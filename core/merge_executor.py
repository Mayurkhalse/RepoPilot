"""Durable, approval-gated MergeExecutor PR-creation workflow.

Safety invariants:
- Disabled by default (`MERGE_EXECUTOR_ENABLED=false`).
- Creates a dedicated branch, commits explicitly approved changes, and opens a pull request.
- **NEVER merges any pull request automatically** (`autoMergeAllowed` is always `False`).
- Requires explicit human approval bound to the canonical proposal SHA-256 digest.
- No single API call may both approve and execute a proposal.
- Revalidates repository policy, hard floors, active incident level, approval freshness,
  installation binding, and base branch SHA immediately before writing.
- Runs safe AST syntax checks only when `SANDBOX_EXECUTION_ENABLED=False` (no arbitrary code).
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
import time
from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from core.ddb import repo_meta_key, verify_repo_installation_binding
from core.errors import AuthorizationError, ExternalServiceError
from core.github_client import BranchNotFoundError
from core.ids import new_ulid
from core.intelligence.jobs import NonRetryableJobError, normalize_and_validate_rel_path
from core.logging import get_logger, log_event
from core.models import utc_now

_logger = get_logger(__name__)

_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")
_BRANCH_RE = re.compile(r"^[A-Za-z0-9._/\-]{1,120}$")

APPROVAL_TTL_SECONDS = 24 * 3600
EXECUTION_LOCK_TTL_SECONDS = 300
MAX_PROPOSAL_CHANGES = 20
MAX_PROPOSAL_FILE_CHARS = 100_000
MAX_PROPOSAL_TOTAL_CHARS = 250_000

EXECUTION_STATES = frozenset(
    {
        "pending_approval",
        "approved",
        "queued",
        "validating",
        "executing",
        "branch_created",
        "pull_request_created",
        "completed",
        "rejected",
        "failed",
        "cancelled",
        "stale",
    }
)

ACTIVE_EXECUTION_STATES = frozenset(
    {"queued", "validating", "executing", "branch_created", "pull_request_created"}
)

LEGAL_TRANSITIONS: dict[str, frozenset[str]] = {
    "pending_approval": frozenset({"approved", "rejected", "cancelled", "stale"}),
    "approved": frozenset({"queued", "rejected", "cancelled", "stale"}),
    "queued": frozenset({"validating", "cancelled", "failed", "stale"}),
    "validating": frozenset({"executing", "failed", "cancelled", "stale"}),
    "executing": frozenset({"branch_created", "failed", "cancelled", "stale"}),
    "branch_created": frozenset({"pull_request_created", "failed", "cancelled"}),
    "pull_request_created": frozenset({"completed", "failed"}),
    "completed": frozenset(),
    "rejected": frozenset(),
    "failed": frozenset(),
    "cancelled": frozenset(),
    "stale": frozenset(),
}

_PROHIBITED_FILENAMES = frozenset(
    {
        ".env",
        ".env.local",
        ".env.production",
        "id_rsa",
        "id_ed25519",
        "credentials.json",
    }
)
_PROHIBITED_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".keystore")
_PROHIBITED_PREFIXES = (".git/", ".github/workflows/")

REQUIRED_WRITE_PERMISSIONS = ("contents:write", "pull_requests:write")


class InvalidStateTransitionError(ValueError):
    """Raised when an execution attempts an illegal state-machine transition."""


class ProposedFileChange(BaseModel):
    """Single explicitly approved file change."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=300)
    content: str = Field(max_length=MAX_PROPOSAL_FILE_CHARS)
    action: Literal["create", "update"] = "update"


class ExecutionProposalCreate(BaseModel):
    """Validated request schema to create a `pending_approval` execution proposal."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=3, max_length=140)
    summary: str = Field(default="", max_length=2000)
    base_branch: str = Field(default="main", min_length=1, max_length=120)
    expected_base_sha: str = Field(min_length=7, max_length=64)
    changes: list[ProposedFileChange] = Field(min_length=1, max_length=MAX_PROPOSAL_CHANGES)
    source_ref: str = Field(default="", max_length=200)


def validate_safe_change_path(raw_path: str) -> str:
    """Validate path against traversal and prohibited secret/workflow file patterns."""
    clean = normalize_and_validate_rel_path(raw_path)
    lower = clean.lower()
    filename = lower.rsplit("/", 1)[-1]
    if filename in _PROHIBITED_FILENAMES or filename.startswith(".env."):
        raise NonRetryableJobError(f"prohibited_file_path:{clean}")
    if lower.endswith(_PROHIBITED_SUFFIXES):
        raise NonRetryableJobError(f"prohibited_file_extension:{clean}")
    if any(lower.startswith(prefix) for prefix in _PROHIBITED_PREFIXES):
        raise NonRetryableJobError(f"prohibited_file_directory:{clean}")
    return clean


def compute_proposal_digest(
    *,
    base_branch: str,
    expected_base_sha: str,
    changes: list[dict[str, Any]],
) -> str:
    """Return canonical SHA-256 digest binding approval to exact proposal content."""
    normalized = sorted(
        (
            str(c["path"]),
            str(c.get("action") or "update"),
            hashlib.sha256(str(c["content"]).encode("utf-8")).hexdigest(),
        )
        for c in changes
    )
    payload = json.dumps(
        {
            "base_branch": base_branch,
            "expected_base_sha": expected_base_sha,
            "changes": normalized,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _execution_sk(exec_id: str) -> str:
    return f"MERGE_EXEC#{exec_id}"


def _audit_sk(exec_id: str, seq: int) -> str:
    return f"MERGE_EXEC_AUDIT#{exec_id}#{seq:04d}"


def _lock_sk() -> str:
    return "MERGE_EXEC_LOCK#ACTIVE"


def _git_blob_sha(content: str) -> str:
    """Compute canonical Git SHA-1 blob digest for idempotent commit reconciliation (ME-M2)."""
    raw = content.encode("utf-8")
    header = f"blob {len(raw)}\0".encode("ascii")
    return hashlib.sha1(header + raw, usedforsecurity=False).hexdigest()


def _branch_name_for(exec_id: str) -> str:
    safe_id = re.sub(r"[^A-Za-z0-9\-]", "", exec_id)[:24].lower()
    return f"repopilot/exec-{safe_id}"


def _safe_notify(
    notification_service: Any | None,
    *,
    repo_id: str,
    event_kind: str,
    dedup_key: str,
    title: str,
    summary: str,
    target: str = "",
) -> None:
    if notification_service is None:
        return
    try:
        notification_service.notify(
            repo_id=repo_id,
            event_kind=event_kind,
            dedup_key=dedup_key,
            title=title,
            summary=summary,
            target=target,
        )
    except Exception as exc:  # noqa: BLE001 - never block execution state updates
        log_event(
            _logger,
            30,
            "MergeExecutor notification failed",
            repo_id=repo_id,
            event_kind=event_kind,
            error=type(exc).__name__,
        )


def _record_activity(
    store: Any,
    *,
    repo_id: str,
    actor: str,
    event_type: str,
    summary: str,
    details: dict[str, Any] | None = None,
) -> None:
    try:
        aid = new_ulid()
        store.put_item(
            {
                "PK": f"REPO#{repo_id}",
                "SK": f"ACTIVITY#{aid}",
                "id": aid,
                "repo_id": repo_id,
                "event_type": event_type,
                "actor": actor,
                "summary": summary[:300],
                "details": details or {},
                "created_at": utc_now().isoformat(),
            }
        )
    except Exception as exc:  # noqa: BLE001
        log_event(
            _logger,
            30,
            "Failed recording MergeExecutor activity",
            repo_id=repo_id,
            error=type(exc).__name__,
        )


def transition_execution_state(
    store: Any,
    record: dict[str, Any],
    new_state: str,
    *,
    actor: str,
    reason: str = "",
    extra_updates: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate and persist a legal state transition with immutable audit entry."""
    current = str(record.get("status") or "")
    if new_state not in EXECUTION_STATES:
        raise InvalidStateTransitionError(f"unknown_state:{new_state}")
    allowed = LEGAL_TRANSITIONS.get(current, frozenset())
    if new_state not in allowed:
        raise InvalidStateTransitionError(f"illegal_transition:{current}->{new_state}")
    now_iso = utc_now().isoformat()
    audit_log = list(record.get("auditLog") or [])
    seq = len(audit_log) + 1
    entry = {
        "seq": seq,
        "from": current,
        "to": new_state,
        "actor": actor,
        "reason": reason[:300],
        "at": now_iso,
    }
    audit_log.append(entry)
    updated = dict(record)
    updated.update(extra_updates or {})
    updated["status"] = new_state
    updated["auditLog"] = audit_log
    updated["updated_at"] = now_iso
    if reason:
        updated["lastReason"] = reason[:300]
    store.put_item(updated)
    store.put_item(
        {
            "PK": f"REPO#{record['repoId']}",
            "SK": _audit_sk(str(record["execId"]), seq),
            "execId": record["execId"],
            **entry,
        }
    )
    return updated


def create_execution_proposal(
    store: Any,
    *,
    repo_id: str,
    actor: str,
    data: ExecutionProposalCreate,
) -> dict[str, Any]:
    """Create a validated `pending_approval` proposal (never auto-approved)."""
    if not _SHA_RE.match(data.expected_base_sha):
        raise NonRetryableJobError("invalid_expected_base_sha")
    if not _BRANCH_RE.match(data.base_branch) or ".." in data.base_branch:
        raise NonRetryableJobError("invalid_base_branch")
    clean_changes: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    total_chars = 0
    for ch in data.changes:
        clean_path = validate_safe_change_path(ch.path)
        if clean_path in seen_paths:
            raise NonRetryableJobError(f"duplicate_change_path:{clean_path}")
        seen_paths.add(clean_path)
        total_chars += len(ch.content)
        if total_chars > MAX_PROPOSAL_TOTAL_CHARS:
            raise NonRetryableJobError("proposal_changes_too_large")
        clean_changes.append({"path": clean_path, "content": ch.content, "action": ch.action})

    digest = compute_proposal_digest(
        base_branch=data.base_branch,
        expected_base_sha=data.expected_base_sha,
        changes=clean_changes,
    )
    exec_id = new_ulid()
    now_iso = utc_now().isoformat()
    branch_name = _branch_name_for(exec_id)
    record: dict[str, Any] = {
        "PK": f"REPO#{repo_id}",
        "SK": _execution_sk(exec_id),
        "execId": exec_id,
        "repoId": repo_id,
        "title": data.title,
        "summary": data.summary,
        "sourceRef": data.source_ref,
        "baseBranch": data.base_branch,
        "expectedBaseSha": data.expected_base_sha,
        "executionBranch": branch_name,
        "changes": clean_changes,
        "changedFiles": [c["path"] for c in clean_changes],
        "proposalDigest": digest,
        "status": "pending_approval",
        "autoMergeAllowed": False,
        "createdBy": actor,
        "approval": None,
        "validation": None,
        "headCommitSha": None,
        "pullRequestNumber": None,
        "pullRequestUrl": None,
        "failureReason": None,
        "auditLog": [
            {
                "seq": 1,
                "from": None,
                "to": "pending_approval",
                "actor": actor,
                "reason": "proposal_created",
                "at": now_iso,
            }
        ],
        "created_at": now_iso,
        "updated_at": now_iso,
    }
    store.put_item(record)
    store.put_item(
        {
            "PK": f"REPO#{repo_id}",
            "SK": _audit_sk(exec_id, 1),
            "execId": exec_id,
            **record["auditLog"][0],
        }
    )
    _record_activity(
        store,
        repo_id=repo_id,
        actor=actor,
        event_type="merge_execution_proposed",
        summary=f"Proposed execution: {data.title} ({len(clean_changes)} files)",
        details={"execId": exec_id, "baseBranch": data.base_branch, "autoMergeAllowed": False},
    )
    return record


def get_execution_record(store: Any, repo_id: str, exec_id: str) -> dict[str, Any] | None:
    row = store.get_item(f"REPO#{repo_id}", _execution_sk(exec_id), consistent_read=True)
    return row if isinstance(row, dict) else None


def approve_execution_proposal(
    store: Any,
    *,
    repo_id: str,
    exec_id: str,
    approver: str,
    proposal_digest: str,
    note: str = "",
    require_distinct_approver: bool = True,
) -> dict[str, Any]:
    """Explicitly approve a `pending_approval` proposal bound to its exact digest."""
    record = get_execution_record(store, repo_id, exec_id)
    if record is None:
        raise KeyError("execution_not_found")
    if require_distinct_approver and str(record.get("createdBy") or "") == approver:
        raise NonRetryableJobError("self_approval_forbidden")
    live_digest = compute_proposal_digest(
        base_branch=str(record["baseBranch"]),
        expected_base_sha=str(record["expectedBaseSha"]),
        changes=list(record.get("changes") or []),
    )
    if proposal_digest != live_digest or proposal_digest != str(record.get("proposalDigest")):
        raise NonRetryableJobError("proposal_digest_mismatch")
    now_ts = int(time.time())
    approval = {
        "approvedBy": approver,
        "approvedAt": utc_now().isoformat(),
        "approvedAtEpoch": now_ts,
        "expiresAtEpoch": now_ts + APPROVAL_TTL_SECONDS,
        "proposalDigest": live_digest,
        "note": note[:300],
    }
    updated = transition_execution_state(
        store,
        record,
        "approved",
        actor=approver,
        reason=note or "explicit_human_approval",
        extra_updates={"approval": approval},
    )
    _record_activity(
        store,
        repo_id=repo_id,
        actor=approver,
        event_type="merge_execution_approved",
        summary=f"Approved execution {exec_id[:10]} ({record['title']})",
        details={"execId": exec_id, "proposalDigest": live_digest},
    )
    return updated


def reject_execution_proposal(
    store: Any,
    *,
    repo_id: str,
    exec_id: str,
    actor: str,
    reason: str = "",
) -> dict[str, Any]:
    record = get_execution_record(store, repo_id, exec_id)
    if record is None:
        raise KeyError("execution_not_found")
    return transition_execution_state(
        store,
        record,
        "rejected",
        actor=actor,
        reason=reason or "explicitly_rejected",
    )


def cancel_execution(
    store: Any,
    *,
    repo_id: str,
    exec_id: str,
    actor: str,
    reason: str = "",
) -> dict[str, Any]:
    record = get_execution_record(store, repo_id, exec_id)
    if record is None:
        raise KeyError("execution_not_found")
    return transition_execution_state(
        store,
        record,
        "cancelled",
        actor=actor,
        reason=reason or "cancelled_by_user",
    )


def verify_approval_valid(record: dict[str, Any], *, now_epoch: int | None = None) -> None:
    """Verify approval exists, matches live canonical digest, and has not expired."""
    approval = record.get("approval")
    if not isinstance(approval, dict) or not approval.get("approvedBy"):
        raise NonRetryableJobError("missing_explicit_approval")
    now_ts = int(time.time()) if now_epoch is None else now_epoch
    if int(approval.get("expiresAtEpoch") or 0) <= now_ts:
        raise NonRetryableJobError("approval_expired")
    live_digest = compute_proposal_digest(
        base_branch=str(record["baseBranch"]),
        expected_base_sha=str(record["expectedBaseSha"]),
        changes=list(record.get("changes") or []),
    )
    if approval.get("proposalDigest") != live_digest or record.get("proposalDigest") != live_digest:
        raise NonRetryableJobError("proposal_modified_after_approval")


def _check_policy_and_incidents(store: Any, repo_id: str) -> None:
    """Revalidate repository policy, hard floors, and active incident level."""
    from functions.event_processor.handler import get_active_incident_level

    incident_level = get_active_incident_level(store, repo_id)
    if incident_level >= 2:
        raise NonRetryableJobError(f"blocked_by_incident_level_{incident_level}")
    saved = store.get_item(f"REPO#{repo_id}", "POLICY#CURRENT", consistent_read=True)
    if isinstance(saved, dict) and isinstance(saved.get("config"), dict):
        cfg = saved["config"]
        merge_pol = cfg.get("merge_policy")
        if isinstance(merge_pol, dict) and merge_pol.get("vetoed") is True:
            raise NonRetryableJobError("blocked_by_policy_veto")


def _run_safe_validation(changes: list[dict[str, Any]]) -> dict[str, Any]:
    """Run safe in-process syntax validation only (never executes untrusted repo code)."""
    checked: list[dict[str, Any]] = []
    for ch in changes:
        path = validate_safe_change_path(str(ch["path"]))
        content = str(ch["content"])
        if path.endswith(".py"):
            try:
                ast.parse(content, filename=path)
            except SyntaxError as exc:
                raise NonRetryableJobError(f"python_syntax_error:{path}:{exc.lineno}") from exc
            checked.append({"path": path, "check": "python_ast", "status": "passed"})
        elif path.endswith(".json"):
            try:
                json.loads(content)
            except json.JSONDecodeError as exc:
                raise NonRetryableJobError(f"json_syntax_error:{path}:{exc.lineno}") from exc
            checked.append({"path": path, "check": "json_parse", "status": "passed"})
        else:
            checked.append({"path": path, "check": "path_only", "status": "passed"})
    return {"mode": "safe_syntax_only", "codeExecuted": False, "results": checked}


def _acquire_repo_lock(store: Any, repo_id: str, exec_id: str) -> bool:
    pk, sk = f"REPO#{repo_id}", _lock_sk()
    now_ts = int(time.time())
    existing = store.get_item(pk, sk, consistent_read=True)
    if isinstance(existing, dict):
        if str(existing.get("job_id") or "") == exec_id:
            return True
        if int(existing.get("ttl") or 0) > now_ts:
            return False
        stale_owner = str(existing.get("job_id") or "")
        try:
            if stale_owner:
                store.delete_item(pk, sk, expected_job_id=stale_owner)
            else:
                store.delete_item(pk, sk)
        except ExternalServiceError:
            return False
    return bool(
        store.put_item(
            {"PK": pk, "SK": sk, "job_id": exec_id, "ttl": now_ts + EXECUTION_LOCK_TTL_SECONDS},
            if_not_exists=True,
        )
    )


def _release_repo_lock(store: Any, repo_id: str, exec_id: str) -> None:
    try:
        store.delete_item(f"REPO#{repo_id}", _lock_sk(), expected_job_id=exec_id)
    except ExternalServiceError:
        pass


def _record_retry_audit(
    store: Any,
    record: dict[str, Any],
    *,
    actor: str,
    error_name: str,
) -> dict[str, Any]:
    """ME-M1: Record a transient retryable failure WITHOUT transitioning to terminal `failed`."""
    now_iso = utc_now().isoformat()
    audit_log = list(record.get("auditLog") or [])
    seq = len(audit_log) + 1
    current = str(record.get("status") or "")
    retry_count = int(record.get("retryCount") or 0) + 1
    entry = {
        "seq": seq,
        "from": current,
        "to": current,
        "actor": actor,
        "reason": f"transient_retry:{error_name}"[:300],
        "at": now_iso,
    }
    audit_log.append(entry)
    updated = dict(record)
    updated["auditLog"] = audit_log
    updated["retryCount"] = retry_count
    updated["lastRetryError"] = error_name[:120]
    updated["updated_at"] = now_iso
    store.put_item(updated)
    store.put_item(
        {
            "PK": f"REPO#{record['repoId']}",
            "SK": _audit_sk(str(record["execId"]), seq),
            "execId": record["execId"],
            **entry,
        }
    )
    return updated


def execute_merge_proposal(
    *,
    store: Any,
    repo_id: str,
    exec_id: str,
    actor: str,
    merge_executor_enabled: bool,
    gh_write_factory: Callable[[str, int], Any] | None = None,
    permission_preflight: Callable[[int], dict[str, bool]] | None = None,
    notification_service: Any | None = None,
    is_final_attempt: bool = False,
) -> dict[str, Any]:
    """Execute an approved proposal by creating a branch, commits, and PR (NEVER merges)."""
    if not merge_executor_enabled:
        raise NonRetryableJobError("merge_executor_disabled")

    record = get_execution_record(store, repo_id, exec_id)
    if record is None:
        raise NonRetryableJobError("execution_not_found")
    if record["status"] in {"cancelled", "rejected", "stale", "completed"}:
        return record

    if not _acquire_repo_lock(store, repo_id, exec_id):
        raise ExternalServiceError("repo_execution_lock_busy")

    try:
        # Re-read under lock so concurrent cancel/reject cannot be bypassed by retry.
        record = get_execution_record(store, repo_id, exec_id) or record
        if record["status"] in {"cancelled", "rejected", "stale", "completed"}:
            return record

        # Step 1: Verify approval & policy before moving to validating
        try:
            verify_approval_valid(record)
        except NonRetryableJobError as exc:
            if str(exc) in {"approval_expired", "proposal_modified_after_approval"}:
                transition_execution_state(
                    store,
                    record,
                    "stale",
                    actor=actor,
                    reason=str(exc),
                    extra_updates={"failureReason": str(exc)},
                )
            else:
                transition_execution_state(
                    store,
                    record,
                    "failed",
                    actor=actor,
                    reason=str(exc),
                    extra_updates={"failureReason": str(exc)},
                )
            raise

        if record["status"] in {"approved", "queued"}:
            if record["status"] == "approved":
                record = transition_execution_state(
                    store, record, "queued", actor=actor, reason="dispatched_to_worker"
                )
            record = transition_execution_state(
                store, record, "validating", actor=actor, reason="revalidating_policy_and_paths"
            )

        try:
            _check_policy_and_incidents(store, repo_id)
            validation = _run_safe_validation(list(record.get("changes") or []))
            # Trusted server-side installation binding verification (never client-supplied)
            binding = store.get_item(*repo_meta_key(repo_id), consistent_read=True)
            if not isinstance(binding, dict):
                raise AuthorizationError(f"missing_installation_binding:{repo_id}")
            inst_id = int(binding.get("installation_id") or 0)
            full_name = str(binding.get("full_name") or "")
            if inst_id <= 0 or not full_name:
                raise AuthorizationError(f"incomplete_installation_binding:{repo_id}")
            verify_repo_installation_binding(store, repo_id, inst_id)

            # ME-H1: Mandatory permission preflight BEFORE any write call (fail closed).
            if permission_preflight is None or not callable(permission_preflight):
                raise NonRetryableJobError("permission_preflight_required")
            try:
                perms = permission_preflight(inst_id)
            except Exception as exc:
                raise NonRetryableJobError(
                    f"permission_preflight_failed:{type(exc).__name__}"
                ) from exc
            if not isinstance(perms, dict):
                raise NonRetryableJobError("permission_preflight_invalid_response")
            missing = [p for p in REQUIRED_WRITE_PERMISSIONS if not perms.get(p)]
            if missing:
                raise NonRetryableJobError(f"missing_github_permissions:{','.join(missing)}")

            if gh_write_factory is None:
                raise NonRetryableJobError("github_write_client_unavailable")

            exec_branch = str(record["executionBranch"])
            if not re.match(r"^repopilot/exec-[a-z0-9\-]{1,24}$", exec_branch):
                raise NonRetryableJobError("invalid_execution_branch_name")

            if record["status"] == "validating":
                record = transition_execution_state(
                    store,
                    record,
                    "executing",
                    actor=actor,
                    reason="validation_passed",
                    extra_updates={"validation": validation},
                )

            gh = gh_write_factory(repo_id, inst_id)
            try:
                base_branch = str(record["baseBranch"])
                expected_sha = str(record["expectedBaseSha"])
                exec_branch = str(record["executionBranch"])

                # Step 2: Stale-base detection
                live_base_sha = gh.get_branch_sha(full_name, base_branch)
                if live_base_sha != expected_sha:
                    record = transition_execution_state(
                        store,
                        record,
                        "stale",
                        actor=actor,
                        reason=f"stale_base_sha:{live_base_sha[:8]}!={expected_sha[:8]}",
                        extra_updates={"failureReason": "stale_base_sha"},
                    )
                    raise NonRetryableJobError("stale_base_sha")

                # Step 3: Idempotent branch creation (ME-L1: only 404 means missing branch)
                if record["status"] == "executing":
                    existing_branch_sha: str | None = None
                    try:
                        existing_branch_sha = gh.get_branch_sha(full_name, exec_branch)
                    except BranchNotFoundError:
                        existing_branch_sha = None
                    if not existing_branch_sha:
                        gh.create_branch(full_name, exec_branch, expected_sha)
                    record = transition_execution_state(
                        store,
                        record,
                        "branch_created",
                        actor=actor,
                        reason=f"branch:{exec_branch}",
                    )

                # Step 4: Idempotent commit reconciliation (ME-M2: skip matching Git blob SHAs)
                head_sha = str(record.get("headCommitSha") or expected_sha)
                if record["status"] == "branch_created":
                    for ch in record.get("changes") or []:
                        path = validate_safe_change_path(str(ch["path"]))
                        content_str = str(ch["content"])
                        desired_blob_sha = _git_blob_sha(content_str)
                        existing_sha = gh.get_file_sha(full_name, path, exec_branch)
                        if existing_sha == desired_blob_sha:
                            continue
                        commit_resp = gh.commit_file_change(
                            full_name,
                            path=path,
                            content=content_str,
                            message=f"{record['title']} [exec:{exec_id[:10]}]",
                            branch=exec_branch,
                            sha=existing_sha,
                        )
                        commit_obj = (
                            commit_resp.get("commit") if isinstance(commit_resp, dict) else None
                        )
                        if isinstance(commit_obj, dict) and commit_obj.get("sha"):
                            head_sha = str(commit_obj["sha"])

                # Step 5: Idempotent PR creation (NEVER merges automatically!)
                if record["status"] == "branch_created":
                    owner = full_name.split("/", 1)[0]
                    existing_pr = gh.find_open_pr_by_head(full_name, f"{owner}:{exec_branch}")
                    if existing_pr:
                        pr_num = int(existing_pr.get("number") or 0)
                        pr_url = str(existing_pr.get("html_url") or "")
                    else:
                        approval = record.get("approval") or {}
                        pr_body = (
                            f"### RepoPilot Approved Execution `{exec_id}`\n\n"
                            f"- Proposal: `{record.get('sourceRef') or record['title']}`\n"
                            f"- Approved by: `@{approval.get('approvedBy')}` at "
                            f"`{approval.get('approvedAt')}`\n"
                            f"- Approval digest: `{str(record['proposalDigest'])[:16]}...`\n"
                            f"- Base SHA: `{expected_sha}`\n"
                            f"- Head SHA: `{head_sha}`\n"
                            f"- Validation: `{validation['mode']}` (no untrusted code executed)\n"
                            f"- Changed files: {', '.join(record.get('changedFiles') or [])}\n\n"
                            "> **This PR was opened for human review and will NOT auto-merge.**"
                        )
                        pr_resp = gh.create_pull_request(
                            full_name,
                            title=str(record["title"]),
                            body=pr_body,
                            head=exec_branch,
                            base=base_branch,
                        )
                        pr_num = int(pr_resp.get("number") or 0)
                        pr_url = str(pr_resp.get("html_url") or "")
                    record = transition_execution_state(
                        store,
                        record,
                        "pull_request_created",
                        actor=actor,
                        reason=f"pr#{pr_num}",
                        extra_updates={
                            "headCommitSha": head_sha,
                            "pullRequestNumber": pr_num,
                            "pullRequestUrl": pr_url,
                        },
                    )
            finally:
                gh.close()

            record = transition_execution_state(
                store,
                record,
                "completed",
                actor=actor,
                reason="pull_request_opened_no_auto_merge",
            )
            _record_activity(
                store,
                repo_id=repo_id,
                actor=actor,
                event_type="merge_execution_completed",
                summary=(
                    f"Opened PR #{record.get('pullRequestNumber')} "
                    f"(exec {exec_id[:10]}, no auto-merge)"
                ),
                details={
                    "execId": exec_id,
                    "pullRequestNumber": record.get("pullRequestNumber"),
                    "branch": record.get("executionBranch"),
                    "autoMergeAllowed": False,
                },
            )
            _safe_notify(
                notification_service,
                repo_id=repo_id,
                event_kind="merge_execution_completed",
                dedup_key=f"merge_exec#done#{exec_id}",
                title="Execution PR created (review required)",
                summary=(
                    f"PR #{record.get('pullRequestNumber')} opened on "
                    f"{record.get('executionBranch')}. Auto-merge is disabled."
                ),
                target=f"pr#{record.get('pullRequestNumber')}",
            )
            return record
        except (NonRetryableJobError, AuthorizationError) as exc:
            # Refresh current status before recording failure (avoid illegal double transition)
            latest = get_execution_record(store, repo_id, exec_id) or record
            if latest["status"] not in {"failed", "stale", "cancelled", "completed"}:
                transition_execution_state(
                    store,
                    latest,
                    "failed",
                    actor=actor,
                    reason=str(exc),
                    extra_updates={"failureReason": str(exc)},
                )
            _safe_notify(
                notification_service,
                repo_id=repo_id,
                event_kind="merge_execution_failed",
                dedup_key=f"merge_exec#fail#{exec_id}#{str(exc)[:40]}",
                title="MergeExecutor execution failed",
                summary=f"Execution {exec_id[:10]} stopped safely: {str(exc)[:120]}",
                target=f"exec#{exec_id}",
            )
            raise
        except Exception as exc:
            # ME-M1: Keep transient failures retryable unless this is the final attempt.
            latest = get_execution_record(store, repo_id, exec_id) or record
            if latest["status"] not in {"failed", "stale", "cancelled", "completed"}:
                if is_final_attempt:
                    transition_execution_state(
                        store,
                        latest,
                        "failed",
                        actor=actor,
                        reason=f"retries_exhausted:{type(exc).__name__}",
                        extra_updates={"failureReason": f"retries_exhausted:{type(exc).__name__}"},
                    )
                else:
                    _record_retry_audit(store, latest, actor=actor, error_name=type(exc).__name__)
            raise
    finally:
        _release_repo_lock(store, repo_id, exec_id)


def parse_proposal_create(raw: dict[str, Any]) -> ExecutionProposalCreate:
    try:
        return ExecutionProposalCreate.model_validate(raw)
    except ValidationError as exc:
        raise NonRetryableJobError("invalid_execution_proposal") from exc
