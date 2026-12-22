# RepoPilot — Implementation Gap Analysis & Sprint Plan

**Companion to:** `docs/EXISTING_FEATURE_AUDIT.md`
**Branch:** `free-deployment` (`2cdd4f2`)
**Date:** 2026-12-22

---

## 1. Gaps Grouped by Domain

### 1.1 Frontend (`frontend/`)
- All 7 pages exist visually (`/`, `/activity`, `/issues`, `/pull-requests`, `/quarantine`, `/policies`, `/settings`) with polished UI components, **but 100% read from `frontend/src/lib/mocks/data.ts`**.
- `frontend/src/lib/api/client.ts` throws `BackendNotConnectedError` whenever `NEXT_PUBLIC_DATA_MODE=live`.
- `useRepoPilot.tsx` updates policies, quarantine decisions, and session preferences in React state only.
- **Missing:** Real HTTP client with auth headers/cookies, login/logout screen, real repository switcher from Neon `REPO#*/META`, loading/error states for live API calls, and server-backed mutations.

### 1.2 Authentication & Multi-User Access Control
- **Missing:** GitHub OAuth sign-in flow (or session cookie/JWT) for the dashboard.
- **Missing:** Backend authorization middleware verifying that the signed-in GitHub user has read/write access to the requested `repo_id` (fail closed on missing binding or denied access).
- **Existing to reuse:** GitHub permission check (`admin`/`maintain`/`write`) already used in `session_control/handler.py` and `merge_executor/handler.py`.

### 1.3 Repository Management & Dashboard REST API (`app/main.py`)
- Currently exposes only: `GET /healthz`, `POST /webhooks/github`, `POST /internal/tick`.
- **Missing REST endpoints (read + write):**
  - `GET /api/repos` (list repositories bound to installations the user can access)
  - `GET /api/repos/{repo_id}/session` & `POST /api/repos/{repo_id}/session` (start/stop holiday mode)
  - `GET /api/repos/{repo_id}/activity` (session `EVT#` timeline)
  - `GET /api/repos/{repo_id}/pull-requests` (PR state, classification, `VERDICT#`, `VERIFY#ci#`, `ACK#`)
  - `GET /api/repos/{repo_id}/issues` (triage state + duplicate info)
  - `GET /api/repos/{repo_id}/quarantine` & decision endpoint (release with `requires_rescreen=true` / reject)
  - `GET /api/repos/{repo_id}/policy` & `PUT /api/repos/{repo_id}/policy` (persist config snapshot)
  - `GET /api/repos/{repo_id}/digests` & `POST /api/repos/{repo_id}/digests` (wire `functions/digest/handler.py`)
  - `POST /api/repos/{repo_id}/prs/{pr_number}/approve` / `veto`

### 1.4 Agents & Knowledge
- Core LangGraph workflow works with Gemini (`gemini-3.5-flash-lite` + `gemini-embedding-2`).
- **Missing:** Full repository file/doc indexing (`knowledge` plugin stage, F16) for grounded RAG replies in `retrieve_knowledge()`.
- **Missing:** Optional lightweight ML/classifier layer in `app/worker.py` (currently heuristics-only).

### 1.5 Automation & Digest
- `functions/digest/handler.py` is implemented and tested, **but not wired** into `app/worker.py` on `/holiday off` or exposed via API.
- **Missing:** Automatic GitHub issue posting for the welcome-back digest.

### 1.6 CI & Verification
- Passive CI evidence ingestion (`check_run`, `check_suite`, `workflow_run`) is **live and working** (`13e3cdd`).
- **Missing:** Sandboxed CI re-runs (F12) and generated tests (F13) — defer until post-MVP (requires isolated container runner, not suitable for Render free tier 512 MB RAM).

### 1.7 Merge Execution
- `functions/merge_executor/handler.py` is fully hardened (M1–M4 + `2cdd4f2` merge-time approver permission check + cross-PR/repo isolation, **79/79** tests passing).
- **Missing:** Explicit production trigger in `app/worker.py` (intentionally disconnected) and `contents: write` on the GitHub App.
- **Missing:** Post-merge watcher & revert PR handler (F15).

### 1.8 Incident Intelligence & Alerts
- `functions/incident_manager/handler.py` exists for AWS SNS/CloudWatch; readers are live in `orchestrator.py` and `merge_executor`.
- **Missing:** Free-tier email/webhook alert adapter (e.g., Resend free tier or Discord/Slack webhook) and FastAPI endpoint/trigger to declare or clear incidents.

### 1.9 Observability & Cost Controls
- Structured JSON logs, correlation IDs, `/healthz`, and atomic hourly rate limits exist.
- **Missing:** Expose `jobs` queue/DLQ stats and per-repo Gemini request/token counters to the dashboard; optional commit SHA env var in `/healthz`.

### 1.10 Security (Do Not Weaken)
- All existing guarantees (HMAC, atomic dedup, M1–M4, A1–A4, `2cdd4f2` approver re-verification, `REPOPILOT_BOT_LOGIN`, `contents: read` default) must be preserved when adding dashboard API routes.

### 1.11 Deployment
- Single Render free Docker service + Neon PostgreSQL + Neon Object Storage + Gemini works cleanly today.
- **No paid infrastructure is required** for the Dashboard API, Digest wiring, Auth, or MergeExecutor integration. Only F12/F13 (sandboxed code execution) would need external/paid compute or GitHub Actions runner orchestration.

---

## 2. Prioritized Dependency Graph

```mermaid
flowchart TD
    A["1. Dashboard Auth & Repo Authz\n(GitHub OAuth + session middleware)"] --> B["2. Read-only Dashboard REST API\n(repos, session, activity, PRs, issues, quarantine)"]
    B --> C["3. Frontend Live Mode Wiring\n(client.ts + useRepoPilot + loading/error states)"]
    B --> D["4. Digest Wiring (F7)\n(trigger on /holiday off + /digests API)"]
    B --> E["5. Dashboard Write Mutations\n(holiday toggle, policy editor, quarantine release)"]
    E --> F["6. Explicit MergeExecutor Trigger (F10/F14)\n(only after contents:write approved)"]
    F --> G["7. Post-Merge Watcher & Revert PR (F15)"]
    A --> H["8. Incident/Alert Webhook or Email Adapter (F22)"]
    I["9. Repo Knowledge Index (F16)"] --> J["10. Richer Issue RAG & PR Reviews"]
```

---

## 3. Unified Architecture (Current Render + Neon + Gemini Stack)

- **Backend:** FastAPI (`app/main.py`) hosting webhooks (`/webhooks/github`), maintenance (`/internal/tick`), **new authenticated Dashboard API (`/api/*`)**, and in-process `DurableJobWorker` (`app/worker.py`).
- **Database:** Neon PostgreSQL (`kv_items`, `counters`, `jobs`, `schema_migrations`) — single source of truth; no MongoDB needed.
- **Object Storage:** Neon Object Storage (`config-snapshots/`, `digests/`).
- **AI:** Google Gemini (`gemini-3.5-flash-lite` + `gemini-embedding-2`).
- **Frontend:** Existing Next.js app (`frontend/`) on Vercel communicating with Render `/api/*` via authenticated HTTPS.

---

## 4. Recommended Next Sprint Scope

### Preserve (Do Not Modify Behavior)
- Webhook HMAC/dedup, durable FIFO queue, worker lease/reconnect recovery (`13e3cdd`).
- A1–A4 PR event processing & self-bot filtering (`74dacdd`).
- M1–M4 + `2cdd4f2` MergeExecutor security invariants.

### Finish First (High Value, Zero New Paid Infra)
1. **GitHub OAuth + repo-scoped auth middleware** in `app/`.
2. **Read-only Dashboard REST API** (`/api/repos`, `/session`, `/activity`, `/pull-requests`, `/issues`, `/quarantine`, `/digests`, `/policy`).
3. **Wire `frontend/` to live API** with proper loading/error/empty states and login flow.
4. **Wire `functions/digest/handler.py`** on `/holiday off` and expose via `/api/repos/{repo_id}/digests`.
5. **Write mutations** for holiday toggle, policy editor, and quarantine release (`requires_rescreen=true`).

### Defer (Post-Sprint)
- Explicit `MergeExecutor` production wiring + `contents: write` (separate approved security milestone).
- Post-merge watcher & revert PR (F15).
- Email alert provider (F22) — use free webhook/Resend when ready.
- Sandboxed CI re-runs (F12) & generated tests (F13).
- Roadmap items F17–F21, F23.

### Security-Critical Acceptance Criteria
- Every `/api/*` route fails closed without a valid authenticated session and verified repo access.
- Cross-repository requests return `403`/`404` with zero data leakage.
- No secret/token ever returned in API responses or logs.
- `MergeExecutor` remains unwired and `contents: write` stays disabled unless explicitly approved.
- All 287+ pytest tests, Ruff, format check, and Mypy remain green.
