# RepoPilot — Sandbox Kernel Verification & Deployed Test Plan

**Branch:** `free-deployment`  
**Date:** 2026-12-22  
**Feature Flags:** `MERGE_EXECUTOR_ENABLED=false`, `SANDBOX_EXECUTION_ENABLED=false`, `MERGE_EXECUTOR_REQUIRE_DISTINCT_APPROVER=true`

---

## 1. Linux Sandbox Architecture

1. **Capability probe (`probe_os_sandbox`):** Verifies `bwrap` binary **and** delegated cgroup v2 (`memory`, `pids`, `cpu` controllers + writable `/sys/fs/cgroup`). Fails closed otherwise.
2. **Bubblewrap isolation (`_build_bwrap_argv`):** `--unshare-all`, `--die-with-parent`, `--new-session`, `--clearenv`, minimal allowlisted `PATH`/`HOME`/`LANG`, isolated `/proc`, `/dev`, `/tmp`, writable `/work` bind, and validated read-only runtime mounts (`_safe_runtime_mounts()`).
3. **cgroup v2 lifecycle (`CgroupV2Scope`):**
   - Validates unique name (`^rp-sbx-[a-z0-9\-]{8,48}$`).
   - Creates `/sys/fs/cgroup/<name>`.
   - Writes & reads back `memory.max` (`512 MiB`), `pids.max` (`64`), `cpu.max` (`50000 100000`).
   - Attaches child PID via `cgroup.procs` and confirms membership by read-back (aborts + kills if unverified).
   - Cleans up via `cgroup.kill` (or `SIGKILL` fallback), waits up to 2s for descendants, and `rmdir`s scope.
4. **Defense in depth:** Per-process `setrlimit` (`CPU`, `AS`, `FSIZE`, `NOFILE`, `NPROC=64`), symlink rejection before path resolve, `os.killpg` on timeout.

---

## 2. Render Compatibility Assessment

**Render free-tier web containers should be assumed NOT to provide delegated cgroup v2 or Bubblewrap unprivileged user namespaces.** Do **not** enable `SANDBOX_EXECUTION_ENABLED=true` on Render. If live untrusted test execution is ever required, deploy a dedicated isolated Linux worker host with delegated cgroup v2 and `bwrap` installed.

### Read-Only Host Capability Check Command
```bash
uname -a
bwrap --version || true
python -c "import json; from core.intelligence.sandbox import probe_os_sandbox; print(json.dumps(probe_os_sandbox(require_aggregate_limits=True), indent=2))"
```

---

## 3. Linux CI Workflow

Added `.github/workflows/sandbox-linux.yml` (`permissions: contents: read`, `ubuntu-latest`):
- Installs `bubblewrap` and prints `uname -a`, `bwrap --version`, and `probe_os_sandbox(require_aggregate_limits=True)`.
- Runs `pytest tests/security/test_linux_sandbox_kernel.py -rs -v` so skipped kernel tests are **visibly reported** if the hosted runner lacks delegated cgroup v2.

---

## 4. MergeExecutor Deployed Test Matrix (`Mayurkhalse/repopilot-test`)

| # | Test Case | Requires `contents:write`? | Requires `MERGE_EXECUTOR_ENABLED=true`? | Expected Result |
|---|---|---|---|---|
| 1 | Create proposal via `POST /merge-executions` | No | No | `200`, `status="pending_approval"`, `autoMergeAllowed=false` |
| 2 | Creator attempts self-approval | No | No | `400 self_approval_forbidden` |
| 3 | Distinct maintainer approves with exact digest | No | No | `200`, `status="approved"` |
| 4 | Execute while flag disabled | No | No | `403 merge_executor_disabled` |
| 5 | Execute without `contents:write` | No | Yes | Fails closed `missing_github_permissions:contents:write` |
| 6 | Branch + commit + PR creation | **Yes** | Yes | `status="completed"`, PR opened, **no auto-merge** |
| 7 | Duplicate delivery / retry | **Yes** | Yes | Reuses branch, skips matching blob SHA, reuses open PR |
| 8 | Stale base SHA | No | Yes | `status="stale"`, zero writes |
| 9 | Approval expiry | No | Yes | `status="stale"`, zero writes |
| 10 | Policy veto / incident level >= 2 | No | Yes | Blocked, zero writes |
| 11 | Cancellation before execute | No | No | `status="cancelled"`, never resumed |

---

## 5. Rollback & Incident Handling

- **MergeExecutor:** Set `MERGE_EXECUTOR_ENABLED=false` on Render immediately to halt all new executions; revoke `contents: write` on the GitHub App if enabled.
- **Sandbox:** Set `SANDBOX_EXECUTION_ENABLED=false` immediately; only Python AST `syntax` checks remain permitted.

---

## 6. macOS & Windows Status

- **macOS (`sandbox-exec`):** Deprecated by Apple, unverified live; keep disabled.
- **Windows:** No native AppContainer/Job Object binding; strictly fails closed (`windows_appcontainer_not_available`).
