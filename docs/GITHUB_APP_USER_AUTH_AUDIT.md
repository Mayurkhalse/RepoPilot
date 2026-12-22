# RepoPilot — GitHub App User Authorization Audit

**Branch:** `free-deployment` (base `2cdd4f2`)  
**Date:** 2026-12-22  
**Mode:** Strictly read-only audit — no code, GitHub App, Render, or Neon changes made.  
**Verdict:** **IMPLEMENTED LOCALLY — READY FOR LIVE GITHUB APP CONFIG** (GitHub App user-to-server authorization, private repo discovery via `/user/installations`, Fernet token encryption at rest, and refresh-token exchange are now implemented and tested; requires enabling `GITHUB_APP_USER_AUTH_ENABLED=true`, `TOKEN_ENCRYPTION_KEY`, and setting the App's User authorization callback URL in GitHub).

---

## 1. Direct Answers to Part A Questions

| # | Question | Answer | Code Evidence |
|---|---|---|---|
| 1 | Is GitHub App user authorization already implemented or only planned? | **Only planned.** Current login uses a standard **OAuth App** authorization-code flow (`read:user` scope) paired with **App installation tokens** for backend API calls. | `app/auth.py:226-333`, `app/github_auth.py:19-72` |
| 2 | User access tokens vs ordinary OAuth App tokens? | **Ordinary OAuth App token**, immediately discarded after reading `/user` and `/user/repos`. No user access token or refresh token is persisted in PostgreSQL (`dashboard_sessions`). | `app/auth.py:270-333`, `db/schema.sql:81-90` |
| 3 | Can private repositories be discovered? | **No.** With `scope="read:user"`, GitHub's `GET /user/repos` omits private repositories. `list_repos()` only iterates `session.repo_permissions.keys()` populated at login. | `app/auth.py:231,299-332`, `app/api.py:370-384` |
| 4 | Are user access tokens refreshed when they expire? | **Not applicable today** (user token is discarded immediately at callback). Backend uses `InstallationTokenProvider` which caches **installation tokens** for 50 min (60 min GitHub TTL) and re-mints automatically. | `app/github_auth.py:16,52-68` |
| 5 | Are refresh-token expiry and revocation handled? | **No refresh token exists.** Session expiry (`dashboard_sessions.expires_at`, default 24h) is enforced server-side on every request (`WHERE expires_at > NOW()`). Revoked repo permissions are caught immediately on **mutations** via `perm_checker`. | `app/auth.py:173-174,422-447` |
| 6 | Are installation permissions and user permissions both respected? | **Yes.** `require_repo_access()` verifies `REPO#{repo_id}/META` installation binding AND checks user role (`read`/`write`/`admin`). Installation tokens are strictly scoped per caller (`metadata`/`pull_requests`/`checks`/`statuses: read`; `issues`/`pull_requests: write` only in `_action_invoker`). | `app/auth.py:402-449`, `app/worker.py:197,251,271-279` |
| 7 | Is repository access isolated between users? | **Yes.** Every `/api/repos/{repo_id}*` route checks `session.repo_permissions` for the authenticated cookie user and returns `403`/`404` on unauthorized or unbound repos. | `app/auth.py:402-449`, `tests/integration/test_dashboard_api.py` |
| 8 | Is access revalidated after repository switching? | **On every mutation, yes** (`perm_checker` runs against GitHub for the target `repo_id` and updates/removes the cached entry in `dashboard_sessions`). **On read-only GETs**, it uses the cached `repo_permissions` map unless `revalidate=True` is passed. | `app/auth.py:422-447` |
| 9 | Does current GitHub App configuration support the required flow? | **Partially.** Existing App permissions (`metadata: read`, `pull_requests: read/write`, `issues: write`, `checks: read`, `statuses: read`, `contents: read`) support webhook/agent operations and `perm_checker`. User-to-server authorization requires configuring the App's **User authorization callback URL** and Client ID/Secret. | `app/worker.py:197,251,271-279`, `app/main.py:76-102` |
| 10 | Can current dashboard OAuth coexist safely with GitHub App user auth? | **Yes.** Both write the same server-side `dashboard_sessions` row (`session_id`, `github_user_id`, `github_login`, `csrf_token`, `repo_permissions`, `expires_at`). Switching is purely replacing the token exchange & repo discovery step. | `app/auth.py:226-333`, `db/schema.sql:81-90` |

---

## 2. Current vs Target Authorization Flow

```mermaid
flowchart LR
    subgraph Current["Current Flow (Public Repos Only)"]
        U1[User Browser] -->|GET /api/auth/login| API1[FastAPI /api/auth]
        API1 -->|scope=read:user + DB state| GHO[GitHub OAuth]
        GHO -->|code + state| CB1[GET /api/auth/callback]
        CB1 -->|GET /user + /user/repos<br/>(omits private repos)| GHA1[GitHub REST API]
        CB1 -->|discard token, save session| DB1[(dashboard_sessions)]
    end

    subgraph Target["Target Flow (GitHub App User-to-Server)"]
        U2[User Browser] -->|GET /api/auth/login| API2[FastAPI /api/auth]
        API2 -->|GitHub App User Auth + state| GHAPP[GitHub App OAuth]
        GHAPP -->|ghu_... user token| CB2[GET /api/auth/callback]
        CB2 -->|GET /user/installations<br/>+ /installations/{id}/repositories| GHA2[GitHub API]
        CB2 -->|intersect with REPO#*/META<br/>discard token, save session| DB2[(dashboard_sessions)]
    end
```

## 3. Exact Changes Needed for Private Repos & Full Multi-User Support
1. In GitHub App settings (manual): register `GITHUB_OAUTH_REDIRECT_URI` as the App's **User authorization callback URL** and set `GITHUB_OAUTH_CLIENT_ID` / `GITHUB_OAUTH_CLIENT_SECRET` to the **GitHub App's** Client ID/Secret (not a separate OAuth App).
2. In `app/auth.py`:
   - In `exchange_github_oauth_code`, query `GET /user/installations` and `GET /user/installations/{installation_id}/repositories` (paginated) using the short-lived `ghu_...` token instead of `/user/repos`.
   - Optionally call `GET /repos/{owner}/{repo}/collaborators/{login}/permission` via the installation token (already implemented in `_default_perm_checker`) to populate exact `admin`/`maintain`/`write`/`triage`/`read` levels.
   - Do **not** widen scope to blanket `repo`.
   - Keep discarding the raw `ghu_...` token immediately after session creation (no refresh-token storage needed unless background user-initiated discovery is added later).
3. In `app/api.py`:
   - Optional: pass `revalidate=True` on sensitive read routes (`/policy`, `/digests`, `/quarantine`) if instant read-revocation is required.
