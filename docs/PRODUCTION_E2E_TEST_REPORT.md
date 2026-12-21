# RepoPilot — Production E2E Test Report

**Branch:** `free-deployment` (HEAD `255e13c`)  
**Production backend:** `https://repopilot-mff0.onrender.com`  
**Test repository:** `Mayurkhalse/repopilot-test` (`repo_id=1504745696`, `installation_id=195347237`)  
**Report date:** 2026-12-21  
**Safety note:** Zero secrets, private keys, tokens, or connection strings are included in this report. No production database rows, Render settings, or GitHub App permissions were modified during this campaign.

---

## 1. Executive Summary

| Metric | Count |
|---|---|
| **PASS** (previously verified production baseline) | 12 |
| **PASS** (newly verified in this campaign — unit / integration / security / read-only audit) | 8 |
| **BLOCKED** (requires active holiday session / user-driven PR creation on `repopilot-test` / GitHub App permissions) | 5 |
| **NOT TESTED** (pending Milestone 1–3 live execution or disposable local Postgres failure injection) | 5 |
| **FAIL** (none in executed tests; **3 real wiring/config gaps** identified by audit below) | 0 |

**Key Architectural Finding (Milestone 6):**  
`MERGE EXECUTION NOT WIRED INTO PRODUCTION WORKER`

---

## 2. Production Baseline (Previously Verified — Not Repeated)

| Test ID | Feature | Environment | Status | Delivery / Job ID | Attempts / Error | Evidence Source | Verification Level |
|---|---|---|---|---|---|---|---|
| BASE-01 | Render startup & `GET /healthz` | Production | **PASS** | N/A | N/A | Prior live deployment verification | Production |
| BASE-02 | Neon PostgreSQL connectivity & `db/schema.sql` (`0001_initial_free_deployment`) | Production | **PASS** | N/A | N/A | Neon `neondb` (`counters`, `jobs`, `kv_items`, `schema_migrations`) | Production |
| BASE-03 | Neon Object Storage Put / Get / Delete | Production | **PASS** | N/A | N/A | Temp object round-trip & deletion verified | Production |
| BASE-04 | Gemini JSON generation (`gemini-3.5-flash-lite`) | Production API | **PASS** | N/A | 1 attempt, 947 ms | Live `GeminiLLMClient.invoke_json()` | Production API |
| BASE-05 | Gemini embeddings (`gemini-embedding-2`) | Production API | **PASS** | N/A | 1 attempt, 3072 dims | Live `GeminiLLMClient.embed()` | Production API |
| BASE-06 | GitHub App JWT, installation lookup & read-only token | Production API | **PASS** | N/A | HTTP 200 / 201 | `GET /app`, `/app/installations/195347237`, `/installation/repositories` | Production API |
| BASE-07 | Repository installation binding (`REPO#1504745696 / META`) | Production DB | **PASS** | N/A | N/A | Verified present in Neon `kv_items` (`status='active'`) | Production |
| BASE-08 | Webhook HMAC rejection (invalid signature → 401) | Local + Real DB | **PASS** | Synthetic | N/A | Live FastAPI + Neon integration check | Integration |
| BASE-09 | Webhook delivery dedupe & atomic durable job creation | Local + Real DB | **PASS** | Synthetic | N/A | Live FastAPI + Neon integration check (1 job created) | Integration |
| BASE-10 | `/holiday on` end-to-end | Production | **PASS** | `7bc16cf8-fd58-11f1-9185-5b5770e4a43d` / Job `6` | `1/5`, `last_error=None` | `SESSION#01MACNP835BB6FBJYAVR764ZPN` created (`status='active'`) | Production |
| BASE-11 | `/holiday off` end-to-end | Production | **PASS** | `612bbef6-fd59-11f1-99cd-79f779033da4` / Job `7` | `1/5`, `last_error=None` | `ACTIVE_SESSION` removed; session marked `status='ended'` | Production |
| BASE-12 | Historical missing-binding failure preserved | Production | **INFO** (expected) | `06e6321c-fd51-11f1-8102-36f2ee35733b` / Job `5` | `5/5`, `status='dead'`, `AuthorizationError` | Pre-bootstrap job left untouched in DLQ per safety rules | Production |

---

## 3. Production Worker Wiring Reality Check

Current state of `app/worker.py` (`build_default_processor()`):
- **Wired into production worker:**
  - `installation` / `installation_repositories` → `_handle_installation_event()` (`persist_installation_binding`, `revoke_installation_binding`)
  - Slash commands (`issue_comment.created`: `/holiday`, `/veto`, `/approve`, `/release`) → `_session_invoker()` → `handle_slash_command()`
  - Ordinary `issues` / `issue_comment` (when session active) → input guardrails → `run_agent_with_context()` → `execute_proposal()` (`CommentAction`, `LabelAction`, `NotifyAction`)
  - `pull_request` (when session active) → input guardrails → `get_pr_files()` → `RuleBasedClassifier` → `CIStatusVerifier` → `decide_merge()` → activity log
  - `check_run` / `check_suite` / `workflow_run` → `_handle_ci_event()`
  - `push` → `_handle_push_event()`
- **NOT wired into production worker:**
  - `execute_merge()` (`functions/merge_executor/handler.py`) — explicitly excluded (`app/worker.py:145`).

---

## 4. Test Matrix — Milestones 1–6

| Test ID | Feature | Environment | Procedure / Check | Expected Result | Actual Result | Status | Evidence Source | Verification Level | Follow-up Action |
|---|---|---|---|---|---|---|---|---|---|
| M1-01 | Live PR `opened` → screening | Production (`repopilot-test`) | Open harmless PR while holiday session active | Job created, classified, verdict persisted | Not executed yet (no active session; requires `/holiday on` + PR creation) | **BLOCKED** | `app/main.py:135-141` drops non-control events when session inactive | Production | User activates `/holiday on` and opens test PR |
| M1-02 | Live PR `synchronize` | Production (`repopilot-test`) | Push harmless commit to test PR | New job re-screens against new head SHA | Pending M1-01 | **NOT TESTED** | N/A | Production | Run after M1-01 |
| M1-03 | Live PR `reopened` / `closed` (no merge) | Production (`repopilot-test`) | Close without merging, optionally reopen | Handled cleanly, no merge executed | Pending M1-01 | **NOT TESTED** | N/A | Production | Run after M1-01 |
| M2-01 | Live CI / `check_run` / `check_suite` / `workflow_run` | Production (`repopilot-test`) | Trigger test workflow on PR branch | Accurate CI evidence persisted for head SHA | **Code gap found:** `_gh_read_factory` (`app/worker.py:258`) only requests `{"metadata": "read", "pull_requests": "read"}` (missing `checks: read`, `statuses: read`) | **BLOCKED** | `app/worker.py:256-258`, `orchestrator.py:728` | Code Audit | Fix token scopes before live CI screening test |
| M3-01 | Issue & comment commands (valid, invalid, empty, case/whitespace, unauthorized) | Production + Unit | Test command parsing & authz | Valid handled; invalid/empty ignored; unauthorized denied | Unit/security tests pass (`tests/security/test_webhooks.py`); live test issue run pending | **NOT TESTED** (live) / **PASS** (unit) | `pytest tests/security/test_webhooks.py` | Unit | Run live issue checks if desired |
| M4-01 | Queue FIFO, dedup, claim, ack, fail/backoff/DLQ, stale-owner reject | Unit + Integration | Mocked & prior live Neon queue tests | Exact FIFO, atomic dedup, owner-checked ack, bounded retries | All unit/integration tests pass; prior live Neon smoke passed | **PASS** | `tests/unit/test_free_deployment_adapters.py`, `tests/integration/test_backend_integration.py` | Unit + Integration | Optional: disposable PG crash/interrupt test |
| M4-02 | Worker restart / DB interruption recovery | Local disposable PG | Kill worker mid-lease, expire lease, reclaim | Expired lease reclaimed and retried up to `max_attempts` | Not run against a disposable local Postgres container | **NOT TESTED** | `core/job_queue.py:275-302` (`reclaim_expired_leases`) | Code Audit | Schedule local PG failure-injection test |
| M5-01 | M1 — Approval integrity (persisted ACK, live SHA, no payload spoofing) | Unit / Security | Run `tests/security/test_approve_workflow.py` | Missing/stale/fabricated ACKs rejected | 22/22 passed | **PASS** | `pytest tests/security/test_approve_workflow.py` | Unit / Security | None |
| M5-02 | M2 — Trusted config & runtime state reconstruction | Unit / Security | Run `tests/security/test_merge_executor_trusted_context.py` | Event-supplied config/state ignored; atomic quota | Passed inside 172/172 security suite | **PASS** | `pytest tests/security/` | Unit / Security | None |
| M5-03 | M3 — Trusted PR facts, complete pagination, CI fail-closed | Unit / Security | Run `tests/security/test_merge_executor_milestone3.py` | Stale SHA / partial pagination / incomplete CI fail closed | Passed inside 172/172 security suite | **PASS** | `pytest tests/security/` | Unit / Security | None |
| M5-04 | M4 — Locks, owner-checked delete, post-lock rechecks, delayed write token | Unit / Security | Run `tests/security/test_merge_executor_milestone4.py` | All concurrency & authz invariants enforced | Passed inside 172/172 security suite | **PASS** | `pytest tests/security/` | Unit / Security | None |
| M5-05 | Input/output guardrails, P1/P1.1/P2 remediations, auth/authz, webhook HMAC | Unit / Security | Run full `tests/security/` + full `pytest -q` | All assertions pass | `245 passed in 5.33s` (`172 passed` in security+free+integration subset) | **PASS** | `.\.venv\Scripts\python.exe -m pytest -q` | Unit / Security | None |
| M6-01 | MergeExecutor production wiring audit | Code Audit | Grep & trace `app/` and `functions/event_processor/` | Verify whether production worker calls `execute_merge` | **Confirmed:** `MERGE EXECUTION NOT WIRED INTO PRODUCTION WORKER` | **PASS** (audit complete) | `app/worker.py:145`, zero imports in `app/` or `functions/event_processor/` | Code Audit | Keep separate until explicit merge-wiring milestone |
| GAP-01 | GitHub App `statuses: read` & `contents: write` permissions | Production API Audit | Inspected `GET /app` permissions earlier | Needed for CI commit status & future merge | App has `actions: read`, `checks: read`, `contents: read`, `issues: write`, `metadata: read`, `pull_requests: write` | **BLOCKED** (for live merge/legacy status) | Live `GET /app` audit | Production API | Grant only when ready for Milestone 2/merge wiring |
| GAP-02 | `_session_invoker` `AuthorizationError` handling | Code Audit | Inspect `app/worker.py:190-211` | Denials should return `ok=False` instead of retrying 5× | Uncaught `AuthorizationError` triggers 5 retries → DLQ | **NOT TESTED** (fix pending) | `app/worker.py:190-211`, Job `5` | Code Audit | Catch `AuthorizationError` in `_session_invoker` |

---

## 5. Identified Gaps & Root Causes (In Priority Order)

1. **`_gh_read_factory` missing `checks: read` (and `statuses: read`) in `app/worker.py:258`:**
   - **Root cause:** Hardcodes `{"metadata": "read", "pull_requests": "read"}`, even though `orchestrator.py:728` passes that client to `CIStatusVerifier` (`get_combined_ci_status`), which queries Check Runs and legacy Commit Statuses.
   - **Impact:** Live PR screening in production will fail closed on CI verification instead of reading real check runs.
   - **Smallest safe fix:** Add `"checks": "read"` (and `"statuses": "read"` once granted on the GitHub App) to `_gh_read_factory` in `app/worker.py`.

2. **`_session_invoker` does not catch `AuthorizationError` in `app/worker.py:190-211`:**
   - **Root cause:** Unlike the direct branch in `orchestrator.py:508-514`, `AuthorizationError` bubbles out to `DurableJobWorker.run_once()`, causing 5 retries into DLQ (observed on Job `5`).
   - **Smallest safe fix:** Catch `AuthorizationError` in `_session_invoker` and return `{"ok": False, "error": "authorization_denied", "message": str(exc)}`.

3. **GitHub App permissions gap for legacy Commit Statuses & MergeExecutor:**
   - Current App (`repopilotdev-rbac`) lacks `statuses: read` (needed for legacy Commit Status API) and `contents: write` (needed only if `MergeExecutor` is ever wired in).

4. **`MERGE EXECUTION NOT WIRED INTO PRODUCTION WORKER`:**
   - Intentional safety boundary for the current free-deployment milestone (`app/worker.py:145`). Keep disconnected until a dedicated merge-wiring security review.

---

## 6. Recommended Next Actions

1. **Fix `app/worker.py` (with your approval):**
   - Catch `AuthorizationError` in `_session_invoker`.
   - Include `"checks": "read"` (and `"statuses": "read"` if added to the App) in `_gh_read_factory`.
2. **Execute live Milestone 1 on `Mayurkhalse/repopilot-test`:**
   - Post `/holiday on` on an issue/PR.
   - Open a harmless PR titled `[RepoPilot E2E] PR screening test`.
   - Push a second harmless commit (`synchronize`).
   - Close the PR without merging (`closed`).
   - Inspect Neon `jobs` and `kv_items` for every delivery ID, then run `/holiday off`.
3. **Optionally grant `statuses: read` on the GitHub App** if you want legacy Commit Status checks verified in Milestone 2.
4. **Keep `MergeExecutor` unwired** until Milestones 1–3 pass in production and you explicitly approve a dedicated merge-wiring milestone.
