# RepoPilot — Complete Feature Status Matrix (F1–F23)

**Branch:** `free-deployment` (base `2cdd4f2`)  
**Date:** 2026-12-22  
**Mode:** Strictly read-only audit grounded in actual source files, tests, and runtime wiring.

## Classification Key
- **VERIFIED_AUTOMATED** — Implemented, wired into live runtime, runs automatically on events, and verified in live production tests.
- **AUTOMATED_NOT_VERIFIED** — Implemented, wired, runs automatically, not yet verified end-to-end in production.
- **INTEGRATED_NOT_AUTOMATED** — Wired into runtime/API, requires explicit manual action/command/dashboard click (no automatic trigger).
- **IMPLEMENTED_NOT_INTEGRATED** — Real code & unit tests exist, NOT wired into `app/main.py` or `app/worker.py`.
- **PARTIALLY_IMPLEMENTED** — Working core exists, key README scope missing.
- **NOT_IMPLEMENTED** — No functional implementation.
- **DEFERRED** — Intentionally deferred roadmap item requiring separate architecture/infra.

---

## Matrix (F1–F23)

| ID | Feature | Source Files | Backend Status | Agent Integration | Frontend | Trigger | Classification | Tests / Evidence | Runtime Dependencies & Limitations |
|---|---|---|---|---|---|---|---|---|---|
| **F1** | Holiday mode control | `functions/session_control/handler.py`, `app/api.py`, `app/worker.py` | Complete | Live (`_session_invoker` & `/api/repos/{id}/session`) | Live (`settings/page.tsx`) | `/holiday on/off/status` or Dashboard | **VERIFIED_AUTOMATED** | Unit + live Jobs `6,7,8,23,24,41,45–50,59–62` + `test_dashboard_api.py` | No scheduled auto-end timer on free tier; live dashboard UI not yet deployed |
| **F2** | Input guardrails & trust tiers | `core/normalise.py`, `plugins/guards/heuristics.py`, `pipeline.py`, `functions/event_processor/handler.py` | Complete (heuristics active) | Live (`orchestrator.py`) | Live (`quarantine/page.tsx`) | Webhook event | **VERIFIED_AUTOMATED** | P1/P1.1/P2 + A4 + live PR #3/#4 | `ml_classifier` and `bedrock_guardrails` not wired in `app/worker.py` |
| **F3** | Activity logging | `functions/event_processor/handler.py`, `core/models.py`, `app/api.py` | Complete | Live | Live (`activity/page.tsx`, `page.tsx`) | All processed events | **VERIFIED_AUTOMATED** | Unit + live PR #3/#4 + `test_dashboard_api.py` | KV prefix scan slices in Python (`L-5`) |
| **F4** | Issue triage & duplicate detection | `agent/graph.py`, `agent/nodes/workflow_nodes.py`, `core/gemini_client.py` | Complete | Live (`_agent_invoker`) | Live (`issues/page.tsx`) | `issues` webhook | **VERIFIED_AUTOMATED** | Unit + live Job `47` (label `question` + `EMB#ISSUE#1`) | No full repo knowledge-base RAG index (F16) |
| **F5** | PR classification | `plugins/classifiers/rule_based.py` | Complete (rule-based) | Live (`orchestrator.py`) | Live (`pull-requests/page.tsx`) | PR webhook (`opened`/`synchronize`/`reopened`/`ready_for_review`) | **VERIFIED_AUTOMATED** | Unit + M3 + live PR #3/#4 | Deterministic rules only |
| **F6** | PR summaries & risk flags | `agent/nodes/workflow_nodes.py`, `core/gemini_client.py` | Complete | Live (`_agent_invoker` + `CommentAction`) | Live (`pull-requests/page.tsx`) | PR webhook | **VERIFIED_AUTOMATED** | Unit + live PR #4 (3 comments, zero dupes) | Requires Gemini API (`gemini-3.5-flash-lite`) |
| **F7** | Welcome-back digest | `functions/digest/handler.py`, `functions/session_control/handler.py`, `app/api.py` | Complete | Wired on `/holiday off` & session stop (atomic claim) | No dedicated digest page (API exists) | `/holiday off`, dashboard stop, `POST /digests/{sid}` | **AUTOMATED_NOT_VERIFIED** | Unit + `test_dashboard_api.py` (atomic claim recovery) | Not yet live-verified post-wiring; no automatic GitHub issue posting or email delivery |
| **F8** | Deterministic policy engine | `core/policy.py`, `core/config.py`, `core/pr_state.py`, `app/api.py` | Complete | Live in `orchestrator.py` (uses default `Config` in `worker.py:181`) | Live (`policies/page.tsx`) | Event processing + dashboard PUT | **PARTIALLY_IMPLEMENTED** | Unit + Hypothesis + live PR #3/#4 | **`app/worker.py:181` hardcodes default `Config` instead of loading `POLICY#CURRENT` / session snapshot** |
| **F9** | Output guardrails | `plugins/output_guards/comment_filter.py`, `action_validator.py`, `core/rate_limit.py` | Complete | Live (`_action_invoker`) | N/A (policy panel) | Before every GitHub write | **VERIFIED_AUTOMATED** | Unit + P1/P1.1/P2 + live Job `47` | None critical |
| **F10** | Docs PR auto-merge | `functions/merge_executor/handler.py`, `plugins/actions/merge.py` | Complete & hardened (M1–M4 + `2cdd4f2`) | **NOT wired** into `app/worker.py` | Status indicator only (`mergeExecutionEnabled: false`) | None in production | **IMPLEMENTED_NOT_INTEGRATED** | **79/79** M1–M4 + hardening tests | Intentionally unwired; GitHub App has `contents: read` only |
| **F11** | Dashboard | `frontend/src/app/*`, `app/api.py`, `app/auth.py` | Complete locally (all 7 pages live-wired) | Connected to `/api/*` | All 7 pages exist & build cleanly | User browser | **PARTIALLY_IMPLEMENTED** | `tsc`, `eslint`, `next build` + `test_dashboard_api.py` | Not yet deployed/live-tested on Vercel↔Render; private repo discovery gap (**F-1**) |
| **F12** | Sandboxed CI re-run | `core/intelligence/sandbox.py`, `app/intelligence_api.py` | App-level restrictions only; `SANDBOX_EXECUTION_ENABLED` defaults to `false` (Python `syntax` only) | Live via `/intelligence/sandbox-runs` | Live (`/intelligence`) | Admin API / UI | **PARTIALLY IMPLEMENTED** | `test_milestone3_intelligence.py` | **NOT OS-isolated**; non-syntax execution requires explicit opt-in & external isolated runner in prod |
| **F13** | Generated tests | `core/intelligence/test_gen.py`, `app/intelligence_api.py` | Syntax validation (`ast.parse`/`py_compile`), non-overwrite `rp_generated_*`; execution gated by F12 | Live via `/intelligence/generated-tests` | Live (`/intelligence`) | Write API / UI | **PARTIALLY IMPLEMENTED** | `test_milestone3_intelligence.py` | Does not execute tests against repo code unless `SANDBOX_EXECUTION_ENABLED=true` |
| **F14** | Small-fix & medium PR merge | Same as F10 | Complete & hardened | **NOT wired** (disabled-by-default gate) | Status indicator only | None | **IMPLEMENTED, INTEGRATION PENDING** | Policy + M1–M4 tests | Requires explicit `contents: write` approval |
| **F15** | Post-merge watcher & revert PR | `core/intelligence/post_merge.py`, `app/intelligence_api.py` | Complete (correlation, dedup, approval-gated proposals, never auto-merges) | Live via `/intelligence/post-merge` | Live (`/intelligence`) | Write API `/evaluate` | **IMPLEMENTED AND VERIFIED** | `test_milestone3_intelligence.py` | Automatic webhook trigger awaits live merge-execution enablement |
| **F16** | Repo knowledge graph | `core/intelligence/knowledge.py`, `app/intelligence_api.py` | Complete (Python AST + JS/TS/Go/Rust imports, incremental update/rename/delete) | Live via `/intelligence/scan` & `/architecture` | Live (`/intelligence`) | Write API `/scan` | **IMPLEMENTED AND VERIFIED** | `test_milestone3_intelligence.py` | Uses PostgreSQL/store; no costly Neo4j required |
| **F17** | Full architecture understanding | `core/intelligence/knowledge.py`, `app/intelligence_api.py` | Complete (DFS cycles, coupling hotspots, BFS change impact) | Live via `/intelligence/architecture` | Live (`/intelligence`) | Write API `/scan` | **IMPLEMENTED AND VERIFIED** | `test_milestone3_intelligence.py` | AST-grounded on scanned files |
| **F18** | Documentation generation | `core/intelligence/docs_intel.py`, `app/intelligence_api.py` | Complete (undocumented public Python symbols, exact `path:line`) | Live via `/intelligence/docs` | Live (`/intelligence`) | Write API `/scan` | **IMPLEMENTED AND VERIFIED** | `test_milestone3_intelligence.py` | Reviewable proposals only; never silently overwrites docs |
| **F19** | Repository health score | `core/intelligence/health.py`, `app/intelligence_api.py` | Complete (formula-backed ratios, warnings, snapshot history) | Live via `/intelligence/health` | Live (`/intelligence`) | Write API `/scan` | **IMPLEMENTED AND VERIFIED** | `test_milestone3_intelligence.py` | No arbitrary magic scores |
| **F20** | Contributor reputation & trust scores | `core/intelligence/health.py`, `app/intelligence_api.py` | Complete (neutral, alphabetical, non-ranking collaboration context) | Live via `/intelligence/contributors` | Live (`/intelligence`) | Read API | **IMPLEMENTED AND VERIFIED** | `test_milestone3_intelligence.py` | Intentionally avoids employee performance rankings |
| **F21** | Multi-language sandbox, other forges | `core/intelligence/sandbox.py`, `app/intelligence_api.py` | Complete for 5 languages + `GitForgeAdapter` protocol | Live via `/intelligence/languages` | Live (`/intelligence`) | Read/Scan API | **PARTIALLY IMPLEMENTED** | `test_milestone3_intelligence.py` | GitHub live-verified; GitLab/Bitbucket are adapter interfaces only |
| **F22** | Incident policy & email alerts | `functions/incident_manager/handler.py`, `core/notifications.py`, `app/api.py` | Reader + API writer + HTTPS webhook alerts live | Live in `orchestrator.py`, `worker.py`, `api.py` | Live (`/settings`) | Manual POST + DLQ | **IMPLEMENTED AND VERIFIED** | `test_operational_automation.py` | Email/push provider not configured (HTTPS webhook active) |
| **F23** | Self-learning from maintainer feedback | `core/intelligence/feedback.py`, `app/intelligence_api.py` | Complete (advisory-only signal recording & aggregation) | Live via `/intelligence/feedback` | Live (`/intelligence`) | Write API | **IMPLEMENTED AND VERIFIED** | `test_milestone3_intelligence.py` | Never auto-relaxes hard-floor safety policies |

---

## Percentage Summary & Calculation Methodology

Total features audited: **23** (`F1`–`F23`).

- **Implemented (code exists in backend/frontend):** `VERIFIED_AUTOMATED` (6: F1, F2, F3, F4, F5, F6, F9 → **7**) + `AUTOMATED_NOT_VERIFIED` (1: F7) + `PARTIALLY_IMPLEMENTED` (3: F8, F11, F22) + `IMPLEMENTED_NOT_INTEGRATED` (2: F10, F14) = **13 / 23 = 56.5%**
  - *(Excluding the 7 intentionally `DEFERRED` long-term roadmap items F12, F13, F17–F21, F23 — wait, 8 deferred: F12, F13, F17, F18, F19, F20, F21, F23 → 15 active-scope features: **13 / 15 = 86.7%** implemented.)*
- **Integrated into live runtime (`app/main.py` / `app/worker.py`):** F1, F2, F3, F4, F5, F6, F7, F8, F9, F11, F22 = **11 / 23 = 47.8%** (or **11 / 15 = 73.3%** of non-deferred features).
- **Verified Automated in live production (`VERIFIED_AUTOMATED`):** F1, F2, F3, F4, F5, F6, F9 = **7 / 23 = 30.4%** (or **7 / 15 = 46.7%** of non-deferred features).

*(Note: `F7`, `F11`, `F22` have local tests passing but are not yet live-verified in production after the latest sprint.)*
