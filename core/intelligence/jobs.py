"""Typed durable intelligence job builders and worker handlers.

Reuses the single existing `PostgresJobQueue` and `DurableJobWorker` (no parallel
queue or background thread). Preserves all M1-M4 safety invariants:
- Never auto-merges or auto-reverts.
- Never runs arbitrary untrusted code when `SANDBOX_EXECUTION_ENABLED=False`.
- Never overwrites valid persisted intelligence with an empty or failed scan.
- Validates strict per-job-type schemas before enqueueing and inside the worker.
- Notification failures never block or fail durable job processing.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from core.ids import new_ulid
from core.intelligence.docs_intel import analyze_docs
from core.intelligence.health import compute_health_metrics
from core.intelligence.knowledge import RepoKnowledgeGraph
from core.intelligence.post_merge import correlate_post_merge_failure
from core.intelligence.sandbox import detect_languages
from core.intelligence.test_gen import generate_test_proposal
from core.logging import get_logger, log_event
from core.models import utc_now

_logger = get_logger(__name__)

_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")
_DRIVE_RE = re.compile(r"^[a-zA-Z]:")

MAX_ENQUEUE_PAYLOAD_BYTES = 64_000

INTELLIGENCE_JOB_TYPES = frozenset(
    {
        "repository_scan",
        "post_merge_evaluation",
        "generated_test_proposal",
        "repository_health_update",
    }
)

RepoSourceFetcher = Callable[[str, str], dict[str, Any]]


class NonRetryableJobError(ValueError):
    """Permanent validation error that must dead-letter immediately without retries."""


class RepositoryScanJobPayload(BaseModel):
    """Strict schema for enqueued `repository_scan` jobs (no client-supplied files)."""

    model_config = ConfigDict(extra="forbid")

    sha: str = Field(default="", max_length=64)
    ref: str = Field(default="", max_length=200)
    changed_files: list[str] = Field(default_factory=list, max_length=200)
    actor: str = Field(default="", max_length=100)


class RepositoryHealthJobPayload(BaseModel):
    """Strict schema for `repository_health_update` jobs."""

    model_config = ConfigDict(extra="forbid")

    sha: str = Field(min_length=7, max_length=64)
    file_paths: list[str] = Field(default_factory=list, max_length=500)
    doc_coverage_ratio: float | None = Field(default=None, ge=0.0, le=1.0)
    cycle_count: int = Field(default=0, ge=0, le=10000)
    actor: str = Field(default="", max_length=100)


class PostMergeJobPayload(BaseModel):
    """Strict schema for `post_merge_evaluation` jobs."""

    model_config = ConfigDict(extra="forbid")

    pr_number: int = Field(default=0, ge=0)
    merge_sha: str = Field(default="", max_length=64)
    failure_sha: str = Field(min_length=7, max_length=64)
    ci_conclusion: str = Field(default="failure", max_length=32)
    actor: str = Field(default="", max_length=100)


class GeneratedTestJobPayload(BaseModel):
    """Strict schema for `generated_test_proposal` jobs."""

    model_config = ConfigDict(extra="forbid")

    source_path: str = Field(min_length=1, max_length=300)
    source_code: str = Field(min_length=1, max_length=50_000)
    pr_number: int = Field(default=0, ge=0)
    head_sha: str = Field(default="", max_length=64)
    run_in_sandbox: bool = False
    actor: str = Field(default="", max_length=100)


def normalize_and_validate_rel_path(rel_path: str) -> str:
    """Validate and normalize a repository-relative path (POSIX & Windows-safe).

    Rejects empty paths, null bytes, leading slashes/backslashes, Windows drive letters,
    parent traversal (`..`), and empty/dot segments.
    """
    if not isinstance(rel_path, str) or not rel_path or "\x00" in rel_path:
        raise NonRetryableJobError(f"invalid_file_path:{rel_path!r}")
    if rel_path.startswith(("/", "\\")) or _DRIVE_RE.match(rel_path):
        raise NonRetryableJobError(f"invalid_file_path:{rel_path}")
    normalized = rel_path.replace("\\", "/")
    parts = normalized.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise NonRetryableJobError(f"invalid_file_path:{rel_path}")
    return "/".join(parts)


def _validate_sha_optional(sha: str, field_name: str) -> None:
    if sha and not _SHA_RE.match(sha):
        raise NonRetryableJobError(f"invalid_{field_name}")


def validate_intelligence_job_payload(job_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Validate per-job-type schema, bounds, SHAs, and paths before enqueue or execution."""
    if job_type not in INTELLIGENCE_JOB_TYPES:
        raise NonRetryableJobError(f"unsupported_intelligence_job_type:{job_type}")
    try:
        serialized = json.dumps(payload)
    except (TypeError, ValueError) as exc:
        raise NonRetryableJobError("invalid_payload_json") from exc
    if len(serialized.encode("utf-8")) > MAX_ENQUEUE_PAYLOAD_BYTES:
        raise NonRetryableJobError("payload_too_large")

    try:
        if job_type == "repository_scan":
            scan_model = RepositoryScanJobPayload.model_validate(payload)
            _validate_sha_optional(scan_model.sha, "sha")
            clean_changed = [normalize_and_validate_rel_path(p) for p in scan_model.changed_files]
            return {**scan_model.model_dump(), "changed_files": clean_changed}
        if job_type == "repository_health_update":
            health_model = RepositoryHealthJobPayload.model_validate(payload)
            _validate_sha_optional(health_model.sha, "sha")
            clean_paths = [normalize_and_validate_rel_path(p) for p in health_model.file_paths]
            return {**health_model.model_dump(), "file_paths": clean_paths}
        if job_type == "post_merge_evaluation":
            pm_model = PostMergeJobPayload.model_validate(payload)
            _validate_sha_optional(pm_model.merge_sha, "merge_sha")
            _validate_sha_optional(pm_model.failure_sha, "failure_sha")
            return pm_model.model_dump()
        test_model = GeneratedTestJobPayload.model_validate(payload)
        _validate_sha_optional(test_model.head_sha, "head_sha")
        clean_source = normalize_and_validate_rel_path(test_model.source_path)
        return {**test_model.model_dump(), "source_path": clean_source}
    except ValidationError as exc:
        raise NonRetryableJobError(f"invalid_job_payload:{job_type}") from exc


def _safe_notify(
    notification_service: Any | None,
    *,
    repo_id: str,
    event_kind: str,
    dedup_key: str,
    title: str,
    summary: str,
    target: str = "",
) -> str:
    if notification_service is None:
        return "skipped_unconfigured"
    try:
        return str(
            notification_service.notify(
                repo_id=repo_id,
                event_kind=event_kind,
                dedup_key=dedup_key,
                title=title,
                summary=summary,
                target=target,
            )
        )
    except Exception as exc:  # noqa: BLE001 - never block job processing on notifications
        log_event(
            _logger,
            30,
            "Intelligence notification failed",
            repo_id=repo_id,
            event_kind=event_kind,
            error=type(exc).__name__,
        )
        return "failed"


def _record_activity(
    store: Any,
    *,
    repo_id: str,
    event_type: str,
    summary: str,
    actor: str = "system",
    details: dict[str, Any] | None = None,
) -> None:
    if store is None:
        return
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
    except Exception as exc:  # noqa: BLE001 - activity logging must not abort primary work
        log_event(
            _logger,
            30,
            "Failed recording intelligence activity",
            repo_id=repo_id,
            event_type=event_type,
            error=type(exc).__name__,
        )


def build_intelligence_job_envelope(
    *,
    job_type: str,
    repo_id: str,
    payload: dict[str, Any],
    trigger: str = "manual",
) -> dict[str, Any]:
    """Construct a validated typed intelligence job envelope for `PostgresJobQueue`."""
    if job_type not in INTELLIGENCE_JOB_TYPES:
        raise NonRetryableJobError(f"unsupported_intelligence_job_type:{job_type}")
    clean_repo = str(repo_id).strip()
    if not clean_repo:
        raise NonRetryableJobError("missing_repository_id")
    validated_payload = validate_intelligence_job_payload(job_type, payload)
    return {
        "job_type": job_type,
        "event_name": f"intel.{job_type}",
        "repo_id": clean_repo,
        "trigger": str(trigger or "manual"),
        "payload": validated_payload,
    }


def enqueue_intelligence_job(
    job_queue: Any,
    *,
    job_type: str,
    repo_id: str,
    dedup_key: str,
    payload: dict[str, Any],
    trigger: str = "manual",
) -> tuple[bool, str]:
    """Enqueue an idempotent typed intelligence job on the existing FIFO job queue."""
    envelope = build_intelligence_job_envelope(
        job_type=job_type,
        repo_id=repo_id,
        payload=payload,
        trigger=trigger,
    )
    group_key = f"{repo_id}#intel#{job_type}"
    job_id = str(
        job_queue.send_fifo(
            body=json.dumps(envelope),
            message_group_id=group_key,
            deduplication_id=dedup_key,
        )
    )
    accepted = not job_id.startswith("dedup-")
    return accepted, job_id


def compute_and_persist_health(
    *,
    store: Any,
    repo_id: str,
    file_paths: list[str],
    doc_coverage_ratio: float | None,
    cycle_count: int,
    sha: str = "",
    job_queue: Any | None = None,
) -> dict[str, Any]:
    """Compute and persist a formula-backed repository health snapshot."""
    items = store.query_prefix(f"REPO#{repo_id}", "ITEM#")
    quarantined = sum(1 for i in items if str(i.get("state") or "") == "QUARANTINED")
    dead_jobs = 0
    if job_queue is not None and hasattr(job_queue, "get_repo_stats"):
        try:
            dead_jobs = int(job_queue.get_repo_stats(repo_id).get("dead") or 0)
        except Exception:  # noqa: BLE001 - degrade gracefully if stats unavailable
            dead_jobs = 0
    health = compute_health_metrics(
        file_paths=file_paths,
        doc_coverage_ratio=doc_coverage_ratio,
        ci_pass_count=0,
        ci_total_count=0,
        quarantined_count=quarantined,
        dead_jobs_count=dead_jobs,
        cycle_count=cycle_count,
    )
    now_iso = utc_now().isoformat()
    store.put_item(
        {
            "PK": f"REPO#{repo_id}",
            "SK": f"INTEL#HEALTH#{new_ulid()}",
            "data": health,
            "sha": sha,
            "created_at": now_iso,
        }
    )
    return health


def _record_scan_status(
    store: Any,
    *,
    repo_id: str,
    sha: str,
    trigger: str,
    status: str,
    reason: str = "",
    file_count: int = 0,
    node_count: int = 0,
    cycle_count: int = 0,
    snapshot_meta: dict[str, Any] | None = None,
) -> None:
    record: dict[str, Any] = {
        "PK": f"REPO#{repo_id}",
        "SK": "INTEL#SCAN#LATEST",
        "sha": sha,
        "trigger": trigger,
        "fileCount": file_count,
        "nodeCount": node_count,
        "cycleCount": cycle_count,
        "status": status,
        "reason": reason,
        "updated_at": utc_now().isoformat(),
    }
    if snapshot_meta:
        record["complete"] = bool(snapshot_meta.get("complete", False))
        record["partial"] = bool(snapshot_meta.get("partial", False))
        record["treeTruncated"] = bool(snapshot_meta.get("tree_truncated", False))
        record["maxFilesReached"] = bool(snapshot_meta.get("max_files_reached", False))
        record["maxBytesReached"] = bool(snapshot_meta.get("max_bytes_reached", False))
        record["eligibleFiles"] = int(snapshot_meta.get("eligible_files", file_count))
        record["fetchedFiles"] = int(snapshot_meta.get("fetched_files", file_count))
        record["skippedFiles"] = int(snapshot_meta.get("skipped_files", 0))
        record["skipReasons"] = dict(snapshot_meta.get("skip_reasons") or {})
    store.put_item(record)


def run_repository_scan(
    *,
    store: Any,
    repo_id: str,
    files: dict[str, str],
    changed_files: list[str] | None = None,
    sha: str = "",
    trigger: str = "manual",
    job_queue: Any | None = None,
    enqueue_health_job: bool = False,
    snapshot_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute incremental knowledge-graph, architecture, docs, and language analysis.

    SAFETY INVARIANT (H-1): Never overwrites existing `INTEL#ARCH`, `INTEL#DOCS`, or
    `INTEL#LANGS` when `files` is empty.
    """
    if len(files) > 500:
        raise NonRetryableJobError("too_many_files_max_500")
    if not files:
        _record_scan_status(
            store,
            repo_id=repo_id,
            sha=sha,
            trigger=trigger,
            status="skipped",
            reason="no_source_files_available",
        )
        return {
            "skipped": True,
            "reason": "no_source_files_available",
            "architecture": None,
            "docs": None,
            "health": None,
            "languages": [],
        }

    normalized_files: dict[str, str] = {}
    for rel_path, content in files.items():
        clean_path = normalize_and_validate_rel_path(rel_path)
        normalized_files[clean_path] = content

    clean_changed = [normalize_and_validate_rel_path(p) for p in (changed_files or [])]

    graph = RepoKnowledgeGraph(repo_id)
    for rel_path, content in normalized_files.items():
        graph.index_file(rel_path, content)
    arch = graph.analyze_architecture(changed_files=clean_changed)
    docs = analyze_docs(normalized_files)
    langs = detect_languages(list(normalized_files.keys()))
    now_iso = utc_now().isoformat()

    # Persist only after analysis succeeded cleanly.
    store.put_item(
        {
            "PK": f"REPO#{repo_id}",
            "SK": "INTEL#ARCH",
            "data": arch,
            "sha": sha,
            "updated_at": now_iso,
        }
    )
    store.put_item(
        {
            "PK": f"REPO#{repo_id}",
            "SK": "INTEL#DOCS",
            "data": docs,
            "sha": sha,
            "updated_at": now_iso,
        }
    )
    store.put_item(
        {
            "PK": f"REPO#{repo_id}",
            "SK": "INTEL#LANGS",
            "languages": langs,
            "sha": sha,
            "updated_at": now_iso,
        }
    )
    is_partial = bool(snapshot_meta and snapshot_meta.get("partial", False))
    scan_status = "completed_partial" if is_partial else "completed"
    scan_reason = "snapshot_partial" if is_partial else ""
    _record_scan_status(
        store,
        repo_id=repo_id,
        sha=sha,
        trigger=trigger,
        status=scan_status,
        reason=scan_reason,
        file_count=len(normalized_files),
        node_count=int(arch.get("nodeCount", 0)),
        cycle_count=len(arch.get("cycles", [])),
        snapshot_meta=snapshot_meta,
    )

    health: dict[str, Any] | None = None
    if enqueue_health_job and job_queue is not None:
        # M-3: never deduplicate health jobs using an empty SHA.
        if sha and _SHA_RE.match(sha):
            enqueue_intelligence_job(
                job_queue,
                job_type="repository_health_update",
                repo_id=repo_id,
                dedup_key=f"intel#health#{repo_id}#{sha}",
                payload={
                    "sha": sha,
                    "file_paths": list(normalized_files.keys()),
                    "doc_coverage_ratio": docs.get("documentationCoverageRatio"),
                    "cycle_count": len(arch.get("cycles", [])),
                },
                trigger=trigger,
            )
    else:
        health = compute_and_persist_health(
            store=store,
            repo_id=repo_id,
            file_paths=list(normalized_files.keys()),
            doc_coverage_ratio=docs.get("documentationCoverageRatio"),
            cycle_count=len(arch.get("cycles", [])),
            sha=sha,
            job_queue=job_queue,
        )
    return {
        "skipped": False,
        "architecture": arch,
        "docs": docs,
        "health": health,
        "languages": langs,
    }


def handle_intelligence_job(
    envelope: dict[str, Any],
    *,
    store: Any,
    job_queue: Any | None = None,
    llm_client: Any | None = None,
    notification_service: Any | None = None,
    sandbox_execution_enabled: bool = False,
    repo_source_fetcher: RepoSourceFetcher | None = None,
) -> dict[str, Any]:
    """Dispatch and execute a single typed intelligence job inside the durable worker."""
    job_type = str(envelope.get("job_type") or "")
    repo_id = str(envelope.get("repo_id") or "").strip()
    trigger = str(envelope.get("trigger") or "worker")
    raw_payload = envelope.get("payload")
    if not isinstance(raw_payload, dict):
        raise NonRetryableJobError("invalid_payload_not_object")
    if not repo_id:
        raise NonRetryableJobError("missing_repository_id")

    payload = validate_intelligence_job_payload(job_type, raw_payload)

    if job_type == "repository_scan":
        sha = str(payload.get("sha") or "")
        changed_files = [str(x) for x in payload.get("changed_files") or []]
        actor = str(payload.get("actor") or trigger)

        if repo_source_fetcher is None:
            _record_scan_status(
                store,
                repo_id=repo_id,
                sha=sha,
                trigger=trigger,
                status="skipped",
                reason="source_fetcher_unavailable",
            )
            return {
                "ok": True,
                "job_type": job_type,
                "skipped": True,
                "reason": "source_fetcher_unavailable",
            }

        try:
            raw_fetch = repo_source_fetcher(repo_id, sha)
        except Exception as exc:
            _record_scan_status(
                store,
                repo_id=repo_id,
                sha=sha,
                trigger=trigger,
                status="failed",
                reason=f"source_retrieval_failed:{type(exc).__name__}",
            )
            _safe_notify(
                notification_service,
                repo_id=repo_id,
                event_kind="intelligence_scan_failed",
                dedup_key=f"intel#scan_failed#{repo_id}#{sha or trigger}",
                title="Repository intelligence scan failed",
                summary=f"Source retrieval failed ({type(exc).__name__}) for {sha[:8] or 'HEAD'}.",
                target=f"repo#{repo_id}",
            )
            raise

        snapshot_meta: dict[str, Any] | None = None
        if (
            isinstance(raw_fetch, dict)
            and isinstance(raw_fetch.get("files"), dict)
            and ("partial" in raw_fetch or "complete" in raw_fetch)
        ):
            fetched_files = {str(k): str(v) for k, v in raw_fetch["files"].items()}
            snapshot_meta = raw_fetch
        else:
            fetched_files = {str(k): str(v) for k, v in raw_fetch.items()}

        if not fetched_files:
            _record_scan_status(
                store,
                repo_id=repo_id,
                sha=sha,
                trigger=trigger,
                status="skipped",
                reason="no_source_files_retrieved",
                snapshot_meta=snapshot_meta,
            )
            return {
                "ok": True,
                "job_type": job_type,
                "skipped": True,
                "reason": "no_source_files_retrieved",
            }

        try:
            result = run_repository_scan(
                store=store,
                repo_id=repo_id,
                files=fetched_files,
                changed_files=changed_files,
                sha=sha,
                trigger=trigger,
                job_queue=job_queue,
                enqueue_health_job=job_queue is not None,
                snapshot_meta=snapshot_meta,
            )
        except Exception as exc:
            _record_scan_status(
                store,
                repo_id=repo_id,
                sha=sha,
                trigger=trigger,
                status="failed",
                reason=f"analysis_failed:{type(exc).__name__}",
            )
            _safe_notify(
                notification_service,
                repo_id=repo_id,
                event_kind="intelligence_scan_failed",
                dedup_key=f"intel#scan_failed#{repo_id}#{sha or trigger}",
                title="Repository intelligence scan failed",
                summary=f"Scan failed ({type(exc).__name__}) for {sha[:8] or 'latest'}.",
                target=f"repo#{repo_id}",
            )
            raise

        _record_activity(
            store,
            repo_id=repo_id,
            event_type="intelligence_scan_completed",
            actor=actor,
            summary=(
                f"Scanned {len(fetched_files)} files "
                f"({len((result['architecture'] or {}).get('cycles', []))} cycles)"
            ),
            details={"sha": sha, "trigger": trigger, "fileCount": len(fetched_files)},
        )
        _safe_notify(
            notification_service,
            repo_id=repo_id,
            event_kind="intelligence_scan_completed",
            dedup_key=f"intel#scan_done#{repo_id}#{sha or trigger}",
            title="Repository intelligence scan completed",
            summary=f"Indexed {len(fetched_files)} files for {sha[:8] or 'repository'}.",
            target=f"repo#{repo_id}",
        )
        return {"ok": True, "job_type": job_type, "skipped": False, "fileCount": len(fetched_files)}

    if job_type == "repository_health_update":
        sha = str(payload.get("sha") or "")
        file_paths = [str(p) for p in payload.get("file_paths") or [] if p]
        if not file_paths:
            arch_row = store.get_item(f"REPO#{repo_id}", "INTEL#ARCH", consistent_read=True) or {}
            arch_data = arch_row.get("data") or {}
            file_paths = [
                str(n.get("path") or n.get("id") or "")
                for n in (arch_data.get("nodes") or [])
                if n.get("path") or n.get("kind") == "file"
            ]
        doc_ratio = payload.get("doc_coverage_ratio")
        if doc_ratio is None:
            docs_row = store.get_item(f"REPO#{repo_id}", "INTEL#DOCS", consistent_read=True) or {}
            doc_ratio = (docs_row.get("data") or {}).get("documentationCoverageRatio")
        cycle_count = int(payload.get("cycle_count") or 0)
        health = compute_and_persist_health(
            store=store,
            repo_id=repo_id,
            file_paths=file_paths,
            doc_coverage_ratio=float(doc_ratio) if isinstance(doc_ratio, (int, float)) else None,
            cycle_count=cycle_count,
            sha=sha,
            job_queue=job_queue,
        )
        return {"ok": True, "job_type": job_type, "summary": health.get("summary", "")}

    if job_type == "post_merge_evaluation":
        merge_sha = str(payload.get("merge_sha") or "")
        failure_sha = str(payload.get("failure_sha") or merge_sha)
        pr_number = int(payload.get("pr_number") or 0)
        ci_conclusion = str(payload.get("ci_conclusion") or "failure")
        actor = str(payload.get("actor") or trigger)

        recent_merges: list[dict[str, Any]] = []
        if pr_number > 0 and merge_sha:
            recent_merges.append({"pr_number": pr_number, "merge_sha": merge_sha})
        else:
            stored_merges = list(store.query_prefix(f"REPO#{repo_id}", "INTEL#MERGE#"))
            # M-3: deterministic newest-first ordering before fallback correlation.
            stored_merges.sort(
                key=lambda r: (str(r.get("created_at") or ""), str(r.get("mergeSha") or "")),
                reverse=True,
            )
            for row in stored_merges:
                if row.get("prNumber") and row.get("mergeSha"):
                    recent_merges.append(
                        {"pr_number": int(row["prNumber"]), "merge_sha": str(row["mergeSha"])}
                    )

        proposal = correlate_post_merge_failure(
            repo_id=repo_id,
            recent_merges=recent_merges,
            failure_sha=failure_sha,
            ci_conclusion=ci_conclusion,
        )
        if proposal is None:
            return {"ok": True, "job_type": job_type, "proposal": None}

        sk = f"INTEL#POSTMERGE#{proposal.merge_sha}"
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
            "actor": actor,
            "created_at": utc_now().isoformat(),
        }
        inserted = store.put_item(record, if_not_exists=True)
        if inserted:
            _record_activity(
                store,
                repo_id=repo_id,
                event_type="post_merge_proposal",
                actor=actor,
                summary=proposal.title,
                details={
                    "prNumber": proposal.pr_number,
                    "mergeSha": proposal.merge_sha,
                    "requiresHumanApproval": True,
                    "autoMergeAllowed": False,
                },
            )
            _safe_notify(
                notification_service,
                repo_id=repo_id,
                event_kind="post_merge_recovery_proposal",
                dedup_key=proposal.dedup_key,
                title=proposal.title,
                summary=proposal.correlation_note,
                target=f"pr#{proposal.pr_number}",
            )
        return {
            "ok": True,
            "job_type": job_type,
            "idempotentHit": not inserted,
            "dedupKey": proposal.dedup_key,
        }

    if job_type == "generated_test_proposal":
        source_path = str(payload["source_path"])
        source_code = str(payload["source_code"])
        pr_number = int(payload.get("pr_number") or 0)
        head_sha = str(payload.get("head_sha") or "")
        run_in_sandbox = bool(payload.get("run_in_sandbox", False))
        actor = str(payload.get("actor") or trigger)
        test_proposal = generate_test_proposal(
            source_path=source_path,
            source_code=source_code,
            llm_client=llm_client,
            run_in_sandbox=run_in_sandbox,
            execution_enabled=sandbox_execution_enabled,
        )
        tid = new_ulid()
        record = {
            "PK": f"REPO#{repo_id}",
            "SK": f"INTEL#GENTEST#{tid}",
            "id": tid,
            "repoId": repo_id,
            "prNumber": pr_number,
            "headSha": head_sha,
            "filePath": test_proposal.file_path,
            "testCode": test_proposal.test_code,
            "rationale": test_proposal.rationale,
            "status": test_proposal.status,
            "syntaxValidatedOnly": not sandbox_execution_enabled,
            "sandboxOutput": test_proposal.sandbox_output,
            "actor": actor,
            "created_at": utc_now().isoformat(),
        }
        store.put_item(record)
        _record_activity(
            store,
            repo_id=repo_id,
            event_type="generated_test_proposal",
            actor=actor,
            summary=f"Proposed {test_proposal.file_path} ({test_proposal.status})",
            details={"prNumber": pr_number, "headSha": head_sha, "status": test_proposal.status},
        )
        _safe_notify(
            notification_service,
            repo_id=repo_id,
            event_kind="generated_test_proposal",
            dedup_key=f"intel#gentest#{repo_id}#{head_sha or tid}#{test_proposal.file_path}",
            title="Generated test proposal created",
            summary=f"{test_proposal.file_path} ({test_proposal.status})",
            target=f"pr#{pr_number}" if pr_number else f"repo#{repo_id}",
        )
        return {"ok": True, "job_type": job_type, "id": tid, "status": test_proposal.status}

    raise NonRetryableJobError(f"unsupported_intelligence_job_type:{job_type}")
