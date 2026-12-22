"""Authenticated REST API for Milestone 3 Advanced Intelligence (F12–F23)."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.auth import require_repo_access
from core.ids import new_ulid
from core.intelligence.feedback import (
    DEFAULT_FEEDBACK_WINDOW,
    reconcile_advisory_suggestions,
    record_suggestion_decision,
    summarize_feedback,
)
from core.intelligence.health import summarize_contributors
from core.intelligence.jobs import (
    INTELLIGENCE_JOB_TYPES,
    NonRetryableJobError,
    enqueue_intelligence_job,
    run_repository_scan,
    validate_intelligence_job_payload,
)
from core.intelligence.post_merge import correlate_post_merge_failure
from core.intelligence.sandbox import (
    LANGUAGE_ADAPTERS,
    SUPPORTED_FORGES,
    SandboxRunner,
    probe_os_sandbox,
)
from core.intelligence.test_gen import generate_test_proposal
from core.models import utc_now

router = APIRouter(prefix="/api/repos/{repo_id}/intelligence", tags=["intelligence"])


class ScanRequest(BaseModel):
    files: dict[str, str] = Field(default_factory=dict)
    changed_files: list[str] = Field(default_factory=list)
    sha: str = Field(default="", max_length=64)


class EnqueueIntelligenceJobRequest(BaseModel):
    dedup_key: str = Field(default="", max_length=200)
    payload: dict[str, Any] = Field(default_factory=dict)


class SandboxRunRequest(BaseModel):
    language: str = Field(default="python", max_length=32)
    check_name: str = Field(default="syntax", max_length=32)
    ref_sha: str = Field(default="", max_length=64)
    files: dict[str, str] = Field(default_factory=dict)
    timeout_seconds: int = Field(default=15, ge=1, le=60)


class GenerateTestRequest(BaseModel):
    source_path: str = Field(min_length=1, max_length=300)
    source_code: str = Field(min_length=1, max_length=50000)
    pr_number: int = Field(default=0, ge=0)
    head_sha: str = Field(default="", max_length=64)
    run_in_sandbox: bool = False


class PostMergeCheckRequest(BaseModel):
    pr_number: int = Field(gt=0)
    merge_sha: str = Field(min_length=7, max_length=64)
    failure_sha: str = Field(min_length=7, max_length=64)
    ci_conclusion: str = Field(default="failure", max_length=32)


class FeedbackRequest(BaseModel):
    item_ref: str = Field(default="", max_length=100)
    signal_kind: str = Field(min_length=1, max_length=64)
    note: str = Field(default="", max_length=500)


def _store_get_json(store: Any, repo_id: str, sk: str) -> dict[str, Any] | None:
    row = store.get_item(f"REPO#{repo_id}", sk, consistent_read=True)
    return row if isinstance(row, dict) else None


def _query_prefix_page(
    store: Any,
    pk: str,
    sk_prefix: str,
    *,
    limit: int = 25,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    if hasattr(store, "query_prefix_page"):
        rows, total = store.query_prefix_page(pk, sk_prefix, limit=limit, offset=offset)
        return list(rows), int(total)
    all_rows = list(store.query_prefix(pk, sk_prefix))
    all_rows.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
    return all_rows[offset : offset + limit], len(all_rows)


@router.post("/scan")
def scan_repository_intelligence(
    request: Request,
    repo_id: str,
    body: ScanRequest,
) -> dict[str, Any]:
    """Run incremental knowledge-graph, architecture, docs & health analysis."""
    require_repo_access(request, repo_id, min_role="write")
    store = request.app.state.store
    job_queue = getattr(request.app.state, "job_queue", None)
    try:
        result = run_repository_scan(
            store=store,
            repo_id=repo_id,
            files=body.files,
            changed_files=body.changed_files,
            sha=body.sha,
            trigger="api:manual",
            job_queue=job_queue,
            enqueue_health_job=False,
        )
    except ValueError as exc:
        detail = str(exc)
        if detail.startswith("invalid_file_path"):
            raise HTTPException(status_code=400, detail="invalid_file_path") from exc
        raise HTTPException(status_code=400, detail=detail) from exc
    return {"ok": True, **result}


@router.get("/jobs")
def list_intelligence_jobs(
    request: Request,
    repo_id: str,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    """List repository-scoped durable intelligence jobs and latest scan metadata."""
    require_repo_access(request, repo_id, write=False)
    job_queue = getattr(request.app.state, "job_queue", None)
    latest_scan = _store_get_json(request.app.state.store, repo_id, "INTEL#SCAN#LATEST")
    if job_queue is None or not hasattr(job_queue, "list_repo_jobs"):
        return {
            "jobs": [],
            "total": 0,
            "limit": limit,
            "offset": offset,
            "latestScan": latest_scan,
        }
    try:
        rows, total = job_queue.list_repo_jobs(
            repo_id,
            group_key_contains="#intel#",
            limit=limit,
            offset=offset,
        )
    except TypeError:
        rows, total = job_queue.list_repo_jobs(repo_id, limit=limit, offset=offset)
    return {
        "jobs": rows,
        "total": total,
        "limit": limit,
        "offset": offset,
        "latestScan": latest_scan,
    }


@router.post("/jobs/{job_type}")
def enqueue_intelligence_job_route(
    request: Request,
    repo_id: str,
    job_type: str,
    body: EnqueueIntelligenceJobRequest,
) -> dict[str, Any]:
    """Enqueue an idempotent typed intelligence job on the existing durable queue."""
    session, _ = require_repo_access(request, repo_id, min_role="write")
    if job_type not in INTELLIGENCE_JOB_TYPES:
        raise HTTPException(status_code=400, detail="unsupported_intelligence_job_type")
    job_queue = getattr(request.app.state, "job_queue", None)
    if job_queue is None:
        raise HTTPException(status_code=503, detail="job_queue_unavailable")
    payload = dict(body.payload)
    payload.setdefault("actor", session.github_login)
    try:
        validated = validate_intelligence_job_payload(job_type, payload)
    except NonRetryableJobError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    sha = str(validated.get("sha") or validated.get("merge_sha") or validated.get("head_sha") or "")
    dedup_key = body.dedup_key.strip() or f"intel#{job_type}#{repo_id}#{sha or new_ulid()}"
    accepted, job_id = enqueue_intelligence_job(
        job_queue,
        job_type=job_type,
        repo_id=repo_id,
        dedup_key=dedup_key,
        payload=validated,
        trigger=f"api:{session.github_login}",
    )
    return {"ok": True, "accepted": accepted, "jobId": job_id, "jobType": job_type}


@router.get("/architecture")
def get_architecture(request: Request, repo_id: str) -> dict[str, Any]:
    require_repo_access(request, repo_id, write=False)
    row = _store_get_json(request.app.state.store, repo_id, "INTEL#ARCH")
    if row is None:
        return {
            "architecture": {
                "repoId": repo_id,
                "nodeCount": 0,
                "fileCount": 0,
                "edgeCount": 0,
                "cycles": [],
                "hotspots": [],
                "impactedByChange": [],
                "nodes": [],
                "edges": [],
            },
            "updatedAt": None,
        }
    return {"architecture": row.get("data", {}), "updatedAt": row.get("updated_at")}


@router.get("/docs")
def get_docs_intelligence(request: Request, repo_id: str) -> dict[str, Any]:
    require_repo_access(request, repo_id, write=False)
    row = _store_get_json(request.app.state.store, repo_id, "INTEL#DOCS")
    if row is None:
        return {
            "docs": {
                "filesScanned": 0,
                "totalPublicSymbols": 0,
                "documentedSymbols": 0,
                "documentationCoverageRatio": None,
                "formula": "documentedSymbols / totalPublicSymbols",
                "findings": [],
            },
            "updatedAt": None,
        }
    return {"docs": row.get("data", {}), "updatedAt": row.get("updated_at")}


@router.get("/health")
def get_repo_health(
    request: Request,
    repo_id: str,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    require_repo_access(request, repo_id, write=False)
    store = request.app.state.store
    rows, total = _query_prefix_page(
        store, f"REPO#{repo_id}", "INTEL#HEALTH#", limit=limit, offset=offset
    )
    history = [{"createdAt": r.get("created_at"), **(r.get("data") or {})} for r in rows]
    latest = history[0] if history else None
    return {
        "latest": latest,
        "history": history,
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@router.get("/contributors")
def get_contributors_context(request: Request, repo_id: str) -> dict[str, Any]:
    require_repo_access(request, repo_id, write=False)
    store = request.app.state.store
    prs = store.query_prefix(f"REPO#{repo_id}", "ITEM#pr#")
    issues = store.query_prefix(f"REPO#{repo_id}", "ITEM#issue#")
    return summarize_contributors(prs=prs, issues=issues)


@router.get("/languages")
def get_languages_and_forges(request: Request, repo_id: str) -> dict[str, Any]:
    require_repo_access(request, repo_id, write=False)
    row = _store_get_json(request.app.state.store, repo_id, "INTEL#LANGS")
    detected = list((row or {}).get("languages") or [])
    adapters = [
        {
            "language": a.language,
            "extensions": list(a.extensions),
            "checks": sorted(a.verify_commands.keys()),
        }
        for a in LANGUAGE_ADAPTERS.values()
    ]
    return {
        "detected": detected,
        "adapters": adapters,
        "forges": SUPPORTED_FORGES,
        "sandboxHostStatus": probe_os_sandbox(),
    }


@router.get("/sandbox-runs")
def list_sandbox_runs(
    request: Request,
    repo_id: str,
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    require_repo_access(request, repo_id, write=False)
    rows, total = _query_prefix_page(
        request.app.state.store, f"REPO#{repo_id}", "INTEL#SANDBOX#", limit=limit, offset=offset
    )
    return {"runs": rows, "total": total, "limit": limit, "offset": offset}


@router.post("/sandbox-runs")
def execute_sandbox_run(
    request: Request,
    repo_id: str,
    body: SandboxRunRequest,
) -> dict[str, Any]:
    session, _ = require_repo_access(request, repo_id, min_role="admin")
    if len(body.files) > 50:
        raise HTTPException(status_code=400, detail="too_many_files_max_50")
    settings = request.app.state.settings
    execution_enabled = bool(getattr(settings, "sandbox_execution_enabled", False))
    is_syntax_only = (
        body.language.lower().strip() == "python" and body.check_name.lower().strip() == "syntax"
    )
    if not is_syntax_only and not execution_enabled:
        raise HTTPException(
            status_code=403,
            detail="sandbox_execution_disabled",
        )
    runner = SandboxRunner()
    res = runner.run(
        language=body.language,
        check_name=body.check_name,
        files=body.files,
        timeout_seconds=body.timeout_seconds,
        execution_enabled=execution_enabled,
    )
    run_id = new_ulid()
    record = {
        "PK": f"REPO#{repo_id}",
        "SK": f"INTEL#SANDBOX#{run_id}",
        "id": run_id,
        "repoId": repo_id,
        "refSha": body.ref_sha,
        "language": res.language,
        "command": res.command,
        "status": res.status,
        "exitCode": res.exit_code,
        "durationMs": res.duration_ms,
        "timedOut": res.timed_out,
        "outputExcerpt": res.output_excerpt,
        "actor": session.github_login,
        "created_at": utc_now().isoformat(),
    }
    request.app.state.store.put_item(record)
    return {"ok": True, "run": record}


@router.get("/generated-tests")
def list_generated_tests(
    request: Request,
    repo_id: str,
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    require_repo_access(request, repo_id, write=False)
    rows, total = _query_prefix_page(
        request.app.state.store, f"REPO#{repo_id}", "INTEL#GENTEST#", limit=limit, offset=offset
    )
    return {"tests": rows, "total": total, "limit": limit, "offset": offset}


@router.post("/generated-tests")
def create_generated_test(
    request: Request,
    repo_id: str,
    body: GenerateTestRequest,
) -> dict[str, Any]:
    session, _ = require_repo_access(request, repo_id, min_role="write")
    if body.source_path.startswith(("/", "\\")) or ".." in body.source_path.split("/"):
        raise HTTPException(status_code=400, detail="invalid_source_path")
    execution_enabled = bool(
        getattr(request.app.state.settings, "sandbox_execution_enabled", False)
    )
    proposal = generate_test_proposal(
        source_path=body.source_path,
        source_code=body.source_code,
        llm_client=getattr(request.app.state, "llm_client", None),
        run_in_sandbox=body.run_in_sandbox,
        execution_enabled=execution_enabled,
    )
    tid = new_ulid()
    record = {
        "PK": f"REPO#{repo_id}",
        "SK": f"INTEL#GENTEST#{tid}",
        "id": tid,
        "repoId": repo_id,
        "prNumber": body.pr_number,
        "headSha": body.head_sha,
        "filePath": proposal.file_path,
        "testCode": proposal.test_code,
        "rationale": proposal.rationale,
        "status": proposal.status,
        "syntaxValidatedOnly": not execution_enabled,
        "sandboxOutput": proposal.sandbox_output,
        "actor": session.github_login,
        "created_at": utc_now().isoformat(),
    }
    request.app.state.store.put_item(record)
    return {"ok": True, "test": record}


@router.get("/post-merge")
def list_post_merge_events(
    request: Request,
    repo_id: str,
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    require_repo_access(request, repo_id, write=False)
    rows, total = _query_prefix_page(
        request.app.state.store, f"REPO#{repo_id}", "INTEL#POSTMERGE#", limit=limit, offset=offset
    )
    return {"events": rows, "total": total, "limit": limit, "offset": offset}


@router.post("/post-merge/evaluate")
def evaluate_post_merge(
    request: Request,
    repo_id: str,
    body: PostMergeCheckRequest,
) -> dict[str, Any]:
    session, _ = require_repo_access(request, repo_id, min_role="write")
    proposal = correlate_post_merge_failure(
        repo_id=repo_id,
        recent_merges=[{"pr_number": body.pr_number, "merge_sha": body.merge_sha}],
        failure_sha=body.failure_sha,
        ci_conclusion=body.ci_conclusion,
    )
    if proposal is None:
        return {"ok": True, "proposal": None}
    sk = f"INTEL#POSTMERGE#{proposal.merge_sha}"
    store = request.app.state.store
    record = {
        "PK": f"REPO#{repo_id}",
        "SK": sk,
        "repoId": repo_id,
        "prNumber": proposal.pr_number,
        "mergeSha": proposal.merge_sha,
        "failureSha": proposal.failure_sha,
        "correlationNote": proposal.correlation_note,
        "requiresHumanApproval": True,
        "autoMergeAllowed": False,
        "title": proposal.title,
        "body": proposal.body,
        "dedupKey": proposal.dedup_key,
        "status": "revert_proposed",
        "actor": session.github_login,
        "created_at": utc_now().isoformat(),
    }
    inserted = store.put_item(record, if_not_exists=True)
    existing = (
        json.loads(json.dumps(record))
        if inserted
        else (store.get_item(f"REPO#{repo_id}", sk) or record)
    )
    return {"ok": True, "proposal": existing, "idempotentHit": not inserted}


@router.get("/feedback")
def list_feedback(
    request: Request,
    repo_id: str,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    require_repo_access(request, repo_id, write=False)
    store = request.app.state.store
    rows, total = _query_prefix_page(
        store, f"REPO#{repo_id}", "INTEL#FEEDBACK#", limit=limit, offset=offset
    )
    # Aggregate advisory suggestions over a bounded repo-wide recent window (never page-sliced).
    window_rows, _ = _query_prefix_page(
        store, f"REPO#{repo_id}", "INTEL#FEEDBACK#", limit=DEFAULT_FEEDBACK_WINDOW, offset=0
    )
    suggestions = reconcile_advisory_suggestions(
        store, repo_id=repo_id, feedback_window=window_rows
    )
    summary = summarize_feedback(rows, repo_id=repo_id, suggestions=suggestions)
    return {**summary, "total": total, "limit": limit, "offset": offset}


@router.post("/feedback")
def record_feedback(
    request: Request,
    repo_id: str,
    body: FeedbackRequest,
) -> dict[str, Any]:
    session, _ = require_repo_access(request, repo_id, min_role="write")
    store = request.app.state.store
    fid = new_ulid()
    record = {
        "PK": f"REPO#{repo_id}",
        "SK": f"INTEL#FEEDBACK#{fid}",
        "id": fid,
        "repoId": repo_id,
        "itemRef": body.item_ref,
        "signal_kind": body.signal_kind,
        "actor": session.github_login,
        "note": body.note,
        "created_at": utc_now().isoformat(),
    }
    store.put_item(record)
    window_rows, _ = _query_prefix_page(
        store, f"REPO#{repo_id}", "INTEL#FEEDBACK#", limit=DEFAULT_FEEDBACK_WINDOW, offset=0
    )
    reconcile_advisory_suggestions(store, repo_id=repo_id, feedback_window=window_rows)
    return {"ok": True, "feedback": record}


class SuggestionDecisionRequest(BaseModel):
    note: str = Field(default="", max_length=500)


_VALID_SUGGESTION_STATUSES = frozenset({"draft", "approved", "rejected"})
_SUGGESTIONS_FILTER_WINDOW = 200


@router.get("/suggestions")
def list_suggestions(
    request: Request,
    repo_id: str,
    status: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    require_repo_access(request, repo_id, write=False)
    store = request.app.state.store
    if status is not None:
        normalized_status = status.strip().lower()
        if normalized_status not in _VALID_SUGGESTION_STATUSES:
            raise HTTPException(status_code=400, detail="invalid_suggestion_status")
        # Filter within a bounded repo-wide window BEFORE pagination so totals match pages.
        window_rows, raw_total = _query_prefix_page(
            store, f"REPO#{repo_id}", "INTEL#SUGGEST#", limit=_SUGGESTIONS_FILTER_WINDOW, offset=0
        )
        matching = [r for r in window_rows if str(r.get("status") or "") == normalized_status]
        filtered_total = len(matching)
        page_rows = matching[offset : offset + limit]
        return {
            "suggestions": page_rows,
            "policyMutationMode": "advisory_only",
            "autoApplyAllowed": False,
            "total": filtered_total,
            "windowTruncated": raw_total > _SUGGESTIONS_FILTER_WINDOW,
            "limit": limit,
            "offset": offset,
        }
    rows, total = _query_prefix_page(
        store, f"REPO#{repo_id}", "INTEL#SUGGEST#", limit=limit, offset=offset
    )
    return {
        "suggestions": rows,
        "policyMutationMode": "advisory_only",
        "autoApplyAllowed": False,
        "total": total,
        "windowTruncated": False,
        "limit": limit,
        "offset": offset,
    }


@router.get("/suggestions/{suggestion_id}")
def get_suggestion(
    request: Request,
    repo_id: str,
    suggestion_id: str,
) -> dict[str, Any]:
    require_repo_access(request, repo_id, write=False)
    store = request.app.state.store
    item = store.get_item(f"REPO#{repo_id}", f"INTEL#SUGGEST#{suggestion_id}", consistent_read=True)
    if not isinstance(item, dict):
        raise HTTPException(status_code=404, detail="suggestion_not_found")
    audit_rows, _ = _query_prefix_page(
        store, f"REPO#{repo_id}", f"INTEL#SUGGEST_AUDIT#{suggestion_id}#", limit=100, offset=0
    )
    return {
        "suggestion": item,
        "audit": audit_rows,
        "policyMutationMode": "advisory_only",
        "autoApplyAllowed": False,
    }


@router.post("/suggestions/{suggestion_id}/approve")
def approve_suggestion(
    request: Request,
    repo_id: str,
    suggestion_id: str,
    body: SuggestionDecisionRequest,
) -> dict[str, Any]:
    session, _ = require_repo_access(request, repo_id, min_role="write")
    try:
        result = record_suggestion_decision(
            request.app.state.store,
            repo_id=repo_id,
            suggestion_id=suggestion_id,
            decision="approved",
            actor=session.github_login,
            note=body.note,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="suggestion_not_found") from exc
    return {"ok": True, **result}


@router.post("/suggestions/{suggestion_id}/reject")
def reject_suggestion(
    request: Request,
    repo_id: str,
    suggestion_id: str,
    body: SuggestionDecisionRequest,
) -> dict[str, Any]:
    session, _ = require_repo_access(request, repo_id, min_role="write")
    try:
        result = record_suggestion_decision(
            request.app.state.store,
            repo_id=repo_id,
            suggestion_id=suggestion_id,
            decision="rejected",
            actor=session.github_login,
            note=body.note,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="suggestion_not_found") from exc
    return {"ok": True, **result}
