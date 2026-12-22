# RepoPilot — Updated Architecture (`free-deployment`)

```text
GitHub User
   │
   ▼
Next.js Frontend (`frontend/`, `NEXT_PUBLIC_DATA_MODE=live`)
   │  HttpOnly session cookie + X-CSRF-Token
   ▼
FastAPI Backend (`app/main.py`, `app/api.py`, Render free tier)
   ├── GitHub App User Auth & Token Crypto (`app/auth.py`, `core/token_crypto.py` → Fernet-encrypted tokens in `dashboard_sessions`)
   ├── Webhook Intake (`POST /webhooks/github`, HMAC + atomic dedup)
   ├── Maintenance Scheduler (`POST /internal/tick`, Bearer secret + atomic lock + `scheduler_runs`, triggered by `.github/workflows/scheduler-tick.yml`)
   ├── Notifications (`core/notifications.py`, HTTPS webhook + `notification_deliveries` dedup/retry)
   ├── Dashboard REST API (`/api/*`, incl. `/approvals`, `/jobs`, `/notifications`, `/scheduler/runs`)
   └── In-Process `DurableJobWorker` (`app/worker.py`, loads per-repo `POLICY#CURRENT` / session snapshot dynamically)
         │
         ▼
   Neon PostgreSQL (`kv_items`, `counters`, `jobs`, `dashboard_sessions`, `oauth_states`, `notification_preferences`, `notification_deliveries`, `scheduler_runs`)
   Neon Object Storage (`config-snapshots/`, `digests/`)
   Google Gemini (`gemini-3.5-flash-lite`, `gemini-embedding-2`)
         │
         ▼
   Event Processor & LangGraph Agent (`orchestrator.py`, `agent/`)
         │
         ▼
   Deterministic Policy Engine (`core/policy.py`) & Output Guardrails
         │
         ▼
   Controlled Action Executors (`CommentAction`, `LabelAction`, `NotifyAction`)
   [MergeExecutor remains intentionally UNWIRED from production worker]
```
