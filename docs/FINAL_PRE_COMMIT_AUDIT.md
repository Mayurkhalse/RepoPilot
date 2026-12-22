# RepoPilot — Final Pre-Commit Audit

**Branch:** `free-deployment` (base `2cdd4f2`)  
**Date:** 2026-12-22  
**Final Verdict:** **CONDITIONAL PASS** — safe to commit as a public-repo / local-verified milestone; address **F-1** (private repository discovery) before onboarding private repositories via OAuth, and keep **L-5** on the scalability backlog.

> [!IMPORTANT]
> No commits, pushes, deployments, Render/Neon changes, or GitHub App permission changes were performed. Only one minimal security-ordering defect (**F-2**) was fixed directly and retested.

---

## 1. Findings by Severity

### F-1 (Medium / Functional Limitation) — `read:user` OAuth scope is sufficient for identity & public repos, NOT private repo discovery
- **File & lines:** `app/auth.py:231`, `app/auth.py:299-332`, `app/api.py:370-384`
- **Detail:** `build_github_authorize_url` requests `scope="read:user"`, and `exchange_github_oauth_code` queries `GET /user/repos?per_page=100&affiliation=owner,collaborator,organization_member`. With `read:user` alone, GitHub omits **private** repositories from `/user/repos`. Because `list_repos()` (`app/api.py:377`) only iterates `session.repo_permissions.keys()`, users whose bound repositories are private will authenticate cleanly but see an empty repository list.
- **Recommended follow-up:** For private repository support without requesting blanket OAuth `repo` write scope, migrate dashboard login to a **GitHub App user-to-server OAuth token** (scoped strictly to App installations) and query `GET /user/installations` + `/user/installations/{id}/repositories`.

### F-2 (Low / Fixed) — `declare_incident` read `INCIDENT#ACTIVE` before verifying auth/CSRF
- **File & lines:** `app/api.py:1134-1144`
- **Detail:** Previously called `store.get_item(*active_incident_key(repo_id), consistent_read=True)` before `require_repo_access(...)`.
- **Fix applied:** Reordered so `require_repo_access(request, repo_id, min_role="write")` executes **first** (auth + CSRF + Origin + binding + live permission check), then checks `if (body.level == 0 or body.level < current_level) and not session.can_admin_repo(repo_id): raise HTTPException(403, ...)`.
- **Retest:** `pytest tests/integration/test_dashboard_api.py -q` → **8 passed**; `ruff check`, `ruff format --check`, and `mypy` on `app/api.py` → **all passed**.

### L-5 (Low / Known Scalability Limitation) — Prefix queries fetch all rows before Python slicing
- **File & lines:** `core/ddb.py:31-33` (`DynamoDBStore.query_prefix` has no `limit` or cursor parameter), `app/api.py` (`/activity`, `/pull-requests`, `/issues`, `/quarantine`, `/digests`, `/incidents`)
- **Detail:** API responses enforce bounded `limit` (`1..200`) and `offset` (`>=0`), but underlying single-table `query_prefix` retrieves all matching rows for the partition/prefix into Python memory before slicing. Safe for small/medium repositories; add SQL `LIMIT`/`OFFSET` or cursor pagination when scaling to large repositories.

### I-1 (Informational) — `verify_origin` allows omitted `Origin` header
- **File & lines:** `app/auth.py:374-382`
- **Detail:** Browser cross-origin mutations always include `Origin` and are strictly compared with `hmac.compare_digest` against `DASHBOARD_ORIGIN`. Non-browser requests without `Origin` still require a valid session cookie and matching `X-CSRF-Token`.

---

## 2. Review Priority Checklist

| # | Priority | Status | Evidence |
|---|---|---|---|
| 1 | Auth, OAuth, cookie, CSRF, permission functions | **PASS** | `app/auth.py` (atomic state consume, `compare_digest` CSRF/Origin, `HttpOnly`/`Secure`/`SameSite`, matching `delete_cookie` attrs) |
| 2 | `read:user` scope sufficiency | **CONDITIONAL** | Sufficient for identity & public repos; private repo discovery requires GitHub App user-to-server flow (**F-1**) |
| 3 | Live GitHub permission revalidation | **PASS** | `app/auth.py:422-447` revalidates via `perm_checker` on all mutations and persists updated/revoked permissions to session; `app/main.py:76-102` wires default read-only checker from `token_provider` |
| 4 | Role enforcement & origin checks on mutations | **PASS** | `min_role="admin"` on policy, session, digest generation, quarantine release, incident clear/lower; **F-2** fixed ordering on `declare_incident` |
| 5 | Digest atomicity & failure recovery | **PASS** | `app/api.py:124-184` & `functions/session_control/handler.py:212-246` use `if_not_exists=True` claim (`status="generating"` → `"done"`) and delete claim on exception |
| 6 | Approval / veto locking & state transitions | **PASS** | `approve_pr` checks PR existence, live SHA, 40-hex format; `veto_pr` checks PR existence, `MERGE#LOCK`, updates `MERGEJOB#` rows, sets `VETOED`, records activity |
| 7 | Frontend API contracts vs backend models | **PASS** | Normalized `/issues`, `/pull-requests`, `/quarantine`, `EventKind` icons & filters, `PoliciesPage` `Config` mapping, `SettingsPage` live session |
| 8 | L-5 unbounded prefix queries | **OPEN (Low)** | Documented above (`core/ddb.py:31-33`) |
| 9 | All 7 frontend pages free of unintended mock-only behavior | **PASS** | Overview, Issues, Pull Requests, Activity, Quarantine, Policies, and Settings all wire live APIs when `NEXT_PUBLIC_DATA_MODE=live` with unauth/loading/empty/error states |
| 10 | Migration & deployment config consistency | **PASS** | `db/schema.sql` (`0002_dashboard_auth`) is idempotent; `DEPLOYMENT_GUIDE.md` matches `app/settings.py` env var names (`COOKIE_SAMESITE=none`, `COOKIE_SECURE=true`, `AUTH_PERMISSION_CACHE_TTL_SECONDS`) |

---

## 3. Validation Results

| Check | Result |
|---|---|
| `.\.venv\Scripts\python.exe -m pytest -q` (pre-F-2) | **295 passed, 1 deselected** (`11.33s`) |
| `tests/security/test_merge_executor_*.py` + `test_dashboard_api.py` | **65 passed** (`2.97s`) |
| `tests/integration/test_dashboard_api.py` (post-F-2) | **8 passed** (`1.59s`) |
| `ruff check` & `ruff format --check` (repo & post-F-2 `app/api.py`) | **All checks passed / 111 files already formatted** |
| `mypy` (repo & post-F-2 `app/api.py`) | **Success: no issues found** (`78 source files`) |
| `git diff --check` | **Exit 0** (LF→CRLF notices only) |
| `frontend/`: `npm run typecheck`, `npm run lint`, `npm run build` | **Exit 0** (all 7 routes prerendered) |

### Invariants Confirmed
- `MergeExecutor` remains **unwired** from `app/worker.py`.
- No `contents: write` permission introduced.
- M1–M4 and A1–A4 remain intact.
- No secrets, `.env` values, or production settings were modified or exposed.

## 4. Final Verdict
**CONDITIONAL PASS** — ready for commit review on `free-deployment`, with **F-1** (GitHub App user-to-server login for private repo discovery) and **L-5** (DB-level pagination) tracked as follow-up items before private-repo / large-scale production rollout.
