# RepoPilot — Independent P1.1 Security Verification

**Audit Type:** Read-only independent review  
**Date:** 2026-12-20  
**Commits Reviewed:** `a7a4d8f`, `2fbafe3`, `0f5c098`, `ee0c89c` (`main`)  
**Rule compliance:** No source, test, config, or existing doc files modified; no commits, pushes, or live AWS/GitHub operations performed.

---

## 1. Executive Summary

All three P1.1 remediation commits are minimal, correctly scoped, and resolve `P1IV-001`, `P1IV-002`, and `P1IV-003` without regressing `GRD-001`, `GRD-002`, or touching `GRD-003` through `GRD-010`. No material security gaps remain in P1/P1.1 scope.

**Final recommendation:** **APPROVE P2**

---

## 2. Commit Verification

- `HEAD` is `ee0c89c`.
- `a7a4d8f`: modifies only `plugins/actions/merge.py` (2 lines changed).
- `2fbafe3`: modifies only `functions/merge_executor/handler.py` (15 insertions, 4 deletions).
- `0f5c098`: modifies only `plugins/output_guards/comment_filter.py` and adds `tests/security/test_p1_1_guardrails.py`.
- `ee0c89c`: adds only `docs/audit/P1_1_REMEDIATION.md`.
- Pre-existing untracked reports (`GUARDRAILS_SECURITY_AUDIT.md`, `P1_INDEPENDENT_VERIFICATION.md`) remain preserved untouched.

---

## 3. P1IV-001 — Trusted Merge Dependency Injection (`a7a4d8f`)

| # | Property | Verdict | Evidence |
| --- | --- | --- | --- |
| 1 | No `payload.get("store")` fallback remains | **PASS** | `plugins/actions/merge.py:105` assigns `store = self._store` exclusively. |
| 2 | Missing constructor-injected store fails closed | **PASS** | `plugins/actions/merge.py:106-114` returns `merge_action.store_unavailable`. |
| 3 | Attacker-controlled payload cannot substitute fake store | **PASS** | Verified by `test_p1iv001_merge_action_ignores_payload_store_and_uses_trusted_store`. |
| 4 | Trusted store enforces veto & rescreen checks | **PASS** | `functions/merge_executor/handler.py:60-108` enforces `VETO#ACTIVE` and `requires_rescreen` with `consistent_read=True`. |
| 5 | Direct `execute_merge()` cannot bypass persistent checks | **PASS** | `execute_merge()` rejects `store is None` with `rule="store_unavailable"`. |

---

## 4. P1IV-002 — Merge Lock Release Failure Handling (`2fbafe3`)

| # | Property | Verdict | Evidence |
| --- | --- | --- | --- |
| 1 | Lock release failure is caught | **PASS** | `_release_lock_safely()` (`handler.py:29-35`) catches exceptions from `store.delete_item()`. |
| 2 | Original error remains identifiable | **PASS** | Both callers (`handler.py:199-219`) preserve `rule` (`store_read_failed`/`vetoed`) and original exception type in `reason`. |
| 3 | Secondary release error not silently discarded | **PASS** | Reports `lock release failed (<ExcName>); reconciliation required`. |
| 4 | Does not falsely claim lock was released | **PASS** | Sets `uncertain_outcome=not released` and returns the failure note. |
| 5 | Uncertain external merge outcome preserved | **PASS** | Post-GitHub exception path (`handler.py:222-243`) still writes `status="uncertain_external_outcome"`. |
| 6 | Conditional lock ownership check on delete | **PARTIAL** | `delete_item(lock_pk, lock_sk)` is unconditional (`P11V-001`, Low — defense-in-depth). Safe in normal flow because this worker won `if_not_exists=True` immediately prior. |

---

## 5. P1IV-003 — HTML & Markdown Output Scanning (`0f5c098`)

| # | Property | Verdict | Evidence |
| --- | --- | --- | --- |
| 1 | HTML decimal/hex entities decoded | **PASS** | `html.unescape(text)` (`comment_filter.py:50`); tested with `&#76;GTM`, `&#x4C;GTM`, `&#x72;eady`. |
| 2 | Inline Markdown emphasis/backticks stripped in scan copy | **PASS** | `_INLINE_MD_MARKERS_RE = re.compile(r"[`*_~]+")` (`line 45, 54`); tested with `L**G**TM`, `L__G__TM`, `` `LGTM` ``. |
| 3 | Unicode NFKC & invisible chars still handled | **PASS** | Lines `51-53` preserved unchanged from P1. |
| 4 | Original published `body` untouched | **PASS** | Verified in `test_p1iv003_legitimate_code_comment_remains_publishable`. |
| 5 | Normalization error fails closed | **PASS** | Returns `comment_filter.normalization_error` on exception. |
| 6 | Secret, URL, and citation checks not weakened | **PASS** | Existing checks run against `body` / `scan_body` and canonicalized `cited_paths`. |

---

## 6. Minor Defense-in-Depth Note (Non-Blocking)

- **`P11V-001` (Low):** `_release_lock_safely()` calls `store.delete_item(lock_pk, lock_sk)` without a DynamoDB condition verifying `job_id == job.job_id`. Consider adding conditional delete support during future DynamoDB hardening or live dev testing.

---

## 7. Verification Executed

- `.\.venv\Scripts\python.exe -m pytest tests/security/test_p1_guardrails_remediation.py tests/security/test_p1_1_guardrails.py tests/security/test_security_boundaries.py tests/integration/test_session_and_pr_workflows.py -v` — **31 passed in 2.32s**.
- Prior full-suite result (`133 passed in 4.24s` at `ee0c89c`) was not rerun since no code changed afterward.
- `git status --short` confirms only untracked audit reports exist.

---

## 8. Final Decision

**APPROVE P2** — All P1 and P1.1 findings (`GRD-001`, `GRD-002`, `P1IV-001`, `P1IV-002`, `P1IV-003`) are independently verified fixed with strong regression tests and zero material gaps remaining.
