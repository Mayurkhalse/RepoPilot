# SEC-008 Adversarial Audit — AWS SAM & Lambda Infrastructure

**Primary file:** `infra/template.yaml`  
**Audit Status:** **PARTIALLY VERIFIED** (`P1V-005` High, `P1V-006` Medium, `P1V-008` Medium, `P1V-009` Low, `P1V-010` Low)

---

### P1V-005 — `EventProcessorFn` Runtime Wiring vs IAM Policy Divergence

- **Severity:** **HIGH**
- **Affected component:** `infra/template.yaml:185-209`, `functions/event_processor/handler.py:274-303`
- **Evidence:**
  - `infra/template.yaml` grants `EventProcessorFn` `LambdaInvokePolicy` for `AgentRunnerFn`, `ActionExecutorFn`, and `SessionControlFn` — and **NO** Bedrock or Secrets Manager permissions.
  - Yet `functions/event_processor/handler.py:274-303` instantiates `BotoBedrockClient` **directly in-process** (will fail with `AccessDeniedException` in AWS) and passes **neither `gh_read` nor `gh_write`** into `OrchestratorDependencies` (every PR classification, slash command, and action write silently fails closed in AWS).
- **Impact:** The deployed AWS stack cannot actually process PRs, slash commands, agent calls, or GitHub writes until `EventProcessorFn` invokes the dedicated Lambdas instead of running in-process.
- **Recommended remediation:** Wire `EventProcessorFn` to invoke `AgentRunnerFn`, `ActionExecutorFn`, and `SessionControlFn` via `boto3.client("lambda").invoke(...)` (matching its existing IAM policy) and remove direct `BotoBedrockClient` creation from `event_processor/handler.py`.

### P1V-006 — Missing SES Permissions, Wildcard Bedrock ARNs, & Unused KMS Consideration

- **Severity:** **MEDIUM**
- **Affected component:** `infra/template.yaml:221-229`, `284-296`
- **Evidence:**
  - `DigestFn` receives `REPOPILOT_SES_SENDER_EMAIL` globally but has no `ses:SendEmail` permission (and no SES sending code yet).
  - `AgentRunnerFn` allows `bedrock:InvokeModel`/`Converse`/`ApplyGuardrail` on `foundation-model/*` and `guardrail/*` wildcards rather than scoping to `!Ref BedrockModelId` / `!Ref BedrockGuardrailId` when provided.
  - `DigestFn` uses `AlarmsTopic`? Fixed — now uses `DigestTopic`. Good!

### P1V-008 — `AgentRunnerFn` Trusts Caller-Supplied `incident_level`

- **Severity:** **MEDIUM**
- **Affected component:** `functions/agent_runner/handler.py:66-92`
- **Evidence:** `agent_runner.lambda_handler` reads `incident_level` from the caller JSON event rather than performing a strongly consistent read of `INCIDENT#ACTIVE` from DynamoDB (despite already constructing `store = BotoDynamoDBStore(...)` and README §16.1 requiring it).
- **Recommended remediation:** Read `get_active_incident_level(store, repo_id)` directly inside `agent_runner.lambda_handler` and take `max(caller_level, active_level)` (fail closed).

### P1V-009 — `scripts/validate_infra.py` Blind Spot

- **Severity:** **LOW**
- **Evidence:** Static validator checks handler callability, `REPOPILOT_*` env var names, and literal `"*"` IAM actions — it cannot detect runtime-vs-IAM mismatches like `P1V-005` or `foundation-model/*` ARN wildcards.

### P1V-010 — Unused IAM Policies on `TimerHandlerFn`

- **Severity:** **LOW**
- **Affected component:** `infra/template.yaml:272-282`
- **Evidence:** Grants `LambdaInvokePolicy` on `MergeExecutorFn` and `DigestFn`, though `functions/timer_handler/handler.py` only validates timer payloads and never invokes them.
