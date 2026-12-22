# RepoPilot — Existing Feature Audit (NO IMPLEMENTATION)

**Branch:** `free-deployment` (HEAD `2cdd4f2`, matches `origin/free-deployment` except local `2cdd4f2` unpushed — see note)
**AWS branch preserved:** `aws-deployment` (`3903bf9`) | **Stable base:** `main` (`8c721e5`)
**Production backend:** `https://repopilot-mff0.onrender.com` (Render free tier, Docker, FastAPI + in-process `DurableJobWorker`)
**Audit date:** 2026-12-22
**Mode:** Audit only — zero source files modified, zero commits/pushes/deploys.

---

## 1. Status Classification Key

- **IMPLEMENTED** — Functional implementation exists and is connected to the live `free-deployment` application runtime.
- **PARTIALLY IMPLEMENTED** — Some functionality exists and runs, but key pieces from README are missing.
- **IMPLEMENTED BUT NOT INTEGRATED** — Real code and tests exist, but NOT wired into `app/main.py` or `app/worker.py`.
- **DOCUMENTED ONLY** — Mentioned in README/docs without functional code.
- **MISSING** — No meaningful implementation found.
- **BLOCKED** — Code exists but cannot execute in production due to missing permissions, infra, or configuration.

---

## 2. Feature Matrix (README F1–F23)

| ID | Feature | Status | Key Source Files | API / Entry Point | Data / Storage | Worker / Webhook Integration | Frontend | Tests | Missing / Notes |
|---|---|---|---|---|---|---|---|---|---|
| **F1** | Holiday mode control | **IMPLEMENTED** | `functions/session_control/handler.py`, `core/ddb.py`, `app/worker.py` | `POST /webhooks/github` (`issue_comment.created`: `/holiday on/off/status`) | `kv_items`: `REPO#{id}/ACTIVE_SESSION`, `SESSION#{sid}`; Neon S3 config snapshot | **Live** (`app/worker.py` `_session_invoker`); idempotent + concurrent-safe (`13e3cdd`) | Mock only (`settings/page.tsx`) | Unit + live PR/issue verified (Jobs `6, 7, 8, 23, 24, 41, 45–50, 59–62`) | No live dashboard button or `holiday-mode.yml` repo fetch; no scheduled auto-end timer on free tier |
| **F2** | Input guardrails & trust tiers | **IMPLEMENTED** | `core/normalise.py`, `plugins/guards/heuristics.py`, `ml_classifier.py`, `bedrock_guardrails.py`, `pipeline.py`, `functions/event_processor/handler.py` | Called by `orchestrator.py` | `kv_items`: `ITEM#{repo}#PR#{num}/VERDICT#{id}` (canonical uppercase `PR`) | **Live** (heuristics + normalise + A4 editor trust attribution) | Mock only (`quarantine/page.tsx`) | Unit + security (P1/P1.1/P2) + live PR #3/#4 | `ml_classifier` and `bedrock_guardrails` not wired into `app/worker.py` (only `HeuristicsGuard` is active in production) |
| **F3** | Activity logging | **IMPLEMENTED** | `functions/event_processor/handler.py` (`log_activity`), `core/models.py` (`EventKind`) | Internal helper | `kv_items`: `SESSION#{sid}/EVT#{ulid}` | **Live** (all session/guard/classify/reply/CI events recorded) | Mock only (`activity/page.tsx`) | Unit + live PR #3/#4 | No REST API endpoint to serve activity events to dashboard |
| **F4** | Issue triage & duplicate detection | **IMPLEMENTED** | `agent/graph.py`, `agent/nodes/workflow_nodes.py`, `core/gemini_client.py` (`embed`) | Called via `agent_invoker` | `kv_items`: `REPO#{id}/EMB#ISSUE#{num}` (base64 float32 JSONB) | **Live** (verified on Job `47`: label `question` + `EMB#ISSUE#1` created) | Mock only (`issues/page.tsx`) | Unit + integration + live Job `47` | No knowledge-base file retrieval (`retrieve_knowledge` relies on minimal context without full repo index) |
| **F5** | PR classification | **IMPLEMENTED** | `plugins/classifiers/rule_based.py` | Called via `orchestrator.py` | `kv_items`: `REPO#{id}/ITEM#pr#{num}` | **Live** (verified on PR #3/#4: `docs (xs, risk=low)`) | Mock only (`pull-requests/page.tsx`) | Unit + M3 + live PR #3/#4 | Deterministic rules only; no architecture-aware classification (F17) |
| **F6** | PR summaries & risk flags | **IMPLEMENTED** | `agent/nodes/workflow_nodes.py` (`summarise_pr`, `flag_risks`), `core/gemini_client.py` | Called via `agent_invoker` + `CommentAction` | Activity log + GitHub PR comment | **Live** (verified on PR #4: exactly 3 comments for `opened`, `synchronize`, `reopened`) | Mock only | Unit + live PR #3/#4 | Works cleanly with `gemini-3.5-flash-lite` |
| **F7** | Welcome-back digest | **IMPLEMENTED BUT NOT INTEGRATED** | `functions/digest/handler.py` | AWS `lambda_handler` only | Reads `SESSION#{sid}/EVT#`, writes S3 `digests/{repo}/{sid}.md` | **NOT wired** into `app/main.py` or `app/worker.py` (no FastAPI endpoint or automatic `/holiday off` trigger) | None | Unit tests (`tests/integration/test_operational_gaps.py`) | Needs REST endpoint + trigger on `/holiday off` + optional GitHub issue posting |
| **F8** | Deterministic policy engine | **IMPLEMENTED** | `core/policy.py`, `core/config.py`, `core/pr_state.py` | Called by `orchestrator.py` & `merge_executor` | Config snapshot in Neon S3 | **Live** (evaluates policy & logs `deny: merge_policy.enabled is false`) | Mock only (`policies/page.tsx`) | Unit + Hypothesis property tests + live PR #3/#4 | No live policy editor API yet |
| **F9** | Output guardrails | **IMPLEMENTED** | `plugins/output_guards/comment_filter.py`, `action_validator.py`, `core/rate_limit.py` | Called by `action_executor` / `worker.py` | Atomic hourly counters (`counters` table) | **Live** (verified Job `47`: `reply_blocked: denied` on unsafe/uncited reply) | None | Unit + security (P1/P1.1/P2) + live Job `47` | None critical |
| **F10** | Docs PR auto-merge | **IMPLEMENTED BUT NOT INTEGRATED** | `functions/merge_executor/handler.py`, `plugins/actions/merge.py` | `execute_merge()` / AWS `lambda_handler` only | `ITEM#{repo}#PR#{num}` (`ACK#`, `VERDICT#`, `VERIFY#ci#`, `MERGE#LOCK`) | **NOT wired** into `app/worker.py`; `APP_PERMS` has `contents: read` only; `merge_policy.enabled=false` | Mock only | **79/79** M1–M4 + hardening (`2cdd4f2`) tests pass | Needs explicit worker wiring + `contents: write` + `merge_policy.enabled=true` |
| **F11** | Dashboard | **PARTIALLY IMPLEMENTED** (UI scaffold only) | `frontend/src/app/*`, `frontend/src/lib/api/client.ts`, `frontend/src/hooks/useRepoPilot.tsx` | **None** — `client.ts` throws `BackendNotConnectedError` in `live` mode | Mock in-memory state (`frontend/src/lib/mocks/data.ts`) | **Zero** connection to FastAPI / Neon | 7 pages exist (`/`, `/activity`, `/issues`, `/pull-requests`, `/quarantine`, `/policies`, `/settings`) — **100% mock data** | Next.js build/lint (no live API tests) | Needs auth, REST API in `app/main.py`, and real `fetch()` client |
| **F12** | Sandboxed CI re-run | **MISSING** | None (only `plugins/verifiers/ci_status.py` reads GitHub checks) | None | None | None | None | None | README specifies ECS Fargate sandbox; not implemented on AWS or free tier |
| **F13** | Generated tests | **MISSING** | None | None | None | None | None | None | Depends on sandbox (F12) |
| **F14** | Small-fix & medium PR merge | **IMPLEMENTED BUT NOT INTEGRATED** | Same as F10 (`core/policy.py` supports rules) | Same as F10 | Same as F10 | **NOT wired** | Mock only | Policy unit tests pass | Same blockers as F10 |
| **F15** | Post-merge watcher & revert PR | **MISSING** | Only `EventKind.POST_MERGE_FAILED` / `REVERT_OPENED` enums and `breaker_key()` exist | None | `REPO#{id}/BREAKER` reader exists in `merge_executor` | No watcher/revert handler exists | None | None | Needs implementation after F10 |
| **F16** | Repo knowledge graph | **MISSING** | None (`core/registry.py` reserves `"knowledge"` stage) | None | None | None | None | None | Not implemented |
| **F17** | Full architecture understanding | **DOCUMENTED ONLY** | None | None | None | None | None | None | Roadmap item |
| **F18** | Documentation generation | **DOCUMENTED ONLY** | None | None | None | None | None | None | Roadmap item |
| **F19** | Repository health score | **DOCUMENTED ONLY** | None | None | None | None | None | None | Roadmap item |
| **F20** | Contributor reputation & trust scores | **DOCUMENTED ONLY** | Only static `trust_tier_from_association()` exists | None | None | None | None | None | Roadmap item |
| **F21** | Multi-language sandbox, other forges | **DOCUMENTED ONLY** | None | None | None | None | None | None | Roadmap item |
| **F22** | Incident policy & email alerts | **PARTIALLY IMPLEMENTED** | `functions/incident_manager/handler.py`, `functions/event_processor/handler.py` (`get_active_incident_level`) | AWS `lambda_handler` (SNS/CloudWatch) | `REPO#{id}/INCIDENT#ACTIVE`, `INCIDENT#{id}` | **Reader live** in `orchestrator.py` & `merge_executor`; **writer NOT wired** into FastAPI/worker; no email sender on free tier | Mock only | Unit tests pass | Needs FastAPI admin/alert hook + Resend/SMTP/webhook email adapter |
| **F23** | Self-learning from maintainer feedback | **MISSING** | None | None | None | None | None | None | Roadmap item |

---

## 3. Additional README Specifications Status

| Area | Status | Evidence |
|---|---|---|
| Webhook intake, HMAC, dedupe | **IMPLEMENTED** | `app/main.py` (`POST /webhooks/github`), `functions/webhook_intake/handler.py`, `core/job_queue.py` (`enqueue_webhook_atomic`). Live verified. |
| Normalisation & trust tiers | **IMPLEMENTED** | `core/normalise.py`, `functions/event_processor/handler.py` (includes A4 editor trust isolation). Live verified. |
| Plugin interface & registry | **IMPLEMENTED** | `core/plugin_api.py`, `core/registry.py`, entry points in `pyproject.toml`. |
| PR lifecycle state machine | **IMPLEMENTED** | `core/pr_state.py`, `orchestrator.py` (A1 explicit action filter). Live verified on PR #4. |
| CI evidence ingestion (passive) | **IMPLEMENTED** | `app/main.py:134-141` (`13e3cdd`), `orchestrator.py:_handle_ci_event`. Live verified on PR #6 (Jobs `51–58`, `VERIFY#ci#...`). |
| Timers (`timer_handler`) | **IMPLEMENTED BUT NOT INTEGRATED** | `functions/timer_handler/handler.py` only validates AWS EventBridge payloads; no scheduler integration on free tier. |
| Dashboard API & Auth | **MISSING** | Zero `/api/*` routes in `app/main.py`; zero GitHub OAuth / JWT session middleware. |
| Multi-user authorization | **PARTIALLY IMPLEMENTED** | GitHub permission check (`admin`/`maintain`/`write`) enforced on `/holiday`, `/approve`, `/veto`, `/release`, and merge execution (`2cdd4f2`). No dashboard user auth yet. |
| Observability & health | **IMPLEMENTED** | Structured JSON logging (`core/logging.py`), correlation IDs, `GET /healthz`, `POST /internal/tick` (bearer-protected). |
| Cost controls / rate limits | **PARTIALLY IMPLEMENTED** | Atomic PostgreSQL hourly counters (`core/rate_limit.py`, `counters` table). No per-repo Gemini token/cost budget tracking. |
| Testing & CI/CD | **IMPLEMENTED** | **287 passed, 1 deselected** (`pytest -q`), Ruff clean (`108 files`), Mypy clean (`76 files`), GitHub Actions CI + `tests/e2e/` runner (`run_e2e.py`). |

---

## 4. Security Audit Summary

- **M1 (Persisted approval integrity):** **IMPLEMENTED** — strongly consistent `ACK#` query matching `facts.head_sha` + non-empty `user`; fabricated payload evidence rejected.
- **M2 (Trusted config & runtime state):** **IMPLEMENTED** — `merge_executor` loads `ACTIVE_SESSION`, `SESSION#`, S3 config snapshot, `INCIDENT#ACTIVE`, `BREAKER`, and atomic quota internally.
- **M3 (Trusted PR facts & CI evidence):** **IMPLEMENTED** — live GitHub PR/file/check-run/commit-status reconstruction, complete pagination, canonical `ITEM#{repo}#PR#{num}` guard verdicts (A3 + legacy lowercase fallback).
- **M4 (Authorization, locks & races):** **IMPLEMENTED** — owner-checked lock deletion, post-lock rechecks, delayed write-token minting, uncertain external outcome lock preservation.
- **Commit `2cdd4f2` (MergeExecutor pre-integration hardening):** **IMPLEMENTED & VERIFIED** — `_verify_approver_permissions()` re-verifies current write permission of persisted approvers using read-only `gh_read` before lock/write-token minting; cross-PR & cross-repo ACK isolation verified (`79/79` tests pass).
- **A1–A4 (Phase A):** **IMPLEMENTED & LIVE-VERIFIED** on PR #4 (`74dacdd`).
- **Remaining security gap:** Dashboard/API authentication (`GET/POST /api/*`) does not exist yet — must be built with GitHub OAuth + per-repo permission checks before exposing any backend data to the frontend.

---

## 5. Infrastructure Reality Check

| Component | Original README (AWS) | Current `free-deployment` | Live Status |
|---|---|---|---|
| Compute & Worker | 9 AWS Lambdas + API Gateway + SQS FIFO | Render free Docker Web Service (`uvicorn` + `DurableJobWorker`) | **Working live** (`116–321 ms` warm `/healthz`) |
| Database | DynamoDB | Neon PostgreSQL (`neondb`, PG 18.7, `db/schema.sql`) | **Working live** (`check_connection` enabled in `13e3cdd`) |
| Object Storage | AWS S3 | Neon Object Storage (S3-compatible via `boto3`) | **Working live** (`ap-southeast-1`) |
| LLM & Embeddings | Amazon Bedrock + Titan | Google Gemini (`gemini-3.5-flash-lite` + `gemini-embedding-2`) | **Working live** |
| GitHub App | Secrets Manager + Lambda JWT | Render env vars + `InstallationTokenProvider` | **Working live** (`contents: read` only) |
| Scheduling | EventBridge Scheduler | External cron calling `POST /internal/tick` | **Endpoint live** (external cron setup optional) |
| Frontend | Amplify + Express Lambda + MongoDB | Next.js in `frontend/` (currently **100% mock mode**) | **UI exists, API disconnected** |
| Sandbox | ECS Fargate | None | **Not implemented** |
| Email Alerts | SNS / SES | None | **Not implemented** |
