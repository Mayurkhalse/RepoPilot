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
2. Live CI failure/pending/stale `check_run` / `workflow_run` events on `repopilot-test`.
3. Live invalid/unauthorized/duplicate issue-command tests (currently covered in unit/security tests).
4. Disposable local PostgreSQL worker-process kill / DB-disconnect fault injection.
5. Render cold-start / restart timing test.
