"""Integration tests for the free-deployment backend composition and runtime wiring."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from app.container import build_container, build_llm_client, build_object_store
from app.github_auth import InstallationTokenProvider
from app.settings import AppSettings
from app.worker import DurableJobWorker, build_default_processor
from core.ddb import InMemoryDynamoDBStore, active_session_key, persist_installation_binding
from core.errors import ExternalServiceError
from core.gemini_client import GeminiLLMClient
from core.job_queue import JobRecord
from core.s3 import InMemoryObjectStore


@pytest.mark.integration
def test_container_fails_closed_on_partial_neon_storage_and_bad_llm_config() -> None:
    empty_storage = AppSettings(_env_file=None, APP_ENV="development")  # type: ignore[call-arg]
    assert build_object_store(empty_storage) is None

    partial_storage = AppSettings(
        _env_file=None,  # type: ignore[call-arg]
        APP_ENV="development",
        AWS_ENDPOINT_URL_S3="https://storage.example.neon.tech",
        OBJECT_STORAGE_BUCKET_NAME="bucket",
    )
    with pytest.raises(ExternalServiceError, match="Incomplete Neon Object Storage configuration"):
        build_object_store(partial_storage)

    no_chat_model = AppSettings(
        _env_file=None,  # type: ignore[call-arg]
        APP_ENV="development",
        REPOPILOT_LLM_PROVIDER="gemini",
        GEMINI_API_KEY="dummy-key",
        GEMINI_CHAT_MODEL="",
    )
    with pytest.raises(ExternalServiceError, match="GEMINI_CHAT_MODEL"):
        build_llm_client(no_chat_model)

    bad_provider = AppSettings(
        _env_file=None,  # type: ignore[call-arg]
        APP_ENV="development",
        REPOPILOT_LLM_PROVIDER="unknown",
    )
    with pytest.raises(ExternalServiceError, match="Unsupported REPOPILOT_LLM_PROVIDER"):
        build_llm_client(bad_provider)


@pytest.mark.integration
def test_container_builds_neon_object_store_with_all_five_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    def _fake_client(service: str, **kwargs: Any) -> object:
        captured["service"] = service
        captured.update(kwargs)
        return object()

    import boto3  # type: ignore[import-untyped]

    monkeypatch.setattr(boto3, "client", _fake_client)

    settings = AppSettings(
        _env_file=None,  # type: ignore[call-arg]
        APP_ENV="development",
        AWS_ENDPOINT_URL_S3="https://storage.example.neon.tech",
        AWS_ACCESS_KEY_ID="ak-test",
        AWS_SECRET_ACCESS_KEY="sk-test",  # noqa: S106 - test dummy value
        AWS_REGION="us-east-1",
        OBJECT_STORAGE_BUCKET_NAME="repopilot-bucket",
    )
    store = build_object_store(settings)
    assert store is not None
    assert captured["service"] == "s3"
    assert captured["endpoint_url"] == "https://storage.example.neon.tech"
    assert captured["aws_access_key_id"] == "ak-test"
    assert captured["aws_secret_access_key"] == "sk-test"  # noqa: S105 - test dummy value
    assert captured["region_name"] == "us-east-1"
    assert captured["config"].s3 == {"addressing_style": "path"}
    assert captured["config"].request_checksum_calculation == "when_required"


@pytest.mark.integration
def test_token_provider_isolates_read_and_write_scopes_and_refreshes_on_expiry() -> None:
    now = 100.0
    mint_calls: list[tuple[int, dict[str, str]]] = []

    def _minter(app_id: str, key: str, inst_id: int, *, permissions: dict[str, str]) -> str:
        mint_calls.append((inst_id, dict(permissions)))
        return f"tok-{len(mint_calls)}"

    provider = InstallationTokenProvider(
        app_id="12345",
        private_key_pem="dummy-pem",
        ttl_seconds=600,
        minter=_minter,
        clock=lambda: now,
    )

    read_perms = {"metadata": "read", "pull_requests": "read"}
    write_perms = {"issues": "write", "pull_requests": "write"}

    t_read_1 = provider.get_token(77, permissions=read_perms)
    t_read_2 = provider.get_token(77, permissions=read_perms)
    t_write_1 = provider.get_token(77, permissions=write_perms)
    assert t_read_1 == t_read_2 == "tok-1"
    assert t_write_1 == "tok-2"  # Never reuses read token or vice versa

    # Advance clock past TTL -> refreshes
    now = 800.0
    assert provider.get_token(77, permissions=read_perms) == "tok-3"

    with pytest.raises(ExternalServiceError):
        provider.get_token(True, permissions=read_perms)  # type: ignore[arg-type]
    with pytest.raises(ExternalServiceError):
        provider.get_token(0, permissions=read_perms)


@pytest.mark.integration
def test_worker_processor_wires_session_control_end_to_end(fake_gh: Any) -> None:
    store = InMemoryDynamoDBStore()
    objects = InMemoryObjectStore()
    persist_installation_binding(
        store,
        repo_id="42",
        full_name="org/repo",
        installation_id=77,
    )
    fake_gh.close = lambda: None

    class _FakeTokenProvider:
        def __init__(self) -> None:
            self.calls: list[dict[str, str]] = []

        def client(self, inst_id: int, *, permissions: dict[str, str]) -> Any:
            self.calls.append(dict(permissions))
            return fake_gh

    tokens = _FakeTokenProvider()
    processor = build_default_processor(
        store=store,
        object_store=objects,
        llm_client=None,
        github_app_id="12345",
        github_app_private_key="dummy-pem",
        token_provider=tokens,
    )
    job = JobRecord(
        id=1,
        dedup_key="deliv-1",
        group_key="42#issue#1",
        payload={
            "delivery_id": "deliv-1",
            "event_name": "issue_comment",
            "payload": {
                "action": "created",
                "repository": {"id": 42, "full_name": "org/repo", "default_branch": "main"},
                "installation": {"id": 77},
                "sender": {"login": "maintainer"},
                "issue": {"number": 1, "author_association": "OWNER"},
                "comment": {"body": "/holiday on until 2027-01-10", "author_association": "OWNER"},
            },
        },
        status="running",
        attempts=1,
        max_attempts=5,
        locked_by="w1",
    )
    processor(job)

    active = store.get_item(*active_session_key("42"), consistent_read=True)
    assert active is not None and active.get("session_id")
    session_id = str(active["session_id"])
    assert objects.get_text(f"config-snapshots/42/{session_id}.json") is not None
    assert tokens.calls == [{"metadata": "read", "pull_requests": "read"}]
    assert fake_gh.merges == []


@pytest.mark.integration
def test_container_composition_and_shutdown() -> None:
    store = InMemoryDynamoDBStore()
    objects = InMemoryObjectStore()
    closed = {"llm": False}

    class _FakeLLM:
        def close(self) -> None:
            closed["llm"] = True

    settings = AppSettings(
        _env_file=None,  # type: ignore[call-arg]
        APP_ENV="development",
        WORKER_ENABLED=False,
        REPOPILOT_LLM_PROVIDER="none",
    )
    container = build_container(
        settings,
        store=store,
        object_store=objects,
        llm_client=_FakeLLM(),
        initialize_schema=False,
    )
    assert container.store is store
    assert container.object_store is objects
    assert container.worker is None
    container.close()
    # Injected LLM is owned by caller, not closed by container
    assert closed["llm"] is False


@pytest.mark.integration
def test_gemini_retries_429_and_fails_closed_on_non_json() -> None:
    attempts = {"count": 0}

    def _handler(request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        if attempts["count"] == 1:
            return httpx.Response(429, json={"error": "rate limited"})
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": "not-json"}]}}]},
        )

    client = GeminiLLMClient(
        api_key="super-secret-gemini-key",
        model_id="gemini-2.5-flash",
        transport=httpx.MockTransport(_handler),
    )
    try:
        with pytest.raises(ExternalServiceError, match="non-JSON") as exc_info:
            client.invoke_json("sys", "user")
        assert "super-secret-gemini-key" not in str(exc_info.value)
        assert attempts["count"] == 2
    finally:
        client.close()


@pytest.mark.integration
def test_worker_handles_failure_backoff_and_stale_ack() -> None:
    job = JobRecord(
        id=9,
        dedup_key="d9",
        group_key="42#issue#9",
        payload={},
        status="running",
        attempts=1,
        max_attempts=3,
        locked_by="w1",
    )

    class _Queue:
        def __init__(self) -> None:
            self._job: JobRecord | None = job
            self.failed: list[tuple[int, str]] = []
            self.acked: list[int] = []

        def claim_next(self, *, worker_id: str, lease_seconds: int = 120) -> JobRecord | None:
            j = self._job
            self._job = None
            return j

        def fail_or_dlq(
            self, *, job_id: int, worker_id: str, error: str, base_backoff_seconds: int = 10
        ) -> str:
            self.failed.append((job_id, error))
            return "pending"

        def ack(self, *, job_id: int, worker_id: str) -> bool:
            self.acked.append(job_id)
            return False

    q = _Queue()

    def _boom(_j: JobRecord) -> None:
        raise RuntimeError("boom")

    worker = DurableJobWorker(q, _boom)  # type: ignore[arg-type]
    assert worker.run_once() is True
    assert q.failed == [(9, "RuntimeError")]
    assert q.acked == []


@pytest.mark.integration
def test_worker_session_invoker_denies_authorization_error_without_retry() -> None:
    store = InMemoryDynamoDBStore()
    objects = InMemoryObjectStore()
    token_calls: list[dict[str, str]] = []

    class _FakeTokenProvider:
        def client(self, inst_id: int, *, permissions: dict[str, str]) -> Any:
            token_calls.append(dict(permissions))
            raise AssertionError("token must not be minted when repo binding is missing")

    processor = build_default_processor(
        store=store,
        object_store=objects,
        llm_client=None,
        github_app_id="12345",
        github_app_private_key="dummy-pem",
        token_provider=_FakeTokenProvider(),
    )
    job = JobRecord(
        id=5,
        dedup_key="deliv-auth-deny",
        group_key="42#issue#1",
        payload={
            "delivery_id": "deliv-auth-deny",
            "event_name": "issue_comment",
            "payload": {
                "action": "created",
                "repository": {"id": 42, "full_name": "org/repo", "default_branch": "main"},
                "installation": {"id": 77},
                "sender": {"login": "intruder"},
                "issue": {"number": 1},
                "comment": {"body": "/holiday on"},
            },
        },
        status="running",
        attempts=1,
        max_attempts=5,
        locked_by="w1",
    )

    class _Queue:
        def __init__(self) -> None:
            self._job: JobRecord | None = job
            self.failed: list[tuple[int, str]] = []
            self.acked: list[int] = []

        def claim_next(self, *, worker_id: str, lease_seconds: int = 120) -> JobRecord | None:
            j = self._job
            self._job = None
            return j

        def fail_or_dlq(
            self, *, job_id: int, worker_id: str, error: str, base_backoff_seconds: int = 10
        ) -> str:
            self.failed.append((job_id, error))
            return "pending"

        def ack(self, *, job_id: int, worker_id: str) -> bool:
            self.acked.append(job_id)
            return True

    q = _Queue()
    worker = DurableJobWorker(q, processor)  # type: ignore[arg-type]
    assert worker.run_once() is True
    assert q.acked == [5]
    assert q.failed == []
    assert token_calls == []
    assert store.get_item(*active_session_key("42"), consistent_read=True) is None


@pytest.mark.integration
def test_worker_session_invoker_propagates_non_auth_errors_for_retry() -> None:
    store = InMemoryDynamoDBStore()
    persist_installation_binding(
        store,
        repo_id="42",
        full_name="org/repo",
        installation_id=77,
    )

    class _FailingTokenProvider:
        def client(self, inst_id: int, *, permissions: dict[str, str]) -> Any:
            raise ExternalServiceError("transient github outage")

    processor = build_default_processor(
        store=store,
        object_store=InMemoryObjectStore(),
        llm_client=None,
        github_app_id="12345",
        github_app_private_key="dummy-pem",
        token_provider=_FailingTokenProvider(),
    )
    job = JobRecord(
        id=6,
        dedup_key="deliv-transient",
        group_key="42#issue#1",
        payload={
            "delivery_id": "deliv-transient",
            "event_name": "issue_comment",
            "payload": {
                "action": "created",
                "repository": {"id": 42, "full_name": "org/repo", "default_branch": "main"},
                "installation": {"id": 77},
                "sender": {"login": "maintainer"},
                "issue": {"number": 1},
                "comment": {"body": "/holiday on"},
            },
        },
        status="running",
        attempts=1,
        max_attempts=5,
        locked_by="w1",
    )

    class _Queue:
        def __init__(self) -> None:
            self._job: JobRecord | None = job
            self.failed: list[tuple[int, str]] = []
            self.acked: list[int] = []

        def claim_next(self, *, worker_id: str, lease_seconds: int = 120) -> JobRecord | None:
            j = self._job
            self._job = None
            return j

        def fail_or_dlq(
            self, *, job_id: int, worker_id: str, error: str, base_backoff_seconds: int = 10
        ) -> str:
            self.failed.append((job_id, error))
            return "pending"

        def ack(self, *, job_id: int, worker_id: str) -> bool:
            self.acked.append(job_id)
            return True

    q = _Queue()
    worker = DurableJobWorker(q, processor)  # type: ignore[arg-type]
    assert worker.run_once() is True
    assert q.failed == [(6, "ExternalServiceError")]
    assert q.acked == []


@pytest.mark.integration
def test_worker_pr_read_factory_requests_ci_read_permissions() -> None:
    store = InMemoryDynamoDBStore()
    persist_installation_binding(
        store,
        repo_id="42",
        full_name="org/repo",
        installation_id=77,
    )
    sess_pk, sess_sk = active_session_key("42")
    store.put_item({"PK": sess_pk, "SK": sess_sk, "session_id": "sess-1"})

    token_calls: list[dict[str, str]] = []

    class _FakeGH:
        def get_pr_files(self, repo_full_name: str, number: int) -> list[Any]:
            return []

        def get_combined_ci_status(self, repo_full_name: str, ref: str) -> str:
            return "pass"

        def post_comment(self, repo_full_name: str, number: int, body: str) -> dict[str, Any]:
            return {"id": 1}

        def close(self) -> None:
            return None

    class _FakeTokenProvider:
        def client(self, inst_id: int, *, permissions: dict[str, str]) -> Any:
            token_calls.append(dict(permissions))
            return _FakeGH()

    processor = build_default_processor(
        store=store,
        object_store=InMemoryObjectStore(),
        llm_client=None,
        github_app_id="12345",
        github_app_private_key="dummy-pem",
        token_provider=_FakeTokenProvider(),
    )
    job = JobRecord(
        id=10,
        dedup_key="deliv-pr-1",
        group_key="42#pr#7",
        payload={
            "delivery_id": "deliv-pr-1",
            "event_name": "pull_request",
            "payload": {
                "action": "opened",
                "repository": {"id": 42, "full_name": "org/repo", "default_branch": "main"},
                "installation": {"id": 77},
                "sender": {"login": "contrib"},
                "pull_request": {
                    "number": 7,
                    "title": "Add docs",
                    "body": "Small docs update",
                    "author_association": "CONTRIBUTOR",
                    "base": {"sha": "a" * 40},
                    "head": {"sha": "b" * 40},
                },
            },
        },
        status="running",
        attempts=1,
        max_attempts=5,
        locked_by="w1",
    )
    processor(job)
    assert token_calls[0] == {
        "metadata": "read",
        "pull_requests": "read",
        "checks": "read",
        "statuses": "read",
    }
    assert token_calls[1] == {"issues": "write", "pull_requests": "write"}
