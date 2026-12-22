"""Integration tests for GitHub OAuth, CSRF, multi-user/repo isolation, and Dashboard API."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.auth import SESSION_COOKIE_NAME, InMemoryAuthStore
from app.main import create_app
from app.settings import AppSettings
from core.config import Config, HolidayModeConfig
from core.ddb import InMemoryDynamoDBStore, persist_installation_binding
from core.s3 import InMemoryObjectStore


def _make_app(
    *,
    store: InMemoryDynamoDBStore | None = None,
    objects: InMemoryObjectStore | None = None,
    auth_store: InMemoryAuthStore | None = None,
    oauth_exchange_fn: Any | None = None,
) -> tuple[Any, InMemoryDynamoDBStore, InMemoryObjectStore, InMemoryAuthStore]:
    ddb = store or InMemoryDynamoDBStore()
    obj = objects or InMemoryObjectStore()
    auth = auth_store or InMemoryAuthStore()
    settings = AppSettings(
        _env_file=None,  # type: ignore[call-arg]
        APP_ENV="development",
        WORKER_ENABLED=False,
        REPOPILOT_LLM_PROVIDER="none",
        GITHUB_OAUTH_CLIENT_ID="test-client-id",
        GITHUB_OAUTH_CLIENT_SECRET="test-client-secret",  # noqa: S106 - test fixture
        DASHBOARD_ORIGIN="http://localhost:3000",
    )
    app = create_app(
        settings,
        store=ddb,
        object_store=obj,
        auth_store=auth,
        oauth_exchange_fn=oauth_exchange_fn,
    )
    return app, ddb, obj, auth


def _login_user(
    client: TestClient,
    auth: InMemoryAuthStore,
    *,
    user_id: int,
    login: str,
    repo_perms: dict[str, str],
) -> str:
    """Drive OAuth login + callback and return the verified CSRF token."""
    r_login = client.get("/api/auth/login?next=/activity", follow_redirects=False)
    assert r_login.status_code == 302
    loc = r_login.headers["location"]
    assert "github.com/login/oauth/authorize" in loc
    state = loc.split("state=")[1].split("&")[0]
    client.app.state.oauth_exchange_fn = lambda **_kw: (  # type: ignore[attr-defined]
        {"id": user_id, "login": login, "avatar_url": ""},
        repo_perms,
    )
    r_cb = client.get(f"/api/auth/callback?code=ok&state={state}", follow_redirects=False)
    assert r_cb.status_code == 302
    assert r_cb.headers["location"] == "http://localhost:3000/activity"
    assert SESSION_COOKIE_NAME in client.cookies

    # Replaying the same OAuth state MUST fail closed (one-time state)
    r_replay = client.get(f"/api/auth/callback?code=ok&state={state}", follow_redirects=False)
    assert r_replay.status_code == 403

    r_me = client.get("/api/auth/me")
    assert r_me.status_code == 200
    body = r_me.json()["user"]
    assert body["login"] == login
    assert "access_token" not in body
    return str(body["csrfToken"])


@pytest.mark.integration
def test_unauthenticated_api_requests_fail_closed() -> None:
    app, _, _, _ = _make_app()
    with TestClient(app) as client:
        assert client.get("/api/auth/me").status_code == 401
        assert client.get("/api/repos").status_code == 401
        assert client.get("/api/repos/42/session").status_code == 401
        assert client.post("/api/repos/42/session", json={"action": "start"}).status_code == 401


@pytest.mark.integration
def test_oauth_csrf_repo_isolation_and_full_dashboard_workflow() -> None:
    app, ddb, obj, auth = _make_app()
    persist_installation_binding(ddb, repo_id="42", full_name="org/repo-a", installation_id=10)
    persist_installation_binding(ddb, repo_id="99", full_name="other/repo-b", installation_id=20)
    ddb.put_item(
        {
            "PK": "REPO#42",
            "SK": "ITEM#pr#7",
            "number": 7,
            "title": "Docs update",
            "state": "RECEIVED",
            "head_sha": "a" * 40,
        }
    )
    ddb.put_item(
        {
            "PK": "REPO#42",
            "SK": "ITEM#issue#3",
            "number": 3,
            "title": "Suspicious issue",
            "state": "QUARANTINED",
        }
    )

    with TestClient(app) as client:
        csrf = _login_user(
            client,
            auth,
            user_id=1,
            login="alice",
            repo_perms={"42": "admin"},
        )
        headers = {"X-CSRF-Token": csrf}

        # User sees only repo 42, NOT repo 99
        repos = client.get("/api/repos").json()["repos"]
        assert [r["repoId"] for r in repos] == ["42"]
        assert client.get("/api/repos/99").status_code == 403
        assert client.get("/api/repos/999").status_code == 404

        # Missing/wrong CSRF token rejected on mutations
        assert client.post("/api/repos/42/session", json={"action": "start"}).status_code == 403
        assert (
            client.post(
                "/api/repos/42/session",
                json={"action": "start"},
                headers={"X-CSRF-Token": "wrong"},
            ).status_code
            == 403
        )

        # Start holiday session (idempotent)
        r_start1 = client.post(
            "/api/repos/42/session",
            json={"action": "start", "back_on": "2027-01-05"},
            headers=headers,
        )
        assert r_start1.status_code == 200 and r_start1.json()["active"] is True
        sid = r_start1.json()["sessionId"]
        r_start2 = client.post("/api/repos/42/session", json={"action": "start"}, headers=headers)
        assert r_start2.json()["sessionId"] == sid and r_start2.json()["idempotent"] is True

        # Status & Activity
        st = client.get("/api/repos/42/status").json()
        assert st["sessionActive"] is True and st["mergeExecutionEnabled"] is False
        events = client.get("/api/repos/42/activity").json()["events"]
        assert len(events) >= 1

        # Policy validation & persistence
        assert (
            client.put("/api/repos/42/policy", json={"bad": True}, headers=headers).status_code
            == 422
        )
        valid_cfg = Config(holiday_mode=HolidayModeConfig(back_on="2027-01-10")).model_dump(
            mode="json"
        )
        r_pol = client.put("/api/repos/42/policy", json=valid_cfg, headers=headers)
        assert r_pol.status_code == 200
        assert (
            client.get("/api/repos/42/policy").json()["policy"]["holiday_mode"]["back_on"]
            == "2027-01-10"
        )

        # Approve ignores any spoofed body user; uses authenticated alice
        r_app = client.post(
            "/api/repos/42/prs/7/approve",
            json={"head_sha": "a" * 40, "user": "spoofed-admin"},
            headers=headers,
        )
        assert r_app.status_code == 200
        assert r_app.json()["user"] == "alice" and r_app.json()["merged"] is False

        # Veto
        r_veto = client.post(
            "/api/repos/42/prs/7/veto", json={"reason": "needs review"}, headers=headers
        )
        assert r_veto.status_code == 200 and r_veto.json()["vetoedBy"] == "alice"

        # PR detail reflects approval & veto
        pr = client.get("/api/repos/42/pull-requests/7").json()["pullRequest"]
        assert pr["vetoed"] is True and pr["approvals"][0]["user"] == "alice"
        assert pr["mergeExecutionEnabled"] is False

        # Quarantine release sets requires_rescreen=True
        q_res = client.post(
            "/api/repos/42/quarantine/issue%233/decision",
            json={"decision": "release", "note": "checked"},
            headers=headers,
        )
        assert q_res.status_code == 200 and q_res.json()["requiresRescreen"] is True

        # Incidents
        r_inc = client.post(
            "/api/repos/42/incidents",
            json={"level": 2, "trigger": "manual_check"},
            headers=headers,
        )
        assert r_inc.status_code == 200 and r_inc.json()["level"] == 2
        assert client.get("/api/repos/42/incidents").json()["active"]["level"] == 2

        # Stop session auto-generates digest idempotently
        r_stop = client.post("/api/repos/42/session", json={"action": "stop"}, headers=headers)
        assert r_stop.status_code == 200 and r_stop.json()["active"] is False
        assert r_stop.json()["digest"]["s3Key"] == f"digests/42/{sid}.md"
        assert obj.get_text(f"digests/42/{sid}.md") is not None

        # Explicit re-trigger is idempotent
        r_dig = client.post(f"/api/repos/42/digests/{sid}", headers=headers)
        assert r_dig.status_code == 200 and r_dig.json()["digest"]["idempotentHit"] is True

        # Logout clears session
        assert client.post("/api/auth/logout", headers=headers).status_code == 200
        assert client.get("/api/auth/me").status_code == 401


@pytest.mark.integration
def test_read_only_user_cannot_perform_write_mutations() -> None:
    app, ddb, _, auth = _make_app()
    persist_installation_binding(ddb, repo_id="42", full_name="org/repo-a", installation_id=10)
    with TestClient(app) as client:
        csrf = _login_user(
            client,
            auth,
            user_id=2,
            login="viewer",
            repo_perms={"42": "read"},
        )
        assert client.get("/api/repos/42").status_code == 200
        assert (
            client.post(
                "/api/repos/42/session",
                json={"action": "start"},
                headers={"X-CSRF-Token": csrf},
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/repos/42/incidents",
                json={"level": 1, "trigger": "unauthorized"},
                headers={"X-CSRF-Token": csrf},
            ).status_code
            == 403
        )


@pytest.mark.integration
def test_cross_site_cookie_attributes_and_origin_check() -> None:
    ddb = InMemoryDynamoDBStore()
    auth = InMemoryAuthStore()
    persist_installation_binding(ddb, repo_id="42", full_name="org/repo-a", installation_id=10)
    settings = AppSettings(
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
        WORKER_ENABLED=False,
        GITHUB_OAUTH_CLIENT_ID="cid",
        GITHUB_OAUTH_CLIENT_SECRET="csec",  # noqa: S106
        GITHUB_OAUTH_REDIRECT_URI="https://api.example.com/api/auth/callback",
        DASHBOARD_ORIGIN="https://app.example.com",
        COOKIE_SAMESITE="none",
        COOKIE_SECURE=True,
    )
    app = create_app(
        settings,
        store=ddb,
        object_store=InMemoryObjectStore(),
        auth_store=auth,
    )
    with TestClient(app, base_url="https://api.example.com") as client:
        r_login = client.get("/api/auth/login?next=/\\evil.com", follow_redirects=False)
        assert r_login.status_code == 302
        loc = r_login.headers["location"]
        assert "scope=read%3Auser" in loc
        assert "repo" not in loc.split("scope=")[1].split("&")[0]
        state = loc.split("state=")[1].split("&")[0]
        client.app.state.oauth_exchange_fn = lambda **_kw: (  # type: ignore[attr-defined]
            {"id": 1, "login": "alice", "avatar_url": ""},
            {"42": "admin"},
        )
        r_cb = client.get(f"/api/auth/callback?code=ok&state={state}", follow_redirects=False)
        assert r_cb.status_code == 302
        assert r_cb.headers["location"] == "https://app.example.com/"
        set_cookie = r_cb.headers.get("set-cookie", "").lower()
        assert "httponly" in set_cookie
        assert "secure" in set_cookie
        assert "samesite=none" in set_cookie

        csrf = client.get("/api/auth/me").json()["user"]["csrfToken"]
        # Wrong Origin rejected even with valid CSRF token
        r_bad_origin = client.post(
            "/api/repos/42/session",
            json={"action": "start"},
            headers={"X-CSRF-Token": csrf, "Origin": "https://evil.example"},
        )
        assert r_bad_origin.status_code == 403

        r_logout = client.post(
            "/api/auth/logout",
            headers={"X-CSRF-Token": csrf, "Origin": "https://app.example.com"},
        )
        assert r_logout.status_code == 200
        del_cookie = r_logout.headers.get("set-cookie", "").lower()
        assert "secure" in del_cookie and "samesite=none" in del_cookie


@pytest.mark.integration
def test_role_separation_and_live_permission_revocation() -> None:
    app, ddb, _, auth = _make_app()
    persist_installation_binding(ddb, repo_id="42", full_name="org/repo-a", installation_id=10)
    ddb.put_item(
        {
            "PK": "REPO#42",
            "SK": "ITEM#issue#5",
            "number": 5,
            "title": "Held issue",
            "state": "QUARANTINED",
            "verdict": "suspicious",
        }
    )
    ddb.put_item(
        {
            "PK": "REPO#42",
            "SK": "ITEM#pr#9",
            "number": 9,
            "title": "Test PR",
            "state": "RECEIVED",
            "head_sha": "b" * 40,
        }
    )
    with TestClient(app) as client:
        csrf = _login_user(client, auth, user_id=3, login="bob", repo_perms={"42": "write"})
        headers = {"X-CSRF-Token": csrf}

        # Basic write user CANNOT change policy, start session, or release quarantine
        valid_cfg = Config(holiday_mode=HolidayModeConfig(back_on="2027-01-10")).model_dump(
            mode="json"
        )
        assert (
            client.put("/api/repos/42/policy", json=valid_cfg, headers=headers).status_code == 403
        )
        assert (
            client.post(
                "/api/repos/42/session", json={"action": "start"}, headers=headers
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/repos/42/quarantine/issue%235/decision",
                json={"decision": "release"},
                headers=headers,
            ).status_code
            == 403
        )

        # Write user CAN escalate incident, but CANNOT clear it (level=0)
        assert (
            client.post(
                "/api/repos/42/incidents",
                json={"level": 2, "trigger": "outage"},
                headers=headers,
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/repos/42/incidents",
                json={"level": 0, "trigger": "clear"},
                headers=headers,
            ).status_code
            == 403
        )

        # Live permission revocation immediately blocks write user
        client.app.state.perm_checker = lambda **_kw: "read"  # type: ignore[attr-defined]
        assert (
            client.post(
                "/api/repos/42/prs/9/approve",
                json={"head_sha": "b" * 40},
                headers=headers,
            ).status_code
            == 403
        )


@pytest.mark.integration
def test_approve_veto_quarantine_guards_and_digest_claim_recovery() -> None:
    app, ddb, obj, auth = _make_app()
    persist_installation_binding(ddb, repo_id="42", full_name="org/repo-a", installation_id=10)
    ddb.put_item(
        {
            "PK": "REPO#42",
            "SK": "ITEM#pr#7",
            "number": 7,
            "title": "PR 7",
            "state": "RECEIVED",
            "head_sha": "a" * 40,
        }
    )
    ddb.put_item(
        {
            "PK": "ITEM#42#PR#7",
            "SK": "MERGE#LOCK",
            "status": "merging",
        }
    )
    ddb.put_item(
        {
            "PK": "ITEM#42#PR#7",
            "SK": "MERGEJOB#1",
            "status": "pending",
        }
    )
    ddb.put_item(
        {
            "PK": "REPO#42",
            "SK": "ITEM#issue#8",
            "number": 8,
            "title": "Hard blocked",
            "state": "QUARANTINED",
            "verdict": "blocked",
        }
    )
    ddb.put_item(
        {
            "PK": "REPO#42",
            "SK": "ITEM#issue#9",
            "number": 9,
            "title": "Normal issue",
            "state": "RECEIVED",
        }
    )

    with TestClient(app) as client:
        csrf = _login_user(client, auth, user_id=1, login="alice", repo_perms={"42": "admin"})
        headers = {"X-CSRF-Token": csrf}

        # approve_pr rejects missing PR, invalid SHA, and stale SHA
        assert (
            client.post(
                "/api/repos/42/prs/999/approve",
                json={"head_sha": "a" * 40},
                headers=headers,
            ).status_code
            == 404
        )
        assert (
            client.post(
                "/api/repos/42/prs/7/approve",
                json={"head_sha": "not-a-sha"},
                headers=headers,
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/api/repos/42/prs/7/approve",
                json={"head_sha": "c" * 40},
                headers=headers,
            ).status_code
            == 409
        )

        # veto_pr rejects missing PR and warns on in-flight lock + marks MERGEJOB vetoed
        assert (
            client.post("/api/repos/42/prs/999/veto", json={}, headers=headers).status_code == 404
        )
        r_veto = client.post("/api/repos/42/prs/7/veto", json={"reason": "stop"}, headers=headers)
        assert r_veto.status_code == 200
        assert r_veto.json()["vetoedJobs"] == 1
        assert "merging" in (r_veto.json()["inFlightWarning"] or "")
        assert ddb.get_item("ITEM#42#PR#7", "MERGEJOB#1")["status"] == "vetoed"  # type: ignore[index]

        # quarantine rejects invalid ID, non-quarantined item, and hard-blocked release
        assert (
            client.post(
                "/api/repos/42/quarantine/bad-id/decision",
                json={"decision": "release"},
                headers=headers,
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/api/repos/42/quarantine/issue%239/decision",
                json={"decision": "release"},
                headers=headers,
            ).status_code
            == 409
        )
        assert (
            client.post(
                "/api/repos/42/quarantine/issue%238/decision",
                json={"decision": "release"},
                headers=headers,
            ).status_code
            == 403
        )

        # Invalid policy detail does not dump raw pydantic exception URLs/strings
        r_pol_bad = client.put("/api/repos/42/policy", json={"bad": True}, headers=headers)
        assert r_pol_bad.status_code == 422
        assert r_pol_bad.json()["detail"]["error"] == "invalid_policy_config"
        assert isinstance(r_pol_bad.json()["detail"]["fields"], list)

        # Atomic digest claim releases on failure so retry succeeds
        r_start = client.post("/api/repos/42/session", json={"action": "start"}, headers=headers)
        sid = r_start.json()["sessionId"]
        real_put = obj.put_text

        def _fail_once(key: str, text: str, content_type: str = "text/plain") -> None:
            raise RuntimeError("boom")

        obj.put_text = _fail_once  # type: ignore[method-assign]
        with pytest.raises(RuntimeError):
            client.post(f"/api/repos/42/digests/{sid}", headers=headers)
        assert ddb.get_item("REPO#42", f"DIGEST#{sid}") is None
        obj.put_text = real_put  # type: ignore[method-assign]
        r_ok = client.post(f"/api/repos/42/digests/{sid}", headers=headers)
        assert r_ok.status_code == 200 and r_ok.json()["digest"]["status"] == "done"


@pytest.mark.integration
def test_internal_tick_purges_expired_auth_records() -> None:
    ddb = InMemoryDynamoDBStore()
    auth = InMemoryAuthStore()
    auth.create_oauth_state("expired-state", "/", ttl_seconds=1)
    # Force expiration in the past
    from datetime import UTC, datetime, timedelta

    past = datetime.now(tz=UTC) - timedelta(seconds=10)
    auth._states["expired-state"] = ("/", past)
    settings = AppSettings(
        _env_file=None,  # type: ignore[call-arg]
        APP_ENV="development",
        WORKER_ENABLED=False,
        REPOPILOT_LLM_PROVIDER="none",
        INTERNAL_TICK_SECRET="tick-secret",  # noqa: S106
    )
    app = create_app(settings, store=ddb, object_store=InMemoryObjectStore(), auth_store=auth)
    with TestClient(app) as client:
        r = client.post("/internal/tick", headers={"Authorization": "Bearer tick-secret"})
        assert r.status_code == 200
        assert r.json()["oauth_states_purged"] == 1


@pytest.mark.integration
def test_production_oauth_requires_explicit_redirect_uri() -> None:
    settings = AppSettings(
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
        WORKER_ENABLED=False,
        GITHUB_OAUTH_CLIENT_ID="cid",
        GITHUB_OAUTH_CLIENT_SECRET="csec",  # noqa: S106
        GITHUB_OAUTH_REDIRECT_URI="",
    )
    app = create_app(
        settings,
        store=InMemoryDynamoDBStore(),
        object_store=InMemoryObjectStore(),
        auth_store=InMemoryAuthStore(),
    )
    with TestClient(app) as client:
        r = client.get("/api/auth/login", follow_redirects=False)
        assert r.status_code == 503
        assert r.json()["detail"] == "oauth_redirect_uri_not_configured"
