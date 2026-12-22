"""Tests for GitHub App user auth, token encryption, repo policies, notifications & scheduler."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.auth import (
    InMemoryAuthStore,
    build_github_authorize_url,
    exchange_github_app_user_code,
    refresh_github_user_token,
)
from app.main import create_app
from app.settings import AppSettings
from app.worker import build_default_processor
from core.config import Config, HolidayModeConfig
from core.ddb import InMemoryDynamoDBStore, persist_installation_binding
from core.job_queue import JobRecord
from core.notifications import InMemoryNotificationStore, NotificationService
from core.s3 import InMemoryObjectStore
from core.token_crypto import TokenCipher, TokenCryptoError


def test_token_cipher_roundtrip_and_failure_modes() -> None:
    cipher = TokenCipher("test-encryption-key-material-123456")
    enc = cipher.encrypt("ghu_secret_token_value")
    assert enc != "ghu_secret_token_value"
    assert "ghu_" not in enc
    assert cipher.decrypt(enc) == "ghu_secret_token_value"

    wrong = TokenCipher("different-key-material-654321")
    with pytest.raises(TokenCryptoError):
        wrong.decrypt(enc)

    with pytest.raises(TokenCryptoError):
        TokenCipher("")


def test_github_app_user_auth_private_repo_discovery_and_refresh() -> None:
    # Authorize URL omits OAuth `scope` when using GitHub App user-to-server flow.
    url = build_github_authorize_url(
        client_id="Iv1.test",
        redirect_uri="https://api.example.com/api/auth/callback",
        state="state-123",
        include_scope=False,
    )
    assert "scope=" not in url

    def _handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path == "/login/oauth/access_token":
            body = json.loads(request.content.decode("utf-8"))
            if body.get("grant_type") == "refresh_token":
                if body.get("refresh_token") == "ghr_revoked":
                    return httpx.Response(401, json={"error": "bad_refresh_token"})
                return httpx.Response(
                    200,
                    json={
                        "access_token": "ghu_refreshed",
                        "refresh_token": "ghr_new",
                        "expires_in": 28800,
                        "refresh_token_expires_in": 15897600,
                    },
                )
            return httpx.Response(
                200,
                json={
                    "access_token": "ghu_initial",
                    "refresh_token": "ghr_initial",
                    "expires_in": 28800,
                    "refresh_token_expires_in": 15897600,
                },
            )
        if path == "/user":
            return httpx.Response(200, json={"id": 7, "login": "alice", "avatar_url": ""})
        if path == "/user/installations":
            return httpx.Response(200, json={"installations": [{"id": 100}, {"id": 200}]})
        if path == "/user/installations/100/repositories":
            page = request.url.params.get("page")
            if page == "2":
                return httpx.Response(
                    200,
                    json={
                        "repositories": [
                            {"id": 102, "private": True, "permissions": {"push": True}}
                        ]
                    },
                )
            return httpx.Response(
                200,
                headers={
                    "Link": (
                        "<https://api.github.com/user/installations/100/repositories"
                        '?per_page=100&page=2>; rel="next"'
                    )
                },
                json={
                    "repositories": [{"id": 101, "private": True, "permissions": {"admin": True}}]
                },
            )
        if path == "/user/installations/200/repositories":
            # Removed/revoked installation handled gracefully without failing login.
            return httpx.Response(404, json={"message": "Not Found"})
        return httpx.Response(404)

    transport = httpx.MockTransport(_handler)
    user, perms, bundle = exchange_github_app_user_code(
        client_id="Iv1.test",
        client_secret="secret",  # noqa: S106
        code="code-1",
        redirect_uri="https://api.example.com/api/auth/callback",
        transport=transport,
    )
    assert user["login"] == "alice"
    assert perms == {"101": "admin", "102": "write"}
    assert bundle["access_token"] == "ghu_initial"  # noqa: S105
    assert bundle["refresh_token"] == "ghr_initial"  # noqa: S105

    refreshed = refresh_github_user_token(
        client_id="Iv1.test",
        client_secret="secret",  # noqa: S106
        refresh_token="ghr_initial",  # noqa: S106
        transport=transport,
    )
    assert refreshed["access_token"] == "ghu_refreshed"  # noqa: S105

    with pytest.raises(HTTPException) as exc:
        refresh_github_user_token(
            client_id="Iv1.test",
            client_secret="secret",  # noqa: S106
            refresh_token="ghr_revoked",  # noqa: S106
            transport=transport,
        )
    assert exc.value.status_code == 401


def test_notification_service_dedup_retry_and_https_guard() -> None:
    attempts = {"count": 0}

    def _handler(request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        if attempts["count"] == 1:
            return httpx.Response(503, text="unavailable")
        return httpx.Response(200, json={"ok": True})

    store = InMemoryNotificationStore()
    svc = NotificationService(
        store,
        webhook_url="https://hooks.example.com/notify",
        transport=httpx.MockTransport(_handler),
    )
    assert (
        svc.notify(
            repo_id="42",
            event_kind="digest_generated",
            dedup_key="k1",
            title="Digest",
            summary="Done",
        )
        == "failed"
    )
    # Retry succeeds on transient failure
    assert (
        svc.notify(
            repo_id="42",
            event_kind="digest_generated",
            dedup_key="k1",
            title="Digest",
            summary="Done",
        )
        == "sent"
    )
    # Duplicate after sent is skipped
    assert (
        svc.notify(
            repo_id="42",
            event_kind="digest_generated",
            dedup_key="k1",
            title="Digest",
            summary="Done",
        )
        == "duplicate_skipped"
    )
    rows, total = store.list_deliveries("42")
    assert total == 1 and rows[0]["status"] == "sent" and rows[0]["attempts"] == 2

    # Non-HTTPS webhook refused
    insecure = NotificationService(store, webhook_url="http://insecure.example.com")
    assert insecure.webhook_configured is False


def test_worker_loads_repo_specific_policy_and_isolates_repos(monkeypatch: Any) -> None:
    ddb = InMemoryDynamoDBStore()
    obj = InMemoryObjectStore()
    cfg_a = Config(holiday_mode=HolidayModeConfig(back_on="2027-02-01"))
    cfg_b = Config(holiday_mode=HolidayModeConfig(back_on="2027-09-15"))
    ddb.put_item(
        {"PK": "REPO#1", "SK": "POLICY#CURRENT", "config": json.loads(cfg_a.model_dump_json())}
    )
    ddb.put_item(
        {"PK": "REPO#2", "SK": "POLICY#CURRENT", "config": json.loads(cfg_b.model_dump_json())}
    )
    # Corrupted policy on repo 3 must fall back safely to default Config.
    ddb.put_item({"PK": "REPO#3", "SK": "POLICY#CURRENT", "config": {"invalid": True}})

    seen: dict[str, str] = {}

    def _fake_process(envelope: dict[str, Any], deps: Any) -> None:
        rid = str(envelope["payload"]["repository"]["id"])
        seen[rid] = deps.config.holiday_mode.back_on

    import functions.event_processor.orchestrator as orch

    monkeypatch.setattr(orch, "process_event_envelope", _fake_process)
    processor = build_default_processor(
        store=ddb,
        object_store=obj,
        llm_client=None,
        github_app_id="1",
        github_app_private_key="pem",
    )
    for rid in ("1", "2", "3"):
        processor(
            JobRecord(
                id=int(rid),
                dedup_key=f"d-{rid}",
                group_key=f"{rid}#pr#1",
                payload={"payload": {"repository": {"id": int(rid)}}},
                status="running",
                attempts=1,
                max_attempts=5,
            )
        )
    assert seen == {"1": "2027-02-01", "2": "2027-09-15", "3": "TBD"}

    # Dynamic policy update takes effect immediately without rebuilding processor.
    cfg_a_v2 = Config(holiday_mode=HolidayModeConfig(back_on="2027-03-03"))
    ddb.put_item(
        {"PK": "REPO#1", "SK": "POLICY#CURRENT", "config": json.loads(cfg_a_v2.model_dump_json())}
    )
    processor(
        JobRecord(
            id=10,
            dedup_key="d-10",
            group_key="1#pr#2",
            payload={"payload": {"repository": {"id": 1}}},
            status="running",
            attempts=1,
            max_attempts=5,
        )
    )
    assert seen["1"] == "2027-03-03"


@pytest.mark.integration
def test_operational_dashboard_apis_encrypted_tokens_and_tick_lock() -> None:
    ddb = InMemoryDynamoDBStore()
    obj = InMemoryObjectStore()
    auth = InMemoryAuthStore()
    persist_installation_binding(ddb, repo_id="42", full_name="org/private-repo", installation_id=1)
    ddb.put_item(
        {
            "PK": "REPO#42",
            "SK": "ITEM#pr#5",
            "number": 5,
            "title": "Private PR",
            "state": "OPEN",
            "head_sha": "d" * 40,
        }
    )
    settings = AppSettings(
        _env_file=None,  # type: ignore[call-arg]
        APP_ENV="development",
        WORKER_ENABLED=False,
        REPOPILOT_LLM_PROVIDER="none",
        GITHUB_OAUTH_CLIENT_ID="Iv1.cid",
        GITHUB_OAUTH_CLIENT_SECRET="csec",  # noqa: S106
        GITHUB_APP_USER_AUTH_ENABLED=True,
        TOKEN_ENCRYPTION_KEY="unit-test-token-encryption-key-xyz",  # noqa: S106
        INTERNAL_TICK_SECRET="tick-sec",  # noqa: S106
        DASHBOARD_ORIGIN="http://localhost:3000",
    )
    app = create_app(settings, store=ddb, object_store=obj, auth_store=auth)
    with TestClient(app) as client:
        r_login = client.get("/api/auth/login", follow_redirects=False)
        state = r_login.headers["location"].split("state=")[1].split("&")[0]
        assert "scope=" not in r_login.headers["location"]
        client.app.state.oauth_exchange_fn = lambda **_kw: (  # type: ignore[attr-defined]
            {"id": 1, "login": "alice", "avatar_url": ""},
            {"42": "admin"},
            {
                "access_token": "ghu_super_secret",
                "refresh_token": "ghr_super_secret",
                "token_expires_at": datetime.now(tz=UTC) + timedelta(hours=8),
                "refresh_token_expires_at": datetime.now(tz=UTC) + timedelta(days=180),
            },
        )
        r_cb = client.get(f"/api/auth/callback?code=ok&state={state}", follow_redirects=False)
        assert r_cb.status_code == 302
        me = client.get("/api/auth/me").json()["user"]
        assert "ghu_super_secret" not in json.dumps(me)
        assert "github_access_token_enc" not in json.dumps(me)
        # Verify stored session token is encrypted, never plaintext.
        stored_sess = next(iter(auth._sessions.values()))
        assert stored_sess.github_access_token_enc != "ghu_super_secret"  # noqa: S105
        assert "ghu_" not in stored_sess.github_access_token_enc

        csrf = me["csrfToken"]
        headers = {"X-CSRF-Token": csrf}

        # New operational routes
        approvals = client.get("/api/repos/42/approvals").json()
        assert approvals["total"] == 1 and approvals["approvals"][0]["prNumber"] == 5

        jobs = client.get("/api/repos/42/jobs").json()
        assert jobs["total"] == 0 and jobs["stats"]["available"] is False

        r_prefs = client.put(
            "/api/repos/42/notifications/preferences",
            json={
                "digest_issue_enabled": True,
                "digest_webhook_enabled": False,
                "incident_webhook_enabled": True,
                "approval_webhook_enabled": True,
            },
            headers=headers,
        )
        assert r_prefs.status_code == 200
        assert r_prefs.json()["preferences"]["digestIssueEnabled"] is True
        assert client.get("/api/repos/42/notifications").status_code == 200
        assert client.get("/api/repos/42/scheduler/runs").status_code == 200

        pol = client.get("/api/repos/42/policy").json()
        assert "source" in pol and "version" in pol

        # Scheduler tick respects active lock
        ddb.put_item({"PK": "SYSTEM#TICK", "SK": "LOCK#ACTIVE", "ttl": 9999999999})
        r_tick = client.post("/internal/tick", headers={"Authorization": "Bearer tick-sec"})
        assert r_tick.status_code == 200 and r_tick.json()["skipped"] == "already_running"


def test_multifernet_key_rotation_and_h1_fail_closed() -> None:
    old_cipher = TokenCipher("old-rotation-key-111111")
    old_ct = old_cipher.encrypt("ghu_rotate_me")
    rotated_cipher = TokenCipher("new-rotation-key-222222,old-rotation-key-111111")
    assert rotated_cipher.decrypt(old_ct) == "ghu_rotate_me"
    new_ct = rotated_cipher.rotate(old_ct)
    assert new_ct != old_ct
    # New ciphertext decrypts with ONLY the new key, not the old key.
    new_only = TokenCipher("new-rotation-key-222222")
    assert new_only.decrypt(new_ct) == "ghu_rotate_me"
    with pytest.raises(TokenCryptoError):
        old_cipher.decrypt(new_ct)

    # H-1: production validation requires TOKEN_ENCRYPTION_KEY when user auth enabled.
    prod_settings = AppSettings(
        _env_file=None,  # type: ignore[call-arg]
        APP_ENV="production",
        DATABASE_URL="postgresql://unused",
        AWS_ENDPOINT_URL_S3="https://example.invalid",
        AWS_ACCESS_KEY_ID="k",
        AWS_SECRET_ACCESS_KEY="s",  # noqa: S106
        AWS_REGION="us-east-1",
        OBJECT_STORAGE_BUCKET_NAME="b",
        REPOPILOT_GITHUB_APP_ID="1",
        GITHUB_APP_PRIVATE_KEY="pem",
        GITHUB_WEBHOOK_SECRET="wh",  # noqa: S106
        INTERNAL_TICK_SECRET="tick",  # noqa: S106
        REPOPILOT_LLM_PROVIDER="none",
        GITHUB_APP_USER_AUTH_ENABLED=True,
        TOKEN_ENCRYPTION_KEY="",
    )
    assert "TOKEN_ENCRYPTION_KEY" in prod_settings.missing_production_vars()


def test_sql_like_prefix_escaping_for_repo_jobs() -> None:
    from core.job_queue import PostgresJobQueue

    assert PostgresJobQueue._like_repo_prefix("100%_a\\b") == "100\\%\\_a\\\\b#%"


def test_tick_lock_ownership_prevents_deleting_newer_lock() -> None:
    from core.errors import ExternalServiceError

    ddb = InMemoryDynamoDBStore()
    ddb.put_item(
        {"PK": "SYSTEM#TICK", "SK": "LOCK#ACTIVE", "job_id": "tick-B", "ttl": 9999999999},
        if_not_exists=True,
    )
    # Older tick-A must NOT be able to delete tick-B's active lock.
    with pytest.raises(ExternalServiceError):
        ddb.delete_item("SYSTEM#TICK", "LOCK#ACTIVE", expected_job_id="tick-A")
    assert ddb.get_item("SYSTEM#TICK", "LOCK#ACTIVE")["job_id"] == "tick-B"  # type: ignore[index]


@pytest.mark.integration
def test_h2_refresh_revocation_m2_open_approvals_and_m5_list_repos_revalidation() -> None:
    ddb = InMemoryDynamoDBStore()
    obj = InMemoryObjectStore()
    auth = InMemoryAuthStore()
    persist_installation_binding(ddb, repo_id="42", full_name="org/a", installation_id=1)
    persist_installation_binding(ddb, repo_id="43", full_name="org/b", installation_id=2)
    ddb.put_item(
        {"PK": "REPO#42", "SK": "ITEM#pr#1", "number": 1, "state": "OPEN", "head_sha": "a" * 40}
    )
    ddb.put_item(
        {"PK": "REPO#42", "SK": "ITEM#pr#2", "number": 2, "state": "CLOSED", "head_sha": "b" * 40}
    )
    ddb.put_item(
        {"PK": "REPO#42", "SK": "ITEM#pr#3", "number": 3, "state": "MERGED", "head_sha": "c" * 40}
    )

    settings = AppSettings(
        _env_file=None,  # type: ignore[call-arg]
        APP_ENV="development",
        WORKER_ENABLED=False,
        REPOPILOT_LLM_PROVIDER="none",
        GITHUB_OAUTH_CLIENT_ID="Iv1.cid",
        GITHUB_OAUTH_CLIENT_SECRET="csec",  # noqa: S106
        GITHUB_APP_USER_AUTH_ENABLED=True,
        TOKEN_ENCRYPTION_KEY="rotation-test-key-xyz",  # noqa: S106
        INTERNAL_TICK_SECRET="tick-sec",  # noqa: S106
    )
    app = create_app(
        settings,
        store=ddb,
        object_store=obj,
        auth_store=auth,
        perm_checker=lambda *, repo_id, **_kw: "admin" if repo_id == "42" else "",
    )
    with TestClient(app) as client:
        r_login = client.get("/api/auth/login", follow_redirects=False)
        state = r_login.headers["location"].split("state=")[1].split("&")[0]
        client.app.state.oauth_exchange_fn = lambda **_kw: (  # type: ignore[attr-defined]
            {"id": 1, "login": "alice", "avatar_url": ""},
            {"42": "admin", "43": "admin"},
            {
                "access_token": "ghu_old",
                "refresh_token": "ghr_old",
                "token_expires_at": datetime.now(tz=UTC) + timedelta(seconds=60),
                "refresh_token_expires_at": datetime.now(tz=UTC) + timedelta(days=30),
            },
        )
        client.app.state.token_refresh_fn = lambda **_kw: {  # type: ignore[attr-defined]
            "access_token": "ghu_new",
            "refresh_token": "ghr_new",
            "token_expires_at": datetime.now(tz=UTC) + timedelta(hours=8),
            "refresh_token_expires_at": datetime.now(tz=UTC) + timedelta(days=180),
        }
        assert (
            client.get(
                f"/api/auth/callback?code=ok&state={state}", follow_redirects=False
            ).status_code
            == 302
        )

        # M-5: repo 43 revoked live, only repo 42 returned; H-2: token refreshed seamlessly.
        repos = client.get("/api/repos").json()["repos"]
        assert [r["repoId"] for r in repos] == ["42"]
        stored_sess = next(iter(auth._sessions.values()))
        assert (
            TokenCipher("rotation-test-key-xyz").decrypt(stored_sess.github_access_token_enc)
            == "ghu_new"
        )

        # M-2: approvals counts & returns ONLY open PR #1 (excludes closed #2 and merged #3).
        approvals = client.get("/api/repos/42/approvals").json()
        assert approvals["total"] == 1
        assert [a["prNumber"] for a in approvals["approvals"]] == [1]

        # L-2: scheduler runs explicitly labeled as system scope.
        assert client.get("/api/repos/42/scheduler/runs").json()["scope"] == "system"

        # H-2: failed refresh invalidates session with 401.
        stored_sess.token_expires_at = datetime.now(tz=UTC) - timedelta(seconds=5)
        auth.save_session(stored_sess)

        def _fail_refresh(**_kw: Any) -> dict[str, Any]:
            raise HTTPException(status_code=401, detail="revoked")

        client.app.state.token_refresh_fn = _fail_refresh  # type: ignore[attr-defined]
        assert client.get("/api/auth/me").status_code == 401
        assert len(auth._sessions) == 0


def test_worker_dlq_triggers_notification_without_blocking() -> None:
    from app.worker import DurableJobWorker

    notif_store = InMemoryNotificationStore()
    notif_svc = NotificationService(notif_store, webhook_url="https://hooks.example.com/dlq")

    class _FakeQueue:
        def claim_next(self, **_kw: Any) -> JobRecord:
            return JobRecord(
                id=77,
                dedup_key="dk-77",
                group_key="42#pr#1",
                payload={},
                status="running",
                attempts=5,
                max_attempts=5,
            )

        def fail_or_dlq(self, **_kw: Any) -> str:
            return "dead"

    def _boom(_job: JobRecord) -> None:
        raise RuntimeError("boom")

    sent: list[dict[str, Any]] = []
    notif_svc.notify = lambda **kw: sent.append(kw) or "sent"  # type: ignore[method-assign]
    worker = DurableJobWorker(_FakeQueue(), _boom, notification_service=notif_svc)  # type: ignore[arg-type]
    assert worker.run_once() is True
    assert (
        len(sent) == 1 and sent[0]["event_kind"] == "worker_job_dlq" and sent[0]["repo_id"] == "42"
    )


@pytest.mark.integration
def test_h1_callback_fails_closed_without_cipher() -> None:
    settings = AppSettings(
        _env_file=None,  # type: ignore[call-arg]
        APP_ENV="development",
        WORKER_ENABLED=False,
        REPOPILOT_LLM_PROVIDER="none",
        GITHUB_OAUTH_CLIENT_ID="Iv1.cid",
        GITHUB_OAUTH_CLIENT_SECRET="csec",  # noqa: S106
        GITHUB_APP_USER_AUTH_ENABLED=True,
        TOKEN_ENCRYPTION_KEY="",
    )
    app = create_app(
        settings,
        store=InMemoryDynamoDBStore(),
        object_store=InMemoryObjectStore(),
        auth_store=InMemoryAuthStore(),
    )
    with TestClient(app) as client:
        r_login = client.get("/api/auth/login", follow_redirects=False)
        state = r_login.headers["location"].split("state=")[1].split("&")[0]
        client.app.state.oauth_exchange_fn = lambda **_kw: (  # type: ignore[attr-defined]
            {"id": 1, "login": "alice", "avatar_url": ""},
            {"42": "admin"},
            {"access_token": "ghu_x"},
        )
        r_cb = client.get(f"/api/auth/callback?code=ok&state={state}", follow_redirects=False)
        assert r_cb.status_code == 503
        assert r_cb.json()["detail"] == "token_encryption_not_configured"
