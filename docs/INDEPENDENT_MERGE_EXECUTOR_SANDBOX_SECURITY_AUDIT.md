# RepoPilot — Independent MergeExecutor & Sandbox Security Audit

**Branch:** `free-deployment`  
**Base Commit:** `0a8cd80be7ce51b90e775bb9588ef0fc85ef2b97` (plus uncommitted sprint changes)  
**Audit Date:** 2026-12-22  
**Mode:** Strictly READ-ONLY. Zero source, test, config, or existing doc modifications. Zero commits, pushes, deploys, or external API writes.

---

## 1. Executive Verdict

- **Overall Verdict:** **PASS WITH TARGETED HARDENING ITEMS (No Critical blockers while both flags stay `false`)**
- **MergeExecutor:** **READY FOR CONTROLLED TESTING** (after `contents: write` is explicitly granted; address **ME-M2** before heavy retry scenarios).
- **Sandbox Execution:** **CONDITIONALLY READY on Linux** (once `bwrap` + interpreter prefix tested live on a Linux runner); **NOT READY on macOS** (unverified deprecated `sandbox-exec`); **NOT READY on Windows** (honestly fails closed).

| Severity | Count |
|---|---|
| CRITICAL | **0** |
| HIGH | **1** (`SB-H1` — Linux `setrlimit` is per-process, not cgroup aggregate; `bwrap` unverified live) |
| MEDIUM | **3** (`ME-M2`, `SB-M1`, `SB-M2`) |
| LOW | **2** (`ME-L1`, `ME-L2`) |
| INFORMATIONAL | **1** (`TX-I1`) |

---

## 2. Detailed Findings

### SB-H1 (HIGH) — Linux `setrlimit` does not enforce aggregate cgroup v2 process-tree limits
- **Location:** [core/intelligence/sandbox.py:239-262](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/core/intelligence/sandbox.py#L239-L262)
- **Evidence:** `preexec_fn` applies `RLIMIT_CPU`, `RLIMIT_AS` (`512 MiB`), `RLIMIT_FSIZE` (`20 MiB`), and `RLIMIT_NOFILE` (`256`) per process. There is no cgroup v2 memory/PID/CPU controller (`RLIMIT_NPROC` is also unset).
- **Impact:** A fork bomb or multi-process child tree inside `bwrap` can consume aggregate memory/CPU across multiple child processes until the wall-clock timeout fires `os.killpg`.
- **Remediation:** Add `RLIMIT_NPROC` and run Linux verification with `systemd-run --scope` / cgroup v2 limits (or a dedicated container runner) before enabling `SANDBOX_EXECUTION_ENABLED=true`.

### ME-M2 (MEDIUM) — Step 4 (`commit_file_change`) runs unconditionally on retry from `branch_created` / `pull_request_created`
- **Location:** [core/merge_executor.py:748-765](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/core/merge_executor.py#L748-L765)
- **Evidence:** On retry after a transient failure in `create_pull_request()` (or crash after `pull_request_created`), the loop calls `gh.commit_file_change(...)` again for every file in `changes` without checking whether the blob SHA on `exec_branch` already matches or skipping when `headCommitSha` is already persisted.
- **Impact:** May create duplicate commits on the execution branch during retry recovery (duplicate branches and duplicate PRs *are* prevented).
- **Remediation:** Guard Step 4 with `if record["status"] in {"executing", "branch_created"}:` and compare target git blob SHA before calling `commit_file_change()`.

### SB-M1 (MEDIUM) — Bubblewrap read-only mounts omit custom runtime prefixes (e.g., `/opt`, virtualenvs)
- **Location:** [core/intelligence/sandbox.py:214-216](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/core/intelligence/sandbox.py#L214-L216)
- **Evidence:** `_build_bwrap_argv()` only mounts `("/usr", "/lib", "/lib64", "/bin", "/etc/alternatives")`.
- **Impact:** Fails closed safely (`ENOENT`), so no security escape — but `python3`/Node installed under `/opt/hostedtoolcache` or a virtualenv will fail to launch inside `bwrap` on Linux CI runners.
- **Remediation:** Conditionally `--ro-bind` the resolved parent prefix of `sys.executable` (and verify live on a Linux runner with `bwrap`).

### SB-M2 (MEDIUM) — macOS Seatbelt profile interpolates `workspace` path without escaping; `sandbox-exec` is deprecated
- **Location:** [core/intelligence/sandbox.py:222-236](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/core/intelligence/sandbox.py#L222-L236)
- **Evidence:** `f'(subpath "{ws}")'` interpolates `workspace.resolve()` directly without escaping quotes/backslashes. Apple also marks `sandbox-exec` deprecated.
- **Impact:** Low exploitability (tempdir prefix `rp-sandbox-`), but unescaped SBPL interpolation is brittle and live macOS execution is unverified.
- **Remediation:** Escape `\\` and `"` in `ws` and verify on a real macOS runner before claiming macOS support.

### ME-L1 (LOW) — `get_branch_sha(exec_branch)` catches broad `Exception`
- **Location:** [core/merge_executor.py:733-736](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/core/merge_executor.py#L733-L736)
- **Evidence:** Any error (including transient 5xx/timeout, not just 404) is treated as "branch does not exist yet" and proceeds to `create_branch()`.
- **Impact:** Safe (GitHub returns 422 if branch already exists), though narrower 404 detection avoids unnecessary `create_branch` calls.

### ME-L2 (LOW) — Creator can approve their own proposal via separate `/approve` request
- **Location:** [app/merge_executor_api.py:119-144](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/app/merge_executor_api.py#L119-L144)
- **Evidence:** No single request can self-approve and execute, but `approve_execution_proposal()` does not require `approver != record["createdBy"]`.
- **Impact:** Intentional for solo-maintainer repos; consider optional dual-control setting for multi-maintainer orgs.

### TX-I1 (INFORMATIONAL) — Test quality breakdown
- **Real OS-level sandbox enforcement tests:** **0** (current dev host is Windows; `bwrap`/`sandbox-exec` cannot run kernel tests here).
- **Mocked / unit / static argv tests:** `test_merge_executor_and_sandbox_readiness.py` genuinely verifies ME-H1 fail-closed (`None`/raising), ME-M1 retry recovery without terminal `"failed"`, final-attempt exhaustion, cancel safety, fail-closed refusal when `probe_os_sandbox()` is unavailable, and static `bwrap`/`seatbelt` flags — **but** static flag checks do NOT prove kernel enforcement.

---

## 3. Repo-Wide Bypass & Symbol Scan Summary

- `merge_pull_request`: **0 call sites** in `app/*.py`, `core/merge_executor.py`, `core/intelligence/*.py` (only Protocol/definition in `core/github_client.py:43,413` and legacy unwired `functions/merge_executor/handler.py:718`).
- `subprocess` / `Popen`: **only** `core/intelligence/sandbox.py` and `scripts/audit_deps.py`. Zero `create_subprocess` anywhere.
- `MERGE_EXECUTOR_ENABLED`: defaults `false` in `app/settings.py:80`, `.env.example`, `render.yaml`.
- `SANDBOX_EXECUTION_ENABLED`: defaults `false` in `app/settings.py:78`, `.env.example`, `render.yaml`.
- `execute_merge_proposal`: **single** production caller (`app/worker.py:335`), which passes live `_permission_preflight` (`app/worker.py:299-344`).
- Windows sandbox: **strictly fails closed** (`windows_appcontainer_not_available`); zero legacy AppContainer/Job Object code exists.

---

## 4. Exact Additional Tests Required Before Enabling Either Feature

1. **Before enabling `SANDBOX_EXECUTION_ENABLED=true` on Linux:** Run live `bwrap` adversarial tests in a Linux CI runner proving: blocked host file reads (`/etc/shadow`, app `.env`), blocked network egress, blocked symlink escape, killed child fork tree on timeout, and clean tempdir teardown.
2. **Before enabling `MERGE_EXECUTOR_ENABLED=true`:** Fix **ME-M2** (skip redundant `commit_file_change` on retry), explicitly grant `contents: write` on `Mayurkhalse/repopilot-test`, and run one bounded live proposal → approve → branch → commit → PR test (confirming **no auto-merge**).
