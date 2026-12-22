"""Durable background worker polling the PostgreSQL FIFO job queue."""

from __future__ import annotations

import os
import socket
import threading
import uuid
from collections.abc import Callable
from typing import Any

from core.job_queue import JobRecord, PostgresJobQueue
from core.logging import get_logger, log_event

_logger = get_logger(__name__)

JobProcessor = Callable[[JobRecord], None]


class DurableJobWorker:
    """Single controlled background worker thread with graceful shutdown and lease recovery."""

    def __init__(
        self,
        queue: PostgresJobQueue,
        processor: JobProcessor,
        *,
        poll_seconds: float = 2.0,
        lease_seconds: int = 120,
        worker_id: str | None = None,
        notification_service: Any | None = None,
    ) -> None:
        self._queue = queue
        self._processor = processor
        self._poll_seconds = max(0.1, float(poll_seconds))
        self._lease_seconds = max(10, int(lease_seconds))
        host = socket.gethostname()
        self._worker_id = worker_id or f"{host}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self.last_error: str | None = None
        self._notification_service = notification_service

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def worker_id(self) -> str:
        return self._worker_id

    def start(self) -> None:
        if self.is_running:
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name=f"repopilot-worker-{self._worker_id}",
            daemon=True,
        )
        self._thread.start()
        log_event(_logger, 20, "Started durable job worker", worker_id=self._worker_id)

    def stop(self, *, timeout_seconds: float = 15.0) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout_seconds)
            self._thread = None
        log_event(_logger, 20, "Stopped durable job worker", worker_id=self._worker_id)

    def run_once(self) -> bool:
        """Claim and process at most one job. Returns True if a job was handled."""
        job = self._queue.claim_next(
            worker_id=self._worker_id,
            lease_seconds=self._lease_seconds,
        )
        if job is None:
            return False
        try:
            self._processor(job)
        except Exception as exc:  # noqa: BLE001 - retry with backoff / DLQ on poison message
            from core.intelligence.jobs import NonRetryableJobError

            self.last_error = f"{type(exc).__name__}"
            if isinstance(exc, NonRetryableJobError):
                status = self._queue.fail_or_dlq(
                    job_id=job.id,
                    worker_id=self._worker_id,
                    error=type(exc).__name__,
                    force_dlq=True,
                )
            else:
                status = self._queue.fail_or_dlq(
                    job_id=job.id,
                    worker_id=self._worker_id,
                    error=type(exc).__name__,
                )
            log_event(
                _logger,
                40,
                "Job processing failed",
                job_id=job.id,
                group_key=job.group_key,
                result_status=status,
                error=type(exc).__name__,
            )
            if status == "dead" and self._notification_service is not None:
                try:
                    repo_id = job.group_key.split("#", 1)[0] if "#" in job.group_key else "global"
                    self._notification_service.notify(
                        repo_id=repo_id,
                        event_kind="worker_job_dlq",
                        dedup_key=f"dlq#{job.id}",
                        title="Worker job moved to DLQ",
                        summary=f"Job #{job.id} ({job.group_key}) failed: {type(exc).__name__}",
                        target=f"job#{job.id}",
                    )
                except Exception as notif_exc:  # noqa: BLE001 - never block worker loop
                    log_event(
                        _logger,
                        30,
                        "DLQ notification delivery failed",
                        job_id=job.id,
                        error=type(notif_exc).__name__,
                    )
            return True

        acked = self._queue.ack(job_id=job.id, worker_id=self._worker_id)
        if not acked:
            log_event(
                _logger,
                30,
                "Skipped ack for job whose lease expired",
                job_id=job.id,
                worker_id=self._worker_id,
            )
        return True

    def _run_loop(self) -> None:
        try:
            requeued, dead = self._queue.reclaim_expired_leases()
            if requeued or dead:
                log_event(
                    _logger,
                    20,
                    "Recovered expired job leases on startup",
                    requeued=requeued,
                    dead=dead,
                )
        except Exception as exc:  # noqa: BLE001 - continue polling after transient DB hiccup
            self.last_error = type(exc).__name__
            log_event(_logger, 30, "Startup lease recovery failed", error=type(exc).__name__)

        while not self._stop_event.is_set():
            try:
                handled = self.run_once()
                if handled:
                    continue
            except Exception as exc:  # noqa: BLE001 - keep worker alive across DB blips
                self.last_error = type(exc).__name__
                log_event(_logger, 40, "Worker poll error", error=type(exc).__name__)
            self._stop_event.wait(self._poll_seconds)


def build_default_processor(
    *,
    store: Any,
    object_store: Any,
    llm_client: Any | None,
    github_app_id: str,
    github_app_private_key: str,
    token_provider: Any | None = None,
    bot_login: str = "",
    job_queue: Any | None = None,
    notification_service: Any | None = None,
    email_provider: Any | None = None,
    email_to: str = "",
    email_notifications_enabled: bool = False,
    digest_github_issue_enabled: bool = False,
    sandbox_execution_enabled: bool = False,
    merge_executor_enabled: bool = False,
) -> JobProcessor:
    """Build in-process event processor reusing RepoPilot's domain services.

    NOTE: Does NOT wire `MergeExecutor` automatically; merge execution remains
    a separately reviewed integration milestone.
    """
    from agent.nodes.workflow_nodes import AgentDependencies
    from agent.state import AgentState
    from core.config import Config, HolidayModeConfig
    from core.ddb import verify_repo_installation_binding
    from core.errors import AuthorizationError
    from core.github_client import GitHubRESTClient, mint_installation_token
    from core.models import ActionProposal, ActionResult, ItemContext
    from core.plugin_api import OutputGuard
    from functions.action_executor.handler import execute_proposal
    from functions.agent_runner.handler import run_agent_with_context
    from functions.event_processor.handler import get_active_incident_level
    from functions.event_processor.orchestrator import (
        OrchestratorDependencies,
        process_event_envelope,
    )
    from functions.session_control.handler import handle_slash_command
    from plugins.guards.heuristics import HeuristicsGuard
    from plugins.output_guards.action_validator import ActionValidatorGuard
    from plugins.output_guards.comment_filter import CommentFilterGuard

    def _make_client(inst_id: int, permissions: dict[str, str]) -> GitHubRESTClient:
        if token_provider is not None:
            return token_provider.client(inst_id, permissions=permissions)  # type: ignore[no-any-return]
        token = mint_installation_token(
            github_app_id,
            github_app_private_key,
            inst_id,
            permissions=permissions,
        )
        return GitHubRESTClient(token)

    def _extract_repo_id(envelope: dict[str, Any]) -> str:
        payload = envelope.get("payload")
        if isinstance(payload, dict):
            repo_obj = payload.get("repository")
            if isinstance(repo_obj, dict) and repo_obj.get("id"):
                return str(repo_obj["id"])
        return str(envelope.get("repo_id") or "")

    def _load_repo_config(repo_id: str) -> Config:
        """Resolve repository-specific validated Config (never leaks across repos)."""
        from core.ddb import active_session_key, session_key

        default_cfg = Config(holiday_mode=HolidayModeConfig(back_on="TBD"))
        if not repo_id:
            return default_cfg
        try:
            active = store.get_item(*active_session_key(repo_id), consistent_read=True)
            if active and active.get("session_id"):
                sess = store.get_item(
                    *session_key(repo_id, str(active["session_id"])), consistent_read=True
                )
                key = str((sess or {}).get("config_s3_key") or "")
                if key and object_store is not None:
                    raw = object_store.get_text(key)
                    if raw:
                        return Config.model_validate_json(raw)
        except Exception as exc:  # noqa: BLE001 - fall back to POLICY#CURRENT / default safely
            log_event(
                _logger,
                30,
                "Failed to load session config snapshot; falling back",
                repo_id=repo_id,
                error=type(exc).__name__,
            )
        try:
            saved = store.get_item(f"REPO#{repo_id}", "POLICY#CURRENT", consistent_read=True)
            if saved and isinstance(saved.get("config"), dict):
                return Config.model_validate(saved["config"])
        except Exception as exc:  # noqa: BLE001 - fail safely to restrictive default Config
            log_event(
                _logger,
                30,
                "Invalid persisted repository policy; falling back to default",
                repo_id=repo_id,
                error=type(exc).__name__,
            )
        return default_cfg

    def _process(job: JobRecord) -> None:
        envelope = dict(job.payload)

        def _repo_source_fetcher(repo_id: str, sha: str) -> dict[str, str]:
            """L-3: Verify server-side installation binding before minting read-only token."""
            from core.ddb import repo_meta_key

            binding = store.get_item(*repo_meta_key(repo_id), consistent_read=True)
            if not isinstance(binding, dict):
                raise AuthorizationError(f"missing_installation_binding:{repo_id}")
            inst_id = int(binding.get("installation_id") or 0)
            full_name = str(binding.get("full_name") or "")
            if inst_id <= 0 or not full_name:
                raise AuthorizationError(f"incomplete_installation_binding:{repo_id}")
            verify_repo_installation_binding(store, repo_id, inst_id)
            gh_read = _make_client(inst_id, {"metadata": "read", "contents": "read"})
            try:
                if hasattr(gh_read, "get_repo_source_snapshot_with_meta"):
                    return dict(
                        gh_read.get_repo_source_snapshot_with_meta(full_name, sha or "HEAD")
                    )
                return gh_read.get_repo_source_snapshot(full_name, sha or "HEAD")
            finally:
                gh_read.close()

        job_type = str(envelope.get("job_type") or "")
        if job_type == "merge_execution":
            from core.merge_executor import execute_merge_proposal

            def _gh_exec_write_factory(rid: str, inst_id: int) -> Any:
                verify_repo_installation_binding(store, rid, inst_id)
                return _make_client(
                    inst_id,
                    {"metadata": "read", "contents": "write", "pull_requests": "write"},
                )

            def _permission_preflight(inst_id: int) -> dict[str, bool]:
                """ME-H1: Check live installation permissions before any write token use."""
                if token_provider is not None and hasattr(token_provider, "get_permissions"):
                    raw_perms = token_provider.get_permissions(inst_id)
                    if not isinstance(raw_perms, dict):
                        return {}
                    return {
                        "contents:write": raw_perms.get("contents") == "write",
                        "pull_requests:write": raw_perms.get("pull_requests") == "write",
                    }
                if not github_app_id or not github_app_private_key:
                    return {}
                import httpx

                from core.github_client import create_github_app_jwt

                app_jwt = create_github_app_jwt(github_app_id, github_app_private_key)
                with httpx.Client(timeout=10.0) as client:
                    resp = client.get(
                        f"https://api.github.com/app/installations/{inst_id}",
                        headers={
                            "Authorization": f"Bearer {app_jwt}",
                            "Accept": "application/vnd.github+json",
                        },
                    )
                if resp.status_code != 200:
                    return {}
                data = resp.json()
                raw_perms = data.get("permissions") if isinstance(data, dict) else {}
                if not isinstance(raw_perms, dict):
                    return {}
                return {
                    "contents:write": raw_perms.get("contents") == "write",
                    "pull_requests:write": raw_perms.get("pull_requests") == "write",
                }

            execute_merge_proposal(
                store=store,
                repo_id=str(envelope.get("repo_id") or ""),
                exec_id=str(envelope.get("exec_id") or ""),
                actor=str(envelope.get("actor") or "worker"),
                merge_executor_enabled=merge_executor_enabled,
                gh_write_factory=_gh_exec_write_factory
                if (token_provider is not None or (github_app_id and github_app_private_key))
                else None,
                permission_preflight=_permission_preflight,
                notification_service=notification_service,
                is_final_attempt=job.attempts >= job.max_attempts,
            )
            return

        if job_type:
            from core.intelligence.jobs import INTELLIGENCE_JOB_TYPES, handle_intelligence_job

            if job_type in INTELLIGENCE_JOB_TYPES:
                fetcher = (
                    _repo_source_fetcher
                    if (token_provider is not None or (github_app_id and github_app_private_key))
                    else None
                )
                handle_intelligence_job(
                    envelope,
                    store=store,
                    job_queue=job_queue,
                    llm_client=llm_client,
                    notification_service=notification_service,
                    sandbox_execution_enabled=sandbox_execution_enabled,
                    repo_source_fetcher=fetcher,
                )
                return

        repo_id_for_cfg = _extract_repo_id(envelope)
        config = _load_repo_config(repo_id_for_cfg)
        out_guards: list[OutputGuard] = [
            CommentFilterGuard(
                link_allowlist=config.guardrails.output.link_allowlist,
                max_chars=config.guardrails.output.max_comment_chars,
            ),
            ActionValidatorGuard(),
        ]
        agent_deps = AgentDependencies(bedrock=llm_client, store=store)

        def _issues_permission_preflight(inst_id: int) -> dict[str, bool]:
            from core.digest_delivery import check_installation_issues_write_permission

            return check_installation_issues_write_permission(
                inst_id,
                token_provider=token_provider,
                github_app_id=github_app_id,
                github_app_private_key=github_app_private_key,
            )

        def _digest_delivery_fn(
            *, repo_id: str, session_id: str, title: str, markdown_body: str
        ) -> dict[str, Any]:
            from core.digest_delivery import dispatch_digest_deliveries

            def _gh_issue_write_factory(rid: str, inst_id: int) -> Any:
                verify_repo_installation_binding(store, rid, inst_id)
                return _make_client(inst_id, {"metadata": "read", "issues": "write"})

            return dispatch_digest_deliveries(
                store=store,
                repo_id=repo_id,
                session_id=session_id,
                title=title,
                markdown_body=markdown_body,
                email_provider=email_provider,
                email_to=email_to,
                email_notifications_enabled=email_notifications_enabled,
                digest_github_issue_enabled=digest_github_issue_enabled,
                gh_write_factory=_gh_issue_write_factory
                if (token_provider is not None or (github_app_id and github_app_private_key))
                else None,
                permission_preflight=_issues_permission_preflight,
            )

        def _session_invoker(payload: dict[str, Any]) -> dict[str, Any]:
            repo_id = str(payload["repo_id"])
            inst_id = int(payload["installation_id"])
            try:
                verify_repo_installation_binding(store, repo_id, inst_id)
                gh_read = _make_client(inst_id, {"metadata": "read", "pull_requests": "read"})
                try:
                    res = handle_slash_command(
                        repo_id=repo_id,
                        repo_full_name=str(payload["repo_full_name"]),
                        sender_login=str(payload["sender_login"]),
                        comment_body=str(payload["comment_body"]),
                        item_number=int(payload["item_number"]),
                        item_type=str(payload["item_type"]),
                        head_sha=payload.get("head_sha"),
                        config=config,
                        store=store,
                        object_store=object_store,
                        gh_read=gh_read,
                        digest_delivery_fn=_digest_delivery_fn,
                    )
                    return {"ok": True, "handled": res.handled, "message": res.message}
                finally:
                    gh_read.close()
            except AuthorizationError as exc:
                log_event(
                    _logger,
                    30,
                    "Session control authorization denied",
                    repo_id=repo_id,
                    installation_id=inst_id,
                    error=str(exc),
                )
                return {"ok": False, "error": "authorization_denied", "message": str(exc)}

        def _agent_invoker(
            state: AgentState, verdict: str, incident_level: int
        ) -> tuple[list[ActionProposal], list[str]]:
            repo_obj = state.get("repo")
            repo_id = str(getattr(repo_obj, "repo_id", "") or "")
            effective_level = max(
                incident_level,
                get_active_incident_level(store, repo_id or "global"),
            )
            return run_agent_with_context(
                state,
                verdict=verdict,  # type: ignore[arg-type]
                incident_level=effective_level,
                deps=agent_deps,
            )

        def _action_invoker(
            proposal: ActionProposal,
            repo_full_name: str,
            session_id: str,
            ctx: ItemContext,
            incident_level: int,
            installation_id: int,
        ) -> ActionResult:
            verify_repo_installation_binding(store, ctx.repo_id, installation_id)
            gh_write = _make_client(installation_id, {"issues": "write", "pull_requests": "write"})
            try:
                return execute_proposal(
                    proposal,
                    repo_full_name=repo_full_name,
                    session_id=session_id,
                    ctx=ctx,
                    config=config,
                    output_guards=out_guards,
                    store=store,
                    gh_write=gh_write,
                    incident_level=max(
                        incident_level, get_active_incident_level(store, ctx.repo_id)
                    ),
                )
            finally:
                gh_write.close()

        def _gh_read_factory(repo_id: str, inst_id: int) -> Any:
            verify_repo_installation_binding(store, repo_id, inst_id)
            return _make_client(
                inst_id,
                {
                    "metadata": "read",
                    "pull_requests": "read",
                    "checks": "read",
                    "statuses": "read",
                },
            )

        deps = OrchestratorDependencies(
            config=config,
            store=store,
            object_store=object_store,
            input_guards=[HeuristicsGuard()],
            output_guards=out_guards,
            agent_deps=agent_deps,
            session_invoker=_session_invoker,
            agent_invoker=_agent_invoker,
            action_invoker=_action_invoker,
            gh_read_factory=_gh_read_factory,
            bot_login=bot_login,
        )
        process_event_envelope(envelope, deps)

    return _process
