"""Unit tests for free-deployment adapters (settings, Postgres, Queue, Storage, Gemini, Worker)."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from app.settings import AppSettings
from app.worker import DurableJobWorker
from core.bedrock import pack_float32_vector, unpack_float32_vector
from core.errors import ExternalServiceError
from core.gemini_client import GeminiLLMClient
from core.job_queue import PostgresJobQueue
from core.postgres_store import PostgresStore, decode_json_value, encode_json_value
from core.s3 import BotoS3Store


class _FakeCursor:
    def __init__(self, responses: list[tuple[Any, int]]) -> None:
        self.queries: list[tuple[str, Any]] = []
        self._responses = list(responses)
        self._current_row: Any = None
        self._current_rows: list[Any] = []
        self.rowcount = 0

    def __enter__(self) -> _FakeCursor:
        return self

    def __exit__(self, *args: Any) -> None:
        return None

    def execute(self, sql: str, params: Any = None) -> None:
        self.queries.append((sql, params))
        if self._responses:
            data, rc = self._responses.pop(0)
            self.rowcount = rc
            if isinstance(data, list):
                self._current_rows = data
                self._current_row = data[0] if data else None
            else:
                self._current_row = data
                self._current_rows = [data] if data is not None else []
        else:
            self._current_row = None
            self._current_rows = []
            self.rowcount = 0

    def fetchone(self) -> Any:
        return self._current_row

    def fetchall(self) -> list[Any]:
        return self._current_rows


class _FakeConn:
    def __init__(self, cursor: _FakeCursor) -> None:
        self._cursor = cursor
        self.committed = 0
        self.rolled_back = 0

    def __enter__(self) -> _FakeConn:
        return self

    def __exit__(self, *args: Any) -> None:
        return None

    def cursor(self) -> _FakeCursor:
        return self._cursor

    def commit(self) -> None:
        self.committed += 1

    def rollback(self) -> None:
        self.rolled_back += 1


class _FakePool:
    def __init__(self, responses: list[tuple[Any, int]] | None = None) -> None:
        self.cur = _FakeCursor(responses or [])
        self.conn = _FakeConn(self.cur)

    def connection(self) -> _FakeConn:
        return self.conn


@pytest.mark.unit
def test_app_settings_validates_required_production_vars() -> None:
    dev = AppSettings(_env_file=None, APP_ENV="development")  # type: ignore[call-arg]
    dev.validate_for_production()

    prod = AppSettings(_env_file=None, APP_ENV="production")  # type: ignore[call-arg]
    missing = prod.missing_production_vars()
    assert "DATABASE_URL" in missing
    assert "GEMINI_API_KEY" in missing
    assert "GEMINI_CHAT_MODEL" in missing
    assert "GEMINI_EMBEDDING_MODEL" in missing
    assert "AWS_ENDPOINT_URL_S3" in missing
    assert "AWS_ACCESS_KEY_ID" in missing
    assert "AWS_SECRET_ACCESS_KEY" in missing
    assert "AWS_REGION" in missing
    assert "OBJECT_STORAGE_BUCKET_NAME" in missing
    with pytest.raises(ValueError, match="DATABASE_URL"):
        prod.validate_for_production()


@pytest.mark.unit
def test_postgres_jsonb_bytes_roundtrip_and_store_contracts() -> None:
    vec = pack_float32_vector([0.25, -0.5, 1.0])
    encoded = encode_json_value({"vector": vec, "nested": [vec]})
    assert isinstance(json.dumps(encoded), str)
    decoded = decode_json_value(json.loads(json.dumps(encoded)))
    assert unpack_float32_vector(decoded["vector"]) == pytest.approx([0.25, -0.5, 1.0])
    assert unpack_float32_vector(decoded["nested"][0]) == pytest.approx([0.25, -0.5, 1.0])

    # put_item(if_not_exists=True) uses TTL-aware ON CONFLICT DO UPDATE
    pool_put = _FakePool([((1,), 1), (None, 0)])
    store_put = PostgresStore(pool_put)
    assert store_put.put_item({"PK": "p", "SK": "s", "ttl": 10}, if_not_exists=True) is True
    assert store_put.put_item({"PK": "p", "SK": "s"}, if_not_exists=True) is False
    assert "kv_items.expires_at <= NOW()" in pool_put.cur.queries[0][0]

    # delete_item(expected_job_id=...) fails closed on mismatch
    pool_del = _FakePool([(None, 0), (None, 1)])
    store_del = PostgresStore(pool_del)
    with pytest.raises(ExternalServiceError, match="lock owner mismatch"):
        store_del.delete_item("ITEM#1#PR#2", "MERGE#LOCK", expected_job_id="wrong")
    assert pool_del.conn.rolled_back == 1
    store_del.delete_item("ITEM#1#PR#2", "MERGE#LOCK", expected_job_id="owner")
    assert "data->>'job_id' = %s" in pool_del.cur.queries[0][0]

    # query_prefix uses literal prefix matching and COLLATE "C"
    pool_q = _FakePool([([({"PK": "p", "SK": "ACK#a_b"},)], 1)])
    rows = PostgresStore(pool_q).query_prefix("p", "ACK#a_b", consistent_read=True)
    assert rows == [{"PK": "p", "SK": "ACK#a_b"}]
    sql_q = pool_q.cur.queries[0][0]
    assert "left(sk, char_length(%s)) = %s" in sql_q
    assert 'COLLATE "C"' in sql_q
    assert "LIKE" not in sql_q

    # increment_counter resets expired rows atomically
    pool_ctr = _FakePool([((1,), 1)])
    assert PostgresStore(pool_ctr).increment_counter("RATE#1#merge", "HOUR#1", 7200) == 1
    assert "counters.expires_at <= NOW()" in pool_ctr.cur.queries[0][0]


@pytest.mark.unit
def test_postgres_job_queue_fifo_claim_atomic_webhook_and_worker() -> None:
    # Atomic webhook enqueue writes DELIVERY# and jobs row inside single commit
    pool = _FakePool([((1,), 1), ((42,), 1)])
    queue = PostgresJobQueue(pool)
    accepted, job_id = queue.enqueue_webhook_atomic(
        delivery_id="d1",
        event_name="issues",
        group_key="1#issue#2",
        envelope={"delivery_id": "d1"},
    )
    assert accepted is True and job_id == "42"
    assert pool.conn.committed == 1
    assert len(pool.cur.queries) == 2

    # Claim SQL enforces head-of-line FIFO per group_key + SKIP LOCKED
    claim_pool = _FakePool(
        [((42, "d1", "1#issue#2", {"delivery_id": "d1"}, "running", 1, 5, "w1"), 1)]
    )
    job = PostgresJobQueue(claim_pool).claim_next(worker_id="w1", lease_seconds=60)
    assert job is not None and job.id == 42 and job.locked_by == "w1"
    claim_sql = claim_pool.cur.queries[0][0]
    assert "FOR UPDATE SKIP LOCKED" in claim_sql
    assert "NOT EXISTS" in claim_sql
    assert "j2.status = 'running'" in claim_sql

    # Worker ack/fail guards ownership
    ack_pool = _FakePool([(None, 0)])
    assert PostgresJobQueue(ack_pool).ack(job_id=42, worker_id="stale") is False

    # Worker handles success and failure cleanly
    handled: list[int] = []
    fake_queue = _FakeWorkerQueue(job)
    worker = DurableJobWorker(fake_queue, lambda j: handled.append(j.id))  # type: ignore[arg-type]
    assert worker.run_once() is True
    assert handled == [42]
    assert fake_queue.acked == [42]


class _FakeWorkerQueue:
    def __init__(self, job: Any) -> None:
        self._job = job
        self.acked: list[int] = []
        self.failed: list[tuple[int, str]] = []

    def claim_next(self, *, worker_id: str, lease_seconds: int = 120) -> Any:
        j = self._job
        self._job = None
        return j

    def ack(self, *, job_id: int, worker_id: str) -> bool:
        self.acked.append(job_id)
        return True

    def fail_or_dlq(
        self, *, job_id: int, worker_id: str, error: str, base_backoff_seconds: int = 10
    ) -> str:
        self.failed.append((job_id, error))
        return "pending"


@pytest.mark.unit
def test_neon_object_store_put_get_content_type_and_errors() -> None:
    calls: list[dict[str, Any]] = []
    objects: dict[str, bytes] = {}

    class _FakeBody:
        def __init__(self, data: bytes) -> None:
            self._data = data

        def read(self) -> bytes:
            return self._data

    class _NotFoundError(Exception):
        response = {"Error": {"Code": "NoSuchKey"}}

    class _FakeS3:
        def __init__(self) -> None:
            self.fail_next = False

        def put_object(self, **kwargs: Any) -> None:
            if self.fail_next:
                raise RuntimeError("storage unavailable")
            calls.append(kwargs)
            objects[kwargs["Key"]] = kwargs["Body"]

        def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
            if self.fail_next:
                raise RuntimeError("storage unavailable")
            assert Bucket == "neon-bucket"
            if Key not in objects:
                raise _NotFoundError("not found")
            return {"Body": _FakeBody(objects[Key])}

    fake = _FakeS3()
    store = BotoS3Store.for_neon(
        bucket_name="neon-bucket",
        endpoint_url="https://storage.example.neon.tech",
        access_key_id="ak",
        secret_access_key="sk",  # noqa: S106 - test dummy value
        region_name="us-east-1",
        client=fake,
    )
    store.put_text("config-snapshots/42/s1.json", '{"ok":true}', content_type="application/json")
    assert len(calls) == 1
    assert calls[0]["Bucket"] == "neon-bucket"
    assert calls[0]["ContentType"] == "application/json"
    assert "ServerSideEncryption" not in calls[0]
    assert store.get_text("config-snapshots/42/s1.json") == '{"ok":true}'
    assert store.get_text("missing.json") is None

    fake.fail_next = True
    with pytest.raises(ExternalServiceError, match="S3 put_object failed"):
        store.put_text("config-snapshots/42/s2.json", "{}")
    with pytest.raises(ExternalServiceError, match="S3 get_object failed"):
        store.get_text("config-snapshots/42/s1.json")


@pytest.mark.unit
@pytest.mark.parametrize(
    ("override", "expected_env"),
    [
        ({"bucket_name": ""}, "OBJECT_STORAGE_BUCKET_NAME"),
        ({"endpoint_url": "   "}, "AWS_ENDPOINT_URL_S3"),
        ({"access_key_id": ""}, "AWS_ACCESS_KEY_ID"),
        ({"secret_access_key": ""}, "AWS_SECRET_ACCESS_KEY"),
        ({"region_name": ""}, "AWS_REGION"),
    ],
)
def test_neon_object_store_rejects_missing_required_fields(
    override: dict[str, str], expected_env: str
) -> None:
    kwargs: dict[str, Any] = {
        "bucket_name": "neon-bucket",
        "endpoint_url": "https://storage.example.neon.tech",
        "access_key_id": "ak",
        "secret_access_key": "sk",
        "region_name": "us-east-1",
        "client": object(),
    }
    kwargs.update(override)
    with pytest.raises(ExternalServiceError, match=expected_env):
        BotoS3Store.for_neon(**kwargs)


@pytest.mark.unit
def test_neon_object_store_configures_boto3_path_style_and_checksum(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    def _fake_client(service: str, **kwargs: Any) -> object:
        captured["service"] = service
        captured.update(kwargs)
        return object()

    import boto3  # type: ignore[import-untyped]

    monkeypatch.setattr(boto3, "client", _fake_client)

    BotoS3Store.for_neon(
        bucket_name="neon-bucket",
        endpoint_url="https://storage.example.neon.tech",
        access_key_id="ak-test",
        secret_access_key="sk-test",  # noqa: S106 - test dummy value
        region_name="us-east-1",
    )

    assert captured["service"] == "s3"
    assert captured["endpoint_url"] == "https://storage.example.neon.tech"
    assert captured["aws_access_key_id"] == "ak-test"
    assert captured["aws_secret_access_key"] == "sk-test"  # noqa: S105 - test dummy value
    assert captured["region_name"] == "us-east-1"
    assert captured["config"].s3 == {"addressing_style": "path"}
    assert captured["config"].request_checksum_calculation == "when_required"


@pytest.mark.unit
def test_aws_boto_s3_store_defaults_unchanged() -> None:
    calls: list[dict[str, Any]] = []

    class _FakeS3:
        def put_object(self, **kwargs: Any) -> None:
            calls.append(kwargs)

    store = BotoS3Store("aws-bucket", client=_FakeS3())
    store.put_text("digests/1.md", "# digest", content_type="text/markdown")
    assert len(calls) == 1
    assert calls[0]["Bucket"] == "aws-bucket"
    assert calls[0]["ServerSideEncryption"] == "AES256"


@pytest.mark.unit
def test_gemini_client_generation_embeddings_headers_and_errors() -> None:
    seen: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith(":generateContent"):
            return httpx.Response(
                200,
                json={"candidates": [{"content": {"parts": [{"text": '{"action":"reply"}'}]}}]},
            )
        if request.url.path.endswith(":embedContent"):
            return httpx.Response(200, json={"embedding": {"values": [0.1, 0.2, 0.3]}})
        return httpx.Response(404)

    client = GeminiLLMClient(
        api_key="test-key-never-in-url",
        model_id="gemini-2.5-flash",
        embedding_model_id="text-embedding-004",
        transport=httpx.MockTransport(_handler),
    )
    try:
        out = client.invoke_json("sys", "user")
        assert out == {"action": "reply"}
        vec = client.embed("hello")
        assert vec == [0.1, 0.2, 0.3]
        with pytest.raises(ExternalServiceError, match="not supported"):
            client.apply_guardrail("text")
    finally:
        client.close()

    assert len(seen) == 2
    assert "gemini-2.5-flash:generateContent" in seen[0].url.path
    assert "text-embedding-004:embedContent" in seen[1].url.path
    for req in seen:
        assert "test-key-never-in-url" not in str(req.url)
        assert req.headers["x-goog-api-key"] == "test-key-never-in-url"
