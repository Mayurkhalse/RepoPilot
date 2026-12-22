# RepoPilot — Final MergeExecutor & Sandbox Hardening Report

**Branch:** `free-deployment`  
**Base Commit:** `0a8cd80be7ce51b90e775bb9588ef0fc85ef2b97`  
**Date:** 2026-12-22  
**Status:** Nothing committed, pushed, deployed, or modified externally. Both feature flags remain `false`.

---

## 1. Findings Remediation Status

| Finding | Severity | Status | Exact Implementation |
|---|---|---|---|
| **ME-M2** | MEDIUM | **FIXED** | Added `_git_blob_sha()` in `core/merge_executor.py`. Step 4 is skipped if status is past `branch_created`, and skips `commit_file_change()` whenever the remote Git blob SHA already matches the desired content SHA-1 digest. Prevents duplicate commits on retry after transient response loss. |
| **ME-L1** | LOW | **FIXED** | Added `BranchNotFoundError(ExternalServiceError)` in `core/github_client.py`, raised strictly on HTTP `404` in `get_branch_sha()`. Narrowed `core/merge_executor.py` Step 3 to catch `BranchNotFoundError` only so `403`, `429`, `500`, and timeouts propagate safely. |
| **ME-L2** | LOW | **FIXED** | Enabled dual-control **by default** (`MERGE_EXECUTOR_REQUIRE_DISTINCT_APPROVER=true` in `app/settings.py`, `require_distinct_approver: bool = True` in `approve_execution_proposal()`). Enforced server-side in `app/merge_executor_api.py` (`self_approval_forbidden`). |
| **SB-H1** | HIGH | **PARTIALLY FIXED (fail-closed)** | Added `probe_cgroup_v2()` in `core/intelligence/sandbox.py` checking `/sys/fs/cgroup/cgroup.controllers` (`memory`, `pids`, `cpu`) and write delegation. `probe_os_sandbox(require_aggregate_limits=True)` fails closed when delegated cgroup v2 is unavailable. Added `RLIMIT_NPROC=64` (per-UID defense in depth). Full live Linux cgroup v2 container runner execution remains **unverified** on this Windows host. |
| **SB-M1** | MEDIUM | **FIXED** | Added `_safe_runtime_mounts()` validating absolute paths, rejecting control chars, `..`, symlinks, and forbidden prefixes (`/`, `/home`, `/root`, `/etc`, `/var`, `/proc`, `/sys`), and optionally mounting `sys.executable`'s resolved prefix read-only. |
| **SB-M2** | MEDIUM | **FIXED** | Added `_escape_sbpl_string()` rejecting `\x00` and control chars and escaping `\` and `"` before SBPL profile interpolation in `_build_seatbelt_argv()`. macOS `sandbox-exec` remains explicitly flagged `deprecated: True` and unverified live. |

---

## 2. Files Changed

- `core/github_client.py` — `BranchNotFoundError`, strict HTTP `404` detection in `get_branch_sha()`.
- `core/merge_executor.py` — `_git_blob_sha()`, idempotent Step 4 skip, narrowed `BranchNotFoundError`, default `require_distinct_approver=True`.
- `app/settings.py` — added `MERGE_EXECUTOR_REQUIRE_DISTINCT_APPROVER=true`.
- `app/merge_executor_api.py` — passes `require_distinct_approver` server-side.
- `core/intelligence/sandbox.py` — `probe_cgroup_v2()`, `RLIMIT_NPROC`, `_safe_runtime_mounts()`, `_escape_sbpl_string()`, fail-closed aggregate-limit gate.
- `tests/integration/test_merge_executor_workflow.py` — verifies self-approval rejection & distinct-approver flow; uses `BranchNotFoundError`.
- `tests/security/test_merge_executor_and_sandbox_readiness.py` — tests ME-M2 blob-SHA skip, ME-L1 non-404 propagation, SB-M1 forbidden mounts, SB-M2 SBPL escaping & control-char rejection.

---

## 3. Validation Results

| Check | Result |
|---|---|
| `.\.venv\Scripts\python.exe -m pytest -q` | **333 passed, 1 deselected** (`10.47s`) |
| `ruff check` & `ruff format --check` (`131 files`) | **All checks passed!** |
| `mypy core agent plugins functions scripts app` | **Success: no issues found in 92 source files** |
| `git diff --check` | **Exit 0** |
| `npm --prefix frontend run typecheck && lint && build` | Verified via `task-4073` |

---

## 4. Platform Verification & Readiness Decisions

- **Live OS-level sandbox tests executed:** **0** (current environment is Windows).
  - **Linux (`bwrap` + cgroup v2):** Code-complete & fail-closed; **NOT YET VERIFIED** on a live Linux runner with delegated cgroup v2.
  - **macOS (`sandbox-exec`):** Code-complete with safe escaping; **deprecated & UNVERIFIED** on a live macOS runner.
  - **Windows:** Strictly fails closed (`windows_appcontainer_not_available`).
- **MergeExecutor:** **READY FOR CONTROLLED TESTING** (disabled: `MERGE_EXECUTOR_ENABLED=false`; dual-control `MERGE_EXECUTOR_REQUIRE_DISTINCT_APPROVER=true`; requires explicit `contents: write` grant on `Mayurkhalse/repopilot-test`).
- **Sandbox Execution:** **CONDITIONALLY READY** on Linux pending live cgroup v2 + `bwrap` runner tests; **NOT READY** on macOS / Windows.

---

## 5. Security Invariants Confirmed

- `MERGE_EXECUTOR_ENABLED=false`
- `SANDBOX_EXECUTION_ENABLED=false`
- Zero `merge_pull_request()` call sites in `app/*.py`, `core/merge_executor.py`, or `core/intelligence/*.py`.
- Zero GitHub App permission changes; zero commits, pushes, or deployments.
