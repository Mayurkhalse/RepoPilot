# P2 Input & Output Guardrail Remediation (`GRD-003` – `GRD-006`)

**Date:** 2026-12-20  
**Base Commit:** `ee0c89c` (`main`)  
**Scope:** Strictly `GRD-003`, `GRD-004`, `GRD-005`, and `GRD-006` from `docs/audit/GUARDRAILS_SECURITY_AUDIT.md`. Findings `GRD-007` through `GRD-010` and P3 were NOT modified. P1 and P1.1 fixes remain intact.

---

## 1. GRD-003 — Encoded Payload Screening
- **Root cause:** `core/normalise.py` replaced printable Base64 and URL-encoded blobs with `[REDACTED_*]` placeholders before `HeuristicsGuard` ran, so decoded instructions were never inspected. Fixed feature weights (`0.40`/`0.35`) fell below `known` (`0.45`) and `trusted` (`0.60`) thresholds.
- **Changes:**
  - `core/models.py`: Added optional `decoded_payloads: list[str] = Field(default_factory=list)` on `NormalisedText`.
  - `core/normalise.py`: Captures bounded decoded Base64 and URL-encoded payloads (`_MAX_DECODE_DEPTH=2`, `_MAX_DECODED_BYTES=4096`, `_MAX_DECODED_PAYLOADS=10`) strictly into `decoded_payloads` while keeping redacted placeholders in `text`.
  - `plugins/guards/heuristics.py`: Screens both `item.text` and `item.decoded_payloads` without double-counting already matched labels (`decoded_heuristic:<label>`). Benign Base64/URL-encoded content stays below block thresholds.

## 2. GRD-004 — Unicode, HTML Entity & Markdown Evasions
- **Root cause:** `_INVISIBLE_UNICODE_RE` omitted Unicode tag chars (`U+E0000..U+E007F`) and variation selectors; unclosed `<details>`, single-quoted/parenthesized Markdown link titles, HTML entities, and interleaved/nested percent-encoding were not handled.
- **Changes (`core/normalise.py`):**
  - Extended invisible stripping to `\u00ad`, `\u200b-\u200f`, `\u202a-\u202e`, `\u2060-\u206f`, `\ufe00-\ufe0f`, `\ufeff`, `\U000e0000-\U000e007f`, and Unicode category `Cf`.
  - Updated `_DETAILS_BLOCK_RE` to cover unclosed `<details` blocks.
  - Added single-quoted and parenthesized Markdown link-title stripping.
  - Added HTML entity decoding (`html.unescape`) and short/interleaved percent-encoding decoding (`_bounded_unquote`) into `decoded_payloads` for screening without mutating display text.

## 3. GRD-005 — ML Classifier Score Validation & Chunk Overlap
- **Root cause:** `MLClassifierGuard` used non-overlapping `1200`-char chunks and did not validate predictor outputs with `math.isfinite()` or reject invalid types/ranges.
- **Changes (`plugins/guards/ml_classifier.py`):**
  - Added overlapping sliding-window chunking (`chunk_overlap=200`, validated `0 <= chunk_overlap < chunk_chars`).
  - Added `_validate_score()` rejecting `bool`, non-numeric types, `NaN`, `±inf`, and out-of-range values, failing closed with `ml_classifier:invalid_output:fail_closed` (`verdict_hint="suspicious"`).
  - Preserved `required=False` optional skip behavior when `predictor=None`.

## 4. GRD-006 — Strict URL Parsing & Hostname Validation
- **Root cause:** `CommentFilterGuard._is_url_allowed()` compared `parsed.netloc` instead of exact `parsed.hostname` + scheme, and `_URL_RE` missed protocol-relative (`//evil.example`) and dangerous non-HTTP schemes.
- **Changes (`plugins/output_guards/comment_filter.py`):**
  - Extended `_URL_RE` to detect protocol-relative URLs and `ftp`/`file`/`javascript`/`data`/`vbscript` schemes.
  - Updated `_is_url_allowed()` to reject protocol-relative URLs, non-`http(s)` schemes, userinfo/credentials, non-default ports, and malformed IDN hostnames; normalizes trailing dots and enforces exact hostname or `.allowed` subdomain boundaries.

## 5. Regression Tests Added

File: `tests/security/test_p2_guardrails_remediation.py`
- `test_grd003_encoded_injection_blocked_even_for_trusted_tier`
- `test_grd003_nested_url_encoded_injection_and_benign_base64`
- `test_grd003_oversized_base64_handled_safely`
- `test_grd004_unicode_tags_html_entities_links_and_interleaved_pct`
- `test_grd005_ml_classifier_rejects_non_finite_and_invalid_outputs` (7 parametrized invalid outputs)
- `test_grd005_ml_classifier_uses_overlapping_chunks`
- `test_grd006_rejects_deceptive_protocol_relative_and_userinfo_urls` (7 parametrized deceptive URLs)
- `test_grd006_allows_exact_and_trailing_dot_and_subdomain_when_configured`

## 6. Verification & Residual Risks

- `ruff check`, `ruff format --check`, `mypy`, `scripts/validate_infra.py`, and `pytest tests/ -v` results recorded in the final P2 report.
- **Residual risks / deferred items:** `GRD-007` through `GRD-010` remain untouched for P3; no live AWS/Bedrock/GitHub verification was performed.
