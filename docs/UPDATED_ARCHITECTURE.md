# RepoPilot — Updated Architecture (`free-deployment`)

```text
GitHub User
   │
   ▼
Next.js Frontend (`frontend/`, `NEXT_PUBLIC_DATA_MODE=live`)
   │  HttpOnly session cookie + X-CSRF-Token
   ▼
FastAPI Backend (`app/main.py`, `app/api.py`, Render free tier)
   ├── GitHub OAuth & Repo Authz (`app/auth.py` → `dashboard_sessions`, `oauth_states`)
   ├── Webhook Intake (`POST /webhooks/github`, HMAC + atomic dedup)
   ├── Maintenance (`POST /internal/tick`, Bearer secret)
   ├── Dashboard REST API (`/api/*`)
   └── In-Process `DurableJobWorker` (`app/worker.py`)
         │
         ▼
   Neon PostgreSQL (`kv_items`, `counters`, `jobs`, `dashboard_sessions`, `oauth_states`)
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
