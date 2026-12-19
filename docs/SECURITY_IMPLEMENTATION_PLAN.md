# RepoPilot — Security Implementation Plan

**Source of Truth:** [README.md §14, §16.1](../README.md)

## 1. Non-Negotiable Security Invariants

1. **No write credentials in agent:** `agent_runner` holds zero GitHub App private keys or write tokens.
2. **No destructive tools in agent:** Only read-only tools and structured proposal builders exist in `agent/tools.py`.
3. **Deterministic policy boundary:** `core/policy.py` is a pure function consuming structured facts (`PRFacts`, `Classification`, `Evidence`, `Config`, `RepoState`) — never raw contributor text.
4. **Fail closed:** Any exception in an input guard, output guard, signature verifier, permission check, or policy validation denies the action / quarantines the item.
5. **Auditability:** Every allow/deny decision records `allowed`, `rule`, `reason`, and correlation ID.
6. **Least privilege:** Separate IAM roles per Lambda function; GitHub App permissions minimized.
7. **Master switch OFF:** `merge_policy.enabled` defaults to `false`; explicit maintainer approval required for merges in initial release.

## 2. Trust Boundaries & Mitigations Matrix

| Component | Trust Boundary | Attacker-Controlled Inputs | Controls | Verification Test |
|---|---|---|---|---|
| `webhook_intake` | Internet → API Gateway | HTTP headers, raw JSON body | HMAC-SHA256 over **raw body**, `hmac.compare_digest`, delivery GUID dedupe, active session check, strict JSON decode | Forged sig (401), modified body (401), missing sig (401), duplicate delivery (200 no-op), malformed JSON (400), inactive session dropped |
| `session_control` | GitHub comment → control plane | Comment text, sender login | Verify write/maintain/admin permission via GitHub API (never trust comment text) | Spoofed `/holiday off` / `/approve` / `/veto` from non-maintainer rejected |
| `core/normalise.py` | Untrusted text → Guardrails | Titles, bodies, comments, branch names, commit messages, diff lines | HTML comment/`<details>` stripping, zero-width & bidi char removal, NFKC, whitespace collapse, base64/URL blob flagging, length truncation with `original_len` | Hidden HTML comment, bidi trojan chars, zero-width splitting, base64 payload, oversized field truncation |
| `plugins/guards/*` | Normalised text → Agent | Normalised text + `stripped_features` | Heuristics + ML adapter + Bedrock Guardrails; trust-tier thresholds (`trusted`, `known`, `new`); `blocked` never reaches agent; `suspicious` forces restricted mode | Injection regression corpus (precision/recall), fail-closed on guard exception, trust-tier escalation |
| `agent/*` | Screened text → Proposals | Delimited data fields | Untrusted data wrapped in XML-like delimiters with anti-instruction system prompt; versioned prompts; JSON schema validation; restricted mode disables replies | Tool inventory assertion (no merge/close/push/approve), restricted mode emits zero replies, malformed LLM output dropped |
| `plugins/classifiers/rule_based.py` | GitHub metadata → Policy | File paths & line counts (not PR text) | Glob matching order (`security_sensitive` → `breaking` → `dependency` → `docs` → size tiers); path normalization prevents traversal tricks | Protected workflow path, `..` traversal path, huge docs PR, PR description lying about "docs only" |
| `core/policy.py` | Structured facts → Merge decision | `PRFacts`, `Evidence`, `Config`, `RepoState` | Pure function: master switch → breaker → incident level → hard floor → type rule → SHA-bound evidence → rate limit | Invariant/property tests: hard floor unbreakable, stale SHA rejected, adding protected path never turns deny→allow |
| `plugins/output_guards/*` | Proposals → GitHub writes | Draft comment text, labels, action kind | Secret regexes (AWS/GitHub/PEM), URL allowlist, approval-language block without policy decision, required footer, length cap, citation check | Leaked secret blocked, phishing URL blocked, "LGTM/merging" blocked without decision, suspicious item reply blocked |
| `action_executor` | Validated proposals → GitHub API | `ActionProposal` | Re-runs output guards, enforces hourly DynamoDB rate limit, logs audit event for allowed & blocked | Rate-limit exhaustion blocks write, rejected action writes audit entry with reason |
| `merge_executor` | Timer expiry → GitHub merge | `PRFacts`, `MergeJob` | Full re-decision at expiry, `sha` parameter on merge API call, explicit approval check | Head SHA moved between verify and merge → denied; vetoed job → denied; incident level > 0 → denied |
| `digest` | DynamoDB → Maintainer outputs | Screened summaries only | Never includes raw contributor text; deterministic priority ordering | Quarantined items sorted first; no raw unscreened text in output |

## 3. Incident Operating Levels (Fail-Closed Enforcement)

- Level `0` (Normal): All enabled features run.
- Level `1` (Degraded): Intake, logging, classification, input guardrail continue; agent replies, auto-merge, sandbox runs stop.
- Level `2` (Safe mode): Intake and logging only; agent, comments, labels, merges, sandbox stop.
- Level `3` (Halt): Webhook ack + queue retention only; everything else stops.

Every execution Lambda checks the active incident level (strongly consistent read) and fails closed if level forbids its work.

## 4. Secrets & IAM Hygiene

- Never commit `.env`, PEM keys, tokens, or local DB files (enforced via `.gitignore`).
- All secrets loaded from environment variables locally and AWS Secrets Manager in cloud.
- Structured JSON logs never emit raw contributor text or secrets at INFO level.
