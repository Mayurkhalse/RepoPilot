"""Regression tests for Final v1.0 Audit Remediation (H-1, M-1, M-2, L-1)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from app.auth import SESSION_COOKIE_NAME, DashboardSession, InMemoryAuthStore
from app.main import create_app
from app.settings import AppSettings
from core.ddb import InMemoryDynamoDBStore, persist_installation_binding
from core.digest_delivery import (
    _find_existing_digest_issue,
    check_installation_issues_write_permission,
    deliver_digest_github_issue,
)
from core.notifications import InMemoryNotificationStore
from core.s3 import InMemoryObjectStore


class _NoGetPermsTokenProvider:
    """Mimics real InstallationTokenProvider (intentionally lacks get_permissions)."""

    def client(self, installation_id: int, *, permissions: dict[str, str]) -> Any:
        del installation_id, permissions
        raise AssertionError("Should not mint write client during preflight denial test")


def test_h1_shared_permission_preflight_app_jwt_fallback() -> None:
    tp = _NoGetPermsTokenProvider()

    # 1. Feature returns actual issues:write via App-JWT fallback.
    def _ok_transport(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/app/installations/7"
        return httpx.Response(200, json={"permissions": {"issues": "write", "metadata": "read"}})

    with patch("core.github_client.create_github_app_jwt", return_value="fake-jwt"):
        res_ok = check_installation_issues_write_permission(
            7,
            token_provider=tp,
            github_app_id="123",
            github_app_private_key="pem",
            transport=httpx.MockTransport(_ok_transport),
        )
    assert res_ok == {"issues:write": True}

    # 2. Missing issues:write field fails closed.
    with patch("core.github_client.create_github_app_jwt", return_value="fake-jwt"):
        res_missing = check_installation_issues_write_permission(
            7,
            token_provider=tp,
            github_app_id="123",
            github_app_private_key="pem",
            transport=httpx.MockTransport(
                lambda _r: httpx.Response(200, json={"permissions": {"metadata": "read"}})
            ),
        )
    assert res_missing == {"issues:write": False}

    # 3. Malformed response fails closed.
    with patch("core.github_client.create_github_app_jwt", return_value="fake-jwt"):
        res_bad = check_installation_issues_write_permission(
            7,
            token_provider=tp,
            github_app_id="123",
            github_app_private_key="pem",
            transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"unexpected": 1})),
        )
    assert res_bad == {}

    # 4. HTTP error / App-JWT failure fails closed.
    with patch("core.github_client.create_github_app_jwt", return_value="fake-jwt"):
        res_err = check_installation_issues_write_permission(
            7,
            token_provider=tp,
            github_app_id="123",
            github_app_private_key="pem",
            transport=httpx.MockTransport(lambda _r: httpx.Response(500, json={"error": "boom"})),
        )
    assert res_err == {}

    with patch("core.github_client.create_github_app_jwt", side_effect=RuntimeError("bad key")):
        res_jwt_err = check_installation_issues_write_permission(
            7,
            token_provider=tp,
            github_app_id="123",
            github_app_private_key="pem",
        )
    assert res_jwt_err == {}

    # 5. Disabled feature skips delivery without calling preflight.
    store = InMemoryDynamoDBStore()
    disabled = deliver_digest_github_issue(
        store=store,
        repo_id="42",
        session_id="s-off",
        title="Digest",
        markdown_body="Body",
        enabled=False,
        permission_preflight=lambda _i: (_ for _ in ()).throw(AssertionError("must not call")),
    )
    assert disabled["status"] == "skipped_disabled"


def test_m1_in_memory_notification_store_matches_postgres_retry_semantics() -> None:
    ns = InMemoryNotificationStore()

    # Initial claim succeeds.
    assert (
        ns.claim_delivery(
            repo_id="42",
            channel="email",
            event_kind="worker_job_dlq",
            dedup_key="email:dlq#1",
            target="job#1",
        )
        is True
    )
    # Pending cannot be reclaimed.
    assert (
        ns.claim_delivery(
            repo_id="42",
            channel="email",
            event_kind="worker_job_dlq",
            dedup_key="email:dlq#1",
            target="job#1",
        )
        is False
    )

    # Transient 'failed' can be reclaimed.
    ns.mark_delivery("email:dlq#1", status="failed", error="Timeout")
    assert (
        ns.claim_delivery(
            repo_id="42",
            channel="email",
            event_kind="worker_job_dlq",
            dedup_key="email:dlq#1",
            target="job#1",
        )
        is True
    )

    # 'permanent_failed' MUST NOT be reclaimed.
    ns.mark_delivery("email:dlq#1", status="permanent_failed", error="resend_http_400")
    assert (
        ns.claim_delivery(
            repo_id="42",
            channel="email",
            event_kind="worker_job_dlq",
            dedup_key="email:dlq#1",
            target="job#1",
        )
        is False
    )

    # 'sent' MUST NOT be reclaimed.
    assert (
        ns.claim_delivery(
            repo_id="42",
            channel="webhook",
            event_kind="worker_job_dlq",
            dedup_key="wh:dlq#2",
            target="job#2",
        )
        is True
    )
    ns.mark_delivery("wh:dlq#2", status="sent")
    assert (
        ns.claim_delivery(
            repo_id="42",
            channel="webhook",
            event_kind="worker_job_dlq",
            dedup_key="wh:dlq#2",
            target="job#2",
        )
        is False
    )


def test_m2_suggestions_status_filter_before_pagination_and_validation() -> None:
    store = InMemoryDynamoDBStore()
    auth_store = InMemoryAuthStore()
    persist_installation_binding(store, repo_id="42", full_name="org/alpha", installation_id=7)
    persist_installation_binding(store, repo_id="99", full_name="org/beta", installation_id=7)

    # Seed 4 suggestions in repo 42 (2 approved, 2 draft) and 1 approved in repo 99.
    for sid, st in [
        ("s-1", "draft"),
        ("s-2", "approved"),
        ("s-3", "draft"),
        ("s-4", "approved"),
    ]:
        store.put_item(
            {
                "PK": "REPO#42",
                "SK": f"INTEL#SUGGEST#{sid}",
                "id": sid,
                "repoId": "42",
                "status": st,
                "policyMutationMode": "advisory_only",
                "autoApplyAllowed": False,
            }
        )
    store.put_item(
        {
            "PK": "REPO#99",
            "SK": "INTEL#SUGGEST#s-other",
            "id": "s-other",
            "repoId": "99",
            "status": "approved",
            "policyMutationMode": "advisory_only",
            "autoApplyAllowed": False,
        }
    )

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
        job_queue=object(),
        auth_store=auth_store,
        perm_checker=lambda **_kw: "write",
    )
    sess = DashboardSession(
        session_id="sess-m2",
        github_user_id=1,
        github_login="reader",
        avatar_url="",
        csrf_token=csrf_val,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        repo_permissions={"42": "read"},
    )
    auth_store.save_session(sess)

    with TestClient(app) as client:
        client.cookies.set(SESSION_COOKIE_NAME, sess.session_id)

        # Filtered pagination spans multiple pages with accurate total=2.
        p1 = client.get("/api/repos/42/intelligence/suggestions?status=approved&limit=1&offset=0")
        p2 = client.get("/api/repos/42/intelligence/suggestions?status=approved&limit=1&offset=1")
        assert p1.status_code == 200 and p2.status_code == 200
        assert p1.json()["total"] == 2 and len(p1.json()["suggestions"]) == 1
        assert p2.json()["total"] == 2 and len(p2.json()["suggestions"]) == 1
        assert p1.json()["suggestions"][0]["id"] != p2.json()["suggestions"][0]["id"]
        assert all(s["repoId"] == "42" for s in p1.json()["suggestions"] + p2.json()["suggestions"])

        # Empty filtered result returns total=0.
        empty = client.get("/api/repos/42/intelligence/suggestions?status=rejected")
        assert empty.status_code == 200
        assert empty.json()["total"] == 0 and empty.json()["suggestions"] == []

        # Unfiltered pagination returns total=4.
        all_p = client.get("/api/repos/42/intelligence/suggestions?limit=2&offset=0")
        assert all_p.status_code == 200
        assert all_p.json()["total"] == 4 and len(all_p.json()["suggestions"]) == 2

        # Invalid status fails with 400.
        bad = client.get("/api/repos/42/intelligence/suggestions?status=bogus")
        assert bad.status_code == 400


def test_l1_bounded_issue_reconciliation_pagination_and_errors() -> None:
    marker = "<!-- repopilot-digest:42:s1 -->"

    # 1. Marker found on page 2.
    class _Page2GH:
        def __init__(self) -> None:
            self.pages_called: list[int] = []

        def list_issues(
            self, full_name: str, *, state: str = "all", per_page: int = 50, page: int = 1
        ) -> list[dict[str, Any]]:
            del full_name, state
            self.pages_called.append(page)
            if page == 1:
                return [{"html_url": f"https://gh/i/{i}", "body": "other"} for i in range(per_page)]
            return [{"html_url": "https://gh/i/target", "body": f"Digest\n\n{marker}"}]

    gh2 = _Page2GH()
    found, err = _find_existing_digest_issue(gh2, "o/r", marker, per_page=5, max_pages=3)
    assert err is None and found is not None and found["html_url"] == "https://gh/i/target"
    assert gh2.pages_called == [1, 2]

    # 2. Pagination ceiling respected when marker is absent.
    class _FullPagesGH:
        def __init__(self) -> None:
            self.pages_called: list[int] = []

        def list_issues(
            self, full_name: str, *, state: str = "all", per_page: int = 50, page: int = 1
        ) -> list[dict[str, Any]]:
            del full_name, state
            self.pages_called.append(page)
            return [{"html_url": f"https://gh/i/{page}-{i}", "body": "x"} for i in range(per_page)]

    gh_full = _FullPagesGH()
    found_none, err_none = _find_existing_digest_issue(
        gh_full, "o/r", marker, per_page=5, max_pages=3
    )
    assert found_none is None and err_none is None and gh_full.pages_called == [1, 2, 3]

    # 3. API error during reconciliation returns error reason (caller retries instead of duping).
    class _ErrGH:
        def list_issues(
            self, full_name: str, *, state: str = "all", per_page: int = 50, page: int = 1
        ) -> list[dict[str, Any]]:
            del full_name, state, per_page, page
            raise RuntimeError("github_502")

    found_err, err_msg = _find_existing_digest_issue(_ErrGH(), "o/r", marker)
    assert found_err is None and err_msg is not None and "reconcile_failed" in err_msg

    # deliver_digest_github_issue refuses to call create_issue when reconciliation fails.
    store = InMemoryDynamoDBStore()
    persist_installation_binding(store, repo_id="42", full_name="o/r", installation_id=7)
    create_called = False

    class _NoCreateOnErrGH(_ErrGH):
        def create_issue(self, full_name: str, *, title: str, body: str) -> dict[str, Any]:
            nonlocal create_called
            del full_name, title, body
            create_called = True
            return {"html_url": "https://gh/i/dupe"}

    res = deliver_digest_github_issue(
        store=store,
        repo_id="42",
        session_id="s-rec-err",
        title="Digest",
        markdown_body="Body",
        enabled=True,
        gh_write_factory=lambda _r, _i: _NoCreateOnErrGH(),
        permission_preflight=lambda _i: {"issues:write": True},
    )
    assert res["status"] == "retryable_failed"
    assert create_called is False


def test_h1_dashboard_digest_route_uses_shared_preflight_end_to_end() -> None:
    """Exercise POST /api/repos/{id}/digests/{sid} with a token provider lacking get_permissions."""

    class _FakeIssueClient:
        def __init__(self, created: list[dict[str, Any]]) -> None:
            self._created = created

        def list_issues(
            self, full_name: str, *, state: str = "all", per_page: int = 50, page: int = 1
        ) -> list[dict[str, Any]]:
            del full_name, state, per_page, page
            return []

        def create_issue(self, full_name: str, *, title: str, body: str) -> dict[str, Any]:
            rec = {
                "full_name": full_name,
                "title": title,
                "body": body,
                "html_url": f"https://github.com/{full_name}/issues/101",
            }
            self._created.append(rec)
            return rec

        def close(self) -> None:
            pass

    class _RouteTokenProvider:
        def __init__(self, created: list[dict[str, Any]]) -> None:
            self._created = created
            self.requested_permissions: list[dict[str, str]] = []

        def client(self, installation_id: int, *, permissions: dict[str, str]) -> Any:
            assert installation_id == 7
            self.requested_permissions.append(dict(permissions))
            return _FakeIssueClient(self._created)

    def _run_route(
        *,
        digest_gh_enabled: bool,
        app_jwt_side_effect: Any = None,
        perm_response: httpx.Response | None = None,
        role: str = "admin",
        authenticated: bool = True,
        repo_id: str = "42",
    ) -> tuple[Any, list[dict[str, Any]], list[dict[str, str]]]:
        store = InMemoryDynamoDBStore()
        auth_store = InMemoryAuthStore()
        persist_installation_binding(store, repo_id="42", full_name="org/alpha", installation_id=7)
        store.put_item(
            {"PK": "REPO#42", "SK": "SESSION#sess-d1", "session_id": "sess-d1", "status": "ended"}
        )
        created: list[dict[str, Any]] = []
        tp = _RouteTokenProvider(created)
        webhook_key = "wh-secret-key"
        csrf_val = "csrf-digest"
        app = create_app(
            settings=AppSettings(
                _env_file=None,  # type: ignore[call-arg]
                APP_ENV="development",
                GITHUB_WEBHOOK_SECRET=webhook_key,
                GITHUB_APP_ID="12345",
                GITHUB_APP_PRIVATE_KEY="test-pem",
                DIGEST_GITHUB_ISSUE_ENABLED=digest_gh_enabled,
                EMAIL_NOTIFICATIONS_ENABLED=False,
                WORKER_ENABLED=False,
            ),
            store=store,
            object_store=InMemoryObjectStore(),
            job_queue=object(),
            auth_store=auth_store,
            perm_checker=lambda **_kw: role,
        )
        sess = DashboardSession(
            session_id="sess-route",
            github_user_id=1,
            github_login="owner",
            avatar_url="",
            csrf_token=csrf_val,
            expires_at=datetime.now(UTC) + timedelta(hours=1),
            repo_permissions={"42": role} if role else {},
        )
        auth_store.save_session(sess)

        mock_client_cls = httpx.Client
        if perm_response is not None:

            def _make_client(*args: Any, **kwargs: Any) -> httpx.Client:
                kwargs["transport"] = httpx.MockTransport(lambda _r: perm_response)
                return mock_client_cls(*args, **kwargs)
        else:

            def _make_client(*args: Any, **kwargs: Any) -> httpx.Client:
                raise AssertionError("HTTP preflight should not run")

        jwt_kwargs: dict[str, Any] = (
            {"side_effect": app_jwt_side_effect}
            if app_jwt_side_effect is not None
            else {"return_value": "fake-app-jwt"}
        )
        with (
            TestClient(app) as client,
            patch("core.github_client.create_github_app_jwt", **jwt_kwargs),
            patch("httpx.Client", side_effect=_make_client),
        ):
            app.state.token_provider = tp
            if authenticated:
                client.cookies.set(SESSION_COOKIE_NAME, sess.session_id)
            resp = client.post(
                f"/api/repos/{repo_id}/digests/sess-d1",
                headers={"X-CSRF-Token": csrf_val},
            )
        return resp, created, tp.requested_permissions

    # 1. Granted issues:write via App-JWT fallback delivers issue with least privilege.
    r_ok, created_ok, perms_ok = _run_route(
        digest_gh_enabled=True,
        perm_response=httpx.Response(200, json={"permissions": {"issues": "write"}}),
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["digest"]["deliveries"]["githubIssue"]["status"] == "delivered"
    assert len(created_ok) == 1
    assert perms_ok == [{"metadata": "read", "issues": "write"}]

    # 2. Missing issues:write fails closed; no issue created and no write token minted.
    r_no_perm, created_no, perms_no = _run_route(
        digest_gh_enabled=True,
        perm_response=httpx.Response(200, json={"permissions": {"metadata": "read"}}),
    )
    assert r_no_perm.status_code == 200
    assert r_no_perm.json()["digest"]["deliveries"]["githubIssue"]["status"] == "permanent_failed"
    assert created_no == [] and perms_no == []

    # 3. Malformed App-JWT response and JWT failure fail closed.
    r_bad, created_bad, perms_bad = _run_route(
        digest_gh_enabled=True,
        perm_response=httpx.Response(200, json={"unexpected": True}),
    )
    assert r_bad.status_code == 200
    assert r_bad.json()["digest"]["deliveries"]["githubIssue"]["status"] == "permanent_failed"
    assert created_bad == [] and perms_bad == []

    r_err, created_err, perms_err = _run_route(
        digest_gh_enabled=True,
        app_jwt_side_effect=RuntimeError("jwt_error"),
    )
    assert r_err.status_code == 200
    assert r_err.json()["digest"]["deliveries"]["githubIssue"]["status"] == "permanent_failed"
    assert created_err == [] and perms_err == []

    # 4. Feature disabled skips GH issue delivery without calling App-JWT or token provider.
    r_off, created_off, perms_off = _run_route(digest_gh_enabled=False)
    assert r_off.status_code == 200
    assert r_off.json()["digest"]["deliveries"]["githubIssue"]["status"] == "skipped_disabled"
    assert created_off == [] and perms_off == []

    # 5. Auth & authorization checks remain enforced.
    r_unauth, _, _ = _run_route(digest_gh_enabled=False, authenticated=False)
    assert r_unauth.status_code == 401
    r_write_only, _, _ = _run_route(digest_gh_enabled=False, role="write")
    assert r_write_only.status_code == 403
    r_other_repo, _, _ = _run_route(digest_gh_enabled=False, repo_id="99")
    assert r_other_repo.status_code == 404
