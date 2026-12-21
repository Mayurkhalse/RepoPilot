"""FastAPI application entry point for Render / free-tier deployment."""

from __future__ import annotations

import hmac
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.container import BackendContainer, build_container
from app.settings import AppSettings
from app.worker import DurableJobWorker
from core.ddb import active_session_key
from core.logging import get_logger, log_event
from functions.webhook_intake.handler import (
    SUPPORTED_EVENTS,
    _derive_group_id,
    _is_session_control_event,
    verify_github_signature,
)

_logger = get_logger(__name__)


def _verify_tick_secret(auth_header: str | None, expected_secret: str) -> bool:
    if not expected_secret or not auth_header or not auth_header.startswith("Bearer "):
        return False
    provided = auth_header[7:].strip()
    return hmac.compare_digest(provided, expected_secret)


def create_app(
    settings: AppSettings | None = None,
    *,
    store: Any | None = None,
    object_store: Any | None = None,
    job_queue: Any | None = None,
    pool: Any | None = None,
    worker: DurableJobWorker | None = None,
) -> FastAPI:
    """Create the FastAPI application with injectable adapters for testing."""
    cfg = settings or AppSettings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        container: BackendContainer = build_container(
            cfg,
            pool=pool,
            store=store,
            object_store=object_store,
            job_queue=job_queue,
            worker=worker,
        )
        app.state.container = container
        app.state.settings = container.settings
        app.state.pool = container.pool
        app.state.store = container.store
        app.state.object_store = container.object_store
        app.state.job_queue = container.job_queue
        app.state.llm_client = container.llm_client
        app.state.worker = container.worker
        if container.worker is not None:
            container.worker.start()
        try:
            yield
        finally:
            container.close()

    app = FastAPI(title="RepoPilot API", version="0.1.0", lifespan=lifespan)

    @app.get("/healthz")
    def healthz(request: Request) -> JSONResponse:
        db_ok = True
        active_pool = getattr(request.app.state, "pool", None)
        if active_pool is not None:
            try:
                with active_pool.connection() as conn, conn.cursor() as cur:
                    cur.execute("SELECT 1")
            except Exception:  # noqa: BLE001 - report unhealthy without leaking details
                db_ok = False
        active_worker = getattr(request.app.state, "worker", None)
        worker_running = bool(active_worker and active_worker.is_running)
        status_code = 200 if db_ok else 503
        return JSONResponse(
            status_code=status_code,
            content={
                "status": "ok" if db_ok else "degraded",
                "db": "ok" if db_ok else "error",
                "worker_running": worker_running,
                "env": cfg.app_env,
            },
        )

    @app.post("/webhooks/github")
    async def github_webhook(request: Request) -> JSONResponse:
        raw_body = await request.body()
        signature = request.headers.get("x-hub-signature-256")
        delivery_id = request.headers.get("x-github-delivery") or ""
        event_name = request.headers.get("x-github-event") or ""

        if not verify_github_signature(raw_body, signature, cfg.github_webhook_secret):
            log_event(_logger, 30, "Rejected webhook with invalid signature", event_name=event_name)
            return JSONResponse(status_code=401, content={"error": "invalid_signature"})

        if not delivery_id or not event_name:
            return JSONResponse(status_code=400, content={"error": "missing_required_headers"})

        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return JSONResponse(status_code=400, content={"error": "malformed_json"})
        if not isinstance(payload, dict):
            return JSONResponse(status_code=400, content={"error": "payload_must_be_object"})

        if event_name not in SUPPORTED_EVENTS:
            return JSONResponse(
                status_code=200, content={"status": "ignored", "reason": "unsupported_event"}
            )

        active_store = getattr(request.app.state, "store", None)
        active_queue = getattr(request.app.state, "job_queue", None)
        if active_store is None or active_queue is None:
            return JSONResponse(status_code=503, content={"error": "storage_unavailable"})

        repo_obj = payload.get("repository") or {}
        repo_id = str(repo_obj.get("id") or "")
        if not repo_id and event_name not in {"installation", "installation_repositories"}:
            return JSONResponse(status_code=400, content={"error": "missing_repository_id"})

        # Queue CI events even without an active session so _handle_ci_event can record
        # passive verification evidence; no autonomous actions run outside an active session.
        ci_evidence_event = event_name in {"check_run", "check_suite", "workflow_run"}
        is_control = _is_session_control_event(event_name, payload)
        if repo_id and not is_control and not ci_evidence_event:
            sess_pk, sess_sk = active_session_key(repo_id)
            if not active_store.get_item(sess_pk, sess_sk, consistent_read=True):
                return JSONResponse(
                    status_code=200,
                    content={"status": "dropped", "reason": "session_inactive"},
                )

        group_key = _derive_group_id(repo_id or "global", event_name, payload)
        envelope = {
            "delivery_id": delivery_id,
            "event_name": event_name,
            "payload": payload,
            "is_control": is_control,
        }
        accepted, job_id = active_queue.enqueue_webhook_atomic(
            delivery_id=delivery_id,
            event_name=event_name,
            group_key=group_key,
            envelope=envelope,
        )
        if not accepted:
            return JSONResponse(status_code=200, content={"status": "duplicate"})
        return JSONResponse(status_code=202, content={"status": "accepted", "job_id": job_id})

    @app.post("/internal/tick")
    def internal_tick(request: Request) -> JSONResponse:
        if not _verify_tick_secret(request.headers.get("authorization"), cfg.internal_tick_secret):
            return JSONResponse(status_code=401, content={"error": "unauthorized"})

        active_queue = getattr(request.app.state, "job_queue", None)
        active_store = getattr(request.app.state, "store", None)
        requeued = 0
        dead = 0
        kv_purged = 0
        ctr_purged = 0
        if active_queue is not None and hasattr(active_queue, "reclaim_expired_leases"):
            requeued, dead = active_queue.reclaim_expired_leases()
        if active_store is not None and hasattr(active_store, "purge_expired"):
            kv_purged, ctr_purged = active_store.purge_expired()
        return JSONResponse(
            status_code=200,
            content={
                "ok": True,
                "leases_requeued": requeued,
                "leases_dead": dead,
                "kv_purged": kv_purged,
                "counters_purged": ctr_purged,
            },
        )

    return app


app = create_app()
