# RepoPilot — Production E2E Test Report

**Branch:** `free-deployment` (HEAD `6eba42a` + uncommitted Phase A fixes & E2E tests)
**Production backend:** `https://repopilot-mff0.onrender.com`
**Test repository:** `Mayurkhalse/repopilot-test` (`repo_id=1504745696`, `installation_id=195347237`)
**Report updated:** 2026-12-21
**Safety note:** Zero secrets, private keys, tokens, or connection strings appear in this report. No production database rows, Render settings, or GitHub App permissions were modified. No PR was merged.

---

## 1. Executive Summary

| Status | Count | Notes |
|---|---|---|
| **PASS** (historical production baseline + Milestone 1) | 19 | Infra, GitHub App, Holiday lifecycle, PR #3 (`opened`, `synchronize`, `closed` — 15/15 jobs `done` on attempt `1/5`), Session deactivation (`job_id=23`) |
| **PASS** (newly verified — Phase A fixes, E2E automation, M1–M4 security, read-only live smoke) | 10 | `266 passed, 1 deselected` in default pytest + `1 passed` in `-m live` smoke |
| **FAIL** | 0 | All executed tests pass |
| **BLOCKED** | 2 | Live deployment of Phase A fixes (needs user approval to commit/push); legacy `MergeExecutor` production wiring (intentionally disabled) |
| **NOT TESTED** | 3 | Disposable local Postgres crash/restart fault injection; live CI workflow failure/pending checks on `repopilot-test`; live `repopilot-test` verification of Phase A fixes after deploy |

**Merge Execution Verdict (Phase K):**
`MERGE EXECUTION NOT WIRED INTO PRODUCTION WORKER`

---

## 2. Historical Production Baseline (Previously Verified — Not Re-run)

| Test ID | Feature | Delivery / Job ID | Status | Attempts / Error | Evidence |
|---|---|---|---|---|---|
| BASE-01 | Render startup & `GET /healthz` | N/A | **PASS** | N/A | `{"status":"ok","db":"ok","worker_running":true,"env":"production"}` |
| BASE-02 | Neon PostgreSQL connectivity & `db/schema.sql` (`0001_initial_free_deployment`) | N/A | **PASS** | N/A | `counters`, `jobs`, `kv_items`, `schema_migrations` verified |
| BASE-03 | Neon Object Storage Put / Get / Delete | N/A | **PASS** | N/A | Temp object round-trip & deletion verified |
| BASE-04 | Gemini JSON generation (`gemini-3.5-flash-lite`) | N/A | **PASS** | 1 attempt, 947 ms | Live `GeminiLLMClient.invoke_json()` |
| BASE-05 | Gemini embeddings (`gemini-embedding-2`) | N/A | **PASS** | 1 attempt, 3072 dims | Live `GeminiLLMClient.embed()` |
| BASE-06 | GitHub App JWT, installation lookup, `statuses: read` token mint | N/A | **PASS** | HTTP 200 / 201 | Verified on App & installation `195347237` |
| BASE-07 | Repository installation binding (`REPO#1504745696 / META`) | N/A | **PASS** | N/A | Active in Neon `kv_items` |
| BASE-08 | Initial `/holiday on` & `/holiday off` | `7bc16cf8...` / Job `6`, `612bbef6...` / Job `7` | **PASS** | `1/5`, `None` | Session created & cleanly ended |
| BASE-09 | Historical pre-bootstrap failure (preserved in DLQ) | `06e6321c...` / Job `5` | **INFO** | `5/5`, `dead`, `AuthorizationError` | Left untouched per safety rules |

---

## 3. Milestone 1 Production Evidence (PR #3 on `Mayurkhalse/repopilot-test`)

- **Session activated:** Job `8` (`ad6755cc-fd5f-11f1-8c15-e162f5ce20c1`), `done`, `1/5`, `SESSION#01MACRKVBXHGXJ7Q3G2N1TANC7`.
- **PR #3 `opened`:** Job `10` (`c348eb26-fd5f-11f1-82d1-567d508b79c5`), `done`, `1/5`, `head_sha=63d70f0d0538746381b75bbd650e5f860920bae3`, verdict `clean` (`0.0`, `trusted`), classified `docs (xs, risk=low)`, policy `deny` (`merge_policy.enabled is false`), Gemini summary posted.
- **PR #3 `synchronize`:** Job `17` (`eb6d65f0-fd5f-11f1-8011-a5dd897674b3`), `done`, `1/5`, `head_sha=27900f002c54951cced93cfaf797577cf8ed11bd`, verdict `clean` (`0.32`, `trusted`), classified `docs (xs, risk=low)`, Gemini summary posted.
- **PR #3 `closed` (without merge):** Job `20` (`f4998154-fd5f-11f1-8f59-3756d97f62ed`), `done`, `1/5`, `head_sha=27900f002c54951cced93cfaf797577cf8ed11bd`.
- **Other events during PR #3:** Jobs `9, 11–16, 18–19, 21–22` — all `done`, `1/5`, `last_error=None`.
- **Campaign session deactivated:** `/holiday off` → Job `23` (`a79bec2e-fd60-11f1-9e90-57c7665f0a74`), `done`, `1/5`, `last_error=None`; `ACTIVE_SESSION` removed; `SESSION#01MACRKVBXHGXJ7Q3G2N1TANC7` marked `ended` (`2026-12-21T17:05:01.988569+00:00`).

---

## 4. Phase A — Four Milestone 1 Production Findings (Fixed & Verified Locally)

| ID | Severity | Finding & Root Cause | Minimal Fix Applied | Regression Test | Remaining Action |
|---|---|---|---|---|---|
| **A1** | Medium | `pull_request.edited` & `closed` triggered full re-classification & duplicate Gemini summaries (`orchestrator.py`) | Explicit `_PR_SCREEN_ACTIONS = {"opened", "synchronize", "reopened", "ready_for_review"}`; `closed`/`converted_to_draft` update state only; `edited` screens without re-summarizing; unknown actions ignored | `tests/e2e/test_phase_a_regressions.py` (`test_a1_*`) | Deploy to Render after approval |
| **A2** | Low–Medium | RepoPilot screened its own `repopilotdev-rbac[bot]` comments (Jobs `12, 15, 19, 22`) | Added `bot_login` (`REPOPILOT_BOT_LOGIN`) to `AppSettings` / `OrchestratorDependencies`; ignores only exact self-bot login on `issue_comment` (external bots like `coderabbitai[bot]` still screened) | `tests/e2e/test_phase_a_regressions.py` (`test_a2_*`) | Set `REPOPILOT_BOT_LOGIN=repopilotdev-rbac[bot]` in Render when deploying |
| **A3** | Medium | `verdict_key()` wrote lowercase `ITEM#{repo}#pr#{num}` while `ack_key`/`merge_job_key` used uppercase `PR` | Normalized `pr` → `PR` in `core/ddb.py:verdict_key()`; added legacy lowercase read fallback in `functions/merge_executor/handler.py:_load_latest_guard_verdict()` | `tests/e2e/test_phase_a_regressions.py` (`test_a3_*`) | No DB migration needed |
| **A4** | **High** (security) | `normalise_webhook_event()` inherited PR/issue author's `author_association` for different editors (e.g., CodeRabbit body edit attributed `trusted`) | Attribute `sender_association` only when `sender.login` matches author login (case-insensitive, both non-empty); otherwise fail closed to `"NONE"`. Comments never inherit issue/PR author association. | `tests/e2e/test_phase_a_regressions.py` (`test_a4_*`) | Deploy to Render after approval |

---

## 5. New Reusable E2E Automation & Validation Results

**Created:**
- `tests/e2e/test_phase_a_regressions.py` — A1–A4 regression tests.
- `tests/e2e/test_webhook_e2e.py` — FastAPI HTTP webhook HMAC, header validation, malformed JSON, unsupported event, duplicate dedupe, and `/internal/tick` bearer auth matrix.
- `tests/e2e/test_production_smoke.py` — `@pytest.mark.live` read-only `/healthz` smoke test.
- `docs/TESTING_GUIDE.md` — documented local, security, E2E, integration, and live smoke commands.

**Executed Validation (all passing):**
- `.\.venv\Scripts\python.exe -m pytest -q` → **`266 passed, 1 deselected in 4.51s`**
- `.\.venv\Scripts\python.exe -m pytest -m live tests/e2e/test_production_smoke.py -v` → **`1 passed in 0.70s`**
- `.\.venv\Scripts\ruff.exe check core agent plugins functions scripts tests app` → **`All checks passed!`**
- `.\.venv\Scripts\ruff.exe format --check core agent plugins functions scripts tests app` → **`105 files already formatted`**
- `.\.venv\Scripts\mypy.exe core agent plugins functions scripts app` → **`Success: no issues found in 76 source files`**

---

## 6. Merge Execution Readiness (Phase K)

- **`MERGE EXECUTION NOT WIRED INTO PRODUCTION WORKER`**
- `app/worker.py` explicitly excludes `execute_merge()`.
- `functions/merge_executor/handler.py` retains all M1–M4 security invariants (172/172 security + adapter tests passing locally).
- Do not wire or enable automated merging until Phase A fixes are deployed and re-verified live on `repopilot-test`, and a dedicated merge-wiring review is approved.

---

## 7. Prioritized Next Actions

1. Review & approve committing/pushing Phase A fixes (`core/ddb.py`, `functions/event_processor/handler.py`, `functions/event_processor/orchestrator.py`, `functions/merge_executor/handler.py`, `app/settings.py`, `app/container.py`, `app/worker.py`), `tests/e2e/`, and updated docs.
2. Set optional `REPOPILOT_BOT_LOGIN=repopilotdev-rbac[bot]` on Render so self-authored bot comments are skipped automatically.
3. Re-run a quick live PR check on `repopilot-test` after deploy to verify A1–A4 in production.
4. Schedule a disposable local PostgreSQL failure-injection run for worker crash/restart mid-lease recovery (Phase F).
5. Keep `MergeExecutor` unwired until explicitly approved.
