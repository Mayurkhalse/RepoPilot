"""FastAPI application entry point for Render / free-tier deployment."""

from __future__ import annotations

import hmac
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api import router as api_router
from app.auth import AuthStore
from app.container import BackendContainer, build_container
from app.intelligence_api import router as intelligence_router
from app.merge_executor_api import router as merge_executor_router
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
    auth_store: AuthStore | None = None,
    oauth_exchange_fn: Any | None = None,
    perm_checker: Any | None = None,
    pr_lookup_fn: Any | None = None,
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
            auth_store=auth_store,
        )
        app.state.container = container
        app.state.settings = container.settings
        app.state.pool = container.pool
        app.state.store = container.store
        app.state.object_store = container.object_store
        app.state.job_queue = container.job_queue
        app.state.llm_client = container.llm_client
        app.state.worker = container.worker
        app.state.auth_store = container.auth_store
        app.state.notification_store = container.notification_store
        app.state.notification_service = container.notification_service
        app.state.email_provider = container.email_provider
        app.state.token_provider = container.token_provider
        app.state.token_cipher = container.token_cipher
        app.state.oauth_exchange_fn = oauth_exchange_fn
        if perm_checker is not None:
            app.state.perm_checker = perm_checker
        elif container.token_provider is not None:
            tp = container.token_provider

            def _default_perm_checker(
                *,
                repo_id: str,
                full_name: str,
                installation_id: int,
                login: str,
            ) -> str:
                from core.github_client import GitHubRESTClient

                del repo_id
                token = tp.get_token(
                    installation_id,
                    permissions={"metadata": "read", "pull_requests": "read"},
                )
                gh = GitHubRESTClient(token)
                try:
                    return gh.get_user_permission(full_name, login).lower()
                finally:
                    gh.close()

            app.state.perm_checker = _default_perm_checker
        else:
            app.state.perm_checker = None

        if pr_lookup_fn is not None:
            app.state.pr_lookup_fn = pr_lookup_fn
        elif container.token_provider is not None:
            tp_pr = container.token_provider

            def _default_pr_lookup(
                *,
                full_name: str,
                installation_id: int,
                pr_number: int,
            ) -> dict[str, Any]:
                from core.github_client import GitHubRESTClient

                token = tp_pr.get_token(
                    installation_id,
                    permissions={"metadata": "read", "pull_requests": "read"},
                )
                gh = GitHubRESTClient(token)
                try:
                    return gh.get_pull_request(full_name, pr_number)
                finally:
                    gh.close()

            app.state.pr_lookup_fn = _default_pr_lookup
        else:
            app.state.pr_lookup_fn = None
        if container.worker is not None:
            container.worker.start()
        try:
            yield
        finally:
            container.close()

    app = FastAPI(title="RepoPilot API", version="0.1.0", lifespan=lifespan)
    if cfg.dashboard_origin.strip():
        app.add_middleware(
            CORSMiddleware,
            allow_origins=[cfg.dashboard_origin.strip()],
            allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
            allow_headers=["Content-Type", "X-CSRF-Token", "Authorization"],
        )
    app.include_router(api_router)
    app.include_router(intelligence_router)
    app.include_router(merge_executor_router)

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

        # M-1 + F15: Persist passive merge correlation metadata regardless of holiday mode so
        # subsequent CI failures (which bypass session gating) can correlate reliably.
        # Also backfill if a failing CI event arrived out-of-order BEFORE the merge webhook.
        if repo_id and event_name == "pull_request" and payload.get("action") == "closed":
            pr_obj = payload.get("pull_request") or {}
            merge_sha = str(pr_obj.get("merge_commit_sha") or "")
            pr_num = int(pr_obj.get("number") or 0)
            if pr_obj.get("merged") is True and merge_sha and pr_num > 0:
                try:
                    from core.intelligence.jobs import enqueue_intelligence_job
                    from core.models import utc_now

                    head_obj = pr_obj.get("head") or {}
                    base_obj = pr_obj.get("base") or {}
                    active_store.put_item(
                        {
                            "PK": f"REPO#{repo_id}",
                            "SK": f"INTEL#MERGE#{merge_sha}",
                            "repoId": repo_id,
                            "prNumber": pr_num,
                            "mergeSha": merge_sha,
                            "headSha": str(head_obj.get("sha") or ""),
                            "baseRef": str(base_obj.get("ref") or ""),
                            "created_at": utc_now().isoformat(),
                        },
                        if_not_exists=True,
                    )
                    early_ci = active_store.get_item(
                        f"REPO#{repo_id}",
                        f"INTEL#CI_FAIL#{merge_sha}",
                        consistent_read=True,
                    )
                    if early_ci:
                        enqueue_intelligence_job(
                            active_queue,
                            job_type="post_merge_evaluation",
                            repo_id=repo_id,
                            dedup_key=f"intel#postmerge#{repo_id}#{merge_sha}",
                            payload={
                                "pr_number": pr_num,
                                "merge_sha": merge_sha,
                                "failure_sha": merge_sha,
                                "ci_conclusion": str(early_ci.get("conclusion") or "failure"),
                            },
                            trigger="webhook:pull_request_backfill",
                        )
                except Exception as exc:  # noqa: BLE001 - never block webhook intake
                    log_event(
                        _logger,
                        30,
                        "Failed persisting merge correlation record",
                        repo_id=repo_id,
                        pr_number=pr_num,
                        error=type(exc).__name__,
                    )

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

        # Trigger typed durable intelligence jobs cleanly on the same queue (never block webhook).
        if repo_id:
            try:
                from core.intelligence.jobs import enqueue_intelligence_job

                default_branch = str(repo_obj.get("default_branch") or "main")
                if event_name == "push":
                    ref = str(payload.get("ref") or "")
                    after_sha = str(payload.get("after") or "")
                    if (
                        ref == f"refs/heads/{default_branch}"
                        and after_sha
                        and after_sha != "0" * 40
                    ):
                        enqueue_intelligence_job(
                            active_queue,
                            job_type="repository_scan",
                            repo_id=repo_id,
                            dedup_key=f"intel#scan#{repo_id}#{after_sha}",
                            payload={"sha": after_sha, "ref": ref},
                            trigger="webhook:push",
                        )
                elif ci_evidence_event:
                    ci_obj = (
                        payload.get("check_run")
                        or payload.get("check_suite")
                        or payload.get("workflow_run")
                        or {}
                    )
                    conclusion = str(ci_obj.get("conclusion") or "").lower()
                    head_sha = str(ci_obj.get("head_sha") or "")
                    if conclusion in {"failure", "failed", "timed_out"} and head_sha:
                        merge_row = active_store.get_item(
                            f"REPO#{repo_id}",
                            f"INTEL#MERGE#{head_sha}",
                            consistent_read=True,
                        )
                        if merge_row:
                            enqueue_intelligence_job(
                                active_queue,
                                job_type="post_merge_evaluation",
                                repo_id=repo_id,
                                dedup_key=f"intel#postmerge#{repo_id}#{head_sha}",
                                payload={
                                    "pr_number": int(merge_row.get("prNumber") or 0),
                                    "merge_sha": head_sha,
                                    "failure_sha": head_sha,
                                    "ci_conclusion": conclusion,
                                },
                                trigger=f"webhook:{event_name}",
                            )
                        else:
                            from core.models import utc_now

                            active_store.put_item(
                                {
                                    "PK": f"REPO#{repo_id}",
                                    "SK": f"INTEL#CI_FAIL#{head_sha}",
                                    "repoId": repo_id,
                                    "headSha": head_sha,
                                    "conclusion": conclusion,
                                    "created_at": utc_now().isoformat(),
                                },
                                if_not_exists=True,
                            )
            except Exception as exc:  # noqa: BLE001 - never fail accepted webhook
                log_event(
                    _logger,
                    30,
                    "Failed enqueueing follow-up intelligence job",
                    event_name=event_name,
                    repo_id=repo_id,
                    error=type(exc).__name__,
                )

        return JSONResponse(status_code=202, content={"status": "accepted", "job_id": job_id})

    @app.post("/internal/tick")
    def internal_tick(request: Request) -> JSONResponse:
        if not _verify_tick_secret(request.headers.get("authorization"), cfg.internal_tick_secret):
            return JSONResponse(status_code=401, content={"error": "unauthorized"})

        active_queue = getattr(request.app.state, "job_queue", None)
        active_store = getattr(request.app.state, "store", None)
        active_auth = getattr(request.app.state, "auth_store", None)
        active_pool = getattr(request.app.state, "pool", None)

        # Atomic ownership-conditioned lock to prevent overlapping scheduler ticks (60s TTL).
        import time as _time

        from core.errors import ExternalServiceError
        from core.ids import new_ulid

        tick_lock_pk, tick_lock_sk = "SYSTEM#TICK", "LOCK#ACTIVE"
        tick_id = new_ulid()
        lock_acquired = False
        if active_store is not None:
            now_ts = int(_time.time())
            existing_lock = active_store.get_item(tick_lock_pk, tick_lock_sk, consistent_read=True)
            if existing_lock and int(existing_lock.get("ttl") or 0) > now_ts:
                return JSONResponse(
                    status_code=200,
                    content={"ok": True, "skipped": "already_running"},
                )
            if existing_lock:
                stale_owner = str(existing_lock.get("job_id") or "")
                try:
                    if stale_owner:
                        active_store.delete_item(
                            tick_lock_pk, tick_lock_sk, expected_job_id=stale_owner
                        )
                    else:
                        active_store.delete_item(tick_lock_pk, tick_lock_sk)
                except ExternalServiceError:
                    return JSONResponse(
                        status_code=200,
                        content={"ok": True, "skipped": "already_running"},
                    )
            if not active_store.put_item(
                {"PK": tick_lock_pk, "SK": tick_lock_sk, "job_id": tick_id, "ttl": now_ts + 60},
                if_not_exists=True,
            ):
                return JSONResponse(
                    status_code=200,
                    content={"ok": True, "skipped": "already_running"},
                )
            lock_acquired = True

        run_id: int | None = None
        if active_pool is not None:
            try:
                with active_pool.connection() as conn, conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO scheduler_runs (task_name, status) "
                        "VALUES ('internal_tick', 'running') RETURNING id"
                    )
                    row = cur.fetchone()
                    conn.commit()
                    run_id = int(row[0]) if row else None
            except Exception:  # noqa: BLE001 - history tracking must not block maintenance
                run_id = None

        requeued = 0
        dead = 0
        kv_purged = 0
        ctr_purged = 0
        oauth_states_purged = 0
        sessions_purged = 0
        try:
            if active_queue is not None and hasattr(active_queue, "reclaim_expired_leases"):
                requeued, dead = active_queue.reclaim_expired_leases()
            if active_store is not None and hasattr(active_store, "purge_expired"):
                kv_purged, ctr_purged = active_store.purge_expired()
            if active_auth is not None and hasattr(active_auth, "purge_expired"):
                oauth_states_purged, sessions_purged = active_auth.purge_expired()
            summary = {
                "ok": True,
                "leases_requeued": requeued,
                "leases_dead": dead,
                "kv_purged": kv_purged,
                "counters_purged": ctr_purged,
                "oauth_states_purged": oauth_states_purged,
                "sessions_purged": sessions_purged,
            }
            if active_pool is not None and run_id is not None:
                try:
                    with active_pool.connection() as conn, conn.cursor() as cur:
                        cur.execute(
                            "UPDATE scheduler_runs SET status='ok', finished_at=NOW(), "
                            "summary=%s::jsonb WHERE id=%s",
                            (json.dumps(summary), run_id),
                        )
                        conn.commit()
                except Exception as rec_exc:  # noqa: BLE001
                    log_event(
                        _logger,
                        30,
                        "Failed updating scheduler_runs record",
                        error=type(rec_exc).__name__,
                    )
            return JSONResponse(status_code=200, content=summary)
        except Exception as exc:  # noqa: BLE001
            if active_pool is not None and run_id is not None:
                try:
                    with active_pool.connection() as conn, conn.cursor() as cur:
                        cur.execute(
                            "UPDATE scheduler_runs SET status='failed', finished_at=NOW(), "
                            "error=%s WHERE id=%s",
                            (type(exc).__name__, run_id),
                        )
                        conn.commit()
                except Exception as rec_exc:  # noqa: BLE001
                    log_event(
                        _logger,
                        30,
                        "Failed updating scheduler_runs record",
                        error=type(rec_exc).__name__,
                    )
            return JSONResponse(status_code=500, content={"ok": False, "error": type(exc).__name__})
        finally:
            if active_store is not None and lock_acquired:
                try:
                    active_store.delete_item(tick_lock_pk, tick_lock_sk, expected_job_id=tick_id)
                except ExternalServiceError:
                    # Lock already expired and was replaced by another invocation.
                    pass

    return app


app = create_app()
