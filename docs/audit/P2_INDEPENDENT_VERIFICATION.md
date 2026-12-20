# RepoPilot — Independent P2 Security Verification (`GRD-003` – `GRD-006`)

**Audit Type:** Read-only independent review  
**Date:** 2026-12-20  
**Commits Reviewed:** `7e6f713`, `c633938`, `868c5c5`, `1e73f72` (`main`)  
**Rule compliance:** No source, test, config, or existing doc files modified; no commits, pushes, or live AWS/GitHub operations performed.

---

## 1. Summary & Final Decision

All four P2 findings (`GRD-003`, `GRD-004`, `GRD-005`, `GRD-006`) are genuinely addressed with focused tests, P1/P1.1 protections remain intact, and no `GRD-007`–`GRD-010` or P3 files were modified. Two minor Low-severity defense-in-depth observations were noted (non-blocking).

**Final decision:** **APPROVE P3**

---

## 2. Finding-by-Finding Verification

### `GRD-003` — Encoded Payload Screening (`7e6f713`) — **PASS**
- **Locations:** `core/models.py:117`, `core/normalise.py:27-29, 118-160`, `plugins/guards/heuristics.py:97-105`.
- **Verified:**
  - Decoding is explicitly bounded: `_MAX_DECODE_DEPTH = 2`, `_MAX_DECODED_BYTES = 4096`, `_MAX_DECODED_PAYLOADS = 10`.
  - Redacted placeholders stay in `NormalisedText.text` (passed to the LLM); decoded text is isolated in `decoded_payloads` strictly for heuristic screening.
  - `HeuristicsGuard` tracks `matched_labels` so overlapping matches across `text` and `decoded_payloads` are never double-counted.
  - Encoded prompt injections are blocked even for `trusted` tier; benign Base64 stays `clean`.
- **Minor Low note (`P2V-002`):** Base64-decoded strings run `_bounded_unquote()` but not `html.unescape()`. Consider adding bounded `html.unescape()` on Base64-decoded text during P3 cleanup.

### `GRD-004` — Unicode & Markdown Normalization (`7e6f713`) — **PASS**
- **Locations:** `core/normalise.py:14-25, 49-51, 80-116, 152-158`.
- **Verified:**
  - Strips `\u00ad`, `\u200b-\u200f`, `\u202a-\u202e`, `\u2060-\u206f`, `\ufe00-\ufe0f`, `\ufeff`, `\U000e0000-\U000e007f`, and Unicode category `Cf`.
  - Strips unclosed `<details>` blocks plus double-quoted, single-quoted, and parenthesized Markdown link titles.
  - Screens HTML entities and short/interleaved percent-encoding via `decoded_payloads` without mutating original display text.

### `GRD-005` — ML Classifier Validation & Chunk Overlap (`c633938`) — **PARTIAL** (non-blocking Low)
- **Locations:** `plugins/guards/ml_classifier.py:22-92`.
- **Verified:**
  - `_validate_score()` rejects `bool`, non-numeric types, `NaN`, `±inf`, and out-of-range scores, failing closed with `ml_classifier:invalid_output:fail_closed` (`verdict_hint="suspicious"`).
  - `required=False` skipping when `predictor=None` is preserved safely.
  - Sliding-window overlap catches injections crossing chunk boundaries (`test_grd005_ml_classifier_uses_overlapping_chunks`).
- **Minor Low finding (`P2V-001`):**
  - **Location:** `plugins/guards/ml_classifier.py:32`.
  - **Root cause:** `resolved_overlap = (200 if chunk_chars > 200 else 0) if chunk_overlap is None else chunk_overlap`. If a caller passes `chunk_chars=201` without `chunk_overlap`, `step = 201 - 200 = 1`, producing pathological chunk counts on long text. (Production default `chunk_chars=1200` has `step=1000`, so normal runtime is unaffected.)
  - **Recommended remediation:** Use `min(200, chunk_chars // 4)` when `chunk_chars > 200` (e.g., `chunk_chars=201` → `overlap=50`, `step=151`).

### `GRD-006` — Strict URL Parsing & Hostname Validation (`868c5c5`) — **PASS**
- **Locations:** `plugins/output_guards/comment_filter.py:26-30, 80-120`.
- **Verified:**
  - `_URL_RE` catches protocol-relative URLs (`//evil.example`) and dangerous schemes (`ftp`, `file`, `javascript`, `data`, `vbscript`).
  - `_is_url_allowed()` rejects `//`, non-`http(s)` schemes, userinfo/credentials, non-default ports, and malformed IDNs.
  - Trailing dots are normalized and host matching enforces exact hostname or `.allowed` subdomain boundaries (`github.com.evil.example` and `evilgithub.com` are rejected).
  - Secret detection, citation grounding, and P1/P1.1 `_normalize_for_scan()` remain intact.

---

## 3. Cross-Cutting Regression & Git Verification

- **Tests executed:** `pytest tests/security/test_p2_guardrails_remediation.py tests/security/test_p1_guardrails_remediation.py tests/security/test_p1_1_guardrails.py tests/security/test_security_boundaries.py tests/unit/test_core_adapters.py -v` — **55 passed in 2.47s**.
- Prior reported full-suite result (`153 passed in 4.25s` at `1e73f72`) was not rerun since no code changed afterward.
- Commit scope verified: `7e6f713`, `c633938`, `868c5c5`, `1e73f72` touch only P2 files and tests; P1/P1.1 fixes are unchanged; `GRD-007`–`GRD-010` are untouched.
- Pre-existing untracked audit reports remain preserved.

---

## 4. Final Decision

**APPROVE P3** — P2 remediations are verified sound with zero blocking vulnerabilities. Consider folding `P2V-001` (`min(200, chunk_chars // 4)`) and `P2V-002` (`html.unescape()` on Base64-decoded strings) into P3 cleanup.
