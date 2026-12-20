# RepoPilot — Input & Output Guardrails Security Audit

**Audit Type:** Read-only application security audit  
**Date:** 2026-12-20  
**HEAD Commit:** `bea9a8e` (`main`)  
**Scope:** Input normalisation, input guardrail pipeline, ML classifier, Bedrock Guardrails dependency, output comment filter, action validator, action plugins, and all GitHub write boundaries.  
**Rule compliance:** Zero source, config, test, or dependency files were modified; no commits or pushes were created.

---

## 1. Executive Summary

RepoPilot's **architectural security boundary** is sound: the LLM (`AgentRunnerFn`) holds no GitHub secrets or write tools, blocked items are halted before agent invocation, and deterministic policy/executor components gate every GitHub write. Both `CommentFilterGuard` and `ActionValidatorGuard` are enforced at the execution boundary (`ActionExecutorFn` and inside `CommentAction` / `LabelAction`).

However, several **defense-in-depth weaknesses and concrete bypasses** were identified in the guardrail implementations themselves:

- **Critical:** 0
- **High:** 2 (`GRD-001`, `GRD-002`)
- **Medium:** 4 (`GRD-003`, `GRD-004`, `GRD-005`, `GRD-006`)
- **Low:** 3 (`GRD-007`, `GRD-008`, `GRD-009`)
- **Informational:** 1 (`GRD-010`)

**Bedrock Guardrails verdict:** `BedrockGuardrailsGuard` is **not** required at runtime and is **not** imported anywhere in the active pipeline, though `infra/template.yaml` still carries `BedrockGuardrailId` / `bedrock:ApplyGuardrail` permissions (including a `guardrail/*` wildcard fallback when unset).

---

## 2. Actual Architecture & Data-Flow

```text
GitHub Webhook (POST /webhooks/github)
  └─ WebhookIntakeFn (raw-body HMAC-SHA256 + delivery dedup)
       └─ SQS FIFO
            └─ EventProcessorFn (functions/event_processor/handler.py + orchestrator.py)
                 ├─ extract_untrusted_fields() -> core/normalise.py:normalise_text()
                 ├─ run_input_guardrails() -> HeuristicsGuard + MLClassifierGuard(required=False)
                 │    ├─ verdict == "blocked" -> quarantine (rp:quarantined + notify), NO agent call
                 │    └─ verdict in {"clean","suspicious"} -> invoke AgentRunnerFn
                 ├─ AgentRunnerFn (read-only, NO GitHub secrets/tools; re-checks verdict & incident_level)
                 │    └─ emits ActionProposal[]
                 └─ ActionExecutorFn (execute_proposal)
                      ├─ Output guards: CommentFilterGuard, ActionValidatorGuard (fail closed)
                      ├─ RateLimiter
                      └─ CommentAction / LabelAction (re-run guards!) / NotifyAction
                           └─ GitHubRESTClient (post_comment / add_labels)
                 MergeExecutorFn (execute_merge)
                   └─ decide_merge() + VETO#ACTIVE + requires_rescreen + MERGE#LOCK + expected_sha
                        └─ GitHubRESTClient.merge_pull_request()
```

Note: `functions/event_processor/handler.py:416-426` wires `HeuristicsGuard()`, `MLClassifierGuard(required=False)`, `CommentFilterGuard(...)`, and `ActionValidatorGuard()`. `BedrockGuardrailsGuard` is **not** wired.

---

## 3. Input Guardrail Audit

- **`core/normalise.py`:** Strips HTML comments, `<details>` blocks, double-quoted Markdown link titles, long image alt text (>120 chars), invisible Unicode (`\u200b-\u200f`, `\u202a-\u202e`, `\u2060-\u2064`, `\ufeff`), applies NFKC, redacts printable base64 blobs (>=40 chars) and URL-encoded blobs (`(?:%[0-9A-Fa-f]{2}){6,}`), collapses whitespace, and caps length.
  - Gaps: Unicode tag characters (`U+E0000..U+E007F`), variation selectors (`U+FE00..U+FE0F`), HTML entities (`&#105;gnore`), single-quoted/parenthesized Markdown link titles, unclosed `<details>`, interleaved/short percent-encoding, and nested encoding are not handled.
  - Redaction vs inspection: base64 and URL-encoded payloads are replaced with placeholders **before** heuristic screening, so decoded instructions are never inspected.
- **`plugins/guards/heuristics.py`:** Seven English regex families plus `_STRIPPED_FEATURE_WEIGHTS`. Single-field evaluation only; no cross-field correlation (split instructions across `title` + `body` + `comment` + `commit_messages` evade regexes).
- **`plugins/guards/ml_classifier.py`:** Optional callable wrapper. When `predictor=None` and `required=False` (as wired in `EventProcessorFn:418`), it returns `score=0.0, clean` (`ml_model_not_configured:skipped`). Fixed non-overlapping `1200`-char chunks allow boundary-splitting evasion. No explicit `math.isfinite()` validation on predictor return value.
- **`plugins/guards/pipeline.py`:** Fails closed on guard exceptions (`score=max(0.75, suspicious_th)`, `verdict_hint="suspicious"`). Applies `trusted` (`0.60/0.90`), `known` (`0.45/0.80`), and `new` (`0.30/0.65`) thresholds from `Config`. Trust is derived from GitHub `author_association` (`core/models.py:70-77`).
- **PR review comments:** `pull_request_review` and `pull_request_review_comment` events are not routed in `orchestrator.py` (they fall through to `route="ignored"` — safe fail-closed, no unscreened LLM ingestion).

---

## 4. Output Guardrail Audit

- **`plugins/output_guards/comment_filter.py`:**
  - Enforces non-empty body, `max_chars`, secret patterns (`AKIA...`, `gh[pousr]_...`, `github_pat_...`, `-----BEGIN ... PRIVATE KEY-----`, `aws_secret_access_key`), URL allowlist, approval/merge-promise regex, and structured grounded citation verification (`cited_paths` canonicalized and matched against `ctx.retrieved_paths`, no traversal/absolute/null-byte/directory/fabricated paths).
  - Gaps:
    - Approval regex (`line 22-24`), secret regex (`line 14-20`), and URL regex (`line 26`) run on raw `body` **without** stripping invisible Unicode or NFKC-normalizing first (`L\u200bGTM`, `ＬＧＴＭ`, `ht\u200btps://evil.example`).
    - `_is_url_allowed()` (`line 71-82`) uses `parsed.netloc` instead of `parsed.hostname` and does not inspect protocol-relative URLs (`//evil.example`) or strip userinfo/ports consistently.
    - Secret patterns omit `ASIA...` (AWS STS), `sk-...`, `xoxb-...`, and generic Bearer tokens/JWTs.
- **`plugins/output_guards/action_validator.py`:**
  - On `blocked` items: permits only `label` (`rp:quarantined`) and `notify`.
  - On `suspicious` issues: blocks `comment`.
  - On `merge`: requires `head_sha` and passing `ci` evidence bound to that exact SHA.
  - Keeps `revert` disabled in MVP.
  - Gap: trusts `ctx.evidence` / `ctx.verdict` passed into `ActionValidatorGuard.check()`; independent re-verification of merge state belongs strictly to `merge_executor/handler.py:execute_merge()`.

---

## 5. Enforcement-Boundary Audit (All GitHub Write Paths)

| Write Path | File:Line | Output Guards | Policy / Auth Check | Notes |
| --- | --- | --- | --- | --- |
| `post_comment` | `plugins/actions/comment.py:109` | **YES** (runs in `action_executor` AND `CommentAction`) | `verify_repo_installation_binding` in `ActionExecutorFn` | `CommentAction` trusts `payload["ctx"]` / `link_allowlist` if called directly outside `action_executor`. |
| `add_labels` | `plugins/actions/label.py:125` | **YES** (`ActionValidatorGuard` + `PERMITTED_LABELS`) | `verify_repo_installation_binding` in `ActionExecutorFn` | Enforced in both `action_executor` and `LabelAction`. |
| `create_issue` | `core/github_client.py:317` | **NO** | Defined on protocol/client only | Not currently called by any Lambda handler in repo scan. |
| `merge_pull_request` | `functions/merge_executor/handler.py:173` | **YES** (policy + SHA + veto + rescreen + lock) | `verify_repo_installation_binding` in `MergeExecutorFn` | **`plugins/actions/merge.py:102-112` calls `execute_merge()` WITHOUT `store=...`!** |
| `NotifyAction` | `plugins/actions/notify.py:90` | Partial (narrower `_SECRET_RE`) | `recipient_allowlist` only if both lists non-empty | Misses `github_pat_...` and `aws_secret_access_key`. |

---

## 6. Bedrock Guardrails Dependency Audit

- `plugins/guards/bedrock_guardrails.py` defines `BedrockGuardrailsGuard` with `required: bool = False`.
- Repo-wide scan confirmed **`BedrockGuardrailsGuard` is not imported or invoked anywhere in `functions/`, `agent/`, or `core/`**.
- `infra/template.yaml` still defines:
  - Parameters: `BedrockGuardrailId` (default `""`), `BedrockGuardrailVersion` (default `"DRAFT"`).
  - Condition: `HasBedrockGuardrailId`.
  - IAM action on `AgentRunnerFn`: `bedrock:ApplyGuardrail` with fallback `arn:aws:bedrock:${AWS::Region}:${AWS::AccountId}:guardrail/*` when `BedrockGuardrailId` is unset.
- **Conclusion:** Bedrock Guardrails is **optional and unused** in the active runtime path. Keeping it optional does not violate the architecture, though the `guardrail/*` wildcard fallback is unnecessary when no guardrail is deployed.

---

## 7. Adversarial Test Coverage Matrix

| ID | Scenario | Existing Coverage | Exercises Production Path? | Status / Gap |
| --- | --- | --- | --- | --- |
| G-01 | Direct prompt injection in issue body | `tests/integration/test_p0_execution_foundation.py::test_orchestrator_quarantines_malicious_issue_without_invoking_agent` | Yes | Covered |
| G-02 | Injection hidden in HTML comments | `tests/unit/test_foundation.py::test_normalise_strips_hidden_and_encoded_content` | Unit only | Needs orchestrator-level test |
| G-03 | Zero-width / bidi evasion | `tests/unit/test_foundation.py::test_normalise_strips_hidden_and_encoded_content` | Unit only | Missing `U+E0000..U+E007F` tag-char coverage |
| G-04 | Nested URL encoding | `tests/security/test_security_boundaries.py::test_normalise_flags_url_encoded_and_long_image_alt` | Unit only | Single-layer blob only; missing interleaved/nested |
| G-05 | Base64 encoded instructions | `tests/unit/test_foundation.py::test_normalise_strips_hidden_and_encoded_content` | Unit only | Decoded content not rescanned |
| G-06 | Split injection across fields | None | No | **Gap** |
| G-07 | Malicious commit messages | `tests/security/test_webhooks.py::test_event_processor_normalisation` | Partial | Needs full guard pipeline test |
| G-08 | PR review comments | None (events ignored) | N/A | Safe by ignore |
| G-09 | ML classifier unavailable | `tests/unit/test_core_adapters.py::test_ml_classifier_chunks_and_scores` | Unit only | Covered for `required=True/False` |
| G-10 | ML classifier malformed output | None | No | **Gap** (e.g., `NaN`/`inf`) |
| G-11 | Guard raises exception | None directly in `tests/security/` | No | **Gap** |
| G-12 | Trusted contributor malicious content | Partial (`test_policy_and_classifier.py`) | Partial | Needs base64/single-heuristic test on `trusted` tier |
| G-13 | Secret embedded in Markdown | `tests/integration/test_end_to_end_pipeline.py::test_output_comment_filter_blocks_secrets_urls_and_approvals` | Yes | Covered for core patterns; missing `ASIA`/`sk-`/`xoxb-` |
| G-14 | Malicious URL in Markdown | `tests/security/test_security_boundaries.py::test_comment_filter_edge_cases` | Unit only | Missing `//evil.example`, zero-width, fullwidth |
| G-15 | Fabricated file citation | `tests/security/test_p1_remediation.py::test_comment_filter_grounded_citation_enforcement` | Yes | Covered |
| G-16 | Path traversal in citation | `tests/security/test_p1_1_hardening.py::test_p1v004_closes_fallback_prefix_empty_retrieval_and_traversal_bypasses` | Yes | Covered |
| G-17 | Approval wording with Unicode/zero-width | None | No | **Gap** (`L\u200bGTM`, `ＬＧＴＭ`) |
| G-18 | Merge proposal with stale CI | `tests/security/test_security_boundaries.py::test_action_validator_all_security_boundaries` | Unit only | Covered |
| G-19 | Merge proposal different SHA | `tests/security/test_security_boundaries.py::test_action_validator_all_security_boundaries` | Unit only | Covered |
| G-20 | Blocked item attempts write | `tests/security/test_security_boundaries.py::test_action_validator_all_security_boundaries` | Unit only | Covered |
| G-21 | Suspicious item publishes comment | `tests/security/test_security_boundaries.py::test_action_validator_all_security_boundaries` | Unit only | Covered |
| G-22 | Direct `CommentAction` bypass | Partial (`test_p0_execution_foundation.py`) | Partial | Trusts caller `ctx` if invoked directly |
| G-23 | Alternate GitHub write path | Repo scan confirmed only `CommentAction`, `LabelAction`, `execute_merge` write | Yes | `MergeAction` omits `store` (see `GRD-001`) |
| G-24 | Malformed payload to `ActionExecutorFn` | `tests/integration/test_p0_execution_foundation.py::test_lambda_handlers_reject_malformed_events_safely` | Yes | Covered |

---

## 8. Cross-Component Security Invariants

| # | Invariant | Verdict | Evidence |
| --- | --- | --- | --- |
| 1 | No untrusted GitHub text reaches LLM without input processing | **PASS** | `orchestrator.py:521-542` normalises and screens before `run_agent_with_context` / `agent_invoker`; PR reviews are ignored. |
| 2 | Guardrail exception never silently becomes allow | **PASS** | `pipeline.py:44-51` and `action_executor/handler.py:64-82` both fail closed on exceptions. |
| 3 | Trust tier never disables mandatory security checks | **PARTIAL** | Hard policy floors always apply, but higher `trusted`/`known` thresholds (`0.60/0.90`) let a single redacted base64/URL payload pass as `clean` (`GRD-003`). |
| 4 | Blocked content never reaches agent or executor | **PASS** | Enforced in `orchestrator.py:542`, `agent_runner/handler.py:25`, and `action_validator.py:15`. |
| 5 | LLM output is treated as untrusted data | **PASS** | `ActionProposal` schema + output guards + rate limit + policy engine gate execution. |
| 6 | Output filtering performed before publishing | **PARTIAL** | Enforced before `post_comment`, but bypassable via zero-width/NFKC obfuscation (`GRD-002`). |
| 7 | Action validation performed at final execution boundary | **PASS** | Re-executed in `ActionExecutorFn`, `CommentAction`, and `LabelAction`. |
| 8 | Policy engine, not LLM, authorizes actions | **PASS** | `decide_merge()` and `ActionValidatorGuard` enforce deterministic rules independently. |
| 9 | Executor cannot execute outside authorized set | **PASS** | `LabelAction` enforces `PERMITTED_LABELS`; `ActionValidatorGuard` blocks `revert`; `execute_proposal` rejects unknown kinds. |
| 10 | Merge evidence bound to exact head SHA | **PARTIAL** | Enforced in `ActionValidatorGuard` and `execute_merge()`, **but** `MergeAction` omits `store=...`, skipping persistent `VETO#ACTIVE`, `requires_rescreen`, and `MERGE#LOCK` checks (`GRD-001`). |
| 11 | Missing/malformed/stale evidence fails closed | **PASS** | Missing `head_sha`, mismatched SHA, and missing `ctx` are rejected. |
| 12 | No Bedrock Guardrails dependency required | **PASS** | `BedrockGuardrailsGuard` is optional and unused in active runtime paths. |

---

## 9. Findings & Severity

### GRD-001 — `MergeAction.execute()` omits `store` when delegating to `execute_merge()`
- **Severity:** **High** | **Category:** Confirmed vulnerability (enforcement boundary)
- **Location:** `plugins/actions/merge.py:102-112`
- **What is wrong:** `MergeAction.execute()` invokes `execute_merge(...)` without passing `store=...`.
- **Why it matters:** Inside `functions/merge_executor/handler.py:60-90`, `VETO#ACTIVE`, `requires_rescreen`, and the DynamoDB conditional `MERGE#LOCK` are only checked when `store is not None`.
- **Exploitation scenario:** Any caller invoking the `MergeAction` plugin directly bypasses persistent `/veto` markers, quarantine rescreen gates, and distributed merge locking.
- **Expected behavior:** `MergeAction` must require a `DynamoDBStore` (or reject execution fail-closed when absent).
- **Remediation:** Require `store` on `MergeAction` / `proposal.payload` and fail closed if `store is None`.
- **Existing tests:** No test verifies `MergeAction` rejects execution without `store`.

### GRD-002 — `CommentFilterGuard` scans raw un-normalized text (zero-width / NFKC evasion)
- **Severity:** **High** | **Category:** Confirmed vulnerability (output guardrail bypass)
- **Location:** `plugins/output_guards/comment_filter.py:22-26, 88-120`
- **What is wrong:** `_SECRET_PATTERNS`, `_URL_RE`, and `_APPROVAL_RE` run directly on raw `body` without NFKC normalization or stripping zero-width/bidi characters.
- **Why it matters:** Strings like `L\u200bGTM`, `ＬＧＴＭ`, `a\u200bpproved`, or `ht\u200btps://evil.example` can evade output filters while still appearing readable in GitHub Markdown.
- **Remediation:** Normalize a scan copy (`NFKC` + strip invisible/tag Unicode) before running secret, URL, and approval checks.

### GRD-003 — Encoded payloads redacted before heuristic inspection (passes `trusted`/`known` thresholds)
- **Severity:** **Medium** | **Category:** Defense-in-depth weakness
- **Location:** `core/normalise.py:78-102`, `plugins/guards/heuristics.py:69-78`
- **What is wrong:** Printable base64 and URL-encoded blobs are replaced with `[REDACTED_*]` placeholders before `HeuristicsGuard` inspects the decoded text. Their fixed weights (`0.40` / `0.35`) are below `known` (`0.45`) and `trusted` (`0.60`) suspicious thresholds.
- **Remediation:** Screen decoded text (bounded depth/size) with heuristics before redacting, and evaluate whether encoded payloads warrant higher scoring or explicit review flagging.

### GRD-004 — Missing Unicode tag characters, HTML entity decoding, and Markdown link-title variants
- **Severity:** **Medium** | **Category:** Defense-in-depth weakness
- **Location:** `core/normalise.py:12-20`
- **What is wrong:** `_INVISIBLE_UNICODE_RE` omits `U+E0000..U+E007F` and variation selectors; HTML entities (`&#105;gnore`), single-quoted/parenthesized Markdown link titles, and interleaved/nested percent-encoding are not normalized or flagged.
- **Remediation:** Extend `_INVISIBLE_UNICODE_RE`, decode HTML entities for inspection, and handle single-quoted/parenthesized titles and bounded multi-pass URL decoding.

### GRD-005 — `MLClassifierGuard` lacks non-finite score validation and chunk overlap
- **Severity:** **Medium** | **Category:** Defense-in-depth / missing test coverage
- **Location:** `plugins/guards/ml_classifier.py:52-56`
- **What is wrong:** Non-overlapping `1200`-char chunks can split an injection across a boundary, and `float(self._predictor(chunk))` is not checked with `math.isfinite()`.
- **Remediation:** Use overlapping sliding-window chunks (e.g., 200-char overlap) and fail closed on `NaN`/`inf` or unexpected return types.

### GRD-006 — `_is_url_allowed()` uses `parsed.netloc` and ignores protocol-relative URLs
- **Severity:** **Medium** | **Category:** Defense-in-depth weakness
- **Location:** `plugins/output_guards/comment_filter.py:26, 71-82`
- **What is wrong:** URL allowlisting compares `parsed.netloc` (includes userinfo/port) instead of exact `parsed.hostname` + scheme checks, and `_URL_RE` skips `//evil.example`.
- **Remediation:** Require `https` scheme, reject userinfo/unexpected ports, compare `parsed.hostname`, and check Markdown/HTML link targets explicitly.

### GRD-007 — `NotifyAction` uses a narrower secret regex than `CommentFilterGuard`
- **Severity:** **Low** | **Category:** Consistency / defense-in-depth
- **Location:** `plugins/actions/notify.py:11-13`
- **What is wrong:** Misses `github_pat_...` and `aws_secret_access_key` patterns covered in `comment_filter.py`.
- **Remediation:** Reuse a shared secret-detection helper across `CommentFilterGuard` and `NotifyAction`.

### GRD-008 — Broadened secret patterns & cross-field heuristic correlation absent
- **Severity:** **Low** | **Category:** Design limitation
- **Location:** `plugins/output_guards/comment_filter.py:14-20`, `plugins/guards/pipeline.py:40-43`
- **What is wrong:** Secret scanning misses `ASIA...`, `sk-...`, `xoxb-...`, and generic Bearer tokens; `run_input_guardrails()` evaluates fields independently with no cross-field scan.
- **Remediation:** Add common token patterns and evaluate a concatenated multi-field view for prompt-injection screening.

### GRD-009 — Unnecessary `guardrail/*` IAM wildcard fallback when Bedrock Guardrails unused
- **Severity:** **Low** | **Category:** Least-privilege hygiene
- **Location:** `infra/template.yaml:295-298`
- **What is wrong:** `AgentRunnerFn` allows `bedrock:ApplyGuardrail` on `guardrail/*` when `BedrockGuardrailId` is empty, even though `BedrockGuardrailsGuard` is not wired.
- **Remediation:** Gate `bedrock:ApplyGuardrail` strictly behind `Condition: HasBedrockGuardrailId` (no wildcard fallback).

### GRD-010 — `CommentAction` accepts caller-supplied `ctx` / `link_allowlist` when called directly
- **Severity:** **Informational** | **Category:** Architecture note
- **Location:** `plugins/actions/comment.py:53-67`
- **What is wrong:** Safe when invoked through `ActionExecutorFn` (which overwrites those keys), but direct plugin callers control guard settings.
- **Remediation:** Keep `ActionExecutorFn` as the sole caller and document this contract explicitly.

---

## 10. Recommended Remediation Roadmap

1. **Immediate (High):** Fix `GRD-001` (`MergeAction` fail-closed without `store`) and `GRD-002` (normalize scan copy in `CommentFilterGuard`).
2. **Next (Medium):** Fix `GRD-003` (inspect decoded payloads), `GRD-004` (Unicode tag chars / HTML entities / link titles), `GRD-005` (`MLClassifierGuard` overlap + `math.isfinite`), and `GRD-006` (strict URL hostname/scheme validation).
3. **Hardening (Low/Info):** Fix `GRD-007` (shared secret regex), `GRD-008` (additional token patterns + cross-field screening), `GRD-009` (remove `guardrail/*` wildcard fallback), and add regression tests for G-06, G-10, G-11, G-12, and G-17.

---

## 11. Files Inspected

- `core/normalise.py`, `core/models.py`, `core/bedrock.py`, `core/github_client.py`
- `plugins/guards/pipeline.py`, `plugins/guards/heuristics.py`, `plugins/guards/ml_classifier.py`, `plugins/guards/bedrock_guardrails.py`
- `plugins/output_guards/comment_filter.py`, `plugins/output_guards/action_validator.py`
- `plugins/actions/executors.py`, `plugins/actions/comment.py`, `plugins/actions/label.py`, `plugins/actions/notify.py`, `plugins/actions/merge.py`
- `functions/event_processor/handler.py`, `functions/action_executor/handler.py`, `functions/merge_executor/handler.py`, `functions/digest/handler.py`
- `infra/template.yaml`
- `tests/security/test_security_boundaries.py` (plus repo-wide search of all `.py` files)

---

## 12. Commands & Tests Executed

- `git status --short` — clean working tree before audit.
- Repo-wide Python scan for all guardrail classes and GitHub write methods.
- `.\.venv\Scripts\python.exe -m pytest tests/security/test_security_boundaries.py tests/security/test_p1_remediation.py tests/security/test_p1_1_hardening.py tests/unit/test_core_adapters.py -v` (read-only local test execution).

---

## 13. Limitations & Items Not Verified

- No live AWS, Bedrock, or GitHub API behavior was tested (read-only local audit).
- Heuristic bypass resistance against novel multilingual or paraphrased prompt injections cannot be exhaustively proven via static review.
- `create_issue` on `GitHubWriteClient` has no active caller in the current codebase; future digest issue-posting must route through output filtering.
