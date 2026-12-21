# MergeExecutor Operations & Reconciliation Guide

This document describes manual recovery procedures for `MERGE#LOCK` records (M4-02) and the GitHub branch-protection dependency (M4-06).

---

## 1. `MERGE#LOCK` States and Recovery (M4-02)

Key schema:
- `PK`: `ITEM#<repo_id>#PR#<pr_number>`
- `SK`: `MERGE#LOCK`

Lock records intentionally have **no automatic TTL expiry or background reaper**. Automatic deletion risks double-merging or clearing an ambiguous external merge.

| Status | Meaning | Safe Action |
|---|---|---|
| `merging` | A worker acquired the lock and has not yet written a terminal state. A hard Lambda crash, timeout, or OOM between lock claim and status update can leave this state permanently. | Follow the manual reconciliation procedure below. |
| `merged` | GitHub confirmed the PR merge and the resulting commit SHA was recorded in `merge_commit_sha`. | Leave in place (terminal record). Do not delete. |
| `uncertain_external_outcome` | The GitHub merge call raised an exception or timed out; the remote merge may or may not have succeeded. | **Never delete automatically based on age.** Follow the manual reconciliation procedure below. |

### Manual Reconciliation Procedure

Before deleting or updating a stale `merging` or `uncertain_external_outcome` lock:

1. Read the lock item (`PK=ITEM#<repo_id>#PR#<pr_number>`, `SK=MERGE#LOCK`) and record its `job_id`, `head_sha`, `status`, and timestamp.
2. Inspect the actual PR on GitHub (`GET /repos/<full_name>/pulls/<pr_number>` or GitHub UI):
   - **If the PR is already merged:** update the lock record to `status="merged"` and record the actual `merge_commit_sha`. Do **not** retry the merge.
   - **If the PR is closed without merging:** leave the lock or mark it reconciled according to team audit policy; no retry is needed.
   - **If the PR is still open:** verify the current PR `head.sha` matches the expected SHA and confirm no active Lambda invocation is still running. Only then conditionally delete the lock using `job_id` ownership verification:
     ```powershell
     aws dynamodb delete-item `
       --table-name repopilot-dev `
       --key '{"PK":{"S":"ITEM#<repo_id>#PR#<pr_number>"},"SK":{"S":"MERGE#LOCK"}}' `
       --condition-expression "job_id = :jid" `
       --expression-attribute-values '{":jid":{"S":"<recorded_job_id>"}}'
     ```
3. Record the reconciliation action and operator in your incident/change log.

---

## 2. GitHub Branch-Protection Dependency (M4-06)

- RepoPilot passes `expected_sha` to GitHub's merge API, which atomically rejects merges if the PR **head** SHA changed after verification.
- `expected_sha` does **not** lock the base branch, prevent concurrent base-branch pushes, or atomically enforce required CI checks inside RepoPilot.
- RepoPilot's pre-merge checks are defense-in-depth, **not** a substitute for server-side GitHub branch protection.
- Before enabling automated merge execution on any repository, configure GitHub branch protection (or rulesets) on the default branch with:
  - Required status checks matching your CI workflows.
  - Up-to-date branch checks enabled where appropriate.
  - Restrictions against force-pushes and branch deletion.
