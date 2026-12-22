# RepoPilot — Deployment Guide (`free-deployment`)

## Required Production Environment Variables (Names Only)
- **Existing (Render):** `APP_ENV=production`, `LOG_LEVEL=INFO`, `DATABASE_URL`, `AWS_ENDPOINT_URL_S3`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_REGION`, `OBJECT_STORAGE_BUCKET_NAME`, `REPOPILOT_LLM_PROVIDER=gemini`, `GEMINI_API_KEY`, `GEMINI_CHAT_MODEL=gemini-3.5-flash-lite`, `GEMINI_EMBEDDING_MODEL=gemini-embedding-2`, `REPOPILOT_GITHUB_APP_ID`, `GITHUB_APP_PRIVATE_KEY`, `GITHUB_WEBHOOK_SECRET`, `REPOPILOT_BOT_LOGIN`, `INTERNAL_TICK_SECRET`, `REPOPILOT_REQUIRE_EXPLICIT_MERGE_APPROVAL=true`, `WORKER_ENABLED=true`, `DB_POOL_MIN_SIZE=1`, `DB_POOL_MAX_SIZE=5`.
- **New for Dashboard Live Mode (optional until enabling OAuth):**
  - `GITHUB_OAUTH_CLIENT_ID`
  - `GITHUB_OAUTH_CLIENT_SECRET`
  - `GITHUB_OAUTH_REDIRECT_URI` (e.g., `https://repopilot-mff0.onrender.com/api/auth/callback`)
  - `DASHBOARD_ORIGIN` (your Vercel frontend URL, e.g., `https://<your-app>.vercel.app`)
  - `COOKIE_SECURE=true`
  - `COOKIE_SAMESITE=none` (required when Vercel and Render are on different eTLD+1 domains; use `lax` only when sharing the same site/proxy)
  - `AUTH_PERMISSION_CACHE_TTL_SECONDS=300` (optional)
- **New for Operational Automation & GitHub App User Auth (optional until enabled):**
  - `GITHUB_APP_USER_AUTH_ENABLED=true` (enables `/user/installations` discovery incl. private repos; omits OAuth `scope`; requires `TOKEN_ENCRYPTION_KEY`)
  - `TOKEN_ENCRYPTION_KEY` (MultiFernet comma-separated keys `<current_key>,<previous_key>` for zero-downtime key rotation; newly encrypted tokens always use the first key, older keys decrypt existing sessions until rotated)
  - `NOTIFICATION_WEBHOOK_URL` (optional HTTPS Slack/Discord/generic webhook URL for digest, approval, incident, and worker DLQ alerts; failed deliveries are persisted with `status="failed"` and retried on re-invocation with the same `dedup_key` — no in-memory retry loop; `digest_issue_enabled` GitHub issue posting is not yet implemented)
- **External Scheduler (`.github/workflows/scheduler-tick.yml`):**
  - Runs every 15 minutes against `POST /internal/tick` (atomic lock + `scheduler_runs` history).
  - Requires GitHub repository secrets: `RENDER_BACKEND_URL` and `INTERNAL_TICK_SECRET`.
- **Frontend (`frontend/` on Vercel):**
  - `NEXT_PUBLIC_DATA_MODE=live`
  - `NEXT_PUBLIC_API_URL=https://repopilot-mff0.onrender.com`

## Database Migration
`db/schema.sql` is idempotent and runs automatically on FastAPI lifespan startup, applying:
- `0001_initial_free_deployment` (`kv_items`, `counters`, `jobs`)
- `0002_dashboard_auth` (`oauth_states`, `dashboard_sessions`)
- `0003_operational_automation` (encrypted token columns on `dashboard_sessions`, `notification_preferences`, `notification_deliveries`, `scheduler_runs`, `idx_jobs_group_status_created`)

## Deployment Order (Manual Approval Required)
1. Push `free-deployment` to `origin` after review.
2. Add the OAuth env vars to Render and configure the GitHub OAuth callback URL.
3. Verify `/healthz` returns `200`.
4. Set `NEXT_PUBLIC_DATA_MODE=live` and `NEXT_PUBLIC_API_URL` on Vercel and redeploy frontend.
5. Keep `MergeExecutor` unwired and `contents: read` only until a dedicated merge milestone is approved.
