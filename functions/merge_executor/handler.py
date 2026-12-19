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
from core.models import Classification, Decision, Evidence, MergeJob, PRFacts, RepoState
from core.policy import decide_merge, latest_evidence


@dataclass(frozen=True)
class MergeExecutionResult:
    merged: bool
    decision: Decision
    merge_commit_sha: str | None = None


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
    """Re-validate all invariants and execute a SHA-bound merge only when authorised."""
    if not state.session_active:
        return MergeExecutionResult(
            merged=False,
            decision=Decision(
                allowed=False, rule="session_inactive", reason="holiday session inactive"
            ),
        )
    if store is not None:
        veto_marker = store.get_item(
            f"ITEM#{job.repo_id}#PR#{facts.number}",
            "VETO#ACTIVE",
            consistent_read=True,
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

    resp = gh_write.merge_pull_request(
        repo_full_name,
        facts.number,
        expected_sha=facts.head_sha,
        method=cfg.merge_policy.method,
    )
    return MergeExecutionResult(
        merged=True,
        decision=decision,
        merge_commit_sha=str(resp.get("sha", "")),
    )


def lambda_handler(event: dict[str, object], context: object) -> dict[str, object]:
    """AWS Lambda entry point for re-validated, SHA-bound merge execution."""
    from typing import Any

    from core.config import RuntimeSettings
    from core.ddb import BotoDynamoDBStore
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
    store = BotoDynamoDBStore(
        settings.ddb_table_name,
        region_name=settings.aws_region,
        endpoint_url=settings.aws_endpoint_url,
    )
    gh = GitHubRESTClient(token)
    try:
        res = execute_merge(
            repo_full_name=str(payload["repo_full_name"]),
            job=MergeJob.model_validate(payload["job"]),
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
