# P1.1 Remediation Report (`P1IV-001`, `P1IV-002`, `P1IV-003`)

**Date:** 2026-12-20  
**Base Commit:** `dbab632` (`main`)  
**Scope:** Strictly `P1IV-001`, `P1IV-002`, and `P1IV-003` from `docs/audit/P1_INDEPENDENT_VERIFICATION.md`. Findings `GRD-003`–`GRD-010` were NOT modified.

---

## 1. P1IV-001 — Remove Untrusted Store Injection
- **Status:** **Fixed**
- **Root cause:** `plugins/actions/merge.py:105` fell back to `payload.get("store")` when `self._store` was `None`, allowing an untrusted action payload to supply a store dependency.
- **Change:** Removed `payload.get("store")` completely in `plugins/actions/merge.py`. `MergeAction.execute()` now uses `self._store` exclusively and fails closed (`rule="merge_action.store_unavailable"`) if omitted.

## 2. P1IV-002 — Safe Lock-Release Failure Handling
- **Status:** **Fixed**
- **Root cause:** In `functions/merge_executor/handler.py`, `store.delete_item(lock_pk, lock_sk)` inside the post-lock veto check/exception paths was unguarded, so a secondary DynamoDB delete failure masked the original error.
- **Change:** Added `_release_lock_safely()` in `functions/merge_executor/handler.py`. It catches `delete_item` exceptions, preserves the original failure reason/rule, sets `uncertain_outcome=not released`, and explicitly reports `lock release failed (<ExcName>); reconciliation required` instead of claiming the lock was released. `uncertain_external_outcome` handling after GitHub merge calls remains unchanged.

## 3. P1IV-003 — HTML Entity & Markdown Evasion in Comment Scanning
- **Status:** **Fixed**
- **Root cause:** `_normalize_for_scan()` in `plugins/output_guards/comment_filter.py` did not decode HTML entities or strip inline Markdown emphasis/code markers.
- **Change:** Added `html.unescape()` and `_INLINE_MD_MARKERS_RE = re.compile(r"[`*_~]+")` strictly to the separate security-scanning representation `_normalize_for_scan()`. Original published `body` remains untouched.

## 4. Regression Tests Added

File: `tests/security/test_p1_1_guardrails.py`
- `test_p1iv001_merge_action_ignores_payload_store_and_uses_trusted_store`
- `test_p1iv002_lock_release_failure_preserves_original_error_and_flags_uncertain`
- `test_p1iv003_blocks_html_entity_and_markdown_approval_evasions` (7 parametrized payloads)
- `test_p1iv003_legitimate_code_comment_remains_publishable`

## 5. Verification

- `ruff check core agent plugins functions scripts tests` — **PASS**
- `ruff format --check core agent plugins functions scripts tests` — **PASS** (85 files formatted)
- `mypy core agent plugins functions` — **PASS** (64 source files)
- `python scripts/validate_infra.py` — **PASS**
- `pytest tests/ -v` — exact pass count reported in final summary.

## 6. Remaining Limitations

- Live DynamoDB conditional `PutItem` concurrency and AWS/GitHub E2E testing remain unverified until `repopilot-dev` is deployed.
- `GRD-003` through `GRD-010` remain queued for P2.
