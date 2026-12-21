"""Merge executor Lambda (README §5.12).

Safety restriction for v1:
- `merge_policy.enabled` defaults to False.
- `require_explicit_approval` defaults to True so no automated GitHub merge occurs
  without explicit maintainer approval (`maintainer_ack` on the current head SHA).
- Always re-runs `decide_merge` at execution time and passes `expected_sha` to GitHub.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from core.config import Config
from core.ddb import (
    DynamoDBStore,
    active_session_key,
    breaker_key,
    repo_meta_key,
    session_key,
)
from core.errors import RateLimitExceededError
from core.github_client import GitHubReadClient, GitHubWriteClient
from core.models import (
    Classification,
    Decision,
    Evidence,
    EvidenceStatus,
    MergeJob,
    PRFacts,
    RepoState,
    Verdict,
    trust_tier_from_association,
    utc_now,
)
from core.policy import decide_merge
from core.rate_limit import RateLimiter
from core.s3 import ObjectStore
from functions.event_processor.handler import get_active_incident_level
from plugins.classifiers.rule_based import RuleBasedClassifier


@dataclass(frozen=True)
class MergeExecutionResult:
    merged: bool
    decision: Decision
    merge_commit_sha: str | None = None
    uncertain_outcome: bool = False


_APPROVER_WRITE_PERMISSIONS = frozenset({"admin", "maintain", "write"})


def _verify_approver_permissions(
    gh_read: GitHubReadClient,
    repo_full_name: str,
    approvers: list[str],
) -> tuple[bool, str | None, str | None]:
    """Verify at least one persisted approver currently has repository write permission."""
    saw_api_error = False
    for login in approvers:
        try:
            raw_perm = gh_read.get_user_permission(repo_full_name, login)
        except Exception:  # noqa: BLE001 - fail closed on GitHub API failure
            saw_api_error = True
            continue
        if not isinstance(raw_perm, str) or not raw_perm.strip():
            saw_api_error = True
            continue
        if raw_perm.strip().lower() in _APPROVER_WRITE_PERMISSIONS:
            return True, None, None
    if saw_api_error:
        return (
            False,
            "approver_permission_check_failed",
            "unable to verify current write permission for persisted approver(s)",
        )
    return (
        False,
        "approver_permission_revoked",
        "no persisted approver currently holds repository write permission",
    )


def _release_lock_safely(
    store: DynamoDBStore,
    lock_pk: str,
    lock_sk: str,
    *,
    expected_job_id: str,
) -> tuple[bool, str]:
    """Attempt to delete a pre-GitHub merge lock owned by `expected_job_id`."""
    if not expected_job_id or not str(expected_job_id).strip():
        return False, "lock release skipped (missing job_id); reconciliation required"
    try:
        store.delete_item(lock_pk, lock_sk, expected_job_id=expected_job_id)
    except Exception as exc:  # noqa: BLE001 - report release failure explicitly
        return False, f"lock release failed ({type(exc).__name__}); reconciliation required"
    return True, "lock released"


def _merge_lock_key(repo_id: str, pr_number: int) -> tuple[str, str]:
    return f"ITEM#{repo_id}#PR#{pr_number}", "MERGE#LOCK"


def _parse_breaker_tripped(record: dict[str, Any] | None) -> bool:
    """Parse a REPO#{repo_id} / BREAKER record, failing closed to True if malformed."""
    if record is None:
        return False
    if not isinstance(record, dict):
        return True
    tripped = record.get("tripped")
    if isinstance(tripped, bool):
        return tripped
    return True


def _load_trusted_context(
    store: DynamoDBStore,
    object_store: ObjectStore,
    repo_id: str,
) -> tuple[Config | None, RepoState | None, str | None, str | None]:
    """Load authoritative Config and RepoState from DynamoDB and S3 (fail closed)."""
    try:
        active_pk, active_sk = active_session_key(repo_id)
        active = store.get_item(active_pk, active_sk, consistent_read=True)
    except Exception as exc:  # noqa: BLE001 - fail closed on persistent store failure
        return (
            None,
            None,
            "store_read_failed",
            f"failed to read active session ({type(exc).__name__})",
        )
    if not isinstance(active, dict) or not str(active.get("session_id") or "").strip():
        return None, None, "session_inactive", "no active holiday session"

    session_id = str(active["session_id"]).strip()
    try:
        sess_pk, sess_sk = session_key(repo_id, session_id)
        session = store.get_item(sess_pk, sess_sk, consistent_read=True)
    except Exception as exc:  # noqa: BLE001 - fail closed on persistent store failure
        return (
            None,
            None,
            "store_read_failed",
            f"failed to read session record ({type(exc).__name__})",
        )
    if not isinstance(session, dict) or session.get("status") != "active":
        return None, None, "session_inactive", "active session record missing or not active"

    expected_prefix = f"config-snapshots/{repo_id}/"
    config_s3_key = str(session.get("config_s3_key") or "").strip()
    if (
        not config_s3_key.startswith(expected_prefix)
        or ".." in config_s3_key.split("/")
        or config_s3_key == expected_prefix
    ):
        return (
            None,
            None,
            "config_unavailable",
            "invalid or cross-repository config snapshot key",
        )

    try:
        raw_cfg = object_store.get_text(config_s3_key)
    except Exception as exc:  # noqa: BLE001 - fail closed on S3 read failure
        return (
            None,
            None,
            "config_unavailable",
            f"failed to read config snapshot ({type(exc).__name__})",
        )
    if not raw_cfg:
        return None, None, "config_unavailable", "config snapshot not found"

    try:
        cfg = Config.model_validate_json(raw_cfg)
    except Exception as exc:  # noqa: BLE001 - fail closed on malformed config snapshot
        return (
            None,
            None,
            "config_unavailable",
            f"malformed config snapshot ({type(exc).__name__})",
        )

    try:
        incident_level = get_active_incident_level(store, repo_id)
        breaker_pk, breaker_sk = breaker_key(repo_id)
        breaker_record = store.get_item(breaker_pk, breaker_sk, consistent_read=True)
        breaker_tripped = _parse_breaker_tripped(breaker_record)
        merges_this_hour = RateLimiter(store).get_count(repo_id, "merge")
    except Exception as exc:  # noqa: BLE001 - fail closed on persistent store failure
        return (
            None,
            None,
            "store_read_failed",
            f"failed to read trusted runtime state ({type(exc).__name__})",
        )

    state = RepoState(
        session_active=True,
        incident_level=incident_level,
        breaker_tripped=breaker_tripped,
        merges_this_hour=merges_this_hour,
    )
    return cfg, state, None, None


_VALID_VERDICTS = frozenset({"clean", "suspicious", "blocked"})


def _verify_repo_full_name(
    store: DynamoDBStore,
    repo_id: str,
    event_full_name: str,
) -> tuple[str | None, str | None, str | None]:
    """Return authoritative repository full_name from REPO#{repo_id}/META if it matches."""
    if not event_full_name or not event_full_name.strip():
        return None, "repo_identity_invalid", "missing repository full_name"
    try:
        meta_pk, meta_sk = repo_meta_key(repo_id)
        meta = store.get_item(meta_pk, meta_sk, consistent_read=True)
    except Exception as exc:  # noqa: BLE001 - fail closed on persistent store failure
        return (
            None,
            "store_read_failed",
            f"failed to read repository metadata ({type(exc).__name__})",
        )
    if not isinstance(meta, dict):
        return None, "repo_identity_invalid", "repository metadata not found"
    trusted_full_name = str(meta.get("full_name") or "").strip()
    if not trusted_full_name:
        return None, "repo_identity_invalid", "repository metadata missing full_name"
    if trusted_full_name.lower() != event_full_name.strip().lower():
        return (
            None,
            "repo_identity_mismatch",
            "event repository full_name does not match trusted repository metadata",
        )
    return trusted_full_name, None, None


def _load_latest_guard_verdict(
    store: DynamoDBStore,
    repo_id: str,
    pr_number: int,
    live_head_sha: str,
) -> tuple[Verdict | None, str | None, str | None]:
    """Load the latest persisted VERDICT# for ITEM#{repo_id}#PR#{pr_number} matching live SHA.

    Falls back to legacy lowercase `ITEM#{repo_id}#pr#{pr_number}` if no canonical records exist.
    """
    try:
        rows = store.query_prefix(
            f"ITEM#{repo_id}#PR#{pr_number}",
            "VERDICT#",
            consistent_read=True,
        )
        if not rows:
            rows = store.query_prefix(
                f"ITEM#{repo_id}#pr#{pr_number}",
                "VERDICT#",
                consistent_read=True,
            )
    except Exception as exc:  # noqa: BLE001 - fail closed on persistent store failure
        return (
            None,
            "store_read_failed",
            f"failed to read persisted guard verdict ({type(exc).__name__})",
        )
    dict_rows = [r for r in rows if isinstance(r, dict) and str(r.get("SK") or "")]
    if not dict_rows:
        return None, "guard_verdict_unavailable", "no persisted guard verdict for PR"
    latest = max(dict_rows, key=lambda r: str(r.get("SK") or ""))
    stored_sha = str(latest.get("head_sha") or "").strip()
    if not stored_sha or stored_sha != live_head_sha:
        return (
            None,
            "guard_verdict_stale",
            "latest guard verdict does not match current PR head SHA",
        )
    raw_verdict = str(latest.get("verdict") or "").strip()
    if raw_verdict not in _VALID_VERDICTS:
        return None, "guard_verdict_unavailable", "malformed persisted guard verdict"
    return raw_verdict, None, None  # type: ignore[return-value]


def _reconstruct_trusted_inputs(
    store: DynamoDBStore,
    gh_read: GitHubReadClient,
    *,
    repo_id: str,
    repo_full_name: str,
    pr_number: int,
    verified_sha: str,
    cfg: Config,
) -> tuple[PRFacts | None, Classification | None, list[Evidence], str | None, str | None]:
    """Reconstruct authoritative PRFacts, Classification, and CI Evidence from GitHub + DDB."""
    try:
        pr = gh_read.get_pull_request(repo_full_name, pr_number)
    except Exception as exc:  # noqa: BLE001 - fail closed on GitHub read failure
        return (
            None,
            None,
            [],
            "github_read_failed",
            f"failed to fetch PR #{pr_number} ({type(exc).__name__})",
        )
    if not isinstance(pr, dict) or int(pr.get("number") or 0) != pr_number:
        return (
            None,
            None,
            [],
            "pr_identity_mismatch",
            f"PR identity verification failed #{pr_number}",
        )

    raw_head = pr.get("head")
    raw_base = pr.get("base")
    head: dict[str, Any] = raw_head if isinstance(raw_head, dict) else {}
    base: dict[str, Any] = raw_base if isinstance(raw_base, dict) else {}
    live_head_sha = str(head.get("sha") or "").strip()
    base_sha = str(base.get("sha") or "").strip()
    if not live_head_sha:
        return None, None, [], "sha_mismatch", f"missing live head SHA for PR #{pr_number}"
    if verified_sha != live_head_sha:
        return (
            None,
            None,
            [],
            "sha_mismatch",
            f"verified SHA does not match live PR head ({live_head_sha} != {verified_sha})",
        )

    author_assoc = str(pr.get("author_association") or "NONE")
    trust_tier = trust_tier_from_association(author_assoc)

    try:
        files = gh_read.get_pr_files(repo_full_name, pr_number)
    except Exception as exc:  # noqa: BLE001 - fail closed on incomplete pagination / API error
        return (
            None,
            None,
            [],
            "github_read_failed",
            f"failed to fetch complete PR file list ({type(exc).__name__})",
        )

    additions = sum(int(f.additions) for f in files)
    deletions = sum(int(f.deletions) for f in files)

    guard_verdict, gv_rule, gv_reason = _load_latest_guard_verdict(
        store, repo_id, pr_number, live_head_sha
    )
    if guard_verdict is None:
        return None, None, [], gv_rule or "guard_verdict_unavailable", gv_reason

    trusted_facts = PRFacts(
        number=pr_number,
        base_sha=base_sha,
        head_sha=live_head_sha,
        files=files,
        additions=additions,
        deletions=deletions,
        trust_tier=trust_tier,
        guard_verdict=guard_verdict,
    )
    trusted_cls = RuleBasedClassifier().classify(trusted_facts, cfg)

    try:
        raw_ci = str(gh_read.get_combined_ci_status(repo_full_name, live_head_sha) or "").lower()
    except Exception as exc:  # noqa: BLE001 - fail closed on CI lookup failure
        return (
            None,
            None,
            [],
            "github_read_failed",
            f"failed to fetch CI status ({type(exc).__name__})",
        )
    ci_status: EvidenceStatus = (
        "pass" if raw_ci == "pass" else ("fail" if raw_ci == "fail" else "error")
    )
    # Only authoritative GitHub CI evidence is included.
    # Caller-supplied CI and non-CI evidence (e.g. generated_tests) are never trusted.
    trusted_evidence = [Evidence(kind="ci", status=ci_status, head_sha=live_head_sha)]
    return trusted_facts, trusted_cls, trusted_evidence, None, None


def _recheck_post_lock_state(
    store: DynamoDBStore,
    *,
    repo_id: str,
    pr_number: int,
    require_session_record: bool,
) -> tuple[str | None, str | None]:
    """Re-validate mutable safety gates immediately after acquiring MERGE#LOCK."""
    try:
        if require_session_record:
            active_pk, active_sk = active_session_key(repo_id)
            active = store.get_item(active_pk, active_sk, consistent_read=True)
            if not isinstance(active, dict) or not str(active.get("session_id") or "").strip():
                return "session_inactive", "holiday session became inactive before merge"
            session_id = str(active["session_id"]).strip()
            sess_pk, sess_sk = session_key(repo_id, session_id)
            session = store.get_item(sess_pk, sess_sk, consistent_read=True)
            if not isinstance(session, dict) or session.get("status") != "active":
                return "session_inactive", "active session record missing or not active"
        incident_level = get_active_incident_level(store, repo_id)
        if incident_level > 0:
            return "incident", f"operating level {incident_level} active before merge"
        breaker_pk, breaker_sk = breaker_key(repo_id)
        if _parse_breaker_tripped(store.get_item(breaker_pk, breaker_sk, consistent_read=True)):
            return "circuit_breaker", "circuit breaker tripped before merge"
        pr_record = store.get_item(
            f"REPO#{repo_id}",
            f"ITEM#pr#{pr_number}",
            consistent_read=True,
        )
        if pr_record is not None and pr_record.get("requires_rescreen") is True:
            return "rescreen_required", "PR marked requires_rescreen before merge"
        post_lock_veto = store.get_item(
            f"ITEM#{repo_id}#PR#{pr_number}",
            "VETO#ACTIVE",
            consistent_read=True,
        )
        if post_lock_veto is not None:
            return "vetoed", "veto arrived before external merge call"
    except Exception as exc:  # noqa: BLE001 - fail closed on persistent store failure
        return "store_read_failed", f"post-lock safety check failed ({type(exc).__name__})"
    return None, None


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
    gh_write_factory: Callable[[], GitHubWriteClient] | None = None,
    gh_read: GitHubReadClient | None = None,
    require_explicit_approval: bool = True,
    require_session_record: bool = False,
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
        try:
            ack_rows = store.query_prefix(
                f"ITEM#{job.repo_id}#PR#{facts.number}",
                "ACK#",
                consistent_read=True,
            )
        except Exception as exc:  # noqa: BLE001 - fail closed on persistent store failure
            return MergeExecutionResult(
                merged=False,
                decision=Decision(
                    allowed=False,
                    rule="store_read_failed",
                    reason=f"failed to read persisted approvals ({type(exc).__name__})",
                ),
            )
        matching_approvers: list[str] = []
        seen_approvers: set[str] = set()
        for row in ack_rows:
            if not isinstance(row, dict):
                continue
            user = str(row.get("user") or "").strip()
            if not user:
                continue
            if str(row.get("head_sha") or "").strip() != facts.head_sha:
                continue
            key = user.lower()
            if key not in seen_approvers:
                seen_approvers.add(key)
                matching_approvers.append(user)
        if not matching_approvers:
            return MergeExecutionResult(
                merged=False,
                decision=Decision(
                    allowed=False,
                    rule="explicit_approval_required",
                    reason="initial release requires persisted maintainer ACK on current head SHA",
                ),
            )
        if gh_read is not None:
            perm_ok, perm_rule, perm_reason = _verify_approver_permissions(
                gh_read, repo_full_name, matching_approvers
            )
            if not perm_ok:
                return MergeExecutionResult(
                    merged=False,
                    decision=Decision(
                        allowed=False,
                        rule=perm_rule or "approver_permission_revoked",
                        reason=perm_reason or "approver permission verification failed",
                    ),
                )

    if gh_write is None and gh_write_factory is None:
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
    # Re-check mutable safety gates immediately AFTER winning the lock to narrow the race window.
    deny_rule, deny_reason = _recheck_post_lock_state(
        store,
        repo_id=job.repo_id,
        pr_number=facts.number,
        require_session_record=require_session_record,
    )
    if deny_rule is not None:
        released, release_note = _release_lock_safely(
            store, lock_pk, lock_sk, expected_job_id=job.job_id
        )
        return MergeExecutionResult(
            merged=False,
            uncertain_outcome=not released,
            decision=Decision(
                allowed=False,
                rule=deny_rule,
                reason=f"{deny_reason}; {release_note}",
            ),
        )

    # Atomically reserve hourly merge quota before the external GitHub call.
    # Failed/uncertain attempts are counted conservatively to prevent concurrent bursts.
    try:
        RateLimiter(store).check_and_increment(job.repo_id, "merge", cfg.limits.merges_per_hour)
    except RateLimitExceededError as exc:
        released, release_note = _release_lock_safely(
            store, lock_pk, lock_sk, expected_job_id=job.job_id
        )
        return MergeExecutionResult(
            merged=False,
            uncertain_outcome=not released,
            decision=Decision(
                allowed=False,
                rule="rate_limit",
                reason=f"{exc}; {release_note}",
            ),
        )
    except Exception as exc:  # noqa: BLE001 - release lock before external call and fail closed
        released, release_note = _release_lock_safely(
            store, lock_pk, lock_sk, expected_job_id=job.job_id
        )
        return MergeExecutionResult(
            merged=False,
            uncertain_outcome=not released,
            decision=Decision(
                allowed=False,
                rule="store_read_failed",
                reason=(
                    f"merge rate-limit reservation failed ({type(exc).__name__}); {release_note}"
                ),
            ),
        )

    active_writer = gh_write
    created_writer = False
    if active_writer is None and gh_write_factory is not None:
        try:
            active_writer = gh_write_factory()
            created_writer = True
        except Exception as exc:  # noqa: BLE001 - release lock safely before external merge call
            released, release_note = _release_lock_safely(
                store, lock_pk, lock_sk, expected_job_id=job.job_id
            )
            return MergeExecutionResult(
                merged=False,
                uncertain_outcome=not released,
                decision=Decision(
                    allowed=False,
                    rule="write_token_failed",
                    reason=f"failed to mint write client ({type(exc).__name__}); {release_note}",
                ),
            )
    if active_writer is None:
        released, release_note = _release_lock_safely(
            store, lock_pk, lock_sk, expected_job_id=job.job_id
        )
        return MergeExecutionResult(
            merged=False,
            uncertain_outcome=not released,
            decision=Decision(
                allowed=False,
                rule="write_client_unavailable",
                reason=f"GitHub write client unavailable; {release_note}",
            ),
        )

    try:
        try:
            resp = active_writer.merge_pull_request(
                repo_full_name,
                facts.number,
                expected_sha=facts.head_sha,
                method=cfg.merge_policy.method,
            )
        except Exception as exc:  # noqa: BLE001 - preserve lock on uncertain external outcome
            persist_note = ""
            try:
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
            except Exception as persist_exc:  # noqa: BLE001 - keep existing lock; no secrets
                persist_note = f"; lock status update failed ({type(persist_exc).__name__})"
            return MergeExecutionResult(
                merged=False,
                uncertain_outcome=True,
                decision=Decision(
                    allowed=False,
                    rule="external_merge_uncertain",
                    reason=(
                        f"GitHub merge call failed ({type(exc).__name__}); "
                        f"reconciliation required{persist_note}"
                    ),
                ),
            )

        merge_sha = str(resp.get("sha", ""))
        try:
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
        except Exception as exc:  # noqa: BLE001 - confirmed merge must still report merged=True
            return MergeExecutionResult(
                merged=True,
                uncertain_outcome=True,
                merge_commit_sha=merge_sha,
                decision=Decision(
                    allowed=True,
                    rule="merged_status_persist_failed",
                    reason=(
                        "PR merged on GitHub but failed to persist lock status "
                        f"({type(exc).__name__}); reconciliation required"
                    ),
                ),
            )
        return MergeExecutionResult(
            merged=True,
            decision=decision,
            merge_commit_sha=merge_sha,
        )
    finally:
        if created_writer and hasattr(active_writer, "close"):
            active_writer.close()


def lambda_handler(event: dict[str, object], context: object) -> dict[str, object]:
    """AWS Lambda entry point for re-validated, SHA-bound merge execution."""
    from core.config import RuntimeSettings
    from core.ddb import BotoDynamoDBStore, verify_repo_installation_binding
    from core.errors import AuthorizationError
    from core.github_client import GitHubRESTClient, mint_installation_token
    from core.s3 import BotoS3Store
    from core.secrets import get_secret_string

    if not isinstance(event, dict):
        return {"ok": False, "merged": False, "error": "invalid_event"}

    payload: dict[str, Any] = event
    required = (
        "repo_full_name",
        "installation_id",
        "job",
        "facts",
        "classification",
        "evidence",
    )
    missing = [k for k in required if k not in payload]
    if missing:
        return {"ok": False, "merged": False, "error": f"missing_fields:{missing}"}

    settings = RuntimeSettings()
    if not settings.github_app_id:
        return {"ok": False, "merged": False, "error": "server_misconfigured"}

    try:
        installation_id = int(payload["installation_id"])
        if isinstance(payload["installation_id"], bool) or installation_id <= 0:
            return {"ok": False, "merged": False, "error": "invalid_event"}
        job_model = MergeJob.model_validate(payload["job"])
        facts_input = PRFacts.model_validate(payload["facts"])
    except Exception:  # noqa: BLE001 - avoid leaking raw payload validation details
        return {"ok": False, "merged": False, "error": "invalid_event"}
    if job_model.pr_number != facts_input.number:
        return {
            "ok": False,
            "merged": False,
            "error": "pr_number_mismatch",
            "message": "job.pr_number does not match facts.number",
        }
    store = BotoDynamoDBStore(
        settings.ddb_table_name,
        region_name=settings.aws_region,
        endpoint_url=settings.aws_endpoint_url,
    )
    try:
        verify_repo_installation_binding(store, job_model.repo_id, installation_id)
    except AuthorizationError as exc:
        return {
            "ok": False,
            "merged": False,
            "error": "installation_binding_invalid",
            "message": str(exc),
        }

    trusted_full_name, repo_rule, repo_reason = _verify_repo_full_name(
        store, job_model.repo_id, str(payload["repo_full_name"])
    )
    if trusted_full_name is None:
        return {
            "ok": False,
            "merged": False,
            "error": repo_rule or "repo_identity_invalid",
            "message": repo_reason or "repository identity verification failed",
        }

    object_store = BotoS3Store(
        settings.s3_bucket_name,
        region_name=settings.aws_region,
        endpoint_url=settings.aws_endpoint_url,
    )
    trusted_cfg, trusted_state, err_rule, err_reason = _load_trusted_context(
        store, object_store, job_model.repo_id
    )
    if trusted_cfg is None or trusted_state is None:
        return {
            "ok": True,
            "merged": False,
            "rule": err_rule or "trusted_context_unavailable",
            "reason": err_reason or "unable to load trusted merge configuration or state",
            "merge_commit_sha": None,
        }

    try:
        private_key_pem = get_secret_string(
            settings.github_app_key_secret_name,
            region_name=settings.aws_region,
            endpoint_url=settings.aws_endpoint_url,
        )
    except Exception:  # noqa: BLE001 - never expose secret names or exception details
        return {
            "ok": False,
            "merged": False,
            "error": "secret_retrieval_failed",
            "message": "unable to retrieve GitHub App credentials",
        }

    try:
        read_token = mint_installation_token(
            settings.github_app_id,
            private_key_pem,
            installation_id,
            permissions={
                "pull_requests": "read",
                "checks": "read",
                "statuses": "read",
                "metadata": "read",
            },
        )
    except Exception:  # noqa: BLE001 - never expose key/token details
        return {
            "ok": False,
            "merged": False,
            "error": "token_mint_failed",
            "message": "unable to mint read-only GitHub installation token",
        }

    gh_read = GitHubRESTClient(read_token)
    try:
        trusted_facts, trusted_cls, trusted_evidence, recon_rule, recon_reason = (
            _reconstruct_trusted_inputs(
                store,
                gh_read,
                repo_id=job_model.repo_id,
                repo_full_name=trusted_full_name,
                pr_number=job_model.pr_number,
                verified_sha=job_model.verified_sha,
                cfg=trusted_cfg,
            )
        )
        if trusted_facts is None or trusted_cls is None:
            return {
                "ok": True,
                "merged": False,
                "rule": recon_rule or "trusted_inputs_unavailable",
                "reason": recon_reason or "unable to reconstruct trusted PR inputs",
                "merge_commit_sha": None,
            }

        def _make_write_client() -> GitHubWriteClient:
            write_token = mint_installation_token(
                settings.github_app_id,
                private_key_pem,
                installation_id,
                permissions={
                    "contents": "write",
                    "pull_requests": "write",
                    "metadata": "read",
                },
            )
            return GitHubRESTClient(write_token)

        res = execute_merge(
            repo_full_name=trusted_full_name,
            job=job_model,
            facts=trusted_facts,
            cls=trusted_cls,
            evidence=trusted_evidence,
            cfg=trusted_cfg,
            state=trusted_state,
            gh_write=None,
            gh_write_factory=_make_write_client,
            gh_read=gh_read,
            require_explicit_approval=settings.require_explicit_merge_approval,
            require_session_record=True,
            store=store,
        )
    finally:
        gh_read.close()
    return {
        "ok": True,
        "merged": res.merged,
        "uncertain_outcome": res.uncertain_outcome,
        "rule": res.decision.rule,
        "reason": res.decision.reason,
        "merge_commit_sha": res.merge_commit_sha,
    }
