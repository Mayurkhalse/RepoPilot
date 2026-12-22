"""Authenticated REST API for Milestone 3 Advanced Intelligence (F12–F23)."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.auth import require_repo_access
from core.ids import new_ulid
from core.intelligence.docs_intel import analyze_docs
from core.intelligence.feedback import summarize_feedback
from core.intelligence.health import compute_health_metrics, summarize_contributors
from core.intelligence.knowledge import RepoKnowledgeGraph
from core.intelligence.post_merge import correlate_post_merge_failure
from core.intelligence.sandbox import (
    LANGUAGE_ADAPTERS,
    SUPPORTED_FORGES,
    SandboxRunner,
    detect_languages,
)
from core.intelligence.test_gen import generate_test_proposal
from core.models import utc_now

router = APIRouter(prefix="/api/repos/{repo_id}/intelligence", tags=["intelligence"])


class ScanRequest(BaseModel):
    files: dict[str, str] = Field(default_factory=dict)
    changed_files: list[str] = Field(default_factory=list)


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
    if len(body.files) > 500:
        raise HTTPException(status_code=400, detail="too_many_files_max_500")
    store = request.app.state.store
    graph = RepoKnowledgeGraph(repo_id)
    for rel_path, content in body.files.items():
        if not rel_path or rel_path.startswith(("/", "\\")) or ".." in rel_path.split("/"):
            raise HTTPException(status_code=400, detail="invalid_file_path")
        graph.index_file(rel_path, content)
    arch = graph.analyze_architecture(changed_files=body.changed_files)
    docs = analyze_docs(body.files)
    langs = detect_languages(list(body.files.keys()))

    items = store.query_prefix(f"REPO#{repo_id}", "ITEM#")
    quarantined = sum(1 for i in items if str(i.get("state") or "") == "QUARANTINED")
    job_queue = getattr(request.app.state, "job_queue", None)
    dead_jobs = 0
    if job_queue is not None and hasattr(job_queue, "get_repo_stats"):
        dead_jobs = int(job_queue.get_repo_stats(repo_id).get("dead") or 0)
    health = compute_health_metrics(
        file_paths=list(body.files.keys()),
        doc_coverage_ratio=docs["documentationCoverageRatio"],
        ci_pass_count=0,
        ci_total_count=0,
        quarantined_count=quarantined,
        dead_jobs_count=dead_jobs,
        cycle_count=len(arch["cycles"]),
    )
    now_iso = utc_now().isoformat()
    store.put_item(
        {"PK": f"REPO#{repo_id}", "SK": "INTEL#ARCH", "data": arch, "updated_at": now_iso}
    )
    store.put_item(
        {"PK": f"REPO#{repo_id}", "SK": "INTEL#DOCS", "data": docs, "updated_at": now_iso}
    )
    store.put_item(
        {
            "PK": f"REPO#{repo_id}",
            "SK": f"INTEL#HEALTH#{new_ulid()}",
            "data": health,
            "created_at": now_iso,
        }
    )
    store.put_item(
        {"PK": f"REPO#{repo_id}", "SK": "INTEL#LANGS", "languages": langs, "updated_at": now_iso}
    )
    return {"ok": True, "architecture": arch, "docs": docs, "health": health, "languages": langs}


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
    return {"detected": detected, "adapters": adapters, "forges": SUPPORTED_FORGES}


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
    rows, total = _query_prefix_page(
        request.app.state.store, f"REPO#{repo_id}", "INTEL#FEEDBACK#", limit=limit, offset=offset
    )
    summary = summarize_feedback(rows)
    return {**summary, "total": total, "limit": limit, "offset": offset}


@router.post("/feedback")
def record_feedback(
    request: Request,
    repo_id: str,
    body: FeedbackRequest,
) -> dict[str, Any]:
    session, _ = require_repo_access(request, repo_id, min_role="write")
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
    request.app.state.store.put_item(record)
    return {"ok": True, "feedback": record}
