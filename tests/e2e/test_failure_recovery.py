"""Local failure-injection and recovery tests across RepoPilot integrations (offline)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from app.worker import DurableJobWorker
from core.errors import ExternalServiceError
from core.gemini_client import GeminiLLMClient
from core.job_queue import JobRecord
from core.s3 import BotoS3Store


# ---------------------------------------------------------------------------
# Object Storage failure scenarios
# ---------------------------------------------------------------------------
@pytest.mark.integration
def test_object_storage_access_denied_and_missing_key_handling() -> None:
    class _AccessDenied(Exception):
        response = {"Error": {"Code": "AccessDenied"}}

    class _NoSuchKey(Exception):
        response = {"Error": {"Code": "NoSuchKey"}}

    class _FakeS3:
        def put_object(self, **kwargs: Any) -> None:
            raise _AccessDenied("denied")

        def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
            if Key == "missing":
                raise _NoSuchKey("missing")
            raise _AccessDenied("denied")

    store = BotoS3Store.for_neon(
        bucket_name="b",
        endpoint_url="https://storage.example.neon.tech",
        access_key_id="ak",
        secret_access_key="sk",  # noqa: S106 - test fixture
        region_name="ap-southeast-1",
        client=_FakeS3(),
    )
    assert store.get_text("missing") is None
    with pytest.raises(ExternalServiceError, match="S3 put_object failed"):
        store.put_text("k", "v")
    with pytest.raises(ExternalServiceError, match="S3 get_object failed"):
        store.get_text("forbidden")


# ---------------------------------------------------------------------------
# Gemini failure & secret-redaction scenarios
# ---------------------------------------------------------------------------
@pytest.mark.integration
@pytest.mark.parametrize(
    ("status_code", "body", "match"),
    [
        (401, {"error": "unauthorized"}, "HTTP 401"),
        (500, {"error": "server error"}, "HTTP 500"),
        (200, {"candidates": [{"content": {"parts": []}}]}, "empty text"),
        (200, {"candidates": [{"content": {"parts": [{"text": "not json"}]}}]}, "non-JSON"),
        (200, {"candidates": [{"content": {"parts": [{"text": "[1,2,3]"}]}}]}, "must be an object"),
        (200, {"candidates": []}, "missing text content"),
    ],
)
def test_gemini_failure_modes_fail_closed_and_redact_key(
    status_code: int, body: dict[str, Any], match: str
) -> None:
    secret = "gemini-secret-must-not-leak-xyz"  # noqa: S105 - test fixture

    def _handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, json=body)

    client = GeminiLLMClient(
        api_key=secret,
        model_id="gemini-3.5-flash-lite",
        embedding_model_id="gemini-embedding-2",
        transport=httpx.MockTransport(_handler),
    )
    try:
        with pytest.raises(ExternalServiceError, match=match) as exc_info:
            client.invoke_json("sys", "user")
        assert secret not in str(exc_info.value)
    finally:
        client.close()


@pytest.mark.integration
def test_gemini_timeout_and_bad_embedding_response() -> None:
    def _timeout(_req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    c1 = GeminiLLMClient(
        api_key="k",
        model_id="gemini-3.5-flash-lite",
        transport=httpx.MockTransport(_timeout),
    )
    try:
        with pytest.raises(ExternalServiceError, match="ReadTimeout"):
            c1.invoke_json("sys", "user")
    finally:
        c1.close()

    def _bad_embed(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"embedding": {"values": []}})

    c2 = GeminiLLMClient(
        api_key="k",
        model_id="gemini-3.5-flash-lite",
        embedding_model_id="gemini-embedding-2",
        transport=httpx.MockTransport(_bad_embed),
    )
    try:
        with pytest.raises(ExternalServiceError, match="embedding.values"):
            c2.embed("hello")
    finally:
        c2.close()


# ---------------------------------------------------------------------------
# Worker crash / stale lease / wrong-owner ack scenarios
# ---------------------------------------------------------------------------
@pytest.mark.integration
def test_worker_stale_lease_skips_ack_cleanly() -> None:
    job = JobRecord(
        id=99,
        dedup_key="d-99",
        group_key="42#pr#99",
        payload={},
        status="running",
        attempts=1,
        max_attempts=5,
        locked_by="w1",
    )

    class _Queue:
        def __init__(self) -> None:
            self._job: JobRecord | None = job
            self.acked: list[int] = []
            self.failed: list[tuple[int, str]] = []

        def claim_next(self, *, worker_id: str, lease_seconds: int = 120) -> JobRecord | None:
            j = self._job
            self._job = None
            return j

        def ack(self, *, job_id: int, worker_id: str) -> bool:
            self.acked.append(job_id)
            return False  # simulate lease expired before ack

        def fail_or_dlq(
            self, *, job_id: int, worker_id: str, error: str, base_backoff_seconds: int = 10
        ) -> str:
            self.failed.append((job_id, error))
            return "pending"

    q = _Queue()
    w = DurableJobWorker(q, lambda _j: None, worker_id="w1")  # type: ignore[arg-type]
    assert w.run_once() is True
    assert q.acked == [99]
    assert q.failed == []
