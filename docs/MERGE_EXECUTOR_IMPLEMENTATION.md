# RepoPilot — MergeExecutor Architecture & Implementation Guide

## 1. Purpose & Non-Negotiable Safety Rule

MergeExecutor provides a **durable, approval-gated branch → commit → pull request workflow** built inside RepoPilot's existing `PostgresJobQueue` and `DurableJobWorker`.

- **Default state:** `MERGE_EXECUTOR_ENABLED=false`.
- **No automatic merging:** RepoPilot opens a pull request for human review and **never calls `merge_pull_request()`** (`autoMergeAllowed` is always `False`).
- **No arbitrary code execution:** While `SANDBOX_EXECUTION_ENABLED=false`, validation runs safe in-process Python `ast.parse()` / JSON syntax checks only.

## 2. Explicit State Machine

Legal transitions enforced in `core/merge_executor.py` (`LEGAL_TRANSITIONS`):

```text
pending_approval ──► approved ──► queued ──► validating ──► executing
       │                │           │           │              │
       ├──► rejected    ├──► rejected├──► failed ├──► failed    ├──► branch_created
       ├──► cancelled   ├──► cancelled├──► cancelled├──► cancelled├──► pull_request_created
       └──► stale       └──► stale  └──► stale  └──► stale     └──► completed
```

Terminal states (`completed`, `rejected`, `failed`, `cancelled`, `stale`) have no outgoing transitions. Every transition persists an immutable audit entry under `MERGE_EXEC_AUDIT#{exec_id}#{seq:04d}` and appends to `auditLog`.

## 3. Approval & Policy Model

- Creating a proposal (`POST /api/repos/{repo_id}/merge-executions`) never approves or executes it.
- Explicit approval (`POST .../{exec_id}/approve`) requires the canonical SHA-256 `proposal_digest` (`base_branch`, `expected_base_sha`, sorted `(path, action, sha256(content))`). Any mutation after approval invalidates the approval and transitions the record to `stale`.
- Approvals expire after `24h` (`APPROVAL_TTL_SECONDS = 86_400`).
- Execution (`POST .../{exec_id}/execute`) is a separate endpoint and revalidates approval, policy veto (`POLICY#CURRENT`), active incident level (`>= 2` blocks), server-side installation binding (`repo_meta_key`), and live base-branch SHA immediately before writing.

## 4. GitHub Permission Requirements

When activating `MERGE_EXECUTOR_ENABLED=true`, the GitHub App installation must have:
- `metadata: read` (existing)
- `contents: write` (**NOT yet configured** — required for branch & commit creation)
- `pull_requests: write` (existing — required for opening PRs)

If permission preflight fails, execution stops fail-closed with `missing_github_permissions:...` and performs zero writes.

## 5. Idempotency, Locking & Recovery

- Per-repository lock (`MERGE_EXEC_LOCK#ACTIVE`, TTL 300s, ownership-conditioned delete) prevents overlapping executions on the same repository.
- Before creating a branch (`repopilot/exec-{id}`), the executor checks `get_branch_sha()`.
- Before committing each file, the executor checks `get_file_sha()`.
- Before opening a PR, the executor checks `find_open_pr_by_head()`.
- Permanent validation failures raise `NonRetryableJobError` and dead-letter immediately (`force_dlq=True`).
- All notifications run inside `_safe_notify()` so delivery errors never block state persistence.

## 6. Security Boundaries

- Prohibited file paths (`.env`, `.env.*`, `.git/`, `.github/workflows/`, `id_rsa`, `*.pem`, `*.key`, `..`, drive letters, null bytes) are rejected at creation and execution time.
- Client-supplied `installation_id` values are never accepted or trusted.
- Existing `functions/merge_executor/handler.py` M1–M4 protections remain intact and unwired.
