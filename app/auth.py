"""Dashboard GitHub OAuth authentication, CSRF protection, and repo authorization."""

from __future__ import annotations

import hmac
import json
import secrets
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from urllib.parse import urlencode

import httpx
from fastapi import HTTPException, Request

SESSION_COOKIE_NAME = "repopilot_session"
CSRF_HEADER_NAME = "x-csrf-token"
_OAUTH_STATE_TTL_SECONDS = 600
_ADMIN_PERMS = frozenset({"admin", "maintain"})
_WRITE_PERMS = frozenset({"admin", "maintain", "write"})
_READ_PERMS = frozenset({"admin", "maintain", "write", "triage", "read"})
_MAX_REPO_PAGES = 10
_TOKEN_REFRESH_BUFFER_SECONDS = 300
_REFRESH_LOCKS_GUARD = threading.Lock()
_REFRESH_LOCKS: dict[str, threading.Lock] = {}


def _get_session_refresh_lock(session_id: str) -> threading.Lock:
    with _REFRESH_LOCKS_GUARD:
        lock = _REFRESH_LOCKS.get(session_id)
        if lock is None:
            lock = threading.Lock()
            _REFRESH_LOCKS[session_id] = lock
        return lock


def ensure_fresh_github_user_token(request: Request, session: DashboardSession) -> DashboardSession:
    """Refresh expiring GitHub App user token under a per-session lock; invalidate on failure."""
    settings = getattr(request.app.state, "settings", None)
    if settings is None or not getattr(settings, "github_app_user_auth_enabled", False):
        return session
    if not session.github_access_token_enc or session.token_expires_at is None:
        return session
    now = datetime.now(tz=UTC)
    if session.token_expires_at > now + timedelta(seconds=_TOKEN_REFRESH_BUFFER_SECONDS):
        return session

    lock = _get_session_refresh_lock(session.session_id)
    with lock:
        auth_store = get_auth_store(request)
        latest = auth_store.get_session(session.session_id)
        if latest is None:
            raise HTTPException(status_code=401, detail="session_invalid_or_expired")
        # Another concurrent request may already have refreshed the token.
        if latest.token_expires_at is not None and latest.token_expires_at > datetime.now(
            tz=UTC
        ) + timedelta(seconds=_TOKEN_REFRESH_BUFFER_SECONDS):
            return latest

        token_cipher = getattr(request.app.state, "token_cipher", None)
        if token_cipher is None or not latest.github_refresh_token_enc:
            auth_store.delete_session(latest.session_id)
            raise HTTPException(status_code=401, detail="session_token_expired")
        if (
            latest.refresh_token_expires_at is not None
            and latest.refresh_token_expires_at <= datetime.now(tz=UTC)
        ):
            auth_store.delete_session(latest.session_id)
            raise HTTPException(status_code=401, detail="session_refresh_token_expired")

        try:
            refresh_token = token_cipher.decrypt(latest.github_refresh_token_enc)
            refresh_fn = (
                getattr(request.app.state, "token_refresh_fn", None) or refresh_github_user_token
            )
            bundle = refresh_fn(
                client_id=settings.github_oauth_client_id,
                client_secret=settings.github_oauth_client_secret,
                refresh_token=refresh_token,
            )
            latest.github_access_token_enc = token_cipher.encrypt(str(bundle["access_token"]))
            if bundle.get("refresh_token"):
                latest.github_refresh_token_enc = token_cipher.encrypt(str(bundle["refresh_token"]))
            latest.token_expires_at = bundle.get("token_expires_at")
            latest.refresh_token_expires_at = bundle.get("refresh_token_expires_at")
            auth_store.save_session(latest)
            return latest
        except HTTPException:
            auth_store.delete_session(latest.session_id)
            raise
        except Exception as exc:  # noqa: BLE001 - fail closed and invalidate broken session
            auth_store.delete_session(latest.session_id)
            raise HTTPException(status_code=401, detail="session_token_refresh_failed") from exc


@dataclass
class DashboardSession:
    """Server-side authenticated dashboard session (never exposes GitHub tokens)."""

    session_id: str
    github_user_id: int
    github_login: str
    avatar_url: str
    csrf_token: str
    repo_permissions: dict[str, str] = field(default_factory=dict)
    expires_at: datetime = field(default_factory=lambda: datetime.now(tz=UTC) + timedelta(hours=24))
    github_access_token_enc: str = ""
    github_refresh_token_enc: str = ""
    token_expires_at: datetime | None = None
    refresh_token_expires_at: datetime | None = None

    def is_expired(self) -> bool:
        return datetime.now(tz=UTC) >= self.expires_at

    def public_profile(self) -> dict[str, Any]:
        return {
            "userId": self.github_user_id,
            "login": self.github_login,
            "avatarUrl": self.avatar_url,
            "csrfToken": self.csrf_token,
            "expiresAt": self.expires_at.isoformat(),
        }

    def can_read_repo(self, repo_id: str) -> bool:
        perm = (self.repo_permissions.get(str(repo_id)) or "").strip().lower()
        return perm in _READ_PERMS

    def can_write_repo(self, repo_id: str) -> bool:
        perm = (self.repo_permissions.get(str(repo_id)) or "").strip().lower()
        return perm in _WRITE_PERMS

    def can_admin_repo(self, repo_id: str) -> bool:
        perm = (self.repo_permissions.get(str(repo_id)) or "").strip().lower()
        return perm in _ADMIN_PERMS


class AuthStore(Protocol):
    def create_oauth_state(self, state: str, redirect_after: str, ttl_seconds: int) -> None: ...

    def consume_oauth_state(self, state: str) -> str | None: ...

    def save_session(self, session: DashboardSession) -> None: ...

    def get_session(self, session_id: str) -> DashboardSession | None: ...

    def delete_session(self, session_id: str) -> None: ...

    def purge_expired(self) -> tuple[int, int]: ...


class InMemoryAuthStore:
    """In-memory AuthStore for unit and integration tests."""

    def __init__(self) -> None:
        self._states: dict[str, tuple[str, datetime]] = {}
        self._sessions: dict[str, DashboardSession] = {}

    def create_oauth_state(self, state: str, redirect_after: str, ttl_seconds: int) -> None:
        exp = datetime.now(tz=UTC) + timedelta(seconds=max(1, ttl_seconds))
        self._states[state] = (redirect_after, exp)

    def consume_oauth_state(self, state: str) -> str | None:
        entry = self._states.pop(state, None)
        if entry is None:
            return None
        redirect_after, exp = entry
        if datetime.now(tz=UTC) >= exp:
            return None
        return redirect_after

    def save_session(self, session: DashboardSession) -> None:
        self._sessions[session.session_id] = session

    def get_session(self, session_id: str) -> DashboardSession | None:
        sess = self._sessions.get(session_id)
        if sess is None or sess.is_expired():
            if sess is not None:
                self._sessions.pop(session_id, None)
            return None
        return sess

    def delete_session(self, session_id: str) -> None:
        self._sessions.pop(session_id, None)

    def purge_expired(self) -> tuple[int, int]:
        now = datetime.now(tz=UTC)
        expired_states = [k for k, (_, exp) in self._states.items() if now >= exp]
        for k in expired_states:
            self._states.pop(k, None)
        expired_sessions = [k for k, s in self._sessions.items() if now >= s.expires_at]
        for k in expired_sessions:
            self._sessions.pop(k, None)
        return len(expired_states), len(expired_sessions)


class PostgresAuthStore:
    """PostgreSQL-backed AuthStore persisting OAuth states and dashboard sessions."""

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    def create_oauth_state(self, state: str, redirect_after: str, ttl_seconds: int) -> None:
        exp = datetime.now(tz=UTC) + timedelta(seconds=max(1, ttl_seconds))
        with self._pool.connection() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO oauth_states (state, redirect_after, expires_at)
                VALUES (%s, %s, %s)
                """,
                (state, redirect_after, exp),
            )
            conn.commit()

    def consume_oauth_state(self, state: str) -> str | None:
        with self._pool.connection() as conn, conn.cursor() as cur:
            cur.execute(
                """
                DELETE FROM oauth_states
                WHERE state = %s
                RETURNING redirect_after, expires_at
                """,
                (state,),
            )
            row = cur.fetchone()
            conn.commit()
        if row is None:
            return None
        redirect_after, exp = row
        if exp is None or datetime.now(tz=UTC) >= exp:
            return None
        return str(redirect_after)

    def save_session(self, session: DashboardSession) -> None:
        with self._pool.connection() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO dashboard_sessions (
                    session_id, github_user_id, github_login, avatar_url,
                    csrf_token, repo_permissions, expires_at,
                    github_access_token_enc, github_refresh_token_enc,
                    token_expires_at, refresh_token_expires_at
                )
                VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s)
                ON CONFLICT (session_id) DO UPDATE
                  SET github_login = EXCLUDED.github_login,
                      avatar_url = EXCLUDED.avatar_url,
                      repo_permissions = EXCLUDED.repo_permissions,
                      expires_at = EXCLUDED.expires_at,
                      github_access_token_enc = EXCLUDED.github_access_token_enc,
                      github_refresh_token_enc = EXCLUDED.github_refresh_token_enc,
                      token_expires_at = EXCLUDED.token_expires_at,
                      refresh_token_expires_at = EXCLUDED.refresh_token_expires_at
                """,
                (
                    session.session_id,
                    session.github_user_id,
                    session.github_login,
                    session.avatar_url,
                    session.csrf_token,
                    json.dumps(session.repo_permissions),
                    session.expires_at,
                    session.github_access_token_enc,
                    session.github_refresh_token_enc,
                    session.token_expires_at,
                    session.refresh_token_expires_at,
                ),
            )
            conn.commit()

    def get_session(self, session_id: str) -> DashboardSession | None:
        with self._pool.connection() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT session_id, github_user_id, github_login, avatar_url,
                       csrf_token, repo_permissions, expires_at,
                       github_access_token_enc, github_refresh_token_enc,
                       token_expires_at, refresh_token_expires_at
                FROM dashboard_sessions
                WHERE session_id = %s AND expires_at > NOW()
                """,
                (session_id,),
            )
            row = cur.fetchone()
        if row is None:
            return None
        raw_perms = json.loads(row[5]) if isinstance(row[5], str) else (row[5] or {})
        perms = {str(k): str(v) for k, v in dict(raw_perms).items()}
        return DashboardSession(
            session_id=str(row[0]),
            github_user_id=int(row[1]),
            github_login=str(row[2]),
            avatar_url=str(row[3] or ""),
            csrf_token=str(row[4]),
            repo_permissions=perms,
            expires_at=row[6],
            github_access_token_enc=str(row[7] or ""),
            github_refresh_token_enc=str(row[8] or ""),
            token_expires_at=row[9],
            refresh_token_expires_at=row[10],
        )

    def delete_session(self, session_id: str) -> None:
        with self._pool.connection() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM dashboard_sessions WHERE session_id = %s", (session_id,))
            conn.commit()

    def purge_expired(self) -> tuple[int, int]:
        with self._pool.connection() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM oauth_states WHERE expires_at <= NOW()")
            states_deleted = int(cur.rowcount or 0)
            cur.execute("DELETE FROM dashboard_sessions WHERE expires_at <= NOW()")
            sessions_deleted = int(cur.rowcount or 0)
            conn.commit()
        return states_deleted, sessions_deleted


def build_github_authorize_url(
    *,
    client_id: str,
    redirect_uri: str,
    state: str,
    scope: str = "read:user",
    include_scope: bool = True,
) -> str:
    params: dict[str, str] = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "state": state,
    }
    if include_scope and scope:
        params["scope"] = scope
    return f"https://github.com/login/oauth/authorize?{urlencode(params)}"


def _next_github_link(link_header: str | None) -> str | None:
    if not link_header:
        return None
    for part in link_header.split(","):
        segs = [s.strip() for s in part.split(";")]
        if len(segs) < 2:
            continue
        url_part = segs[0]
        if (
            any(s == 'rel="next"' for s in segs[1:])
            and url_part.startswith("<")
            and url_part.endswith(">")
        ):
            candidate = url_part[1:-1].strip()
            if candidate.startswith("https://api.github.com/"):
                return candidate
    return None


def _extract_repo_perm(repo: dict[str, Any]) -> str | None:
    perms = repo.get("permissions") or {}
    if perms.get("admin"):
        return "admin"
    if perms.get("maintain"):
        return "maintain"
    if perms.get("push"):
        return "write"
    if perms.get("triage"):
        return "triage"
    if perms.get("pull"):
        return "read"
    return None


def _parse_token_bundle(tok_data: dict[str, Any]) -> dict[str, Any]:
    now = datetime.now(tz=UTC)
    exp_raw = tok_data.get("expires_in")
    ref_exp_raw = tok_data.get("refresh_token_expires_in")
    token_exp = now + timedelta(seconds=int(exp_raw)) if exp_raw else None
    ref_exp = now + timedelta(seconds=int(ref_exp_raw)) if ref_exp_raw else None
    return {
        "access_token": str(tok_data.get("access_token") or "").strip(),
        "refresh_token": str(tok_data.get("refresh_token") or "").strip(),
        "token_expires_at": token_exp,
        "refresh_token_expires_at": ref_exp,
    }


def discover_app_installation_repos(
    client: httpx.Client,
    gh_headers: dict[str, str],
) -> dict[str, str]:
    """Discover public AND private repos accessible to the user via GitHub App installations."""
    repo_perms: dict[str, str] = {}
    inst_url: str | None = "https://api.github.com/user/installations?per_page=100"
    seen_inst_urls: set[str] = set()
    inst_pages = 0
    installation_ids: list[int] = []
    while inst_url and inst_url not in seen_inst_urls and inst_pages < _MAX_REPO_PAGES:
        seen_inst_urls.add(inst_url)
        inst_pages += 1
        r_inst = client.get(inst_url, headers=gh_headers)
        if r_inst.status_code != 200:
            raise HTTPException(status_code=502, detail="github_installations_lookup_failed")
        body = r_inst.json()
        installations = body.get("installations") if isinstance(body, dict) else None
        if not isinstance(installations, list):
            raise HTTPException(status_code=502, detail="github_installations_malformed")
        for inst in installations:
            if isinstance(inst, dict) and inst.get("id"):
                installation_ids.append(int(inst["id"]))
        inst_url = _next_github_link(r_inst.headers.get("Link"))

    for inst_id in installation_ids:
        repo_url: str | None = (
            f"https://api.github.com/user/installations/{inst_id}/repositories?per_page=100"
        )
        seen_repo_urls: set[str] = set()
        repo_pages = 0
        while repo_url and repo_url not in seen_repo_urls and repo_pages < _MAX_REPO_PAGES:
            seen_repo_urls.add(repo_url)
            repo_pages += 1
            r_repos = client.get(repo_url, headers=gh_headers)
            if r_repos.status_code in {403, 404}:
                # Installation may have been removed or user access revoked concurrently.
                break
            if r_repos.status_code != 200:
                raise HTTPException(status_code=502, detail="github_repos_lookup_failed")
            body = r_repos.json()
            repos = body.get("repositories") if isinstance(body, dict) else None
            if not isinstance(repos, list):
                raise HTTPException(status_code=502, detail="github_repos_malformed")
            for repo in repos:
                if not isinstance(repo, dict) or not repo.get("id"):
                    continue
                level = _extract_repo_perm(repo)
                if level:
                    repo_perms[str(repo["id"])] = level
            repo_url = _next_github_link(r_repos.headers.get("Link"))
    return repo_perms


def exchange_github_app_user_code(
    *,
    client_id: str,
    client_secret: str,
    code: str,
    redirect_uri: str,
    transport: httpx.BaseTransport | None = None,
) -> tuple[dict[str, Any], dict[str, str], dict[str, Any]]:
    """Exchange GitHub App user-auth code for profile, installation repos, and tokens."""
    with httpx.Client(timeout=15.0, transport=transport) as client:
        r_tok = client.post(
            "https://github.com/login/oauth/access_token",
            headers={"Accept": "application/json"},
            json={
                "client_id": client_id,
                "client_secret": client_secret,
                "code": code,
                "redirect_uri": redirect_uri,
            },
        )
        if r_tok.status_code >= 400:
            raise HTTPException(status_code=502, detail="github_oauth_exchange_failed")
        bundle = _parse_token_bundle(r_tok.json())
        access_token = bundle["access_token"]
        if not access_token:
            raise HTTPException(status_code=401, detail="github_oauth_no_token")
        gh_headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        r_user = client.get("https://api.github.com/user", headers=gh_headers)
        if r_user.status_code != 200:
            raise HTTPException(status_code=401, detail="github_user_lookup_failed")
        user_info = r_user.json()
        repo_perms = discover_app_installation_repos(client, gh_headers)
    return user_info, repo_perms, bundle


def refresh_github_user_token(
    *,
    client_id: str,
    client_secret: str,
    refresh_token: str,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Refresh an expiring GitHub App user-to-server token; fail closed on revocation/expiry."""
    if not refresh_token:
        raise HTTPException(status_code=401, detail="github_refresh_token_missing")
    with httpx.Client(timeout=15.0, transport=transport) as client:
        r_tok = client.post(
            "https://github.com/login/oauth/access_token",
            headers={"Accept": "application/json"},
            json={
                "client_id": client_id,
                "client_secret": client_secret,
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
            },
        )
        if r_tok.status_code >= 400:
            raise HTTPException(status_code=401, detail="github_token_refresh_failed")
        bundle = _parse_token_bundle(r_tok.json())
        if not bundle["access_token"]:
            raise HTTPException(status_code=401, detail="github_token_refresh_revoked")
        return bundle


def exchange_github_oauth_code(
    *,
    client_id: str,
    client_secret: str,
    code: str,
    redirect_uri: str,
    transport: httpx.BaseTransport | None = None,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Exchange OAuth code for user identity and repository permission map (never stored raw)."""
    with httpx.Client(timeout=15.0, transport=transport) as client:
        r_tok = client.post(
            "https://github.com/login/oauth/access_token",
            headers={"Accept": "application/json"},
            json={
                "client_id": client_id,
                "client_secret": client_secret,
                "code": code,
                "redirect_uri": redirect_uri,
            },
        )
        if r_tok.status_code >= 400:
            raise HTTPException(status_code=502, detail="github_oauth_exchange_failed")
        tok_data = r_tok.json()
        access_token = str(tok_data.get("access_token") or "").strip()
        if not access_token:
            raise HTTPException(status_code=401, detail="github_oauth_no_token")

        gh_headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        r_user = client.get("https://api.github.com/user", headers=gh_headers)
        if r_user.status_code != 200:
            raise HTTPException(status_code=401, detail="github_user_lookup_failed")
        user_info = r_user.json()

        repo_perms: dict[str, str] = {}
        next_url: str | None = (
            "https://api.github.com/user/repos?per_page=100"
            "&affiliation=owner,collaborator,organization_member"
        )
        seen_urls: set[str] = set()
        pages = 0
        while next_url and next_url not in seen_urls and pages < _MAX_REPO_PAGES:
            seen_urls.add(next_url)
            pages += 1
            r_repos = client.get(next_url, headers=gh_headers)
            if r_repos.status_code != 200:
                raise HTTPException(status_code=502, detail="github_repos_lookup_failed")
            batch = r_repos.json()
            if not isinstance(batch, list):
                raise HTTPException(status_code=502, detail="github_repos_malformed")
            for repo in batch:
                if not isinstance(repo, dict) or not repo.get("id"):
                    continue
                perms = repo.get("permissions") or {}
                if perms.get("admin"):
                    level = "admin"
                elif perms.get("maintain"):
                    level = "maintain"
                elif perms.get("push"):
                    level = "write"
                elif perms.get("triage"):
                    level = "triage"
                elif perms.get("pull"):
                    level = "read"
                else:
                    continue
                repo_perms[str(repo["id"])] = level
            next_url = _next_github_link(r_repos.headers.get("Link"))

    return user_info, repo_perms


def new_session(
    *,
    github_user_id: int,
    github_login: str,
    avatar_url: str,
    repo_permissions: dict[str, str],
    ttl_seconds: int,
    github_access_token_enc: str = "",
    github_refresh_token_enc: str = "",
    token_expires_at: datetime | None = None,
    refresh_token_expires_at: datetime | None = None,
) -> DashboardSession:
    return DashboardSession(
        session_id=secrets.token_urlsafe(32),
        github_user_id=github_user_id,
        github_login=github_login,
        avatar_url=avatar_url,
        csrf_token=secrets.token_urlsafe(24),
        repo_permissions=dict(repo_permissions),
        expires_at=datetime.now(tz=UTC) + timedelta(seconds=max(300, ttl_seconds)),
        github_access_token_enc=github_access_token_enc,
        github_refresh_token_enc=github_refresh_token_enc,
        token_expires_at=token_expires_at,
        refresh_token_expires_at=refresh_token_expires_at,
    )


def get_auth_store(request: Request) -> AuthStore:
    store: AuthStore | None = getattr(request.app.state, "auth_store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="auth_store_unavailable")
    return store


def require_user(request: Request) -> DashboardSession:
    """Fail-closed authentication dependency returning the verified server-side session."""
    sid = request.cookies.get(SESSION_COOKIE_NAME)
    if not sid:
        raise HTTPException(status_code=401, detail="authentication_required")
    store = get_auth_store(request)
    sess = store.get_session(sid)
    if sess is None:
        raise HTTPException(status_code=401, detail="session_invalid_or_expired")
    return sess


def verify_origin(request: Request) -> None:
    """Defense-in-depth Origin check for cookie-authenticated mutations."""
    origin = (request.headers.get("origin") or "").strip().rstrip("/")
    if not origin:
        return
    settings = getattr(request.app.state, "settings", None)
    expected = (getattr(settings, "dashboard_origin", "") or "").strip().rstrip("/")
    if expected and not hmac.compare_digest(origin, expected):
        raise HTTPException(status_code=403, detail="origin_validation_failed")


def verify_csrf(request: Request, session: DashboardSession) -> None:
    """Enforce CSRF token header (and Origin when present) on authenticated mutations."""
    verify_origin(request)
    provided = (request.headers.get(CSRF_HEADER_NAME) or "").strip()
    if not provided or not hmac.compare_digest(provided, session.csrf_token):
        raise HTTPException(status_code=403, detail="csrf_validation_failed")


def _perm_allows(perm: str, role: str) -> bool:
    p = perm.strip().lower()
    if role == "admin":
        return p in _ADMIN_PERMS
    if role == "write":
        return p in _WRITE_PERMS
    return p in _READ_PERMS


def require_repo_access(
    request: Request,
    repo_id: str,
    *,
    write: bool = False,
    min_role: str | None = None,
    revalidate: bool = False,
) -> tuple[DashboardSession, dict[str, Any]]:
    """Verify authenticated user access AND trusted `REPO#{repo_id}/META` binding."""
    effective_role = min_role or ("write" if write else "read")
    is_mutation = request.method.upper() not in {"GET", "HEAD", "OPTIONS"}
    session = require_user(request)
    if is_mutation:
        verify_csrf(request, session)
    active_store = getattr(request.app.state, "store", None)
    if active_store is None:
        raise HTTPException(status_code=503, detail="storage_unavailable")
    meta = active_store.get_item(f"REPO#{repo_id}", "META", consistent_read=True)
    if meta is None:
        raise HTTPException(status_code=404, detail="repository_not_found")

    perm = (session.repo_permissions.get(str(repo_id)) or "").strip().lower()
    perm_checker = getattr(request.app.state, "perm_checker", None)
    if perm_checker is not None and (revalidate or is_mutation):
        try:
            live_perm = (
                str(
                    perm_checker(
                        repo_id=str(repo_id),
                        full_name=str(meta.get("full_name") or ""),
                        installation_id=int(meta.get("installation_id") or 0),
                        login=session.github_login,
                    )
                    or ""
                )
                .strip()
                .lower()
            )
        except Exception as exc:  # noqa: BLE001 - fail closed when live permission check fails
            raise HTTPException(status_code=502, detail="github_permission_check_failed") from exc
        if live_perm != perm:
            if live_perm:
                session.repo_permissions[str(repo_id)] = live_perm
            else:
                session.repo_permissions.pop(str(repo_id), None)
            get_auth_store(request).save_session(session)
        perm = live_perm

    if not _perm_allows(perm, effective_role):
        raise HTTPException(status_code=403, detail="repository_access_denied")
    return session, meta
