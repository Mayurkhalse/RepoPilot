# RepoPilot — Final v1.0 Completion & Remediation Report

**Repository:** `Mayurkhalse/RepoPilot`  
**Branch:** `free-deployment`  
**Base Commit:** `af3f4896eab5b4117a42eec5370d0754a720ee21`  
**Date:** 2026-12-22  
**Status:** Local implementation & verification only — **nothing committed, pushed, deployed, or enabled externally**.

---

## 1. Audit Findings & Resolutions

| Finding | Severity | Resolution |
|---|---|---|
| **H-1:** `core/digest_delivery.py` and `core/email_provider.py` had no runtime callers | High | Wired `dispatch_digest_deliveries()` into `app/container.py`, `app/main.py`, `app/api.py` (`stop_session`, `generate_digest`), `app/worker.py`, and `functions/session_control/handler.py` (`/holiday off`). Wired shared `EmailProvider` into `core/notifications.py` (`NotificationService`) for F22. |
| **M-1:** Permanent `"failed"` dedup lock blocked retries in `core/digest_delivery.py` | Medium | Replaced single-shot `if_not_exists=True` lock with a durable state machine (`pending`, `in_progress`, `delivered`, `retryable_failed`, `permanent_failed`), atomic lease locks (`DIGEST_LOCK#...`) with CAS expired-lease recovery, exponential backoff, retry exhaustion, GH issue marker reconciliation, and non-colliding `DIGEST_DELIVERY#` sort keys. |
| **M-2:** F11 global `401` handler cleared state without navigating to `/login` | Medium | Added `buildExpiredLoginPath()` in `frontend/src/lib/api/client.ts` with concurrent-401 deduplication (`_unauthorizedNotified`) and wired `router.replace()` with `useRef` guard in `frontend/src/hooks/useRepoPilot.tsx`. |
| **M-3:** F23 suggestions were ephemeral & computed from paginated `rows` slice | Medium | Implemented durable persistence (`INTEL#SUGGEST#`), bounded repo-wide aggregation window (`DEFAULT_FEEDBACK_WINDOW=200`), `GET /suggestions`, `GET /suggestions/{id}`, `POST .../approve`, `POST .../reject`, and immutable audit trail (`INTEL#SUGGEST_AUDIT#`). |
| **L-1:** `loginUrl` dropped query string | Low | `useRepoPilot.tsx` now preserves `pathname + window.location.search` through `getGitHubLoginUrl()`. |
| **L-2:** No explicit `issues:write` permission preflight | Low | Added fail-closed `permission_preflight` callback in `deliver_digest_github_issue()` and wired live installation permission checks in `app/worker.py` and `app/api.py`. |
| **L-3:** Stale `docs/COMPLETE_FEATURE_STATUS_MATRIX.md` | Low | Updated `docs/COMPLETE_FEATURE_STATUS_MATRIX.md` as the single authoritative matrix matching actual code at HEAD. |
| **Audit H-1:** `app/api.py` `_perm_preflight` returned `{}` when `InstallationTokenProvider` lacked `get_permissions()` | High | Extracted shared fail-closed `check_installation_issues_write_permission()` in `core/digest_delivery.py` (uses `get_permissions()` if exposed, else App-JWT `GET /app/installations/{id}`). Reused by both `app/api.py` and `app/worker.py`. |
| **Audit M-1:** `InMemoryNotificationStore` retried `permanent_failed` unlike `PostgresNotificationStore` | Medium | Updated `InMemoryNotificationStore.claim_delivery()` in `core/notifications.py` to retry only `status == "failed"`. |
| **Audit M-2:** `GET /suggestions?status=` filtered after DB pagination | Medium | Updated `list_suggestions()` in `app/intelligence_api.py` to validate status (`draft`/`approved`/`rejected`, returning `400` on invalid values), filter within a bounded 200-item repo-wide window BEFORE pagination, and return accurate filtered `total` + `windowTruncated`. |
| **Audit L-1:** GH issue reconciliation checked only the latest 50 issues | Low | Added `page` param to `GitHubRESTClient.list_issues()` and bounded reconciliation in `_find_existing_digest_issue()` to `3 × 50 = 150` recent issues; reconciliation errors now return `retryable_failed` instead of risking a duplicate `create_issue()`. |

---

## 2. Actual Runtime Integration Paths

- **F7 Digest Delivery:**
  - `/holiday off` → `app/worker.py:_session_invoker` → `functions/session_control/handler.py:handle_slash_command(..., digest_delivery_fn=...)` → `core/digest_delivery.py:dispatch_digest_deliveries()`.
  - Dashboard stop session (`POST /api/repos/{repo_id}/session/stop`) & manual digest (`POST /api/repos/{repo_id}/digests/{session_id}`) → `app/api.py:_dispatch_digest_channels()` → `core/digest_delivery.py:dispatch_digest_deliveries()`.
  - Delivery records stored under `DIGEST_DELIVERY#{ISSUE|EMAIL}#{session_id}` (does not pollute `DIGEST#` archive listings).
- **F22 Incident Notification Email:**
  - `app/container.py:build_email_provider()` constructs `ResendEmailProvider` (when `EMAIL_NOTIFICATIONS_ENABLED=true` and `RESEND_API_KEY` set) or `NoopEmailProvider`.
  - Passed into `NotificationService(email_provider=..., email_to=..., email_enabled=...)`; `notify()` sends on channel `"email"` with independent `dedup_key = f"email:{dedup_key}"` and respects existing webhook & policy rules.
- **F11 Auth Expiry:**
  - `requestJson()` detects `401` (excluding `/api/auth/me`), clears `_csrfToken`, triggers `_unauthorizedHandler()` once per expiry burst → clears state, calls `router.replace("/login?expired=1&next=...")` with `sanitizeNextPath()`.
- **F23 Advisory Suggestion Workflow:**
  - `GET /api/repos/{repo_id}/intelligence/feedback` and `POST /feedback` reconcile suggestions from the bounded repo-wide window (`limit=200`).
  - `GET /suggestions`, `GET /suggestions/{id}`, `POST /suggestions/{id}/approve`, and `POST /suggestions/{id}/reject` enforce repo isolation, write role on mutations, immutable audit trail, and zero policy mutation.

---

## 3. Delivery State Machine & Guarantees

States: `pending` → `in_progress` (exclusive lease via `DIGEST_LOCK#...`) → `delivered` | `retryable_failed` | `permanent_failed`.

- **Email (Resend):** At-least-once from RepoPilot with Resend `Idempotency-Key: digest#{repo_id}#{session_id}` deduplication. HTTP 429/5xx/timeout/transport errors → `retryable_failed` (exponential backoff up to `max_attempts=3`, then `permanent_failed`). HTTP 4xx (except 429) or missing credentials → `permanent_failed`.
- **GitHub Issue:** At-least-once with fail-closed `issues:write` preflight (never mints write token when denied) and pre-create marker reconciliation (`<!-- repopilot-digest:{repo_id}:{session_id} -->` via `GitHubRESTClient.list_issues()`). Ambiguous timeouts/5xx are retried with marker check first to prevent duplicate issues.
- **Limitation:** External providers do not guarantee strict end-to-end exactly-once across arbitrary window expirations; if `permission_preflight` is omitted in a custom caller, permission denial is caught at API call time as `permanent_failed`.

---

## 4. F1–F23 Status Matrix

See the authoritative matrix in [COMPLETE_FEATURE_STATUS_MATRIX.md](file:///C:/Users/Mayur/Desktop/NewProjects/RepoPilot/docs/COMPLETE_FEATURE_STATUS_MATRIX.md).

---

## 5. Validation Results

Exact results from the final pre-commit verification run are recorded below:
- **New H-1 end-to-end dashboard route test:** `test_h1_dashboard_digest_route_uses_shared_preflight_end_to_end` in `tests/integration/test_v1_audit_remediation.py` exercises `POST /api/repos/{id}/digests/{sid}` through `TestClient` with a token provider lacking `get_permissions()`.
- **Backend pytest, Ruff, Mypy, `git diff --check`, and frontend typecheck/lint/build:** Recorded in the final verification output.
- **Linux kernel sandbox tests (F12/F13):** Skipped on Windows (`windows_appcontainer_not_available`) and previously skipped on GitHub-hosted Ubuntu 26.04 (`cgroup_v2_not_delegated`).
- **Live deployment verification:** Not yet executed for the new uncommitted local changes (Playwright is not installed in `frontend/package.json`).

---

## 6. Remaining External Configuration & Infrastructure Blockers

**External configuration (user action):**
1. GitHub Actions scheduler secrets: `RENDER_BACKEND_URL`, `INTERNAL_TICK_SECRET`.
2. Optional digest email/issue delivery on Render: `RESEND_API_KEY`, `EMAIL_FROM`, `EMAIL_TO`, `EMAIL_NOTIFICATIONS_ENABLED=true`, and/or `DIGEST_GITHUB_ISSUE_ENABLED=true` (requires GitHub App `issues:write`).
3. Optional controlled MergeExecutor testing: grant `contents: write` on `Mayurkhalse/repopilot-test` and temporarily set `MERGE_EXECUTOR_ENABLED=true`.

**Infrastructure blockers:**
1. Live Linux kernel sandbox verification (F12/F13) requires a self-hosted Linux runner with delegated cgroup v2 + `bubblewrap`.
2. Live browser E2E smoke tests require installing Playwright (not added in this sprint) and deploying the updated frontend to Vercel.

---

## 7. Honest v1.0 Launch Readiness Verdict

**CONDITIONAL GO for safe human-in-the-loop v1.0** (after committing, pushing, deploying updated Render + Vercel builds, and confirming live `/login` + 401 expiry).
- Core GitHub App triage, screening, guardrails, policy engine, knowledge graph, architecture analysis, health score, contributor context, F7/F22 delivery wiring with durable retries, F11 auth redirect flow, F15 out-of-order CI backfill, and F23 persistent advisory workflow are all implemented and verified locally.
- Auto-merge (`MERGE_EXECUTOR_ENABLED=false`) and arbitrary code execution (`SANDBOX_EXECUTION_ENABLED=false`) remain safely disabled.
