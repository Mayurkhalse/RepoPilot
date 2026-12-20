"""Merge executor Lambda (README §5.12).

Safety restriction for v1:
- `merge_policy.enabled` defaults to False.
- `require_explicit_approval` defaults to True so no automated GitHub merge occurs
  without explicit maintainer approval (`maintainer_ack` on the current head SHA).
- Always re-runs `decide_merge` at execution time and passes `expected_sha` to GitHub.
"""

from __future__ import annotations

from dataclasses import dataclass

from core.config import Config
from core.ddb import DynamoDBStore
from core.github_client import GitHubWriteClient
from core.models import Classification, Decision, Evidence, MergeJob, PRFacts, RepoState, utc_now
from core.policy import decide_merge, latest_evidence


@dataclass(frozen=True)
class MergeExecutionResult:
    merged: bool
    decision: Decision
    merge_commit_sha: str | None = None
    uncertain_outcome: bool = False


def _release_lock_safely(store: DynamoDBStore, lock_pk: str, lock_sk: str) -> tuple[bool, str]:
    """Attempt to delete a pre-GitHub merge lock without masking the original error."""
    try:
        store.delete_item(lock_pk, lock_sk)
    except Exception as exc:  # noqa: BLE001 - report release failure explicitly
        return False, f"lock release failed ({type(exc).__name__}); reconciliation required"
    return True, "lock released"


def _merge_lock_key(repo_id: str, pr_number: int) -> tuple[str, str]:
    return f"ITEM#{repo_id}#PR#{pr_number}", "MERGE#LOCK"


def execute_merge(
    *,
    repo_full_name: str,
    job: MergeJob,
    facts: PRFacts,
    cls: Classification,
    evidence: list[Evidence],
    cfg: Config,
    state: RepoState,
    gh_write: GitHubWriteClient | None,
    require_explicit_approval: bool = True,
    store: DynamoDBStore | None = None,
) -> MergeExecutionResult:
    """Re-validate invariants, acquire conditional merge lock, and execute SHA-bound merge.

    Note: DynamoDB conditional claims prevent concurrent RepoPilot merge workers and make
    in-flight merges visible to `/veto`, but cannot make the external GitHub REST call
    strictly atomic with DynamoDB. Uncertain external failures are persisted explicitly
    for reconciliation instead of silently releasing the lock.
    """
    if not state.session_active:
        return MergeExecutionResult(
            merged=False,
            decision=Decision(
                allowed=False, rule="session_inactive", reason="holiday session inactive"
            ),
        )
    if store is None:
        return MergeExecutionResult(
            merged=False,
            decision=Decision(
                allowed=False,
                rule="store_unavailable",
                reason="persistent store required for veto, rescreen, and merge-lock checks",
            ),
        )
    try:
        veto_marker = store.get_item(
            f"ITEM#{job.repo_id}#PR#{facts.number}",
            "VETO#ACTIVE",
            consistent_read=True,
        )
        pr_record = store.get_item(
            f"REPO#{job.repo_id}",
            f"ITEM#pr#{facts.number}",
            consistent_read=True,
        )
    except Exception as exc:  # noqa: BLE001 - fail closed on persistent store failure
        return MergeExecutionResult(
            merged=False,
            decision=Decision(
                allowed=False,
                rule="store_read_failed",
                reason=f"failed to read persistent merge checks ({type(exc).__name__})",
            ),
        )
    if veto_marker is not None:
        vetoed_by = veto_marker.get("vetoed_by", "maintainer")
        return MergeExecutionResult(
            merged=False,
            decision=Decision(
                allowed=False,
                rule="vetoed",
                reason=f"persistent veto active (by {vetoed_by})",
            ),
        )
    # Mandatory quarantine rescreen gate (P1V-003)
    if pr_record is not None and pr_record.get("requires_rescreen") is True:
        return MergeExecutionResult(
            merged=False,
            decision=Decision(
                allowed=False,
                rule="rescreen_required",
                reason="released quarantined PR requires fresh screening before merge",
            ),
        )
    if job.status == "vetoed":
        return MergeExecutionResult(
            merged=False,
            decision=Decision(allowed=False, rule="vetoed", reason="maintainer vetoed this merge"),
        )
    if facts.head_sha != job.verified_sha:
        return MergeExecutionResult(
            merged=False,
            decision=Decision(
                allowed=False,
                rule="sha_mismatch",
                reason=f"head SHA moved ({facts.head_sha} != {job.verified_sha})",
            ),
        )

    decision = decide_merge(facts, cls, evidence, cfg, state)
    if not decision.allowed:
        return MergeExecutionResult(merged=False, decision=decision)

    if require_explicit_approval:
        ack = latest_evidence(evidence, "maintainer_ack", head_sha=facts.head_sha)
        if ack is None or ack.status != "pass":
            return MergeExecutionResult(
                merged=False,
                decision=Decision(
                    allowed=False,
                    rule="explicit_approval_required",
                    reason="initial release requires explicit maintainer_ack before merging",
                ),
            )

    if gh_write is None:
        return MergeExecutionResult(
            merged=False,
            decision=Decision(
                allowed=False,
                rule="write_client_unavailable",
                reason="GitHub write client not configured",
            ),
        )

    # Atomic conditional merge claim visible to concurrent workers & /veto
    lock_pk, lock_sk = _merge_lock_key(job.repo_id, facts.number)
    try:
        claimed = store.put_item(
            {
                "PK": lock_pk,
                "SK": lock_sk,
                "job_id": job.job_id,
                "head_sha": facts.head_sha,
                "status": "merging",
                "claimed_at": utc_now().isoformat(),
            },
            if_not_exists=True,
        )
    except Exception as exc:  # noqa: BLE001 - fail closed if lock claim fails
        return MergeExecutionResult(
            merged=False,
            decision=Decision(
                allowed=False,
                rule="store_read_failed",
                reason=f"failed to claim merge lock ({type(exc).__name__})",
            ),
        )
    if not claimed:
        return MergeExecutionResult(
            merged=False,
            decision=Decision(
                allowed=False,
                rule="merge_lock_contended",
                reason="another merge claim or uncertain outcome already exists for this PR",
            ),
        )
    # Re-check veto marker immediately AFTER winning the lock to narrow the race window
    try:
        post_lock_veto = store.get_item(
            f"ITEM#{job.repo_id}#PR#{facts.number}",
            "VETO#ACTIVE",
            consistent_read=True,
        )
    except Exception as exc:  # noqa: BLE001 - release lock before external call and fail closed
        released, release_note = _release_lock_safely(store, lock_pk, lock_sk)
        return MergeExecutionResult(
            merged=False,
            uncertain_outcome=not released,
            decision=Decision(
                allowed=False,
                rule="store_read_failed",
                reason=f"post-lock veto check failed ({type(exc).__name__}); {release_note}",
            ),
        )
    if post_lock_veto is not None:
        released, release_note = _release_lock_safely(store, lock_pk, lock_sk)
        return MergeExecutionResult(
            merged=False,
            uncertain_outcome=not released,
            decision=Decision(
                allowed=False,
                rule="vetoed",
                reason=f"veto arrived before external merge call; {release_note}",
            ),
        )

    try:
        resp = gh_write.merge_pull_request(
            repo_full_name,
            facts.number,
            expected_sha=facts.head_sha,
            method=cfg.merge_policy.method,
        )
    except Exception as exc:  # noqa: BLE001 - preserve lock on uncertain external outcome
        if store is not None:
            store.put_item(
                {
                    "PK": lock_pk,
                    "SK": lock_sk,
                    "job_id": job.job_id,
                    "head_sha": facts.head_sha,
                    "status": "uncertain_external_outcome",
                    "error": type(exc).__name__,
                    "updated_at": utc_now().isoformat(),
                }
            )
        return MergeExecutionResult(
            merged=False,
            uncertain_outcome=True,
            decision=Decision(
                allowed=False,
                rule="external_merge_uncertain",
                reason=f"GitHub merge call failed ({type(exc).__name__}); reconciliation required",
            ),
        )

    merge_sha = str(resp.get("sha", ""))
    if store is not None:
        store.put_item(
            {
                "PK": lock_pk,
                "SK": lock_sk,
                "job_id": job.job_id,
                "head_sha": facts.head_sha,
                "status": "merged",
                "merge_commit_sha": merge_sha,
                "completed_at": utc_now().isoformat(),
            }
        )
    return MergeExecutionResult(
        merged=True,
        decision=decision,
        merge_commit_sha=merge_sha,
    )


def lambda_handler(event: dict[str, object], context: object) -> dict[str, object]:
    """AWS Lambda entry point for re-validated, SHA-bound merge execution."""
    from typing import Any

    from core.config import RuntimeSettings
    from core.ddb import BotoDynamoDBStore, verify_repo_installation_binding
    from core.errors import AuthorizationError
    from core.github_client import GitHubRESTClient, mint_installation_token
    from core.secrets import get_secret_string

    payload: dict[str, Any] = event if isinstance(event, dict) else {}
    required = (
        "repo_full_name",
        "installation_id",
        "job",
        "facts",
        "classification",
        "evidence",
        "config",
        "state",
    )
    missing = [k for k in required if k not in payload]
    if missing:
        return {"ok": False, "merged": False, "error": f"missing_fields:{missing}"}

    settings = RuntimeSettings()
    if not settings.github_app_id:
        return {"ok": False, "merged": False, "error": "server_misconfigured"}

    job_model = MergeJob.model_validate(payload["job"])
    store = BotoDynamoDBStore(
        settings.ddb_table_name,
        region_name=settings.aws_region,
        endpoint_url=settings.aws_endpoint_url,
    )
    try:
        verify_repo_installation_binding(store, job_model.repo_id, int(payload["installation_id"]))
    except AuthorizationError as exc:
        return {
            "ok": False,
            "merged": False,
            "error": "installation_binding_invalid",
            "message": str(exc),
        }

    private_key_pem = get_secret_string(
        settings.github_app_key_secret_name,
        region_name=settings.aws_region,
        endpoint_url=settings.aws_endpoint_url,
    )
    token = mint_installation_token(
        settings.github_app_id,
        private_key_pem,
        int(payload["installation_id"]),
        permissions={"contents": "write", "pull_requests": "write"},
    )
    gh = GitHubRESTClient(token)
    try:
        res = execute_merge(
            repo_full_name=str(payload["repo_full_name"]),
            job=job_model,
            facts=PRFacts.model_validate(payload["facts"]),
            cls=Classification.model_validate(payload["classification"]),
            evidence=[Evidence.model_validate(e) for e in payload["evidence"]],
            cfg=Config.model_validate(payload["config"]),
            state=RepoState.model_validate(payload["state"]),
            gh_write=gh,
            require_explicit_approval=settings.require_explicit_merge_approval,
            store=store,
        )
        return {
            "ok": True,
            "merged": res.merged,
            "rule": res.decision.rule,
            "reason": res.decision.reason,
            "merge_commit_sha": res.merge_commit_sha,
        }
    finally:
        gh.close()
