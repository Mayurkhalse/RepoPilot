# RepoPilot — Security Review (Dashboard API & Sprint Changes)

## Preserved Guarantees
- **M1–M4 MergeExecutor invariants:** Unchanged (`79/79` tests passing), including `2cdd4f2` merge-time approver permission re-verification and cross-PR/repo ACK isolation.
- **Merge execution boundary:** `MergeExecutor` remains **unwired** from `app/worker.py`; `contents: read` only.
- **Phase A (A1–A4) & `13e3cdd` reliability:** Unchanged (PR action filtering, self-bot filter, canonical `ITEM#{repo}#PR#{num}`, editor trust isolation, PG `check_connection`, passive CI queueing, concurrent `/holiday on` `if_not_exists=True`).

## New Security Controls Added (Post-Remediation)
1. **GitHub OAuth + One-Time State:** `oauth_states` table consumes `state` atomically (`DELETE ... RETURNING`); replay fails closed with `403`. Default scope minimized to `read:user`; `/user/repos` is paginated and fails closed on non-200 errors; production requires explicit `GITHUB_OAUTH_REDIRECT_URI`.
2. **Server-Side Sessions (Zero Token Leakage):** Raw GitHub OAuth access tokens are **never** persisted in PostgreSQL or returned to frontend JavaScript. Sessions use `HttpOnly` cookies with configurable `COOKIE_SAMESITE` (`none` forces `Secure=True`) and matching `delete_cookie` attributes. Expired auth records are purged by `/internal/tick`.
3. **CSRF & Origin Protection:** Constant-time `hmac.compare_digest()` check of `X-CSRF-Token` plus `Origin` header validation on all cookie-authenticated mutations.
4. **Multi-User, Role Separation & Live Permission Revalidation:** `require_repo_access()` checks `REPO#{repo_id}/META` (`consistent_read=True`), separates `read` / `write` / `admin` (`admin`/`maintain`) roles, and revalidates permissions via GitHub App installation token (`perm_checker`) on mutations.
5. **Hardened Approval, Veto & Quarantine Mutations:** `approve_pr` validates PR existence, live SHA, and 40-char hex format (storing both `approved_at` and `at`). `veto_pr` enforces PR existence, checks `MERGE#LOCK`, updates `MERGEJOB#` rows, and logs activity. `decide_quarantine` validates ID format, requires `state == "QUARANTINED"`, blocks hard-blocked releases, sets `requires_rescreen=true`, and logs activity.
6. **Atomic Digest Claim:** Both `app/api.py` and `functions/session_control/handler.py` claim `DIGEST#{session_id}` atomically with `if_not_exists=True` and release the claim on failure for safe retries.
7. **Live Frontend Integration (No Silent Mock Fallback):** All 7 pages handle unauthenticated/loading/empty/error states safely and never silently fall back to mock data in `NEXT_PUBLIC_DATA_MODE=live`.
8. **Schema-Validated Policy Updates:** `PUT /api/repos/{repo_id}/policy` requires `admin`/`maintain` role, validates with `core.config.Config`, and returns sanitized `422` field errors.
9. **Encrypted Token Storage at Rest (`core/token_crypto.py`):** GitHub App user-to-server access/refresh tokens are Fernet-encrypted (`TOKEN_ENCRYPTION_KEY`) before persistence in `dashboard_sessions` and never exposed in API responses or logs.
10. **Per-Repo Dynamic Worker Policy Isolation (`app/worker.py`):** Each job loads its own repository's validated `Config` (session snapshot → `POLICY#CURRENT` → restrictive default), preventing cross-repo policy leakage.
11. **Database-Level Pagination (`core/postgres_store.py`):** `query_prefix_page()` enforces SQL `LIMIT`/`OFFSET` and `COUNT(*)` (`L-5` resolved for PostgreSQL list endpoints).
12. **Idempotent Scheduler Lock & Notification Guardrails:** `/internal/tick` acquires an atomic 60s lock (`SYSTEM#TICK / LOCK#ACTIVE`) and logs to `scheduler_runs`; `NotificationService` enforces HTTPS-only webhooks with atomic dedup and sanitized error types.
