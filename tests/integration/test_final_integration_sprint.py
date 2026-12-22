"""Integration tests for Final Integration Remediation Sprints 1 & 2 (M1 + M2 + M3)."""

from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.auth import InMemoryAuthStore
from app.main import create_app
from app.settings import AppSettings
from app.worker import build_default_processor
from core.ddb import InMemoryDynamoDBStore, persist_installation_binding
from core.intelligence.jobs import (
    NonRetryableJobError,
    enqueue_intelligence_job,
    handle_intelligence_job,
    normalize_and_validate_rel_path,
    run_repository_scan,
)
from core.job_queue import JobRecord
from core.s3 import InMemoryObjectStore

_REPO_ROOT = Path(__file__).resolve().parents[2]


class _FakeJobQueue:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self._dedup: set[str] = set()
        self._webhooks: set[str] = set()

    def send_fifo(
        self,
        *,
        body: str,
        message_group_id: str,
        deduplication_id: str,
    ) -> str:
        if deduplication_id in self._dedup:
            return f"dedup-{deduplication_id}"
        self._dedup.add(deduplication_id)
        job_id = str(len(self.sent) + 1)
        payload = json.loads(body)
        self.sent.append(
            {
                "id": int(job_id),
                "groupKey": message_group_id,
                "dedupKey": deduplication_id,
                "payload": payload,
                "status": "pending",
                "attempts": 0,
                "maxAttempts": 5,
                "lastError": None,
                "createdAt": f"2026-01-01T00:00:{int(job_id):02d}+00:00",
                "updatedAt": f"2026-01-01T00:00:{int(job_id):02d}+00:00",
                "eventName": str(payload.get("event_name") or ""),
            }
        )
        return job_id

    def enqueue_webhook_atomic(
        self,
        *,
        delivery_id: str,
        event_name: str,
        group_key: str,
        envelope: dict[str, Any],
    ) -> tuple[bool, str]:
        if delivery_id in self._webhooks:
            return False, f"dedup-{delivery_id}"
        self._webhooks.add(delivery_id)
        job_id = self.send_fifo(
            body=json.dumps(envelope),
            message_group_id=group_key,
            deduplication_id=f"wh#{delivery_id}",
        )
        return True, job_id

    def get_repo_stats(self, repo_id: str) -> dict[str, Any]:
        del repo_id
        return {"pending": 0, "running": 0, "done": 0, "dead": 0}

    def list_repo_jobs(
        self,
        repo_id: str,
        *,
        status: str = "",
        group_key_contains: str = "",
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        rows = [j for j in self.sent if str(j["groupKey"]).startswith(f"{repo_id}#")]
        if status:
            rows = [j for j in rows if j["status"] == status]
        if group_key_contains:
            rows = [j for j in rows if group_key_contains in str(j["groupKey"])]
        rows = list(reversed(rows))
        return rows[offset : offset + limit], len(rows)


class _RecordingNotifier:
    def __init__(self, *, fail: bool = False) -> None:
        self.events: list[dict[str, Any]] = []
        self._fail = fail

    def notify(self, **kwargs: Any) -> str:
        if self._fail:
            raise RuntimeError("webhook_down")
        self.events.append(kwargs)
        return "sent"


class _FakeGitHubSourceClient:
    def __init__(self, snapshot: dict[str, str], *, fail: bool = False) -> None:
        self._snapshot = snapshot
        self._fail = fail

    def get_repo_source_snapshot(self, full_name: str, ref: str) -> dict[str, str]:
        del full_name, ref
        if self._fail:
            raise RuntimeError("github_api_error")
        return dict(self._snapshot)

    def close(self) -> None:
        pass


class _FakeTokenProvider:
    def __init__(self, client: _FakeGitHubSourceClient) -> None:
        self._client = client
        self.requested_permissions: list[dict[str, str]] = []

    def client(self, inst_id: int, *, permissions: dict[str, str]) -> _FakeGitHubSourceClient:
        del inst_id
        self.requested_permissions.append(dict(permissions))
        return self._client


def _sign(body: bytes, key: str) -> str:
    mac = hmac.new(key.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return f"sha256={mac}"


def test_h1_empty_or_failed_scan_preserves_existing_intelligence() -> None:
    store = InMemoryDynamoDBStore()
    queue = _FakeJobQueue()
    # Seed valid prior scan
    run_repository_scan(
        store=store,
        repo_id="101",
        files={"pkg/a.py": '"""Doc."""\ndef foo():\n    return 1\n'},
        sha="abc1234",
        trigger="seed",
        job_queue=queue,
    )
    orig_arch = store.get_item("REPO#101", "INTEL#ARCH")
    assert orig_arch is not None and orig_arch["data"]["fileCount"] == 1

    # 1. Empty scan directly does NOT overwrite INTEL#ARCH
    skipped = run_repository_scan(
        store=store,
        repo_id="101",
        files={},
        sha="def5678",
        trigger="manual",
    )
    assert skipped["skipped"] is True
    assert store.get_item("REPO#101", "INTEL#ARCH")["data"]["fileCount"] == 1  # type: ignore[index]
    latest = store.get_item("REPO#101", "INTEL#SCAN#LATEST")
    assert latest is not None and latest["status"] == "skipped"

    # 2. Failed source fetcher preserves INTEL#ARCH and records failed status
    with pytest.raises(RuntimeError, match="boom"):
        handle_intelligence_job(
            {
                "job_type": "repository_scan",
                "repo_id": "101",
                "payload": {"sha": "1112223"},
            },
            store=store,
            repo_source_fetcher=lambda _r, _s: (_ for _ in ()).throw(RuntimeError("boom")),
        )
    assert store.get_item("REPO#101", "INTEL#ARCH")["data"]["fileCount"] == 1  # type: ignore[index]
    failed_latest = store.get_item("REPO#101", "INTEL#SCAN#LATEST")
    assert failed_latest is not None and failed_latest["status"] == "failed"


def test_worker_dispatches_all_four_intelligence_job_types_with_binding_check() -> None:
    store = InMemoryDynamoDBStore()
    objects = InMemoryObjectStore()
    queue = _FakeJobQueue()
    notifier = _RecordingNotifier()
    persist_installation_binding(store, repo_id="101", full_name="org/alpha", installation_id=42)
    tp = _FakeTokenProvider(
        _FakeGitHubSourceClient({"pkg/a.py": '"""Doc."""\ndef foo():\n    return 1\n'})
    )

    processor = build_default_processor(
        store=store,
        object_store=objects,
        llm_client=None,
        github_app_id="123",
        github_app_private_key="unused",
        token_provider=tp,
        job_queue=queue,
        notification_service=notifier,
        sandbox_execution_enabled=False,
    )

    accepted, jid = enqueue_intelligence_job(
        queue,
        job_type="repository_scan",
        repo_id="101",
        dedup_key="intel#scan#101#abc1234",
        payload={"sha": "abc1234"},
        trigger="test",
    )
    assert accepted is True
    dup_accepted, dup_jid = enqueue_intelligence_job(
        queue,
        job_type="repository_scan",
        repo_id="101",
        dedup_key="intel#scan#101#abc1234",
        payload={"sha": "abc1234"},
        trigger="test",
    )
    assert dup_accepted is False
    assert dup_jid == "dedup-intel#scan#101#abc1234"

    # Run repository_scan job (uses read-only token: metadata + contents: read ONLY)
    scan_job = queue.sent[0]
    processor(
        JobRecord(
            id=int(jid),
            dedup_key=scan_job["dedupKey"],
            group_key=scan_job["groupKey"],
            payload=scan_job["payload"],
            status="running",
            attempts=1,
            max_attempts=5,
        )
    )
    assert tp.requested_permissions == [{"metadata": "read", "contents": "read"}]
    assert store.get_item("REPO#101", "INTEL#ARCH")["data"]["fileCount"] == 1  # type: ignore[index]
    assert store.get_item("REPO#101", "INTEL#DOCS") is not None
    assert store.get_item("REPO#101", "INTEL#LANGS") is not None
    latest_scan = store.get_item("REPO#101", "INTEL#SCAN#LATEST")
    assert latest_scan is not None and latest_scan["status"] == "completed"

    # Follow-up repository_health_update job was enqueued automatically
    assert len(queue.sent) == 2
    health_job = queue.sent[1]
    assert health_job["payload"]["job_type"] == "repository_health_update"
    processor(
        JobRecord(
            id=2,
            dedup_key=health_job["dedupKey"],
            group_key=health_job["groupKey"],
            payload=health_job["payload"],
            status="running",
            attempts=1,
            max_attempts=5,
        )
    )
    assert len(store.query_prefix("REPO#101", "INTEL#HEALTH#")) == 1

    # Post-merge evaluation job (human approval required, no auto-merge)
    enqueue_intelligence_job(
        queue,
        job_type="post_merge_evaluation",
        repo_id="101",
        dedup_key="intel#postmerge#101#deadbee",
        payload={
            "pr_number": 7,
            "merge_sha": "deadbee",
            "failure_sha": "deadbee",
            "ci_conclusion": "failure",
        },
        trigger="webhook:check_run",
    )
    pm_job = queue.sent[2]
    processor(
        JobRecord(
            id=3,
            dedup_key=pm_job["dedupKey"],
            group_key=pm_job["groupKey"],
            payload=pm_job["payload"],
            status="running",
            attempts=1,
            max_attempts=5,
        )
    )
    pm_row = store.get_item("REPO#101", "INTEL#POSTMERGE#deadbee")
    assert pm_row is not None
    assert pm_row["requiresHumanApproval"] is True
    assert pm_row["autoMergeAllowed"] is False

    # Generated test proposal job (syntax only when sandbox disabled)
    enqueue_intelligence_job(
        queue,
        job_type="generated_test_proposal",
        repo_id="101",
        dedup_key="intel#gentest#101#abc1234#pkg/a.py",
        payload={"source_path": "pkg/a.py", "source_code": "def foo(): return 1\n"},
        trigger="manual",
    )
    gt_job = queue.sent[3]
    processor(
        JobRecord(
            id=4,
            dedup_key=gt_job["dedupKey"],
            group_key=gt_job["groupKey"],
            payload=gt_job["payload"],
            status="running",
            attempts=1,
            max_attempts=5,
        )
    )
    gt_rows = store.query_prefix("REPO#101", "INTEL#GENTEST#")
    assert len(gt_rows) == 1
    assert gt_rows[0]["syntaxValidatedOnly"] is True

    kinds = {e["event_kind"] for e in notifier.events}
    assert {
        "intelligence_scan_completed",
        "post_merge_recovery_proposal",
        "generated_test_proposal",
    }.issubset(kinds)


def test_m3_path_traversal_windows_and_unix_and_empty_sha_dedup() -> None:
    for bad_path in [
        "",
        "/etc/passwd",
        "\\windows\\system32",
        "C:\\Windows\\win.ini",
        "../secret.py",
        "a\\..\\b.py",
        "pkg/./mod.py",
        "pkg//mod.py",
        "pkg/bad\x00.py",
    ]:
        with pytest.raises(NonRetryableJobError, match="invalid_file_path"):
            normalize_and_validate_rel_path(bad_path)
    assert normalize_and_validate_rel_path("pkg\\sub\\mod.py") == "pkg/sub/mod.py"

    # Empty SHA scan does NOT enqueue an empty-SHA health job
    store = InMemoryDynamoDBStore()
    queue = _FakeJobQueue()
    run_repository_scan(
        store=store,
        repo_id="505",
        files={"a.py": "x = 1\n"},
        sha="",
        trigger="manual",
        job_queue=queue,
        enqueue_health_job=True,
    )
    assert queue.sent == []


def test_m3_deterministic_merge_fallback_ordering() -> None:
    store = InMemoryDynamoDBStore()
    store.put_item(
        {
            "PK": "REPO#606",
            "SK": "INTEL#MERGE#1111111",
            "prNumber": 1,
            "mergeSha": "1111111",
            "created_at": "2026-01-01T00:00:01+00:00",
        }
    )
    store.put_item(
        {
            "PK": "REPO#606",
            "SK": "INTEL#MERGE#9999999",
            "prNumber": 9,
            "mergeSha": "9999999",
            "created_at": "2026-01-02T00:00:01+00:00",
        }
    )
    res = handle_intelligence_job(
        {
            "job_type": "post_merge_evaluation",
            "repo_id": "606",
            "payload": {"failure_sha": "abcdef0", "ci_conclusion": "failure"},
        },
        store=store,
    )
    assert res["ok"] is True
    # Newest merge (PR #9, 9999999) selected deterministically
    assert store.get_item("REPO#606", "INTEL#POSTMERGE#9999999") is not None


def test_m1_merge_record_persisted_without_active_holiday_session() -> None:
    store = InMemoryDynamoDBStore()
    queue = _FakeJobQueue()
    webhook_key = "test-webhook-key"
    # Note: NO ACTIVE_SESSION created!
    app = create_app(
        settings=AppSettings(
            APP_ENV="development",
            GITHUB_WEBHOOK_SECRET=webhook_key,
            WORKER_ENABLED=False,
        ),
        store=store,
        object_store=InMemoryObjectStore(),
        job_queue=queue,
        auth_store=InMemoryAuthStore(),
    )
    with TestClient(app) as client:
        merge_sha = "b" * 40
        pr_body = json.dumps(
            {
                "action": "closed",
                "pull_request": {
                    "number": 9,
                    "merged": True,
                    "merge_commit_sha": merge_sha,
                    "head": {"sha": "c" * 40},
                    "base": {"ref": "main"},
                },
                "repository": {"id": 202, "full_name": "org/repo", "default_branch": "main"},
            }
        ).encode("utf-8")
        r_pr = client.post(
            "/webhooks/github",
            content=pr_body,
            headers={
                "X-Hub-Signature-256": _sign(pr_body, webhook_key),
                "X-GitHub-Delivery": "del-pr-inactive",
                "X-GitHub-Event": "pull_request",
            },
        )
        assert r_pr.status_code == 200
        assert r_pr.json()["reason"] == "session_inactive"
        # Passive merge record WAS persisted despite inactive holiday mode
        merge_row = store.get_item("REPO#202", f"INTEL#MERGE#{merge_sha}")
        assert merge_row is not None and merge_row["prNumber"] == 9

        # Subsequent failing check_run correlates even with holiday mode inactive
        ci_body = json.dumps(
            {
                "action": "completed",
                "check_run": {"conclusion": "failure", "head_sha": merge_sha},
                "repository": {"id": 202, "full_name": "org/repo", "default_branch": "main"},
            }
        ).encode("utf-8")
        r_ci = client.post(
            "/webhooks/github",
            content=ci_body,
            headers={
                "X-Hub-Signature-256": _sign(ci_body, webhook_key),
                "X-GitHub-Delivery": "del-ci-inactive",
                "X-GitHub-Event": "check_run",
            },
        )
        assert r_ci.status_code == 202
        assert any(j["payload"].get("job_type") == "post_merge_evaluation" for j in queue.sent)


def test_h2_m2_api_payload_validation_and_accurate_pagination() -> None:
    store = InMemoryDynamoDBStore()
    queue = _FakeJobQueue()
    auth = InMemoryAuthStore()
    persist_installation_binding(store, repo_id="303", full_name="org/alpha", installation_id=11)
    persist_installation_binding(store, repo_id="999", full_name="other/beta", installation_id=22)
    app = create_app(
        settings=AppSettings(
            _env_file=None,  # type: ignore[call-arg]
            APP_ENV="development",
            WORKER_ENABLED=False,
            REPOPILOT_LLM_PROVIDER="none",
            GITHUB_OAUTH_CLIENT_ID="cid",
            GITHUB_OAUTH_CLIENT_SECRET="csec",  # noqa: S106
            DASHBOARD_ORIGIN="http://localhost:3000",
        ),
        store=store,
        object_store=InMemoryObjectStore(),
        job_queue=queue,
        auth_store=auth,
    )
    with TestClient(app) as client:
        r_login = client.get("/api/auth/login", follow_redirects=False)
        state = r_login.headers["location"].split("state=")[1].split("&")[0]
        client.app.state.oauth_exchange_fn = lambda **_kw: (  # type: ignore[attr-defined]
            {"id": 1, "login": "alice", "avatar_url": ""},
            {"303": "admin"},
        )
        client.get(f"/api/auth/callback?code=ok&state={state}", follow_redirects=False)
        csrf = client.get("/api/auth/me").json()["user"]["csrfToken"]
        headers = {"X-CSRF-Token": csrf}

        # H-2: Client-supplied `files` field rejected (extra="forbid")
        assert (
            client.post(
                "/api/repos/303/intelligence/jobs/repository_scan",
                json={"payload": {"files": {"a.py": "x=1"}}},
                headers=headers,
            ).status_code
            == 400
        )
        # H-2: Invalid SHA rejected
        assert (
            client.post(
                "/api/repos/303/intelligence/jobs/repository_scan",
                json={"payload": {"sha": "not-a-sha!"}},
                headers=headers,
            ).status_code
            == 400
        )
        # H-2: Oversized payload rejected
        assert (
            client.post(
                "/api/repos/303/intelligence/jobs/generated_test_proposal",
                json={"payload": {"source_path": "a.py", "source_code": "x" * 70_000}},
                headers=headers,
            ).status_code
            == 400
        )
        # H-2: Windows path traversal rejected
        assert (
            client.post(
                "/api/repos/303/intelligence/jobs/generated_test_proposal",
                json={"payload": {"source_path": "a\\..\\b.py", "source_code": "x = 1"}},
                headers=headers,
            ).status_code
            == 400
        )
        # H-2: Missing CSRF rejected
        assert (
            client.post(
                "/api/repos/303/intelligence/jobs/repository_scan",
                json={"payload": {}},
            ).status_code
            == 403
        )
        # Nothing invalid entered the queue
        assert len(queue.sent) == 0

        # M-2: Enqueue 3 intelligence jobs + 5 webhook jobs, verify exact filtered total & pages
        for i in range(3):
            r_ok = client.post(
                "/api/repos/303/intelligence/jobs/repository_scan",
                json={"dedup_key": f"scan-303-{i}", "payload": {"sha": f"{i + 1:07x}"}},
                headers=headers,
            )
            assert r_ok.status_code == 200
        for i in range(5):
            queue.send_fifo(
                body=json.dumps({"event_name": "push"}),
                message_group_id="303#push",
                deduplication_id=f"wh-push-{i}",
            )
        p1 = client.get("/api/repos/303/intelligence/jobs?limit=2&offset=0").json()
        p2 = client.get("/api/repos/303/intelligence/jobs?limit=2&offset=2").json()
        assert p1["total"] == 3 and len(p1["jobs"]) == 2
        assert p2["total"] == 3 and len(p2["jobs"]) == 1
        assert client.get("/api/repos/999/intelligence/jobs").status_code == 403


def test_env_example_and_render_yaml_reconciliation() -> None:
    env_example = (_REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    render_yaml = (_REPO_ROOT / "render.yaml").read_text(encoding="utf-8")
    for key in [
        "REPOPILOT_BOT_LOGIN",
        "GITHUB_OAUTH_CLIENT_ID",
        "GITHUB_OAUTH_CLIENT_SECRET",
        "GITHUB_OAUTH_REDIRECT_URI",
        "DASHBOARD_ORIGIN",
        "COOKIE_SECURE",
        "COOKIE_SAMESITE",
        "AUTH_PERMISSION_CACHE_TTL_SECONDS",
        "GITHUB_APP_USER_AUTH_ENABLED",
        "TOKEN_ENCRYPTION_KEY",
        "NOTIFICATION_WEBHOOK_URL",
        "SANDBOX_EXECUTION_ENABLED",
    ]:
        assert key in env_example
        assert key in render_yaml
    assert "SANDBOX_EXECUTION_ENABLED=false" in env_example
    assert 'value: "false"' in render_yaml
