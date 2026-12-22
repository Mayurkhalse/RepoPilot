"""Authenticated REST API for the approval-gated MergeExecutor PR-creation workflow."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from app.auth import require_repo_access
from core.intelligence.jobs import NonRetryableJobError
from core.merge_executor import (
    ACTIVE_EXECUTION_STATES,
    InvalidStateTransitionError,
    approve_execution_proposal,
    cancel_execution,
    create_execution_proposal,
    get_execution_record,
    parse_proposal_create,
    reject_execution_proposal,
    transition_execution_state,
    verify_approval_valid,
)

router = APIRouter(prefix="/api/repos/{repo_id}/merge-executions", tags=["merge-executor"])


class ApproveProposalBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    proposal_digest: str = Field(min_length=16, max_length=128)
    note: str = Field(default="", max_length=300)


class ReasonBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(default="", max_length=300)


def _is_enabled(request: Request) -> bool:
    settings = getattr(request.app.state, "settings", None)
    return bool(getattr(settings, "merge_executor_enabled", False))


def _query_page(
    store: Any,
    pk: str,
    sk_prefix: str,
    *,
    limit: int,
    offset: int,
) -> tuple[list[dict[str, Any]], int]:
    if hasattr(store, "query_prefix_page"):
        rows, total = store.query_prefix_page(pk, sk_prefix, limit=limit, offset=offset)
        return list(rows), int(total)
    all_rows = list(store.query_prefix(pk, sk_prefix))
    all_rows.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
    return all_rows[offset : offset + limit], len(all_rows)


@router.get("")
def list_merge_executions(
    request: Request,
    repo_id: str,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    """List MergeExecutor proposals/executions scoped strictly to `repo_id`."""
    require_repo_access(request, repo_id, write=False)
    rows, total = _query_page(
        request.app.state.store,
        f"REPO#{repo_id}",
        "MERGE_EXEC#",
        limit=limit,
        offset=offset,
    )
    return {
        "executions": rows,
        "total": total,
        "limit": limit,
        "offset": offset,
        "enabled": _is_enabled(request),
        "autoMergeAllowed": False,
    }


@router.post("")
def create_merge_execution_proposal(
    request: Request,
    repo_id: str,
    raw_body: dict[str, Any],
) -> dict[str, Any]:
    """Create a `pending_approval` proposal (never approves or executes)."""
    session, _ = require_repo_access(request, repo_id, min_role="write")
    try:
        parsed = parse_proposal_create(raw_body)
        record = create_execution_proposal(
            request.app.state.store,
            repo_id=repo_id,
            actor=session.github_login,
            data=parsed,
        )
    except NonRetryableJobError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "execution": record}


@router.get("/{exec_id}")
def get_merge_execution(request: Request, repo_id: str, exec_id: str) -> dict[str, Any]:
    require_repo_access(request, repo_id, write=False)
    row = get_execution_record(request.app.state.store, repo_id, exec_id)
    if row is None:
        raise HTTPException(status_code=404, detail="execution_not_found")
    return {"execution": row, "enabled": _is_enabled(request), "autoMergeAllowed": False}


@router.post("/{exec_id}/approve")
def approve_merge_execution(
    request: Request,
    repo_id: str,
    exec_id: str,
    body: ApproveProposalBody,
) -> dict[str, Any]:
    """Explicitly approve a proposal bound to its SHA-256 digest (does NOT execute)."""
    session, _ = require_repo_access(request, repo_id, min_role="write")
    settings = getattr(request.app.state, "settings", None)
    require_distinct = bool(getattr(settings, "merge_executor_require_distinct_approver", True))
    settings = getattr(request.app.state, "settings", None)
    require_distinct = bool(getattr(settings, "merge_executor_require_distinct_approver", True))
    try:
        updated = approve_execution_proposal(
            request.app.state.store,
            repo_id=repo_id,
            exec_id=exec_id,
            approver=session.github_login,
            proposal_digest=body.proposal_digest,
            note=body.note,
            require_distinct_approver=require_distinct,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="execution_not_found") from exc
    except InvalidStateTransitionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except NonRetryableJobError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "execution": updated}


@router.post("/{exec_id}/reject")
def reject_merge_execution(
    request: Request,
    repo_id: str,
    exec_id: str,
    body: ReasonBody,
) -> dict[str, Any]:
    session, _ = require_repo_access(request, repo_id, min_role="write")
    try:
        updated = reject_execution_proposal(
            request.app.state.store,
            repo_id=repo_id,
            exec_id=exec_id,
            actor=session.github_login,
            reason=body.reason,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="execution_not_found") from exc
    except InvalidStateTransitionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"ok": True, "execution": updated}


@router.post("/{exec_id}/execute")
def enqueue_merge_execution(
    request: Request,
    repo_id: str,
    exec_id: str,
) -> dict[str, Any]:
    """Queue an already-approved execution on the durable worker (PR-only, no auto-merge)."""
    session, _ = require_repo_access(request, repo_id, min_role="write")
    if not _is_enabled(request):
        raise HTTPException(status_code=403, detail="merge_executor_disabled")
    store = request.app.state.store
    record = get_execution_record(store, repo_id, exec_id)
    if record is None:
        raise HTTPException(status_code=404, detail="execution_not_found")
    if record["status"] in ACTIVE_EXECUTION_STATES or record["status"] == "completed":
        return {"ok": True, "accepted": False, "execution": record}
    if record["status"] != "approved":
        raise HTTPException(status_code=409, detail=f"execution_not_approved:{record['status']}")
    try:
        verify_approval_valid(record)
    except NonRetryableJobError as exc:
        if str(exc) in {"approval_expired", "proposal_modified_after_approval"}:
            transition_execution_state(
                store,
                record,
                "stale",
                actor=session.github_login,
                reason=str(exc),
                extra_updates={"failureReason": str(exc)},
            )
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    job_queue = getattr(request.app.state, "job_queue", None)
    if job_queue is None:
        raise HTTPException(status_code=503, detail="job_queue_unavailable")
    updated = transition_execution_state(
        store,
        record,
        "queued",
        actor=session.github_login,
        reason="queued_for_worker_execution",
    )
    envelope = {
        "job_type": "merge_execution",
        "event_name": "merge_executor.run",
        "repo_id": repo_id,
        "exec_id": exec_id,
        "actor": session.github_login,
    }
    job_id = str(
        job_queue.send_fifo(
            body=json.dumps(envelope),
            message_group_id=f"{repo_id}#merge_exec",
            deduplication_id=f"merge_exec#{repo_id}#{exec_id}",
        )
    )
    accepted = not job_id.startswith("dedup-")
    return {"ok": True, "accepted": accepted, "jobId": job_id, "execution": updated}


@router.post("/{exec_id}/cancel")
def cancel_merge_execution(
    request: Request,
    repo_id: str,
    exec_id: str,
    body: ReasonBody,
) -> dict[str, Any]:
    session, _ = require_repo_access(request, repo_id, min_role="write")
    try:
        updated = cancel_execution(
            request.app.state.store,
            repo_id=repo_id,
            exec_id=exec_id,
            actor=session.github_login,
            reason=body.reason,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="execution_not_found") from exc
    except InvalidStateTransitionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"ok": True, "execution": updated}
