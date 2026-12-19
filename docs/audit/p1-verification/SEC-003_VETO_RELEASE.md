# SEC-003 Adversarial Audit — Persistent `/veto` & `/release` Security

**Primary files:** `functions/session_control/handler.py`, `functions/merge_executor/handler.py`  
**Audit Status:** **PARTIALLY VERIFIED** (`P1V-002` High, `P1V-003` High)

---

### P1V-002 — TOCTOU Race Between `/veto` and `execute_merge`

- **Severity:** **HIGH**
- **Affected component:** `functions/merge_executor/handler.py` — `execute_merge`
- **Code location:** `functions/merge_executor/handler.py:49-65`, `106`
- **Evidence:** `execute_merge` performs a strongly consistent read of `VETO#ACTIVE` (line 50), runs pure checks (lines 65–95), and then calls `gh_write.merge_pull_request(...)` (line 106). No atomic lock/claim (`awaiting_veto -> merging`) or DynamoDB transaction coordinates with `/veto`.
- **Attack scenario:**
  1. `merge_executor` reads `VETO#ACTIVE` → `None`.
  2. Maintainer posts `/veto`; `session_control` writes `VETO#ACTIVE` and sets `MERGEJOB.status = "vetoed"`.
  3. `merge_executor` executes `PUT /repos/{owner}/{repo}/pulls/{n}/merge` and merges the vetoed PR.
- **Impact:** A maintainer's veto can be silently bypassed under concurrent execution.
- **Existing protection:** Strongly consistent read shrinks the window but does **not** eliminate it.
- **Recommended remediation:** Claim the merge job atomically using a DynamoDB `TransactWriteItems` (condition: `attribute_not_exists(VETO#ACTIVE)` AND `MERGEJOB.status = "awaiting_veto"`) transitioning it to `"merging"` **before** calling GitHub's merge endpoint; similarly have `/veto` fail/escalate if the job is already `"merging"`.
- **Regression test:** Interleave a simulated `/veto` after the `VETO#ACTIVE` read and assert merge cannot proceed once a conditional claim is in place.

### P1V-003 — `requires_rescreen` Never Enforced, Non-Atomic `/veto`, & `item_type` Bug

- **Severity:** **HIGH**
- **Affected component:** `functions/session_control/handler.py` (`veto`, `release`), `functions/event_processor/orchestrator.py`
- **Code location:** `functions/session_control/handler.py:211-260`, `299-330`
- **Evidence:**
  1. `/release` sets `requires_rescreen=True` and `verdict="suspicious"`, but **zero** downstream code reads `requires_rescreen` — a released item is never automatically re-queued or blocked by a rescreen gate.
  2. `/veto` executes multiple independent `put_item` calls (marker, each `MERGEJOB`, item state) without a transaction. A mid-loop failure leaves partial state.
  3. `/veto` does not verify `item_type == "pr"` — commenting `/veto` on issue `#7` writes `ITEM#{repo_id}#PR#7 / VETO#ACTIVE`, silently poisoning PR `#7`.
- **Recommended remediation:**
  - Reject `/veto` when `item_type != "pr"`.
  - Wrap `VETO#ACTIVE` + item state update in `TransactWriteItems`.
  - Enforce `requires_rescreen` in `orchestrator.py` and `core/policy.py` (or `execute_merge`) so released items cannot proceed to privileged actions until re-screened.
