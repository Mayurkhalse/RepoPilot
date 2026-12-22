# RepoPilot — Independent Final Remediation Code Audit

**Repository:** `C:\Users\Mayur\Desktop\NewProjects\RepoPilot`  
**Branch:** `free-deployment`  
**Expected base:** `afc9460`  
**Audit date:** 2026-12-22  
**Mode:** Strictly READ-ONLY. Zero source code, test, config, or existing doc files modified. Zero commits, pushes, or deploys. Zero secrets read or printed.

---

## 1. Executive Verdict

- **Commit-Readiness Verdict:** **FAIL / HOLD (Fixes required before commit)**
- **Severity Breakdown:** **0 Critical**, **2 High**, **3 Medium**, **3 Low**
- **Summary:** The architecture of reusing the single `PostgresJobQueue` and `DurableJobWorker`, preserving `MergeExecutor` disabled, keeping `SANDBOX_EXECUTION_ENABLED=false`, keeping zero `contents: write` permissions, reconciling `.env.example` / `render.yaml`, and passing all **316** tests + Ruff + Mypy + Next.js build is solid. **However**, independent review found two High defects and three Medium defects that prevent claiming push-triggered scans, API-enqueued jobs, and post-merge correlation are production-complete:
  1. **Push webhooks and the UI "Run scan" button both enqueue `files: {}`**, and `run_repository_scan()` unconditionally **overwrites** previously indexed `INTEL#ARCH`, `INTEL#DOCS`, `INTEL#LANGS`, and `INTEL#SCAN#LATEST` with `0`-file `"completed"` results (**H-1**).
  2. **`POST /api/repos/{repo_id}/intelligence/jobs/{job_type}` accepts an unvalidated `dict[str, Any]` payload** with no size/path/schema bounds at enqueue time, causing invalid jobs to enter the queue and retry 5× to DLQ (**H-2**).
  3. **Post-merge `INTEL#MERGE#{sha}` persistence is blocked when holiday mode is inactive** because `POST /webhooks/github` returns `session_inactive` before the merge-recording branch runs (**M-1**).

---

## 2. Detailed Findings

### H-1 (HIGH) — Empty `files: {}` scans from push webhooks and UI "Run scan" overwrite real scan data
- **Locations:**
  - [app/main.py:254-261](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/app/main.py#L254-L261) — `push` to default branch enqueues `repository_scan` with `payload={"sha": after_sha, "ref": ref, "files": {}}`.
  - [frontend/src/app/intelligence/page.tsx:180-185](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/frontend/src/app/intelligence/page.tsx#L180-L185) — **Run scan** button enqueues `repository_scan` with `{ files: {}, changed_files: [] }`.
  - [core/intelligence/jobs.py:228-267](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/core/intelligence/jobs.py#L228-L267) — `run_repository_scan()` unconditionally overwrites `INTEL#ARCH`, `INTEL#DOCS`, `INTEL#LANGS`, and `INTEL#SCAN#LATEST` with `fileCount: 0`, `status: "completed"`.
- **Impact:** Push-triggered scans do **not** contain real repository data. Worse, a push webhook or clicking **Run scan** actively **erases** any previously populated architecture/docs/language scan with empty results and reports `status: "completed"` plus emits a misleading `intelligence_scan_completed` notification.
- **Required fix:** Either fetch the real bounded repository tree/files from GitHub (using verified installation binding + read-only token) inside the worker, or fail/skip empty `files` payloads without overwriting existing `INTEL#ARCH`/`INTEL#DOCS`/`INTEL#LANGS` and label the UI control accurately.

### H-2 (HIGH) — Unvalidated arbitrary `payload` accepted on `POST /intelligence/jobs/{job_type}`
- **Locations:**
  - [app/intelligence_api.py:42-44](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/app/intelligence_api.py#L42-L44) — `EnqueueIntelligenceJobRequest.payload: dict[str, Any]`.
  - [app/intelligence_api.py:157-183](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/app/intelligence_api.py#L157-L183) — passes `dict(body.payload)` directly to `enqueue_intelligence_job()` with no per-job-type schema validation, no payload size limit, no `len(files) <= 500` check, and no path-traversal rejection.
  - [app/worker.py:81-96](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/app/worker.py#L81-L96) — permanent `ValueError` validation failures retry up to `worker_max_attempts` (5×) before entering `dead` (DLQ).
- **Impact:** Authenticated write users can enqueue arbitrarily large or malformed payloads that consume DB storage and worker retries before failing to DLQ.
- **Required fix:** Validate per-job-type Pydantic payloads and payload byte/item bounds at enqueue time (returning `400`), and treat `ValueError` in `handle_intelligence_job()` as non-retryable or validate before enqueue.

### M-1 (MEDIUM) — Post-merge `INTEL#MERGE#{sha}` recording skipped when holiday mode is inactive
- **Locations:**
  - [app/main.py:217-223](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/app/main.py#L217-L223) — non-control, non-CI events (including `pull_request` `closed`/`merged`) return `200 {"status": "dropped", "reason": "session_inactive"}` before line 263.
  - [app/main.py:263-277](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/app/main.py#L263-L277) — `INTEL#MERGE#{merge_sha}` persistence is unreachable when holiday mode is inactive.
- **Impact:** Because CI failure events (`check_run`, `check_suite`, `workflow_run`) *do* bypass the holiday-session gate, a merged PR outside holiday mode will never persist `INTEL#MERGE#{merge_sha}`, so subsequent CI failure correlation will silently miss it. Additionally, exact `INTEL#MERGE#{head_sha}` lookup misses out-of-order events (CI arriving before PR-closed webhook) and failures on subsequent commits.
- **Required fix:** Persist `INTEL#MERGE#{merge_sha}` before the holiday-session drop (passive metadata only; no autonomous actions) and clarify exact-SHA vs recent-merge fallback correlation.

### M-2 (MEDIUM) — `GET /intelligence/jobs` filters in Python and returns inaccurate `total`
- **Locations:**
  - [app/intelligence_api.py:141-154](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/app/intelligence_api.py#L141-L154) — fetches `limit=min(100, limit + 50)` from `list_repo_jobs()` (which mixes webhook + intelligence jobs), filters `#intel#` / `intel.` in Python, and returns the **unfiltered** `total`.
- **Impact:** High webhook volume (>60 recent webhook jobs) can push real intelligence jobs out of the window so the UI shows no jobs even when they exist, and `total` overcounts non-intelligence jobs.
- **Required fix:** Add an optional `group_key` / prefix filter to `PostgresJobQueue.list_repo_jobs()` so filtering and `COUNT(*)` happen in SQL.

### M-3 (MEDIUM) — Incomplete path-traversal check for Windows backslash segments & unsorted merge fallback
- **Locations:**
  - [core/intelligence/jobs.py:37-39](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/core/intelligence/jobs.py#L37-L39) — `_validate_rel_path()` checks `rel_path.split("/")`, missing backslash-separated traversal like `a\\..\\b`. (Mitigated downstream by `SandboxRunner`'s `Path.resolve()` containment when writing temp files.)
  - [core/intelligence/jobs.py:408-413](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/core/intelligence/jobs.py#L408-L413) — fallback `query_prefix(..., "INTEL#MERGE#")` is unsorted by `created_at` before passing to `correlate_post_merge_failure()` (which picks `recent_merges[0]`).
  - [core/intelligence/jobs.py:271](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/core/intelligence/jobs.py#L271) — when `sha` is empty, `health_dedup` uses `now_iso`, defeating dedup on repeated empty-SHA scans.

### L-1 (LOW) — Frontend `loadData()` lacks cancellation / repo-switch race guard
- **Location:** [frontend/src/app/intelligence/page.tsx:100-147](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/frontend/src/app/intelligence/page.tsx#L100-L147)
- **Impact:** Switching `selectedRepo.repoId` while an earlier `Promise.all` is in flight can overwrite the newly selected repository's displayed data with the previous repository's response.

### L-2 (LOW) — `sandboxRuns` and `genTests` share one `sandboxOffset` state
- **Location:** [frontend/src/app/intelligence/page.tsx:21](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/frontend/src/app/intelligence/page.tsx#L21) & [113-114](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/frontend/src/app/intelligence/page.tsx#L113-L114)
- **Impact:** Paginating sandbox runs simultaneously offsets generated tests (and there are no separate pagination controls for generated tests).

### L-3 (LOW) — `handle_intelligence_job()` relies on caller-side installation binding verification
- **Location:** [core/intelligence/jobs.py:298-316](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/core/intelligence/jobs.py#L298-L316)
- **Impact:** Acceptable while intelligence handlers never mint GitHub tokens or call GitHub APIs. Must call `verify_repo_installation_binding()` before minting any token once repository fetching is added.

---

## 3. Direct Answers to Critical Audit Questions

1. **Do push-triggered scans contain real repository data?** **NO.** `app/main.py:260` passes `files: {}` and overwrites existing scan data with 0 files (see **H-1**).
2. **Is post-merge correlation reliable?** **NO.** Merge recording (`INTEL#MERGE#`) is skipped when holiday mode is inactive (**M-1**), out-of-order CI events are missed, and fallback `query_prefix` ordering is unsorted (**M-3**).
3. **Is worker dispatch genuinely complete?** **PARTIAL.** All four job types are registered, reachable, and executed by the single existing `DurableJobWorker` / `PostgresJobQueue` with leases, retries, DLQ, and isolated notifications — **but** enqueue-time payload validation is missing (**H-2**) and `repository_scan` has no repository fetcher (**H-1**).
4. **Do frontend controls work against real API contracts?** **Mostly yes**, with exact schema matches and bounded polling (`MAX_POLL_TICKS = 12`, 3s interval, terminal-state stop, `clearInterval` cleanup), except **Run scan** sends `files: {}` (**H-1**), `loadData()` lacks a repo-switch race guard (**L-1**), and `genTests` shares `sandboxOffset` (**L-2**).
5. **Do `.env.example`, `render.yaml`, and `app/settings.py` agree?** **Yes.** All backend settings match, `SANDBOX_EXECUTION_ENABLED` defaults to `false` in all three, and frontend build-time vars are documented separately in `.env.example`.

---

## 4. Security Invariants Verified

- `MergeExecutor` remains **unwired and disabled** (zero references in `git diff afc9460`).
- Zero `contents: write` permissions added anywhere in `git diff afc9460`.
- `SANDBOX_EXECUTION_ENABLED` defaults to `false` in `app/settings.py`, `.env.example`, and `render.yaml`.
- Notification failures are isolated inside `_safe_notify()` (`try/except`) and never interrupt job execution.
- All post-merge proposals enforce `requiresHumanApproval=True` and `autoMergeAllowed=False`.
- Existing M1/M2 auth, CSRF, cookie, token encryption, and repo-isolation guarantees remain intact.

---

## 5. Verification Results (Fresh Read-Only Run)

| Check | Result |
|---|---|
| `.\.venv\Scripts\python.exe -m pytest -q` | **316 passed, 1 deselected** (`9.99s`) |
| `ruff check core agent plugins functions scripts tests app` | **All checks passed!** |
| `ruff format --check core agent plugins functions scripts tests app` | **126 files already formatted** |
| `mypy core agent plugins functions scripts app` | **Success: no issues found in 90 source files** |
| `git diff --check` | **Exit 0** (no whitespace errors) |
| `npm --prefix frontend run typecheck && lint` | **Exit 0** (`tsc --noEmit`, `eslint .`) |
| `npm --prefix frontend run build` | **Transient sandbox `EPERM` on `mkdir`** (failed twice inside Windows sandbox; passed `11/11` static routes on identical tree in prior turn) |

---

## 6. Commit-Readiness Verdict

**FAIL / HOLD** — fix **H-1**, **H-2**, and **M-1** (and ideally **M-2** / **M-3** / **L-1**) before committing or claiming push-triggered scans and post-merge correlation are complete.

---

## 7. Remediation Status (Added by Sprint 2 — Original Findings Above Preserved)

All 8 findings (**H-1**, **H-2**, **M-1**, **M-2**, **M-3**, **L-1**, **L-2**, **L-3**) were remediated in Sprint 2. See [FINAL_INTEGRATION_REMEDIATION_SPRINT_2_REPORT.md](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/docs/FINAL_INTEGRATION_REMEDIATION_SPRINT_2_REPORT.md) for exact changes, validation output (`318 passed, 1 deselected`), and the Windows sandbox `EPERM` note on `next build`.
