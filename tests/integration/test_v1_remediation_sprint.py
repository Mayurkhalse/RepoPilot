"""Comprehensive regression tests for the Final v1.0 Remediation Sprint.

Covers:
  - F7 / F22: Durable digest delivery state machine, lease recovery, concurrency,
    transient/permanent failure handling, GH issue permission preflight & marker
    reconciliation, runtime wiring, and NotificationService email integration.
  - F23: Persistent advisory suggestion workflow, bounded repo-wide aggregation,
    approval/rejection audit trail, cross-repo isolation, and policy immutability.
  - F15: Out-of-order CI backfill edge cases & deterministic deduplication.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from fastapi.testclient import TestClient

from app.auth import SESSION_COOKIE_NAME, DashboardSession, InMemoryAuthStore
from app.main import create_app
from app.settings import AppSettings
from core.config import Config, HolidayModeConfig
from core.ddb import InMemoryDynamoDBStore, persist_installation_binding
from core.digest_delivery import deliver_digest_email, deliver_digest_github_issue
from core.email_provider import NoopEmailProvider, ResendEmailProvider
from core.notifications import InMemoryNotificationStore, NotificationService
from core.s3 import InMemoryObjectStore
from functions.session_control.handler import handle_slash_command


def _sign(body: bytes, key: str) -> str:
    return "sha256=" + hmac.new(key.encode("utf-8"), body, hashlib.sha256).hexdigest()


class _FakeQueue:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self._dedup: set[str] = set()

    def send_fifo(self, *, body: str, message_group_id: str, deduplication_id: str) -> str:
        if deduplication_id in self._dedup:
            return f"dedup-{deduplication_id}"
        self._dedup.add(deduplication_id)
        self.sent.append(
            {
                "groupKey": message_group_id,
                "dedupKey": deduplication_id,
                "payload": json.loads(body),
            }
        )
        return str(len(self.sent))

    def enqueue_webhook_atomic(
        self, *, delivery_id: str, event_name: str, group_key: str, envelope: dict[str, Any]
    ) -> tuple[bool, str]:
        del event_name
        jid = self.send_fifo(
            body=json.dumps(envelope),
            message_group_id=group_key,
            deduplication_id=f"wh#{delivery_id}",
        )
        return (not jid.startswith("dedup-")), jid


def _make_auth_client(
    store: InMemoryDynamoDBStore,
    auth_store: InMemoryAuthStore,
    *,
    role: str = "write",
) -> tuple[TestClient, str]:
    webhook_key = "wh-secret-key"
    csrf_val = "csrf-1"
    app = create_app(
        settings=AppSettings(
            _env_file=None,  # type: ignore[call-arg]
            APP_ENV="development",
            GITHUB_WEBHOOK_SECRET=webhook_key,
            WORKER_ENABLED=False,
        ),
        store=store,
        object_store=InMemoryObjectStore(),
        job_queue=_FakeQueue(),
        auth_store=auth_store,
        perm_checker=lambda **_kw: role,
    )
    sess = DashboardSession(
        session_id="sess-1",
        github_user_id=1,
        github_login="maintainer",
        avatar_url="",
        csrf_token=csrf_val,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    auth_store.save_session(sess)
    return TestClient(app), sess.session_id


# ---------------------------------------------------------------------------
# F7 / F22 — Delivery state machine, retries, lease recovery, reconciliation
# ---------------------------------------------------------------------------


def test_f7_email_transient_5xx_retries_and_succeeds() -> None:
    store = InMemoryDynamoDBStore()
    clock = [datetime(2026, 12, 22, 12, 0, tzinfo=UTC)]
    attempts = 0

    def _transport(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        assert request.headers["Idempotency-Key"] == "digest#10#s1"
        if attempts == 1:
            return httpx.Response(503, json={"error": "upstream"})
        return httpx.Response(200, json={"id": "msg_ok"})

    provider = ResendEmailProvider(
        api_key="k",
        from_address="noreply@example.com",
        enabled=True,
        transport=httpx.MockTransport(_transport),
    )

    r1 = deliver_digest_email(
        store=store,
        email_provider=provider,
        repo_id="10",
        session_id="s1",
        to_address="dev@example.com",
        subject="Digest",
        text_body="Body",
        enabled=True,
        backoff_base_seconds=30.0,
        now_fn=lambda: clock[0],
    )
    assert r1.status == "retryable_failed" and r1.retryable is True and attempts == 1

    # Inside backoff window: skipped without hitting provider again.
    r_wait = deliver_digest_email(
        store=store,
        email_provider=provider,
        repo_id="10",
        session_id="s1",
        to_address="dev@example.com",
        subject="Digest",
        text_body="Body",
        enabled=True,
        backoff_base_seconds=30.0,
        now_fn=lambda: clock[0],
    )
    assert r_wait.status == "retryable_failed" and attempts == 1

    # Advance past backoff -> retries and succeeds.
    clock[0] = clock[0] + timedelta(seconds=60)
    r2 = deliver_digest_email(
        store=store,
        email_provider=provider,
        repo_id="10",
        session_id="s1",
        to_address="dev@example.com",
        subject="Digest",
        text_body="Body",
        enabled=True,
        backoff_base_seconds=30.0,
        now_fn=lambda: clock[0],
    )
    assert r2.sent is True and r2.status == "delivered" and attempts == 2

    # Delivered item is never redelivered.
    r3 = deliver_digest_email(
        store=store,
        email_provider=provider,
        repo_id="10",
        session_id="s1",
        to_address="dev@example.com",
        subject="Digest",
        text_body="Body",
        enabled=True,
        backoff_base_seconds=30.0,
        now_fn=lambda: clock[0] + timedelta(hours=1),
    )
    assert r3.sent is True and r3.status == "delivered" and attempts == 2


def test_f7_email_permanent_4xx_and_missing_creds_and_retry_exhaustion() -> None:
    store = InMemoryDynamoDBStore()
    bad_400 = ResendEmailProvider(
        api_key="k",
        from_address="noreply@example.com",
        enabled=True,
        transport=httpx.MockTransport(lambda _r: httpx.Response(400, json={"error": "bad"})),
    )
    r400 = deliver_digest_email(
        store=store,
        email_provider=bad_400,
        repo_id="10",
        session_id="s400",
        to_address="dev@example.com",
        subject="Digest",
        text_body="Body",
        enabled=True,
    )
    assert r400.status == "permanent_failed" and r400.retryable is False

    # Missing credentials fail closed without retry loop.
    unconf = ResendEmailProvider(api_key="", from_address="", enabled=True)
    r_unconf = deliver_digest_email(
        store=store,
        email_provider=unconf,
        repo_id="10",
        session_id="sunconf",
        to_address="dev@example.com",
        subject="Digest",
        text_body="Body",
        enabled=True,
    )
    assert r_unconf.status == "permanent_failed"

    # Timeout triggers retryable_failed until max_attempts exhausted -> permanent_failed.
    clock = [datetime(2026, 12, 22, 12, 0, tzinfo=UTC)]

    def _timeout(_r: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout")

    timed_out = ResendEmailProvider(
        api_key="k",
        from_address="noreply@example.com",
        enabled=True,
        transport=httpx.MockTransport(_timeout),
    )
    t1 = deliver_digest_email(
        store=store,
        email_provider=timed_out,
        repo_id="10",
        session_id="stime",
        to_address="dev@example.com",
        subject="Digest",
        text_body="Body",
        enabled=True,
        max_attempts=2,
        backoff_base_seconds=5.0,
        now_fn=lambda: clock[0],
    )
    assert t1.status == "retryable_failed"
    clock[0] = clock[0] + timedelta(seconds=30)
    t2 = deliver_digest_email(
        store=store,
        email_provider=timed_out,
        repo_id="10",
        session_id="stime",
        to_address="dev@example.com",
        subject="Digest",
        text_body="Body",
        enabled=True,
        max_attempts=2,
        backoff_base_seconds=5.0,
        now_fn=lambda: clock[0],
    )
    assert t2.status == "permanent_failed" and "retry_exhausted" in (t2.error or "")


def test_f7_github_issue_permission_preflight_and_marker_reconciliation() -> None:
    store = InMemoryDynamoDBStore()
    persist_installation_binding(store, repo_id="42", full_name="org/alpha", installation_id=7)

    # 1. Missing issues:write permission -> permanent_failed, write factory NOT called.
    write_called = False

    def _factory(_r: str, _i: int) -> Any:
        nonlocal write_called
        write_called = True
        raise AssertionError("Should not mint write client without issues:write")

    res_denied = deliver_digest_github_issue(
        store=store,
        repo_id="42",
        session_id="s-perm",
        title="Digest",
        markdown_body="Summary",
        enabled=True,
        gh_write_factory=_factory,
        permission_preflight=lambda _inst: {"issues:write": False},
    )
    assert res_denied["status"] == "permanent_failed"
    assert res_denied["error"] == "missing_issues_write_permission"
    assert write_called is False

    # 2. Ambiguous timeout after remote issue exists -> retry reconciles marker without dupe.
    created: list[dict[str, Any]] = []
    calls = 0

    class _FlakyIssueGH:
        def list_issues(
            self, full_name: str, *, state: str = "all", per_page: int = 50
        ) -> list[dict[str, Any]]:
            del full_name, state, per_page
            return list(created)

        def create_issue(self, full_name: str, *, title: str, body: str) -> dict[str, Any]:
            nonlocal calls
            del full_name, title
            calls += 1
            created.append({"html_url": "https://github.com/org/alpha/issues/55", "body": body})
            raise httpx.ReadTimeout("connection dropped after create")

        def close(self) -> None:
            pass

    clock = [datetime(2026, 12, 22, 12, 0, tzinfo=UTC)]
    r1 = deliver_digest_github_issue(
        store=store,
        repo_id="42",
        session_id="s-rec",
        title="Digest",
        markdown_body="Summary",
        enabled=True,
        gh_write_factory=lambda _r, _i: _FlakyIssueGH(),
        permission_preflight=lambda _inst: {"issues:write": True},
        backoff_base_seconds=5.0,
        now_fn=lambda: clock[0],
    )
    assert r1["status"] == "retryable_failed" and calls == 1

    clock[0] = clock[0] + timedelta(seconds=30)
    r2 = deliver_digest_github_issue(
        store=store,
        repo_id="42",
        session_id="s-rec",
        title="Digest",
        markdown_body="Summary",
        enabled=True,
        gh_write_factory=lambda _r, _i: _FlakyIssueGH(),
        permission_preflight=lambda _inst: {"issues:write": True},
        backoff_base_seconds=5.0,
        now_fn=lambda: clock[0],
    )
    assert r2["status"] == "delivered" and r2["reconciled"] is True
    assert r2["issueUrl"].endswith("/issues/55") and calls == 1


def test_f7_expired_lease_recovery_and_concurrency() -> None:
    store = InMemoryDynamoDBStore()
    now = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
    # Simulate crashed worker holding an expired lease.
    store.put_item(
        {
            "PK": "REPO#99",
            "SK": "DIGEST_LOCK#EMAIL#s-crash",
            "job_id": "dead-worker",
            "expires_at": (now - timedelta(seconds=10)).isoformat(),
        }
    )
    provider = ResendEmailProvider(
        api_key="k",
        from_address="noreply@example.com",
        enabled=True,
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"id": "recovered_1"})),
    )
    res = deliver_digest_email(
        store=store,
        email_provider=provider,
        repo_id="99",
        session_id="s-crash",
        to_address="dev@example.com",
        subject="Digest",
        text_body="Body",
        enabled=True,
        now_fn=lambda: now,
    )
    assert res.sent is True and res.status == "delivered"

    # Concurrent threads racing to deliver same session send only once.
    send_count = 0
    lock = threading.Lock()
    barrier = threading.Barrier(2)

    def _concurrent_transport(_r: httpx.Request) -> httpx.Response:
        nonlocal send_count
        with lock:
            send_count += 1
        return httpx.Response(200, json={"id": "once_1"})

    p_conc = ResendEmailProvider(
        api_key="k",
        from_address="noreply@example.com",
        enabled=True,
        transport=httpx.MockTransport(_concurrent_transport),
    )
    results: list[str] = []

    def _worker() -> None:
        barrier.wait()
        r = deliver_digest_email(
            store=store,
            email_provider=p_conc,
            repo_id="99",
            session_id="s-conc",
            to_address="dev@example.com",
            subject="Digest",
            text_body="Body",
            enabled=True,
        )
        results.append(r.status)

    t1 = threading.Thread(target=_worker)
    t2 = threading.Thread(target=_worker)
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    assert send_count == 1
    assert "delivered" in results


def test_f7_holiday_off_invokes_digest_delivery_and_f22_notification_email() -> None:
    store = InMemoryDynamoDBStore()
    obj = InMemoryObjectStore()
    persist_installation_binding(store, repo_id="42", full_name="org/alpha", installation_id=7)

    class _GHRead:
        def get_user_permission(self, full_name: str, username: str) -> str:
            del full_name, username
            return "admin"

    delivered_calls: list[dict[str, Any]] = []

    def _delivery_cb(**kwargs: Any) -> dict[str, Any]:
        delivered_calls.append(kwargs)
        return {"githubIssue": {"status": "skipped_disabled"}}

    cfg = Config(holiday_mode=HolidayModeConfig(back_on="2026-12-30"))
    handle_slash_command(
        repo_id="42",
        repo_full_name="org/alpha",
        sender_login="alice",
        comment_body="/holiday on",
        item_number=1,
        item_type="issue",
        head_sha=None,
        config=cfg,
        store=store,
        object_store=obj,
        gh_read=_GHRead(),  # type: ignore[arg-type]
        digest_delivery_fn=_delivery_cb,
    )
    res_off = handle_slash_command(
        repo_id="42",
        repo_full_name="org/alpha",
        sender_login="alice",
        comment_body="/holiday off",
        item_number=1,
        item_type="issue",
        head_sha=None,
        config=cfg,
        store=store,
        object_store=obj,
        gh_read=_GHRead(),  # type: ignore[arg-type]
        digest_delivery_fn=_delivery_cb,
    )
    assert res_off.handled is True
    assert len(delivered_calls) == 1
    assert delivered_calls[0]["repo_id"] == "42"

    # F22: NotificationService uses the shared EmailProvider with independent dedup.
    email_calls = 0

    def _email_tx(_r: httpx.Request) -> httpx.Response:
        nonlocal email_calls
        email_calls += 1
        return httpx.Response(200, json={"id": "inc_1"})

    notif_store = InMemoryNotificationStore()
    svc = NotificationService(
        notif_store,
        email_provider=ResendEmailProvider(
            api_key="k",
            from_address="noreply@example.com",
            enabled=True,
            transport=httpx.MockTransport(_email_tx),
        ),
        email_to="ops@example.com",
        email_enabled=True,
    )
    assert (
        svc.notify(
            repo_id="42",
            event_kind="worker_job_dlq",
            dedup_key="dlq#1",
            title="DLQ",
            summary="Job failed",
        )
        == "sent"
    )
    assert (
        svc.notify(
            repo_id="42",
            event_kind="worker_job_dlq",
            dedup_key="dlq#1",
            title="DLQ",
            summary="Job failed",
        )
        == "duplicate_skipped"
    )
    assert email_calls == 1

    # Disabled email provider returns skipped_unconfigured without calling send.
    svc_off = NotificationService(
        InMemoryNotificationStore(),
        email_provider=NoopEmailProvider(),
        email_to="",
        email_enabled=False,
    )
    assert (
        svc_off.notify(
            repo_id="42",
            event_kind="worker_job_dlq",
            dedup_key="dlq#2",
            title="DLQ",
            summary="Job failed",
        )
        == "skipped_unconfigured"
    )


# ---------------------------------------------------------------------------
# F23 — Persistent advisory suggestions, audit trail, isolation, immutability
# ---------------------------------------------------------------------------


def test_f23_persistent_suggestions_window_audit_and_policy_immutability() -> None:
    store = InMemoryDynamoDBStore()
    auth_store = InMemoryAuthStore()
    persist_installation_binding(store, repo_id="42", full_name="org/alpha", installation_id=7)
    persist_installation_binding(store, repo_id="99", full_name="org/beta", installation_id=7)
    original_policy = {"PK": "REPO#42", "SK": "POLICY#CURRENT", "config": {"version": 1}}
    store.put_item(original_policy)

    client, sid = _make_auth_client(store, auth_store, role="write")
    headers = {"X-CSRF-Token": "csrf-1"}
    with client:
        client.cookies.set(SESSION_COOKIE_NAME, sid)
        for i in range(3):
            r = client.post(
                "/api/repos/42/intelligence/feedback",
                json={"item_ref": f"pr#{i + 1}", "signal_kind": "vetoed", "note": "risky"},
                headers=headers,
            )
            assert r.status_code == 200

        # Even with limit=1 on /feedback, suggestion is computed from bounded repo-wide window!
        fb = client.get("/api/repos/42/intelligence/feedback?limit=1&offset=0")
        assert fb.status_code == 200
        fb_data = fb.json()
        assert len(fb_data["suggestions"]) == 1
        sug_id = fb_data["suggestions"][0]["id"]
        assert fb_data["suggestions"][0]["policyMutationMode"] == "advisory_only"
        assert fb_data["suggestions"][0]["autoApplyAllowed"] is False

        # Paginated listing & cross-repo isolation.
        lst = client.get("/api/repos/42/intelligence/suggestions?limit=10&offset=0")
        assert lst.status_code == 200 and lst.json()["total"] == 1
        cross = client.get(f"/api/repos/99/intelligence/suggestions/{sug_id}")
        assert cross.status_code in {403, 404}

        # Approve suggestion -> immutable audit trail & policy untouched.
        appr = client.post(
            f"/api/repos/42/intelligence/suggestions/{sug_id}/approve",
            json={"note": "Acknowledged for review"},
            headers=headers,
        )
        assert appr.status_code == 200
        assert appr.json()["suggestion"]["status"] == "approved"
        assert appr.json()["suggestion"]["autoApplyAllowed"] is False
        assert appr.json()["suggestion"]["reviewedBy"] == "maintainer"
        assert store.get_item("REPO#42", "POLICY#CURRENT") == original_policy

        # Reject updates status & appends a second immutable audit record.
        rej = client.post(
            f"/api/repos/42/intelligence/suggestions/{sug_id}/reject",
            json={"note": "Not needed"},
            headers=headers,
        )
        assert rej.status_code == 200
        detail = client.get(f"/api/repos/42/intelligence/suggestions/{sug_id}").json()
        assert detail["suggestion"]["status"] == "rejected"
        assert len(detail["audit"]) == 2
        assert store.get_item("REPO#42", "POLICY#CURRENT") == original_policy


# ---------------------------------------------------------------------------
# F15 — Out-of-order CI backfill regression matrix
# ---------------------------------------------------------------------------


def test_f15_backfill_edge_cases_and_deduplication() -> None:
    store = InMemoryDynamoDBStore()
    queue = _FakeQueue()
    webhook_key = "wh-secret-key"
    app = create_app(
        settings=AppSettings(
            _env_file=None,  # type: ignore[call-arg]
            APP_ENV="development",
            GITHUB_WEBHOOK_SECRET=webhook_key,
            WORKER_ENABLED=False,
        ),
        store=store,
        object_store=InMemoryObjectStore(),
        job_queue=queue,
        auth_store=InMemoryAuthStore(),
    )
    sha_normal = "a" * 40
    sha_early = "b" * 40
    sha_other = "c" * 40
    with TestClient(app) as client:

        def _post(event: str, delivery: str, body_dict: dict[str, Any]) -> int:
            raw = json.dumps(body_dict).encode("utf-8")
            return client.post(
                "/webhooks/github",
                content=raw,
                headers={
                    "X-Hub-Signature-256": _sign(raw, webhook_key),
                    "X-GitHub-Delivery": delivery,
                    "X-GitHub-Event": event,
                },
            ).status_code

        # 1. Success / neutral / cancelled CI events are ignored.
        for idx, concl in enumerate(["success", "neutral", "cancelled"]):
            _post(
                "check_run",
                f"d-ign-{idx}",
                {
                    "action": "completed",
                    "check_run": {"conclusion": concl, "head_sha": sha_normal},
                    "repository": {"id": 100, "full_name": "o/r", "default_branch": "main"},
                },
            )
        assert not any(j["payload"].get("job_type") == "post_merge_evaluation" for j in queue.sent)

        # 2. Merge arrives first, then duplicate failing CI -> exactly ONE post_merge job.
        merge_payload = {
            "action": "closed",
            "pull_request": {
                "number": 7,
                "merged": True,
                "merge_commit_sha": sha_normal,
                "head": {"sha": "1" * 40},
                "base": {"ref": "main"},
            },
            "repository": {"id": 100, "full_name": "o/r", "default_branch": "main"},
        }
        assert _post("pull_request", "d-m1", merge_payload) == 200
        assert _post("pull_request", "d-m2", merge_payload) == 200
        for d in ("d-f1", "d-f2"):
            assert (
                _post(
                    "check_run",
                    d,
                    {
                        "action": "completed",
                        "check_run": {"conclusion": "failure", "head_sha": sha_normal},
                        "repository": {"id": 100, "full_name": "o/r", "default_branch": "main"},
                    },
                )
                == 202
            )
        pm_jobs = [
            j
            for j in queue.sent
            if j["payload"].get("job_type") == "post_merge_evaluation"
            and j["payload"]["payload"]["merge_sha"] == sha_normal
        ]
        assert len(pm_jobs) == 1

        # 3. Failing CI with missing PR association / unrelated repo never cross-correlates.
        _post(
            "check_run",
            "d-other-repo",
            {
                "action": "completed",
                "check_run": {"conclusion": "failure", "head_sha": sha_early},
                "repository": {"id": 200, "full_name": "o/other", "default_branch": "main"},
            },
        )
        _post(
            "pull_request",
            "d-merge-100-early",
            {
                "action": "closed",
                "pull_request": {
                    "number": 8,
                    "merged": True,
                    "merge_commit_sha": sha_early,
                    "head": {"sha": "2" * 40},
                    "base": {"ref": "main"},
                },
                "repository": {"id": 100, "full_name": "o/r", "default_branch": "main"},
            },
        )
        assert not any(
            j["payload"].get("job_type") == "post_merge_evaluation"
            and j["payload"]["payload"]["merge_sha"] == sha_early
            for j in queue.sent
        )
        # Missing PR association stays passive with no job.
        _post(
            "check_run",
            "d-unassoc",
            {
                "action": "completed",
                "check_run": {"conclusion": "timed_out", "head_sha": sha_other},
                "repository": {"id": 100, "full_name": "o/r", "default_branch": "main"},
            },
        )
        assert store.get_item("REPO#100", f"INTEL#CI_FAIL#{sha_other}") is not None
        assert not any(
            j["payload"].get("job_type") == "post_merge_evaluation"
            and j["payload"]["payload"]["merge_sha"] == sha_other
            for j in queue.sent
        )
