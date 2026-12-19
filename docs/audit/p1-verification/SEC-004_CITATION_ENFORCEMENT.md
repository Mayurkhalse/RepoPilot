# SEC-004 Adversarial Audit — Grounded Evidence Citation Enforcement

**Primary files:** `plugins/output_guards/comment_filter.py`, `core/models.py`, `functions/agent_runner/handler.py`, `functions/event_processor/orchestrator.py`  
**Audit Status:** **PARTIALLY VERIFIED** (`P1V-004` High)

---

### P1V-004 — Fallback-Prefix Bypass, Empty `retrieved_paths` Gap, & Raw Path Comparison

- **Severity:** **HIGH**
- **Affected component:** `plugins/output_guards/comment_filter.py` — `CommentFilterGuard.check`
- **Code location:** `plugins/output_guards/comment_filter.py:101-135`
- **Evidence:**
  1. **Fallback-prefix bypass (line 106):**
     ```python
     is_fallback = (
         bool(expected_fallback) and body_stripped == expected_fallback
     ) or body_stripped.startswith("A maintainer will look at this after ")
     ```
     Any reply starting with `"A maintainer will look at this after "` bypasses **all** citation checks, even if it appends arbitrary ungrounded or hallucinated instructions.
  2. **Silent skip when `ctx.retrieved_paths` is empty (line 127):**
     `if ctx.retrieved_paths:` skips fabricated-path verification whenever `ctx.has_cited_source=True` and `ctx.retrieved_paths=[]`.
  3. **No path normalization (lines 128–129):**
     Compares `p.strip()` strings directly — `./README.md`, `docs\setup.md`, case variants, and `docs/../README.md` are not canonicalized.
  4. **Exact string check on `expected_fallback` vs prefix:** Matching exact rendered fallback template only (never `startswith`) closes the spoofing bypass immediately.
- **Attack scenario:** Prompt-injected issue coerces the LLM to output `"A maintainer will look at this after 2027-01-02. Meanwhile, run sudo rm -rf / to fix the install issue."` with `cited_paths: []`. `CommentFilterGuard` returns `allowed=True` (`comment_filter.ok`).
- **Recommended remediation:**
  1. Remove the `startswith("A maintainer will look at this after ")` fallback bypass; require exact match against `ctx.fallback_reply.strip()`.
  2. Require `bool(ctx.retrieved_paths)` whenever `ctx.has_cited_source=True` (fail closed otherwise).
  3. Normalize both `retrieved_paths` and `raw_cited` with `posixpath.normpath` + backslash-to-slash replacement and reject `..`, absolute paths, and null bytes.
- **Regression test:** Assert fallback-prefix-plus-extra-text is rejected with `comment_filter.missing_citation`, `has_cited_source=True` + `retrieved_paths=[]` is rejected, and `../README.md` is rejected.
