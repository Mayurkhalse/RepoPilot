"""Local E2E tests for FastAPI HTTP webhook security, deduplication, and internal tick auth."""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.settings import AppSettings
from core.ddb import InMemoryDynamoDBStore
from core.s3 import InMemoryObjectStore


class _InMemoryQueue:
    def __init__(self) -> None:
        self.jobs: list[dict[str, Any]] = []
        self._seen: set[str] = set()

    def enqueue_webhook_atomic(
        self,
        *,
        delivery_id: str,
        event_name: str,
        group_key: str,
        envelope: dict[str, Any],
    ) -> tuple[bool, int | None]:
        if delivery_id in self._seen:
            return False, None
        self._seen.add(delivery_id)
        job_id = len(self.jobs) + 1
        self.jobs.append({"id": job_id, "delivery_id": delivery_id, "event_name": event_name})
        return True, job_id

    def reclaim_expired_leases(self) -> tuple[int, int]:
        return 0, 0


def _sign(body: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


@pytest.mark.integration
def test_webhook_security_and_tick_auth_matrix() -> None:
    wh_secret = "e2e-local-webhook-secret"  # noqa: S105 - test fixture
    tick_secret = "e2e-local-tick-secret"  # noqa: S105 - test fixture
    cfg = AppSettings(
        _env_file=None,  # type: ignore[call-arg]
        APP_ENV="development",
        GITHUB_WEBHOOK_SECRET=wh_secret,
        INTERNAL_TICK_SECRET=tick_secret,
        WORKER_ENABLED=False,
        REPOPILOT_LLM_PROVIDER="none",
    )
    queue = _InMemoryQueue()
    app = create_app(
        cfg, store=InMemoryDynamoDBStore(), object_store=InMemoryObjectStore(), job_queue=queue
    )
    body = json.dumps(
        {
            "action": "created",
            "repository": {"id": 42, "full_name": "org/repo"},
            "issue": {"number": 1},
            "comment": {"body": "/holiday on"},
        }
    ).encode("utf-8")

    with TestClient(app) as client:
        # Healthz
        assert client.get("/healthz").status_code == 200

        # Missing & malformed signatures -> 401
        h_base = {"x-github-delivery": "d-1", "x-github-event": "issue_comment"}
        assert client.post("/webhooks/github", content=body, headers=h_base).status_code == 401
        assert (
            client.post(
                "/webhooks/github",
                content=body,
                headers={**h_base, "x-hub-signature-256": "md5=bad"},
            ).status_code
            == 401
        )
        assert (
            client.post(
                "/webhooks/github",
                content=body,
                headers={**h_base, "x-hub-signature-256": "sha256=" + "0" * 64},
            ).status_code
            == 401
        )

        # Missing delivery / event headers -> 400
        sig = _sign(body, wh_secret)
        assert (
            client.post(
                "/webhooks/github",
                content=body,
                headers={"x-hub-signature-256": sig, "x-github-event": "issue_comment"},
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/webhooks/github",
                content=body,
                headers={"x-hub-signature-256": sig, "x-github-delivery": "d-no-evt"},
            ).status_code
            == 400
        )

        # Malformed JSON & empty body -> 400
        bad_json = b"{not-json"
        assert (
            client.post(
                "/webhooks/github",
                content=bad_json,
                headers={
                    "x-hub-signature-256": _sign(bad_json, wh_secret),
                    "x-github-delivery": "d-bad-json",
                    "x-github-event": "issue_comment",
                },
            ).status_code
            == 400
        )

        # Unsupported event -> 200 ignored, no job enqueued
        assert (
            client.post(
                "/webhooks/github",
                content=body,
                headers={
                    "x-hub-signature-256": sig,
                    "x-github-delivery": "d-unsupported",
                    "x-github-event": "star",
                },
            ).json()["status"]
            == "ignored"
        )
        assert len(queue.jobs) == 0

        # Valid control webhook -> 202 accepted; duplicate -> 200 duplicate
        valid_h = {**h_base, "x-hub-signature-256": sig}
        r1 = client.post("/webhooks/github", content=body, headers=valid_h)
        assert r1.status_code == 202 and r1.json()["job_id"] == 1
        r2 = client.post("/webhooks/github", content=body, headers=valid_h)
        assert r2.status_code == 200 and r2.json()["status"] == "duplicate"
        assert len(queue.jobs) == 1

        # /internal/tick bearer auth
        assert client.post("/internal/tick").status_code == 401
        assert (
            client.post("/internal/tick", headers={"Authorization": "Bearer wrong"}).status_code
            == 401
        )
        assert (
            client.post(
                "/internal/tick", headers={"Authorization": f"Bearer {tick_secret}"}
            ).status_code
            == 200
        )
