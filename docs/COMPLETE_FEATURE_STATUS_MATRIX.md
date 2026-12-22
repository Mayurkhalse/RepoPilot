# RepoPilot — Complete Feature Status Matrix (F1–F23)

**Authoritative location:** `docs/COMPLETE_FEATURE_STATUS_MATRIX.md` (no root copy exists).
**Branch:** `free-deployment`
**Baseline commit:** `af3f4896eab5b4117a42eec5370d0754a720ee21` + uncommitted Final v1.0 Remediation Sprint
**Date:** 2026-12-22

## Status Key
- **Live-verified** — Implemented, wired, and verified against live production services.
- **Implemented & locally tested** — Implemented, wired into real runtime paths, and verified with automated local tests (not yet live-verified in production after latest changes).
- **Implemented but disabled** — Complete & hardened code exists behind a default-`false` safety gate.
- **Implemented awaiting external config** — Wired into runtime behind a default-`false` flag awaiting optional provider credentials/permissions.
- **Partially implemented** — Core works locally; notable scope remains gated or incomplete.
- **Interface-only** — Protocol/interface exists without live external adapter verification.
- **Infrastructure-blocked** — Requires external runner/OS capabilities not available on the current host or GitHub-hosted runner.

---

| # | Feature | Primary Implementation | Runtime Wiring | Classification | Notes / Limitations |
|---|---|---|---|---|---|
| **F1** | Holiday mode control | `functions/session_control/handler.py`, `app/api.py`, `app/worker.py` | Live (`/holiday` + Dashboard) | **Live-verified** | Optional scheduled auto-end timer requires GitHub Actions secrets (`RENDER_BACKEND_URL`, `INTERNAL_TICK_SECRET`). |
| **F2** | Input guardrail & trust tiers | `core/normalise.py`, `plugins/guards/heuristics.py`, `functions/event_processor/orchestrator.py` | Live | **Live-verified** | Heuristics layer active; ML/Bedrock layers optional. |
| **F3** | Activity logging | `functions/event_processor/handler.py`, `app/api.py` | Live | **Live-verified** | Bounded pagination implemented. |
| **F4** | Issue triage & duplicates | `agent/graph.py`, `agent/nodes/workflow_nodes.py`, `core/gemini_client.py` | Live | **Live-verified** | Powered by Gemini (`gemini-3.5-flash-lite` / `gemini-embedding-2`). |
| **F5** | PR classification | `plugins/classifiers/rule_based.py` | Live | **Live-verified** | Deterministic rules. |
| **F6** | PR summary & risk flags | `agent/nodes/workflow_nodes.py`, `core/gemini_client.py` | Live | **Live-verified** | Requires Gemini API key. |
| **F7** | Welcome-back digest | `functions/digest/handler.py`, `core/digest_delivery.py`, `core/email_provider.py`, `app/api.py`, `app/worker.py`, `functions/session_control/handler.py` | Wired into `/holiday off`, `stop_session`, and `POST /digests/{sid}` | **Implemented awaiting external config** | Atomic state machine (`pending`/`in_progress`/`delivered`/`retryable_failed`/`permanent_failed`), CAS lease recovery, `Idempotency-Key`, and GH issue marker reconciliation implemented & locally tested. `DIGEST_GITHUB_ISSUE_ENABLED=false`, `EMAIL_NOTIFICATIONS_ENABLED=false`. GH issue posting requires `issues:write`. |
| **F8** | Policy engine | `core/policy.py`, `core/config.py`, `app/worker.py` | Live (`_load_repo_config` reads session snapshot / `POLICY#CURRENT` / default) | **Live-verified** | Repo-isolated validated `Config`. |
| **F9** | Output guardrail | `plugins/output_guards/*`, `core/rate_limit.py` | Live | **Live-verified** | Enforced before every GitHub write. |
| **F10** | Docs-PR auto-merge | `functions/merge_executor/handler.py`, `core/merge_executor.py`, `app/worker.py` | Behind `MERGE_EXECUTOR_ENABLED=false` | **Implemented but disabled** | No `contents:write` on GitHub App; auto-merge remains disabled. |
| **F11** | Dashboard | `frontend/src/app/*`, `frontend/src/app/login/page.tsx`, `frontend/src/hooks/useRepoPilot.tsx`, `frontend/src/lib/api/client.ts` | Live Vercel ↔ Render (new `/login` & global 401 redirect local-only) | **Implemented & locally tested** | Standalone `/login`, `sanitizeNextPath()`, and concurrent-safe 401 redirect to `/login?expired=1&next=...` added locally; not yet deployed/live-verified on Vercel; Playwright not installed. |
| **F12** | Sandbox CI re-run | `core/intelligence/sandbox.py`, `app/intelligence_api.py` | Behind `SANDBOX_EXECUTION_ENABLED=false` | **Infrastructure-blocked** | Python syntax-only checks work; kernel tests skipped on Windows & GitHub-hosted Ubuntu 26.04 (`cgroup_v2_not_delegated`). |
| **F13** | Generated tests | `core/intelligence/test_gen.py`, `app/intelligence_api.py` | Live API/UI (execution gated by F12) | **Partially implemented** | Syntax validation works; execution against untrusted repo code gated on F12. |
| **F14** | Small-fix & medium PR merge | Same as F10 | Behind `MERGE_EXECUTOR_ENABLED=false` | **Implemented but disabled** | Dual-control `MERGE_EXECUTOR_REQUIRE_DISTINCT_APPROVER=true`. |
| **F15** | Post-merge watcher & revert PR | `core/intelligence/post_merge.py`, `app/main.py`, `app/intelligence_api.py` | Wired into webhook handler (both orderings) | **Implemented & locally tested** | Out-of-order CI failure backfill & merge-first correlation tested across duplicates, unrelated repos, and non-failure conclusions; awaiting live merge test. |
| **F16** | Repo knowledge graph | `core/intelligence/knowledge.py`, `app/intelligence_api.py` | Live | **Live-verified** | Bounded read-only snapshot + completeness metadata (Job #63 scanned `1/1` files in `repopilot-test`). |
| **F17** | Architecture understanding | `core/intelligence/knowledge.py`, `app/intelligence_api.py` | Live | **Live-verified** | Zero-coupling hotspot exclusion fixed & verified. |
| **F18** | Documentation generation | `core/intelligence/docs_intel.py`, `app/intelligence_api.py` | Live read/proposal API | **Partially implemented** | Reviewable proposals with `path:line`; draft PR creation gated on MergeExecutor. |
| **F19** | Repository health score | `core/intelligence/health.py`, `app/intelligence_api.py` | Live | **Live-verified** | Formula-backed ratios and warnings. |
| **F20** | Contributor context | `core/intelligence/health.py`, `app/intelligence_api.py` | Live | **Live-verified** | Neutral, alphabetical, non-ranking collaboration context. |
| **F21** | Multi-language sandbox, other forges | `core/intelligence/sandbox.py`, `app/intelligence_api.py` | Live (GitHub only) | **Interface-only** | GitLab/Bitbucket are adapter interfaces only. |
| **F22** | Incident policy & alerts | `functions/incident_manager/handler.py`, `core/notifications.py`, `core/email_provider.py`, `app/container.py` | HTTPS webhook active; optional email wired via shared `EmailProvider` | **Implemented awaiting external config** | Respects existing dedup & notification rules; `EMAIL_NOTIFICATIONS_ENABLED=false` by default. |
| **F23** | Self-learning from feedback | `core/intelligence/feedback.py`, `app/intelligence_api.py` | Live API | **Implemented & locally tested** | Durable suggestions (`INTEL#SUGGEST#`), bounded repo-wide aggregation window, `GET /suggestions`, `GET /suggestions/{id}`, `POST .../approve`, `POST .../reject`, immutable audit trail (`INTEL#SUGGEST_AUDIT#`). Always `advisory_only` & `autoApplyAllowed=false`; never modifies policies. |
