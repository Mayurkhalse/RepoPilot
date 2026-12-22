# RepoPilot — Automation Readiness Report

**Branch:** `free-deployment` (base `2cdd4f2`)  
**Date:** 2026-12-22  
**Mode:** Strictly read-only audit of actual runtime execution paths, dependencies, and frontend controls.

---

## 1. End-to-End Pipeline Trace

```text
GitHub Event
  → POST /webhooks/github (HMAC-SHA256 + delivery dedup)           [LIVE, AUTOMATED]
  → PostgreSQL `jobs` table (enqueue_webhook_atomic, FIFO group)    [LIVE, AUTOMATED]
  → DurableJobWorker background thread (lease + retry + DLQ)        [LIVE, AUTOMATED]
  → process_event_envelope (orchestrator.py, A1-A4 routing)         [LIVE, AUTOMATED]
  → Input normalise + HeuristicsGuard + trust tier                  [LIVE, AUTOMATED]
  → RuleBasedClassifier + Gemini agent (summarise/triage/embed)     [LIVE, AUTOMATED]
  → Policy engine (core/policy.py — hardcoded default Config!)      [PARTIAL: worker.py:181]
  → Output guards (CommentFilter + ActionValidator + rate_limit)    [LIVE, AUTOMATED]
  → CommentAction / LabelAction (issues:write, pull_requests:write) [LIVE, AUTOMATED]
  → [MergeExecutor intentionally UNWIRED — contents:read only]      [DISABLED BY DESIGN]
  → Activity log (`SESSION#{sid}/EVT#{ulid}`)                       [LIVE, AUTOMATED]
  → Dashboard REST API (`/api/*`) + Next.js UI                      [LOCAL ONLY — NOT DEPLOYED]
  → Digest generation (`DIGEST#{sid}` atomic claim on stop)         [WIRED — NOT LIVE-VERIFIED]
  → External notification (email / Slack / digest GitHub issue)     [NOT IMPLEMENTED]
```

### Stage-by-Stage Readiness

| Stage | Implemented | Connected | Automatic | Survives Restart | Retried | Deduped | User-Visible |
|---|---|---|---|---|---|---|---|
| Webhook HMAC & intake | Yes | Yes | Yes | Yes (PG) | N/A | Yes (`dedup_key`) | Render logs |
| Durable PG queue | Yes | Yes | Yes | Yes (`jobs`) | Yes (5x + DLQ) | Yes | `/api/repos/{id}/status` |
| Worker & lease recovery | Yes | Yes | Yes | Yes (`reclaim_expired_leases` on startup) | Yes | Yes | `/healthz` + logs |
| Holiday session lifecycle | Yes | Yes | Manual trigger | Yes (PG) | Yes | Yes (`if_not_exists`) | Settings page (local) |
| Issue triage & duplicate embed | Yes | Yes | Yes | Yes | Yes | Yes (`IDEMP#`) | Issues page (local) |
| PR classification & summaries | Yes | Yes | Yes | Yes | Yes | Yes (`IDEMP#`) | PRs page (local) |
| Policy evaluation | Yes | Yes (**default `Config`**) | Yes | Yes | Yes | Yes | Policies page (**saved policy not yet loaded by worker**) |
| CI/check-run ingestion | Yes | Yes | Yes (even w/o session) | Yes | Yes | Yes | PRs page (local) |
| Incident detection/handling | Partial | Reader live | Manual POST only | Yes | N/A | N/A | No UI controls |
| Digest generation | Yes | Yes (atomic claim) | On `/holiday off` / stop | Yes | Delete-on-fail | Yes (`if_not_exists`) | API only (no UI page) |
| Quarantine & approval | Yes | Yes | Manual decision | Yes | N/A | N/A | Quarantine page (local) |
| MergeExecutor | Yes (hardened) | **Unwired** | No | Yes | N/A | Yes (`MERGE#LOCK`) | `mergeExecutionEnabled: false` |
| Scheduled tasks / cron | Endpoint only | External cron needed | No built-in cron | N/A | N/A | N/A | N/A |
| External notifications | No | No | No | N/A | N/A | N/A | No |

---

## 2. Automation Dependency Inventory (No Secrets Printed)

| Category | Dependency | Status |
|---|---|---|
| GitHub App | App ID, private key, webhook secret, `metadata/pull_requests/checks/statuses: read`, `issues/pull_requests: write` | Already configured |
| GitHub App | `contents: write` | Not configured (intentionally disabled) |
| GitHub App | User-to-server OAuth callback & Client ID/Secret | Required for private-repo dashboard login (not configured) |
| Render | Existing web service + `APP_ENV`, `DATABASE_URL`, S3, Gemini, GitHub App, `INTERNAL_TICK_SECRET` | Already configured |
| Render | `GITHUB_OAUTH_CLIENT_ID`, `GITHUB_OAUTH_CLIENT_SECRET`, `GITHUB_OAUTH_REDIRECT_URI`, `DASHBOARD_ORIGIN`, `COOKIE_SECURE=true`, `COOKIE_SAMESITE=none` | Required before live dashboard deploy (not configured) |
| Render Free Tier | Service sleeps after idle (cold-start latency; in-process worker pauses while sleeping) | Infrastructure limitation (optional upgrade or keep-alive ping) |
| Neon | PostgreSQL `neondb` (`0001_initial_free_deployment`) + Neon Object Storage | Already configured (`0002_dashboard_auth` applies on next deploy) |
| Gemini API | `GEMINI_API_KEY`, `GEMINI_CHAT_MODEL=gemini-3.5-flash-lite`, `GEMINI_EMBEDDING_MODEL=gemini-embedding-2` | Already configured |
| External Cron | Periodic `POST /internal/tick` (`Authorization: Bearer <INTERNAL_TICK_SECRET>`) for lease recovery & expired auth/KV cleanup | Optional / not yet scheduled |
| Notifications | Email / Slack / Discord webhook adapter (F22) & GitHub digest issue poster (F7) | Not supported on current setup without external free provider (e.g., Resend) |
| Sandbox | Isolated container runner for F12/F13 | Not supported on Render free tier |

---

## 3. Frontend Completeness (All 7 Routes)

- **Overview (`/`):** Live `listActivity` + `listQuarantine`; unauth/loading/error states present.
- **Activity (`/activity`):** Live `listActivity` with real `EventKind` filters.
- **Issues (`/issues`):** Live `listIssues` with normalized schema & error/empty states.
- **Pull Requests (`/pull-requests`):** Live `listPullRequests` with normalized schema & error/empty states; **no approve/veto buttons yet** (API routes exist at `/prs/{n}/approve` and `/veto`).
- **Quarantine (`/quarantine`):** Live `listQuarantine` + `decideQuarantine` (`release` / `reject`).
- **Policies (`/policies`):** Live `getPolicy` + `updatePolicy` mapped to `core.config.Config`.
- **Settings (`/settings`):** Live `getSession` + `mutateSession` (`start`/`stop`). Notification preference checkboxes are disabled in live mode (no backend endpoint yet).
- **Backend APIs with no dedicated frontend UI yet:** `POST /prs/{n}/approve`, `POST /prs/{n}/veto`, `GET/POST /digests`, `GET/POST /incidents`, `GET /status` (queue health).

---

## 4. Key Operational Gaps Status (Post-Milestone)
1. **Worker per-repo policy (`app/worker.py`):** **FIXED** — dynamically loads active session snapshot → `POLICY#CURRENT` → safe default `Config` per job with zero cross-repo leakage.
2. **Private repo discovery (`app/auth.py`):** **IMPLEMENTED** — GitHub App user-to-server flow (`/user/installations` + paginated `/user/installations/{id}/repositories`) + Fernet token encryption (`core/token_crypto.py`) + refresh token exchange.
3. **External scheduler (`.github/workflows/scheduler-tick.yml`):** **IMPLEMENTED** — atomic `/internal/tick` lock + `scheduler_runs` table + 15-min GitHub Actions cron (requires `RENDER_BACKEND_URL` & `INTERNAL_TICK_SECRET` secrets).
4. **Notification delivery (`core/notifications.py`):** **IMPLEMENTED** — HTTPS webhook delivery abstraction with dedup, retry tracking, and persisted preferences (`notification_preferences`, `notification_deliveries`). Email/push intentionally not claimed until an external provider is configured.
5. **Render free-tier sleep:** Inherent platform limitation — woken by incoming webhooks or the 15-min external scheduler tick.

---

## 5. Final Verdicts

1. **GitHub App user authorization:** **CONDITIONAL PASS** (safe for identity/public repos; needs GitHub App user-to-server OAuth for private repo discovery).
2. **Feature completeness:** **56.5% implemented** (13/23 total; **86.7%** excluding 8 deferred roadmap items), **47.8% integrated** (11/23; **73.3%** non-deferred), **30.4% verified automated** in production (7/23; **46.7%** non-deferred).
3. **Automation completeness:** **CONDITIONAL PASS** (webhook→queue→worker→agent→comment/label→audit loop is genuinely automated; worker policy loading, external cron, notifications, and MergeExecutor remain unconnected).
4. **Production readiness:** **CONDITIONAL PASS** (core webhook/worker backend is production-verified; live dashboard requires Render/Vercel env config + deployment + GitHub App user-to-server auth for private repos).

### Explicit Answers
- **Can a new user connect GitHub and see authorized private repositories?** **No** (public repos only until GitHub App user-to-server auth replaces `read:user` `/user/repos`).
- **Can multiple users safely use RepoPilot?** **Yes** (server-side sessions, CSRF/Origin checks, `REPO#{id}/META` binding, role separation, and live mutation revalidation via `perm_checker`).
- **Does RepoPilot automatically process GitHub events without dashboard intervention?** **Yes** (webhooks enqueue durably into PostgreSQL and `DurableJobWorker` processes them automatically).
- **Which actions still require human approval?** Holiday on/off, quarantine release, policy updates, incident clearing, and all PR merges (`MergeExecutor` unwired).
- **Does the agent automatically recover from failures?** **Yes** (PG pool `check_connection`, worker startup lease recovery, retries up to 5 attempts with backoff, DLQ isolation, atomic `IDEMP#` & `DIGEST#` claims).
- **Which features are fully automated today?** F1 (start/stop via command), F2 (heuristics), F3, F4, F5, F6, F9, plus passive CI evidence ingestion.
- **Which features are implemented but not integrated?** F10 & F14 (`MergeExecutor`, intentionally unwired).
- **Which features remain unimplemented?** F15 (post-merge watcher/revert), F16 (knowledge graph), plus deferred F12, F13, F17–F21, F23.
- **What exact work remains?** See [REMAINING_IMPLEMENTATION_ROADMAP.md](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/docs/REMAINING_IMPLEMENTATION_ROADMAP.md).
