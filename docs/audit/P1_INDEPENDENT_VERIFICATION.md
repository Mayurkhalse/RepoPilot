# RepoPilot — Independent P1 Security Fix Verification

**Audit Type:** Read-only independent review  
**Date:** 2026-12-20  
**Commits Reviewed:** `f3fbf23`, `1272b62`, `dbab632` (`main`)  
**Rule compliance:** No source, test, config, or doc files modified; no commits, pushes, or AWS/GitHub calls performed.

---

## 1. GRD-001 — Merge Execution Boundary (`f3fbf23`)

| # | Security Property | Verdict | Evidence |
| --- | --- | --- | --- |
| 1 | Every `execute_merge()` caller passes a trusted persistent store | **PARTIAL** | `functions/merge_executor/handler.py:280` passes `BotoDynamoDBStore`; all tests pass `InMemoryDynamoDBStore`/`ddb_store`. However, `plugins/actions/merge.py:105` falls back to `payload.get("store")` (`P1IV-001`). |
| 2 | `MergeAction` cannot obtain an attacker-controlled store from `payload` | **FAIL** | `plugins/actions/merge.py:105` reads `payload.get("store")` whenever `self._store is None`, accepting an unvalidated caller-supplied object inside action payload data (`P1IV-001`). |
| 3 | Missing store fails closed | **PASS** | `functions/merge_executor/handler.py:60-68` returns `store_unavailable`; `plugins/actions/merge.py:106-114` returns `merge_action.store_unavailable`. |
| 4 | DynamoDB read failures fail closed | **PASS** | `functions/merge_executor/handler.py:70-88` catches exceptions and returns `store_read_failed`. |
| 5 | Veto checks use strongly consistent reads | **PASS** | Both pre-lock (`line 73`) and post-lock (`line 187`) reads pass `consistent_read=True`. |
| 6 | Rescreen checks cannot be bypassed | **PASS** | `functions/merge_executor/handler.py:100-108` blocks when `pr_record.get("requires_rescreen") is True` (using `consistent_read=True`). |
| 7 | Merge lock acquisition is atomic and race-safe | **PARTIAL** | Uses `if_not_exists=True` (`line 162`), which maps to conditional `PutItem` in DynamoDB; live boto3 race behavior is **NOT VERIFIED** locally. |
| 8 | Lock release works on all pre-GitHub failure paths | **PARTIAL** | Releases on post-lock veto (`line 200`) and post-lock read exception (`line 190`), **but** `store.delete_item()` itself is unguarded if DDB remains down (`P1IV-002`). |
| 9 | Uncertain external merge outcome prevents unsafe retry | **PASS** | `functions/merge_executor/handler.py:211-232` preserves `status="uncertain_external_outcome"` lock instead of deleting it. |
| 10 | Direct invocation cannot bypass persistent checks | **PASS** | `execute_merge()` itself enforces `store is None` before policy/merge execution. |

---

## 2. GRD-002 — Output Normalization (`1272b62`)

| # | Security Property | Verdict | Evidence |
| --- | --- | --- | --- |
| 1 | NFKC normalization applied consistently | **PASS** | `plugins/output_guards/comment_filter.py:46` applies `unicodedata.normalize("NFKC", text)`. |
| 2 | Relevant invisible Unicode characters handled | **PASS** | Lines `37-39, 47-48` strip `\u00ad`, `\u200b-\u200f`, `\u202a-\u202e`, `\u2060-\u206f`, `\ufe00-\ufe0f`, `\ufeff`, `\U000e0000-\U000e007f`, and all category `Cf` characters. |
| 3 | Approval/merge-promise detection uses normalized content | **PASS** | Lines `150-152` match `_APPROVAL_RE` and `_APPROVAL_PUNCT_RE` against `scan_body`. |
| 4 | URL validation uses sufficiently normalized content | **PARTIAL** | Lines `141-148` scan `body` and `scan_body` (catches zero-width/NFKC URLs), though `GRD-006` (`parsed.netloc` / `//evil.example`) remains open as planned P2 scope. |
| 5 | Secret detection uses sufficiently normalized content | **PASS** | Lines `133-139` check `_SECRET_PATTERNS` against both `body` and `scan_body`. |
| 6 | Original publishing content remains unchanged | **PASS** | `scan_body` is a separate local variable; `proposal.payload["body"]` is never mutated. |
| 7 | Normalization errors fail closed | **PASS** | Lines `124-131` return `comment_filter.normalization_error` on any exception. |
| 8 | Legitimate technical comments not unnecessarily rejected | **PARTIAL** | Basic docs reply tested, **but** `_APPROVAL_PUNCT_RE` (`l[\s.\-_]*g[\s.\-_]*t[\s.\-_]*m`, `ready[\s.\-_]+to[\s.\-_]+merge`) has no negative test against technical identifiers (`P1IV-003`). |
| 9 | Markdown/HTML cannot trivially bypass policy detection | **PARTIAL** | HTML entities (`&#76;GTM`) and inline Markdown (`L**G**TM`, ``a`pproved` ``) are not stripped before scanning (`P1IV-003`). |
| 10 | Citation & URL protections not weakened | **PASS** | Citation grounding logic (`lines 159-212`) is untouched and still runs on canonicalized `cited_paths`. |

---

## 3. Regression Test Quality

- `tests/security/test_p1_guardrails_remediation.py` genuinely reproduces both original vulnerabilities:
  - Tests `execute_merge(..., store=None)`, DDB read exception, `MergeAction` missing store, active `VETO#ACTIVE`, `requires_rescreen=True` → `False`, lock contention, and post-lock veto read failure releasing `MERGE#LOCK`.
  - Tests 9 Unicode/zero-width/fullwidth/punctuation approval evasions, zero-width URL, zero-width secret, legitimate comment pass, and `_normalize_for_scan` exception fail-closed.
- **Gaps:**
  - No test ensures `MergeAction` rejects a spoofed `payload["store"]` (because it currently accepts it — `P1IV-001`).
  - No test checks `delete_item()` failing during post-lock rollback (`P1IV-002`).
  - No test covers HTML-entity or Markdown-formatted approval evasions (`L**G**TM`, `&#76;GTM`).
  - All concurrency tests use `InMemoryDynamoDBStore` (single-threaded); live DynamoDB conditional `PutItem` contention remains unverified.

---

## 4. Additional Findings

### `P1IV-001` — **Medium**: `MergeAction` accepts `store` from `proposal.payload`
- **Location:** `plugins/actions/merge.py:105`
- **Issue:** `store = self._store if self._store is not None else payload.get("store")` allows a caller supplying `payload["store"]` to inject an untrusted or no-op store when `MergeAction()` is constructed without `self._store`.
- **Remediation:** Remove the `payload.get("store")` fallback; accept `store` strictly via `MergeAction.__init__(self, store: DynamoDBStore | None = None)` and fail closed if `self._store is None`.

### `P1IV-002` — **Low**: Unguarded `store.delete_item()` on post-lock veto error
- **Location:** `functions/merge_executor/handler.py:190`
- **Issue:** If DynamoDB fails during `post_lock_veto` lookup and also fails during `store.delete_item(lock_pk, lock_sk)`, an unhandled exception propagates instead of returning a fail-closed `MergeExecutionResult`.
- **Remediation:** Wrap `store.delete_item(lock_pk, lock_sk)` in `try ... except Exception` and return `store_read_failed` noting that the lock may require reconciliation.

### `P1IV-003` — **Low**: HTML entities and inline Markdown emphasis bypass `_normalize_for_scan()`
- **Location:** `plugins/output_guards/comment_filter.py:44-49`
- **Issue:** `L**G**TM`, `&#76;GTM`, or inline code splits can evade `_APPROVAL_RE` / `_APPROVAL_PUNCT_RE` without being stripped in the scan copy.
- **Remediation:** Decode HTML entities (`html.unescape`) and strip simple inline Markdown emphasis/backtick markers in `_normalize_for_scan()` only (never modifying published `body`), and add negative tests for technical identifiers.

---

## 5. Git Verification

- **Current HEAD:** `dbab632` (`docs(security): document P1 guardrail remediation`).
- **Scope check:**
  - `f3fbf23` modified only `functions/merge_executor/handler.py`, `plugins/actions/merge.py`, and 3 existing merge test files.
  - `1272b62` modified only `plugins/output_guards/comment_filter.py` and added `tests/security/test_p1_guardrails_remediation.py`.
  - `dbab632` added only `docs/audit/P1_GUARDRAILS_REMEDIATION.md`.
- **No P2 findings (`GRD-003`–`GRD-010`) were modified.**
- **Pre-existing untracked report** `docs/audit/GUARDRAILS_SECURITY_AUDIT.md` remains untouched.

---

## 6. Recommendation

**HOLD FOR ADDITIONAL FIXES** (quick targeted patch before P2):
1. Remove `payload.get("store")` fallback in `plugins/actions/merge.py:105` (`P1IV-001`) and add a regression test proving `payload["store"]` is ignored/rejected.
2. Guard `store.delete_item(lock_pk, lock_sk)` in `functions/merge_executor/handler.py:190` (`P1IV-002`).
3. Consider handling `P1IV-003` (`html.unescape` + inline Markdown marker stripping in `_normalize_for_scan()`) either in the same patch or alongside P2.
