# RepoPilot — Remaining Implementation Roadmap

**Branch:** `free-deployment` (base `2cdd4f2`)  
**Date:** 2026-12-22  
**Goal:** Ordered, minimal-risk path from current **CONDITIONAL PASS** state to a fully automated multi-user, private-repo-capable product without unnecessary paid infrastructure.

---

## Completed in Operational Automation Milestone (Local — Pending Deploy)
- **GitHub App user-to-server auth + encrypted token storage** (`core/token_crypto.py`, `app/auth.py`, `app/api.py`, `0003_operational_automation`)
- **Dynamic per-repo policy loading in worker** (`app/worker.py` — session snapshot → `POLICY#CURRENT` → default)
- **DB-level SQL pagination (`L-5`)** (`core/postgres_store.py:query_prefix_page`)
- **Notification delivery & preferences + scheduler lock/history** (`core/notifications.py`, `app/main.py`, `.github/workflows/scheduler-tick.yml`)
- **Operational APIs & dashboard controls** (`/approvals`, `/jobs`, `/notifications`, `/notifications/preferences`, `/scheduler/runs`; PR approve/veto buttons; Overview queue health; Activity jobs/DLQ tab; Settings incident/digest/notification panels; Policies metadata)

## Priority 1 — Close Live Dashboard & Automation Correctness Gaps (No New Paid Infra)
1. **Commit & deploy current `free-deployment` sprint** (after user review) so migration `0002_dashboard_auth` and `/api/*` are live on Render.
2. **Load persisted repo policy inside `app/worker.py:181`:** Replace the hardcoded `Config(holiday_mode=HolidayModeConfig(back_on="TBD"))` with active session S3 snapshot → `POLICY#CURRENT` → default `Config`, so dashboard policy updates immediately govern runtime automation.
3. **GitHub App user-to-server OAuth for private repos:** Replace `GET /user/repos` (`read:user`) in `app/auth.py` with GitHub App user-to-server token exchange (`/user/installations` + `/installations/{id}/repositories`) so new users see authorized **private** repositories without granting blanket `repo` scope.
4. **Configure Render & Vercel env vars + live OAuth smoke test:** `GITHUB_OAUTH_CLIENT_ID`, `GITHUB_OAUTH_CLIENT_SECRET`, `GITHUB_OAUTH_REDIRECT_URI`, `DASHBOARD_ORIGIN`, `COOKIE_SECURE=true`, `COOKIE_SAMESITE=none`, `NEXT_PUBLIC_DATA_MODE=live`, `NEXT_PUBLIC_API_URL`.

## Priority 2 — Operational Automation & Visibility
5. **External cron for `POST /internal/tick`:** Configure a free scheduler (e.g., GitHub Actions scheduled workflow or cron-job.org) every 5–15 min to reclaim expired leases, purge expired `oauth_states`/`dashboard_sessions`/`kv_items`/`counters`, and keep free-tier Render warm when needed.
6. **Surface remaining backend APIs in `frontend/`:**
   - PR approve / veto buttons on `/pull-requests`
   - Digest viewer & manual regenerate button (`/digests`)
   - Incident status & declare/clear controls (`/incidents`)
   - Queue/DLQ health panel (`/status`)
7. **Free-tier notification adapter (F7 / F22):**
   - Post welcome-back digest as a GitHub issue on `/holiday off` (optional toggle).
   - Add webhook (Discord/Slack) or free-tier email adapter (e.g., Resend) for incident alerts.
8. **DB-level pagination (`L-5`):** Add optional `limit` / cursor support to `DynamoDBStore.query_prefix` (and `PostgresStore`) to avoid unbounded memory reads on large repositories.

## Priority 3 — Controlled Merge Automation (Separate Security Approval Required)
9. **Wire `MergeExecutor` into `app/worker.py` (F10/F14):** Only after explicit approval to enable `contents: write` on the GitHub App and `merge_policy.enabled=true` per repo. Preserve all M1–M4 + `2cdd4f2` invariants.
10. **Post-merge watcher & revert PR (F15):** Monitor post-merge CI/health checks and open revert PRs / trip circuit breaker on regression.

## Priority 4 — Deferred Roadmap (Post-MVP)
- **F16:** Repository knowledge graph / full docs RAG indexing.
- **F12 / F13:** Sandboxed CI re-runs & generated tests (requires isolated external compute).
- **F17–F21, F23:** Architecture understanding, doc generation, health score, contributor reputation, multi-forge support, feedback learning loop.
