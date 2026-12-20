# P1 Guardrails Security Remediation Report (`GRD-001` & `GRD-002`)

**Date:** 2026-12-20  
**Base Commit:** `bea9a8e` (`main`)  
**Scope:** Strictly `GRD-001` and `GRD-002` from `docs/audit/GUARDRAILS_SECURITY_AUDIT.md`. Findings `GRD-003` through `GRD-010` were NOT modified.

---

## 1. GRD-001 — Persistent Merge Execution Checks

- **Status:** **Fixed**
- **Root cause:**
  1. `plugins/actions/merge.py` called `execute_merge(...)` without passing `store=...`.
  2. `functions/merge_executor/handler.py:execute_merge()` only checked `VETO#ACTIVE`, `requires_rescreen`, and `MERGE#LOCK` when `store is not None`, allowing callers that omit `store` to bypass persistent security checks.
- **Changes made:**
  - `functions/merge_executor/handler.py`:
    - Fails closed (`rule="store_unavailable"`) when `store is None`.
    - Wraps strongly consistent reads of `VETO#ACTIVE` and `requires_rescreen` in fail-closed error handling (`rule="store_read_failed"`).
    - Wraps `MERGE#LOCK` claim in fail-closed error handling (`rule="store_read_failed"`).
    - Releases `MERGE#LOCK` and fails closed if the post-lock `VETO#ACTIVE` check raises an exception before calling GitHub.
    - Preserves `uncertain_external_outcome` lock state if the external GitHub merge API call fails.
  - `plugins/actions/merge.py`:
    - Accepts `store` via `__init__(store=...)` or `proposal.payload["store"]`, fails closed (`rule="merge_action.store_unavailable"`) if missing, and passes `store=store` to `execute_merge(...)`.
  - Updated existing callers in `tests/unit/test_policy_and_classifier.py`, `tests/integration/test_session_and_pr_workflows.py`, and `tests/integration/test_p0_execution_foundation.py` to provide `InMemoryDynamoDBStore` / `ddb_store`.

## 2. GRD-002 — Output Normalization Before Policy Scanning

- **Status:** **Fixed**
- **Root cause:** `plugins/output_guards/comment_filter.py` ran secret, URL, and approval regexes directly on raw `body`, allowing zero-width characters, bidi controls, fullwidth compatibility characters, and punctuation/whitespace insertion (e.g., `L\u200bGTM`, `ＬＧＴＭ`, `ready\u200b to merge`) to bypass filtering.
- **Changes made:**
  - `plugins/output_guards/comment_filter.py`:
    - Added `_normalize_for_scan()` performing Unicode `NFKC` normalization, stripping invisible/bidi/tag/format characters (`\u00ad`, `\u200b-\u200f`, `\u202a-\u202e`, `\u2060-\u206f`, `\ufe00-\ufe0f`, `\ufeff`, `\U000e0000-\U000e007f`, and Unicode category `Cf`), and collapsing whitespace.
    - Kept original `body` untouched for legitimate publishing while running secret, URL, and approval checks against `scan_body` (and original `body` for secrets/URLs).
    - Added `_APPROVAL_PUNCT_RE` to catch punctuation/whitespace evasion (`l.g.t.m`, `ready-to-merge`, `a\u202epproved`).
    - Fails closed (`rule="comment_filter.normalization_error"`) if normalization raises an exception.

## 3. Regression Tests Added

File: `tests/security/test_p1_guardrails_remediation.py`
- `test_grd001_execute_merge_fails_closed_without_store_or_on_read_error`
- `test_grd001_merge_action_requires_store_and_enforces_veto_and_rescreen`
- `test_grd001_post_lock_failure_releases_lock`
- `test_grd002_blocks_unicode_and_invisible_approval_evasions` (9 parametrized evasion payloads)
- `test_grd002_preserves_legitimate_comments_and_fails_closed_on_norm_error`

## 4. Verification Results

- `ruff check core agent plugins functions scripts tests` — **PASS**
- `ruff format --check core agent plugins functions scripts tests` — **PASS** (84 files formatted)
- `mypy core agent plugins functions` — **PASS** (64 source files)
- `python scripts/validate_infra.py` — **PASS**
- `pytest tests/ -v` — completed in the P1 verification run (exact count recorded in final summary).

## 5. Remaining Limitations & Scope Confirmation

- `GRD-003` through `GRD-010` were intentionally **not** modified in this milestone.
- No AWS deployment or Git push occurred.
- Live DynamoDB conditional write concurrency remains unverified until deployed to `repopilot-dev`.
