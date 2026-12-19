# RepoPilot — Security Audit

All findings below are backed by verified repository code and line numbers. No vulnerabilities are fabricated.

---

## Confirmed Positive Security Controls
- **Constant-time raw-body HMAC-SHA256 verification** occurs strictly before JSON decoding (`functions/webhook_intake/handler.py:124-131,196-205`).
- **Agent has zero write credentials and zero destructive tools** (`agent/tools.py:14-21`, `functions/agent_runner/handler.py:18-32`).
- **Blocked verdicts never reach the agent** (`functions/agent_runner/handler.py:25-26`).
- **Pure deterministic policy engine** (`core/policy.py:31-79`) consumes structured facts only and enforces hard floors, exact SHA matching, master switch (`default=False`), breaker, incident level, and rate limits.
- **Merge executor enforces `require_explicit_approval=True` and `expected_sha`** (`functions/merge_executor/handler.py:34,49-88`).
- **Slash command auth verifies GitHub API permission** (`functions/session_control/handler.py:114-121`), never comment text.

---

## Security Findings

### SEC-001 — Missing Lambda Entry Points (`lambda_handler`)
- **Severity:** **Critical** (Deployment / Availability Blocker)
- **Feature:** Infrastructure / All MVP Lambdas
- **File:** `infra/template.yaml:119,143,158,171`
- **Evidence:** References `functions.webhook_intake.handler.lambda_handler`, `functions.event_processor.handler.lambda_handler`, `functions.action_executor.handler.lambda_handler`, and `functions.digest.handler.lambda_handler`, none of which exist.
- **Impact:** Stack deploys but fails closed on every invocation with `Runtime.HandlerNotFound`.
- **Remediation:** Implement thin `lambda_handler(event, context)` adapters that load secrets/config from Secrets Manager/env vars and delegate to the existing pure handlers.

### SEC-002 — Unpaginated `get_pr_files` Can Hide Protected Paths
- **Severity:** **High** (Authorization / Policy Bypass Risk)
- **Feature:** `F5`, `F8`, `F10`
- **File:** `core/github_client.py:106-119` (`GitHubRESTClient.get_pr_files`)
- **What is wrong:** Calls `GET /repos/{full_name}/pulls/{number}/files` without `per_page=100` or pagination (`page=2..N` / `Link` header). GitHub defaults to 30 files per page.
- **Exploitation scenario:** An attacker opens a PR modifying 30 benign Markdown files plus a 31st file `.github/workflows/ci.yml` or `src/auth/login.py`. `RuleBasedClassifier` classifies it as `docs`, and `decide_merge`'s `hard_floor.paths` check never sees file #31.
- **Expected secure behavior:** Paginate all pages up to GitHub's 3,000-file cap (and fail closed if file count equals the cap or pagination fails).
- **Status:** **Confirmed in code** (live GitHub API call not yet verified).

### SEC-003 — `/veto` and `/release` Do Not Mutate Authoritative State
- **Severity:** **High** (Control Integrity)
- **Feature:** `F1`
- **File:** `functions/session_control/handler.py:211-233` (`veto`), `263-279` (`release`)
- **What is wrong:** Both commands only append activity log records. Neither updates `MERGEJOB` status to `"vetoed"` nor transitions a `QUARANTINED` item back to `CLASSIFIED`.
- **Impact:** If `merge_executor` checks `job.status == "vetoed"` from DynamoDB, a maintainer's `/veto` comment would **not** stop the merge job.
- **Remediation:** Update `MERGEJOB` (`status="vetoed"`) on `/veto` and persist item state transition + re-screen enqueue on `/release`.

### SEC-004 — Output `CommentFilterGuard` Omits Grounded-Citation Check
- **Severity:** **High** (Hallucination / Trust Boundary Violation vs README §5.8)
- **Feature:** `F9`
- **File:** `plugins/output_guards/comment_filter.py:62-104` (`CommentFilterGuard.check`)
- **What is wrong:** README §5.8 requires replies only when retrieval produced a cited source (otherwise fallback). `check()` ignores `ctx.has_cited_source` and `proposal.payload["cited_paths"]`.
- **Remediation:** Enforce citation check in `CommentFilterGuard.check` for issue reply proposals (allowing fallback reply text explicitly).

### SEC-005 — `detect_duplicate` Ignores Stored `model_id` & `text_hash`
- **Severity:** **Medium** (Correctness / Poisoning Resistance)
- **Feature:** `F4`
- **File:** `agent/nodes/workflow_nodes.py:113-135`
- **What is wrong:** Compares `current_vec` against stored vectors without checking `row["model_id"] == deps.bedrock.embedding_model_id` or caching via `text_hash`.
- **Impact:** Changing the embedding model mixes incompatible vector spaces, producing false duplicate flags or missed duplicates.
- **Remediation:** Skip/re-index stored embeddings whose `model_id` differs; short-circuit embedding API call when `text_hash` and `model_id` match.

### SEC-006 — `PluginRegistry.discover_entry_points` Swallows Load Errors
- **Severity:** **Medium** (Fail-Closed Violation)
- **Feature:** Foundation / Plugin System
- **File:** `core/registry.py:49-70`
- **What is wrong:** On `Exception`, logs and continues without raising. If a security guard plugin fails to import, callers may not notice unless `resolve()` later rejects the missing name.
- **Remediation:** Raise `PluginError` (or mark stage degraded) when loading a configured guard/verifier fails.

### SEC-007 — `RateLimiter` Pre-Read + Unconditional Increment Skew
- **Severity:** **Medium** (Availability / Race Condition)
- **Feature:** `F9`
- **File:** `core/rate_limit.py:45-55`
- **What is wrong:** Reads count, increments DynamoDB counter, then checks `new_count > limit`. Safe against *exceeding* the cap (fails closed), but rejected concurrent requests permanently inflate the counter.
- **Remediation:** Use a DynamoDB conditional update (`ConditionExpression: "#c < :limit"`) so rejected requests do not increment the counter.

### SEC-008 — Incomplete Cloud IAM, SNS Subscription & Lifecycle Rules
- **Severity:** **Medium** (Operational Security)
- **Feature:** `F22`, Infrastructure
- **File:** `infra/template.yaml`
- **Evidence:** Missing `session_control`, `agent_runner`, `merge_executor`, `timer_handler`, `incident_manager`; `AlarmsTopic` has no email subscription for `AlertEmail`; `ArtifactsBucket` lacks lifecycle expiry rules & access logging; `EventProcessorFn` lacks SQS/Lambda/Secrets IAM to invoke downstream components.

### SEC-009 — Unvalidated JSON Schema & Unused CI Check
- **Severity:** **Low**
- **File:** `core/schema/holiday-mode.schema.json`
- **Evidence:** Nested config sections (`agent`, `guardrails`, `merge_policy`, `hard_floor`, etc.) are typed as bare `{"type": "object"}`, and nothing references this schema file at runtime or in CI (Pydantic `Config` enforces strictness in Python instead).

### SEC-010 — `get_combined_ci_status` Ignores Legacy Commit Statuses
- **Severity:** **Low**
- **File:** `core/github_client.py:125-135`
- **Evidence:** Only queries `/commits/{head_sha}/check-runs`. Fails closed (`"error"`) when no check runs exist, so it is safe but incompatible with CI providers reporting only via `/commits/{head_sha}/status`.
