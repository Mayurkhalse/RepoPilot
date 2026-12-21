# RepoPilot — Production E2E Test Report

**Branch:** `free-deployment` (`74dacdd` deployed & live-verified)
**Production backend:** `https://repopilot-mff0.onrender.com`
**Test repository:** `Mayurkhalse/repopilot-test` (`repo_id=1504745696`, `installation_id=195347237`)
**Report updated:** 2026-12-22
**Safety note:** Zero secrets, private keys, tokens, or connection strings appear in this report. No PR was merged. No production config or GitHub App permissions were modified during testing.

---

## 1. Overall Integration Matrix

| Component | Connectivity | Functional Test | Failure / Recovery | Result |
|---|---|---|---|---|
| **Render** | **PASS** (`/healthz` 200, `env=production`) | **PASS** (worker active, jobs `24`–`41` processed) | **PARTIAL** (cold-start/restart not fault-injected) | **PASS** |
| **PostgreSQL (Neon)** | **PASS** (`neondb`, PG 18.7) | **PASS** (schema, store, queue, verdicts, sessions) | **PASS** (rollback, dedup, stale lease recovery verified live) | **PASS** |
| **Object Storage (Neon S3)** | **PASS** (`ap-southeast-1`) | **PASS** (put, get, list prefix, delete, gone check) | **PASS** (local `AccessDenied` / `NoSuchKey` tests) | **PASS** |
| **Gemini Chat (`gemini-3.5-flash-lite`)** | **PASS** (HTTP 200) | **PASS** (live JSON probe + PR #3/#4 summaries) | **PASS** (local 401/500/empty/non-JSON/timeout/secret-redaction) | **PASS** |
| **Gemini Embeddings (`gemini-embedding-2`)** | **PASS** (HTTP 200) | **PASS** (live 3072-dim float vector) | **PASS** (local empty-embedding rejection test) | **PASS** |
| **GitHub App Auth** | **PASS** (JWT, `/app`) | **PASS** (`repopilotdev-rbac`, scoped token mint 201) | **PASS** (token cache isolation tested) | **PASS** |
| **GitHub Installation** | **PASS** (`195347237`) | **PASS** (`REPO#1504745696 / META` binding active) | **PARTIAL** (revoked/suspended not tested live) | **PASS** |
| **GitHub API Permissions** | **PASS** | **PASS** (`metadata/pull_requests/checks/statuses: read`, `issues/pull_requests: write`) | **BLOCKED** for merge (`contents: write` intentionally absent) | **PASS** (non-merge) |
| **Webhooks** | **PASS** (live GitHub → Render) | **PASS** (HMAC, dedup, header/JSON checks) | **PASS** (`test_webhook_e2e.py` matrix) | **PASS** |
| **Durable Queue** | **PASS** | **PASS** (FIFO, group isolation, atomic webhook enqueue) | **PASS** (wrong-owner ack reject, retry→DLQ, stale lease reclaim live) | **PASS** |
| **Worker** | **PASS** (`worker_running=true`) | **PASS** (jobs `6`–`41` all `done`, `1/5`) | **PASS** (stale ack skip, `AuthorizationError` deny, non-auth retry) | **PASS** |
| **PR Workflows** | **PASS** | **PASS** (PR #3 & #4: `opened`, `edited`, `synchronize`, `reopened`, `closed`) | **PARTIAL** (`converted_to_draft`/`ready_for_review` unit-tested only) | **PASS** |
| **Issue Workflows** | **PASS** | **PASS** (`/holiday on`, `/holiday off`, issue #1 comments) | **NOT TESTED** (live invalid/unauthorized issue commands) | **PARTIAL** |
| **Commands & Sessions** | **PASS** | **PASS** (`SESSION#01MACYA1...` created & ended cleanly) | **PASS** (missing binding fail-closed + `AuthorizationError` ack) | **PASS** |
| **Notifications / Comments** | **PASS** | **PASS** (exactly 3 PR #4 summaries posted, 0 duplicates) | **PASS** (self-bot ignored, external bot screened) | **PASS** |
| **Security Gates (M1–M4 + A1–A4)** | **PASS** | **PASS** (all security suites + live A1–A4 on PR #4) | **PASS** (fail-closed verified across tests) | **PASS** |
| **Merge Protection** | **N/A** | **PASS** (no test PR merged; `merge_policy.enabled=false`) | **`MERGE EXECUTION NOT WIRED INTO PRODUCTION WORKER`** | **BLOCKED** (by design) |

---

## 2. Live Execution Evidence (2026-12-22)

### Connectivity & Queue Reliability Matrix (Live against Neon, S3, Gemini, GitHub)
- `RENDER_HEALTHZ`: `200 {'status': 'ok', 'db': 'ok', 'worker_running': True, 'env': 'production'}`
- `PG_ROLLBACK`: **PASS**
- `PG_ENQUEUE_DEDUP`: **PASS**
- `PG_FIFO_GROUP_ISOLATION`: **PASS** (2nd job in group A blocked while 1st running; group B claimed concurrently)
- `PG_WRONG_OWNER_ACK_REJECTED`: **PASS**
- `PG_RETRY_TO_DLQ`: **PASS** (`pending` → retry → `dead` at `max_attempts=2`)
- `PG_STALE_LEASE_RECOVERY`: **PASS** (`{'requeued': 1, 'dead': 0}`)
- `PG_CLEANUP`: **PASS** (strictly test-prefixed rows removed)
- `NEON_S3_PUT_GET_LIST_DELETE`: **PASS** (`_e2e_campaign/<uuid>/probe.json`)
- `GEMINI_LIVE_CHAT_JSON`: **PASS** (`{'ok': True, 'kind': 'e2e'}`)
- `GEMINI_LIVE_EMBED`: **PASS** (`{'dims': 3072}`)
- `GH_APP_PR_READ`: **PASS** (`{'pr': 4, 'state': 'closed', 'files': 1, 'ci': 'pass'}`)

### Post-Deployment Phase A Live Verification (PR #4 — Commit `74dacdd`)
- **18/18 jobs (`24`–`41`) `done`, attempt `1/5`, `last_error=None`, `mergedAt=None`.**
- `opened` (`26`, `a3d03994...`), `edited` by `Mayurkhalse` (`28`, `ab3fc7da...` — clean/trusted, no comment), `edited` by `coderabbitai[bot]` (`30`, `ad383040...` — suspicious/new, no comment), `synchronize` (`33`, `b2d7a9cc...`), `closed` #1 (`36`, `b9035404...` — `CLOSED`, no comment), `reopened` (`38`, `beb94728...`), `closed` #2 (`40`, `c5930386...` — `CLOSED`, no comment).
- Self-bot `repopilotdev-rbac[bot]` comments (`29, 35, 39`): **0 `guard_screened` events, 0 `VERDICT#` rows**.
- External bot `coderabbitai[bot]` comments (`27, 31, 34, 37`): all 4 screened as `suspicious` (`0.47`, `new`).
- Canonical key casing: **9/9** PR #4 verdicts under `ITEM#1504745696#PR#4`, **0** under lowercase `ITEM#1504745696#pr#4`.
- Session cleanup: `/holiday off` → Job `41` (`d28496ae-fd6d-11f1-916d-8cf0d012b410`, `done`, `1/5`), `ACTIVE_SESSION` removed, `SESSION#01MACYA1NRJ80X14XWN396A72N` marked `ended`.

### Historical Baseline (Preserved)
- Milestone 1 PR #3 (`jobs 8–22`, all `done`, `1/5`), `/holiday on`/`off` (`jobs 6–7`, `23`), pre-bootstrap `job 5` (`dead`, `5/5`, `AuthorizationError` — untouched).

---

## 3. Automated Test Suite & New Reusable Runner

- **New tests/runner:**
  - `tests/e2e/test_failure_recovery.py` (object storage, Gemini 401/500/empty/non-JSON/timeout/secret-redaction, worker stale-lease ack skip)
  - `tests/e2e/run_e2e.py` (opt-in JSON runner: `local`, `security`, `smoke`, `all`)
- **Validation outputs:**
  - `.\.venv\Scripts\python.exe -m pytest -q` → **`276 passed, 1 deselected in 8.28s`**
  - `.\.venv\Scripts\python.exe tests/e2e/run_e2e.py local` → **`28 passed, 1 deselected in 4.39s`**
  - `.\.venv\Scripts\ruff.exe format --check core agent plugins functions scripts tests app` → **`107 files already formatted`**
  - `.\.venv\Scripts\mypy.exe core agent plugins functions scripts app` → **`Success: no issues found in 76 source files`**

---

## 4. Verdict & Remaining Gaps

**Overall Verdict: Connected & Working End-to-End (Non-Merge Scope)** — Render, Neon PostgreSQL, Neon Object Storage, Gemini (`gemini-3.5-flash-lite` + `gemini-embedding-2`), GitHub App auth/permissions, webhooks, durable queue, worker, holiday sessions, PR screening, and A1–A4 security hardening all work live against production.

**Remaining gaps (intentional or not yet executed live):**
1. `MERGE EXECUTION NOT WIRED INTO PRODUCTION WORKER` (`contents: write` intentionally absent).
2. Render cold-start & service-restart recovery (cannot restart production without explicit approval; warm `/healthz` latency measured at `116–321 ms`).
3. Unauthorized-user live command test (only repo owner authenticated; covered by unit test).
4. Live `check_run`/`workflow_run` persistence **while a holiday session is active** (see Section 5 below).

---

## 5. Final Integration Campaign Results (2026-12-22)

1. **GitHub CI events (PR #5, `e2e/ci-events-20261222`, `headSha=0e27af53d7fd398b3faec801e93881788821d4f3`, closed unmerged):**
   - GitHub Actions run `50875642533` (`RepoPilot E2E CI`: `pass-check` + `fail-check`) completed with `conclusion='failure'`.
   - **Result: PARTIAL / BLOCKED (timing):** No `check_run`/`workflow_run` jobs (`> 50`) were persisted because `app/main.py:135-141` drops all non-control webhooks with `session_inactive` once `/holiday off` (`job 49`) ended the session. Re-run with an active session to observe live CI event ingestion.
2. **GitHub commands (`Mayurkhalse/repopilot-test#1`, Jobs `45`–`50`):**
   - `45` (`d6453ad4...`, `/holiday on`): `done`, `1/5`, created `SESSION#01MACZMSC35X4XSKJ9SJYS7F9S`.
   - `46` (`dafdfd0e...`, repeated `/holiday on`): `done`, `1/5`, **BUG FOUND:** created a duplicate `SESSION#01MACZMZVT2N8FS4VTD9WM7DYN`, leaving the first session orphaned with `status='active'`. **FIXED locally** in `functions/session_control/handler.py` with regression test `test_repeated_holiday_on_does_not_create_duplicate_active_session` (not yet deployed).
   - `47` (`dee6bb18...`, `/unknown-e2e-cmd`): `done`, `1/5` — routed to issue triage, screened `clean`, created `EMB#ISSUE#1` (live Gemini embedding), applied label **`['question']`** (`label_applied: allowed`), and blocked unsafe/uncited reply (`reply_blocked: denied`).
   - `49` (`e39a67c2...`, `/holiday off`): `done`, `1/5`, removed `ACTIVE_SESSION` and ended `SESSION#01MACZMZVT2N8FS4VTD9WM7DYN`.
   - `50` (`e7d8bf8c...`, repeated `/holiday off`): `done`, `1/5`, handled cleanly with no error.
3. **Worker & disposable local PostgreSQL recovery (`postgres:16-alpine` on `127.0.0.1:55432`, stopped & removed):**
   - Worker crash mid-processing + lease expiry + reclaim + late-ack rejection: **PASS** (`requeued=1, dead=0`, late ack `False`).
   - Recovery worker processed all 3 jobs (`[(1, 'done', 2), (2, 'done', 1), (3, 'done', 1)]`) with zero lost jobs and idempotent effect tracking: **PASS**.
   - **DB connection termination (`pg_terminate_backend`) — FIXED (`core/postgres_store.py`):** Added `check=ConnectionPool.check_connection` to `create_connection_pool()`. Re-verified across **3 consecutive kill/reconnect cycles** on disposable `postgres:16-alpine` (`RECONNECT_CYCLE_1..3: PASS`, `done_count=3`, `unique_effects=3`, zero errors on checkout).
   - **CI webhook queueing without active session — FIXED (`app/main.py`):** `check_run`, `check_suite`, and `workflow_run` are now queued even when `ACTIVE_SESSION` is absent so `_handle_ci_event()` can record passive verification evidence (no autonomous actions run outside an active session). Ordinary `pull_request` / `issues` events remain dropped when inactive. Covered by `test_ci_events_queued_without_active_session_while_pr_dropped`.
   - **Concurrent `/holiday on` race — FIXED (`functions/session_control/handler.py`):** `ACTIVE_SESSION` pointer now uses `if_not_exists=True`; losing concurrent calls delete their unused `SESSION#` record and return the winning session ID. Covered by `test_concurrent_holiday_on_leaves_single_consistent_session`.
4. **Render recovery:**
   - Warm `/healthz` latency: **`321 ms`, `304 ms`, `116 ms`**, post-`13e3cdd` **`292 ms`** (all `200`, `db='ok'`, `worker_running=True`).
   - Cold-start / service-restart: **BLOCKED** (not restarting production without explicit approval).

---

## 6. Post-Deployment Live Verification — Commit `13e3cdd` (2026-12-22)

**Result: ALL DEPLOYED `13e3cdd` BEHAVIORS LIVE-VERIFIED PASS — 12/12 new jobs (`51`–`62`) `done`, attempt `1/5`, `last_error=None`, `contents: read`, zero merges.**

- **Deployment & health:** `origin/free-deployment=13e3cdd`; `GET /healthz` → `200` (`292 ms`, `Date: Mon, 21 Dec 2026 19:20:48 GMT`, `{'status': 'ok', 'db': 'ok', 'worker_running': True, 'env': 'production'}`). Commit SHA is not exposed by `/healthz`, so `13e3cdd` is confirmed behaviorally by both passive CI queueing without an active session and `/holiday on` idempotency below.
- **CI webhooks without active session (PR #6, `e2e/verify-13e3cdd-20261222`, `headSha=e85b1ad213f8c8e250eaae618eda2c271d089d2f`, closed unmerged & branch deleted):**
  - Actions run `50879378104` (`RepoPilot Verify 13e3cdd`: `pass-check` + `fail-check`) completed `failure`.
  - **8/8 CI jobs queued & processed (`done`, `1/5`, `last_error=None`) with `ACTIVE_SESSION` absent:**
    - `51` (`ade569ee...`, `workflow_run.requested`), `52` (`ae4301f8...`, `check_run.created`), `53` (`ae489014...`, `check_run.created`), `54` (`b2b0bec4...`, `workflow_run.in_progress`), `55` (`b49601fe...`, `check_run.completed`, `failure`), `56` (`b8357f56...`, `workflow_run.completed`), `57` (`b8287b44...`, `check_run.completed`, `success`), `58` (`b82f9f32...`, `check_suite.completed`).
  - **Persisted passive CI evidence:** `ITEM#1504745696#PR#6 / VERIFY#ci#e85b1ad213f8c8e250eaae618eda2c271d089d2f` (`status='fail'`, `source='check_suite'`).
  - **Ordinary `pull_request.opened` dropped** (0 `pull_request` jobs created) and **0 RepoPilot comments** posted on PR #6 (only CodeRabbit).
- **Holiday session idempotency (`Mayurkhalse/repopilot-test#1`, Jobs `59`–`62`):**
  - `59` (`c62a609a...`, `/holiday on`): `done`, `1/5` → created `SESSION#01MAD0V8CCGERB30VGMRDXBVSP`.
  - `60` (`ca23957c...`, repeated `/holiday on`): `done`, `1/5` → **no duplicate session created**.
  - `61` (`ce5b8460...`, `/holiday off`): `done`, `1/5` → ended `SESSION#01MAD0V8CCGERB30VGMRDXBVSP` (`2026-12-21T19:22:07.796186+00:00`) and cleared `ACTIVE_SESSION`.
  - `62` (`d1a97e10...`, repeated `/holiday off`): `done`, `1/5` → clean no-op.
  - Only historical pre-`13e3cdd` orphaned row `SESSION#01MACZMSC35X4XSKJ9SJYS7F9S` remains untouched per safety rules.
- **Security & final DB counts:** `APP_PERMS` includes `contents: read` (not `write`), `MergeExecutor` remains unwired, `jobs` totals: `done=54`, `dead=1` (unchanged historical `job 5`).
