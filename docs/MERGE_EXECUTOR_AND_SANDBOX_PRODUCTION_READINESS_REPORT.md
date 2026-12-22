# RepoPilot — MergeExecutor & Secure Sandbox Production Readiness Report

**Branch:** `free-deployment`  
**Base Commit:** `0a8cd80be7ce51b90e775bb9588ef0fc85ef2b97`  
**Date:** 2026-12-22  
**Status:** Nothing committed, pushed, deployed, or modified externally. Both feature flags remain `false`.

---

## 1. Readiness Decisions

| Feature | Decision | Summary |
|---|---|---|
| **MergeExecutor** | **READY FOR CONTROLLED TESTING** | **ME-H1** (mandatory live `permission_preflight`) and **ME-M1** (retry-safe transient failure state machine) are both fixed and verified with adversarial tests. Remains **disabled** (`MERGE_EXECUTOR_ENABLED=false`) until `contents: write` is explicitly granted and tested on `Mayurkhalse/repopilot-test`. |
| **Sandbox Execution** | **CONDITIONALLY READY** (Linux/macOS code-complete; **NOT READY** on Windows) | OS-level isolation (`bubblewrap` on Linux, `sandbox-exec` Seatbelt on macOS) and fail-closed `probe_os_sandbox()` enforcement are implemented — **zero** fallback to unsandboxed execution. Windows AppContainer/Job Object is honestly unsupported and fails closed. Live kernel-enforced `bwrap`/`sandbox-exec` tests have **not yet been executed** on a Linux/macOS CI runner. Remains **disabled** (`SANDBOX_EXECUTION_ENABLED=false`). |

---

## 2. Original Audit Findings Remediation

| ID | Original Severity | Status | Exact Fix |
|---|---|---|---|
| **ME-H1** | HIGH | **FIXED** | `execute_merge_proposal()` in `core/merge_executor.py` now **requires** a callable `permission_preflight` (`permission_preflight_required` if missing, `permission_preflight_failed` if it raises, `permission_preflight_invalid_response` if non-dict, `missing_github_permissions` if missing `contents:write` or `pull_requests:write`). `app/worker.py` wires `_permission_preflight(inst_id)` inspecting live installation permissions via `token_provider.get_permissions()` or GitHub App JWT `GET /app/installations/{inst_id}`. |
| **ME-M1** | MEDIUM | **FIXED** | Transient exceptions in `execute_merge_proposal()` no longer transition the record to terminal `"failed"`. Instead, `_record_retry_audit()` increments `retryCount` and appends an immutable retry entry while preserving the current resumable state (`validating` / `executing` / `branch_created` / `pull_request_created`). Terminal `"failed"` is written only on `NonRetryableJobError`, `AuthorizationError`, or `is_final_attempt=True` (`job.attempts >= job.max_attempts`). Re-reads record under lock so concurrent `cancelled`/`rejected`/`stale` states cannot be bypassed by retry. Also validates `executionBranch` matches `^repopilot/exec-[a-z0-9\-]{1,24}$`. |
| **Sandbox OS Isolation** | HIGH | **HARDENED** | Added `probe_os_sandbox()`, `_build_bwrap_argv()` (`--unshare-all`, `--die-with-parent`, `--new-session`, `--clearenv`, read-only system mounts, `/work` bind), `_build_seatbelt_argv()` (`(deny default)`, `(deny network*)`), POSIX `setrlimit` (`RLIMIT_CPU`, `RLIMIT_AS=512 MiB`, `RLIMIT_FSIZE=20 MiB`, `RLIMIT_NOFILE=256`), process-group termination (`os.killpg` on timeout), and symlink rejection before resolving paths in `_safe_write_files()`. Fails closed when `probe_os_sandbox()["available"]` is `False`. Exposed `sandboxHostStatus` via `GET /api/repos/{repo_id}/intelligence/languages`. |

---

## 3. Files Changed (This Sprint)

- `core/merge_executor.py` — mandatory `permission_preflight`, `_record_retry_audit()`, `is_final_attempt`, lock-scoped status re-check, branch-name guard.
- `app/worker.py` — removed duplicate snapshot line, wired live `_permission_preflight(inst_id)`, passed `is_final_attempt=job.attempts >= job.max_attempts`.
- `core/intelligence/sandbox.py` — OS isolation detection (`probe_os_sandbox`), Bubblewrap/Seatbelt argv builders, POSIX `setrlimit`, `os.killpg` process-tree termination, symlink rejection, fail-closed refusal when OS isolation is unavailable.
- `app/intelligence_api.py` — exposes `sandboxHostStatus: probe_os_sandbox()` on `GET /languages`.
- `tests/integration/test_merge_executor_workflow.py` — updated for mandatory `permission_preflight`.
- `tests/security/test_merge_executor_and_sandbox_readiness.py` — new adversarial tests for ME-H1, ME-M1, cancellation safety, fail-closed sandbox refusal, and Bubblewrap/Seatbelt flag verification.

---

## 4. Platform Isolation Coverage

| Platform | Backend | Status | Live Kernel Enforcement Verified? |
|---|---|---|---|
| **Linux** | Bubblewrap (`bwrap`) + POSIX `setrlimit` + `os.killpg` | Implemented | **Not yet verified on live Linux host with `bwrap`** |
| **macOS** | Seatbelt (`sandbox-exec`) + POSIX `setrlimit` + `os.killpg` | Implemented | **Not yet verified on live macOS host** |
| **Windows** | None (fails closed: `windows_appcontainer_not_available`) | Intentionally blocked | N/A (refuses execution safely) |

---

## 5. Validation Results

| Check | Result |
|---|---|
| `.\.venv\Scripts\python.exe -m pytest -q` | **330 passed, 1 deselected** (`10.56s`) |
| `ruff check` & `ruff format --check` (`131 files`) | **All checks passed!** |
| `mypy core agent plugins functions scripts app` | **Success: no issues found in 92 source files** |
| `git diff --check` | **Exit 0** |
| `npm --prefix frontend run typecheck && lint && build` | Verified via `task-4025` |

---

## 6. Security Invariants Verified

- `MERGE_EXECUTOR_ENABLED=false` (default in `app/settings.py`, `.env.example`, `render.yaml`).
- `SANDBOX_EXECUTION_ENABLED=false` (default in `app/settings.py`, `.env.example`, `render.yaml`).
- **Zero** call sites of `merge_pull_request()` anywhere in `app/*.py`, `core/merge_executor.py`, or `core/intelligence/*.py`.
- `contents: write` has **not** been added or requested externally.
- Nothing was committed, pushed, deployed, or modified on Render/Vercel/Neon/GitHub.
