# Phase 8 — RepoPilot AWS Runtime Verification Report

**Date:** 2026-12-19  
**Repository:** `C:\Users\Mayur\Desktop\NewProjects\RepoPilot`  
**Branch:** `main` (local commits through `da33f18`, plus this Phase 8 commit; not pushed)  
**Target Stack:** `repopilot-dev` (NOT deployed — blocked on missing local AWS/SAM CLIs and credentials)

> [!IMPORTANT]
> No live AWS deployment, CloudWatch inspection, Bedrock invocation, or live GitHub webhook/API test was executed in this environment. Every local result below is explicitly distinguished from live AWS verification.

---

## 1. Environment & Tool Availability

| Tool / Check | Status | Details |
| --- | --- | --- |
| Python virtualenv | **PASS** | `.venv\Scripts\python.exe` — Python `3.11.0` |
| Docker | **PASS** | `C:\Program Files\Docker\Docker\resources\bin\docker.exe` — Docker `29.9.3, build 5457199` (config warning inside sandbox) |
| AWS CLI (`aws`) | **BLOCKED** | Not installed on this machine |
| AWS SAM CLI (`sam`) | **BLOCKED** | Not installed on this machine |
| `samconfig.toml` | **NOT TESTED** | Neither `samconfig.toml` nor `infra/samconfig.toml` exists yet |

## 2. AWS Account & Region

| Field | Status | Value |
| --- | --- | --- |
| `aws sts get-caller-identity` | **BLOCKED** | `aws` CLI not installed; no verified AWS account ID or role |
| Configured AWS region | **BLOCKED** | Default in `core/config.py` is `us-east-1`; no live AWS profile verified |
| Dev account confirmation | **BLOCKED** | Cannot confirm target account until AWS CLI and dev credentials are configured |

## 3. Infrastructure Validation Results

| Check | Status | Notes |
| --- | --- | --- |
| `scripts/validate_infra.py` | **PASS** | Passed after P1V-009 hardening (`da33f18` → Phase 8 commit) |
| `sam validate --lint -t infra/template.yaml` | **BLOCKED** | `sam` CLI not installed |
| `sam build -t infra/template.yaml` | **BLOCKED** | `sam` CLI not installed |
| Lambda runtime check | **PASS** | `python3.12` (`x86_64`) in `infra/template.yaml`; local tests run on `3.11.0` |
| `AgentRunnerFn` `EmbeddingModelId` IAM scope | **PASS** | Fixed in Phase 8: added `HasEmbeddingModelId` condition so `foundation-model/${EmbeddingModelId}` is allowed alongside `${BedrockModelId}` |
| CloudWatch LogGroup retention | **BLOCKED** | No explicit `AWS::Logs::LogGroup` with `RetentionInDays` in `infra/template.yaml` yet (defaults to indefinite retention) |

## 4. Deployment Status & Deployed Resources

- **Deployment status:** **BLOCKED** (not executed; no live resources created).
- **Planned stack name:** `repopilot-dev` (never deploy to production).
- **Expected resources defined in `infra/template.yaml`:**
  - `WebhookApi` (`AWS::Serverless::HttpApi`)
  - `RepoPilotTable` (`AWS::DynamoDB::Table`, `PAY_PER_REQUEST`, `GSI1`, PITR, TTL on `ttl`)
  - `ArtifactsBucket` (`AWS::S3::Bucket`, AES256, public access blocked, lifecycle rules on `bundles/` 3d and `reports/` 30d)
  - `EventsQueue` + `EventsDLQ` (`AWS::SQS::Queue`, FIFO, `maxReceiveCount: 5`, visibility timeout 180s)
  - `ScheduleGroup` (`AWS::Scheduler::ScheduleGroup`)
  - `AlarmsTopic`, `DigestTopic`, optional `AlertEmailSubscription`
  - 9 Lambdas: `WebhookIntakeFn`, `EventProcessorFn`, `AgentRunnerFn`, `ActionExecutorFn`, `SessionControlFn`, `MergeExecutorFn`, `TimerHandlerFn`, `DigestFn`, `IncidentManagerFn`
  - `DLQNotEmptyAlarm` (`AWS::CloudWatch::Alarm`)

## 5. Live End-to-End Test Results

| Test | Live AWS Status | Local/Mocked Status |
| --- | --- | --- |
| Test A — GitHub webhook intake (API Gateway → `WebhookIntakeFn` → SQS) | **BLOCKED** | **PASS** (`tests/security/test_webhooks.py`) |
| Test B — Installation lifecycle (DynamoDB persistence & revocation) | **BLOCKED** | **PASS** (`tests/integration/test_operational_gaps.py`) |
| Test C — Issue triage (`EventProcessorFn` → `AgentRunnerFn` → `ActionExecutorFn`) | **BLOCKED** | **PASS** (`tests/integration/test_lambda_orchestration.py`) |
| Test D — Pull request processing (read-only GitHub client + classifier + policy) | **BLOCKED** | **PASS** (`tests/integration/test_lambda_orchestration.py`) |
| Test E — Slash commands & session control | **BLOCKED** | **PASS** (`tests/integration/test_session_and_pr_workflows.py`, `test_lambda_orchestration.py`) |
| Test F — Failure & recovery (timeouts, DLQ, DynamoDB outage, live throttling) | **BLOCKED** | **PASS** (partial mocked coverage in unit/security/integration tests) |

## 6. GitHub App Authentication Results

- **Live token minting against GitHub API:** **BLOCKED** (no dev GitHub App credentials or deployed secrets).
- **Code review:** `verify_repo_installation_binding(store, repo_id, installation_id)` executes before `mint_installation_token()` in `ActionExecutorFn`, `SessionControlFn`, `MergeExecutorFn`, and `EventProcessorFn`'s read-only `gh_read_factory`.
- **Permission boundary:** `EventProcessorFn` requests strictly read-only permissions (`metadata`, `pull_requests`, `checks`, `statuses`). `AgentRunnerFn` holds zero GitHub secrets and zero write tools.

## 7. DynamoDB Installation Binding Verification

- **Live DynamoDB table:** **BLOCKED** (not deployed).
- **Local verification:** **PASS** — installation create, repo add, repo remove, suspend, unsuspend, delete, duplicate delivery, out-of-order `event_ts`, and boolean `installation_id` rejection are all covered in `tests/integration/test_operational_gaps.py` and `tests/security/test_auth_authz_remediation.py`.

## 8. Lambda Invocation Results

- **Live `lambda:InvokeFunction`:** **BLOCKED** (not deployed).
- **Local verification:** **PASS** — `EventProcessorFn` delegates via `core/lambda_invoke.py` (`invoke_json_lambda`) to `AgentRunnerFn`, `ActionExecutorFn`, and `SessionControlFn`, propagates `ExternalServiceError`/`FunctionError` into SQS `batchItemFailures`, and preserves `IDEMP#{delivery_id}` deduplication.

## 9. Bedrock Integration Results

- **Live Bedrock inference / Guardrails / embeddings:** **BLOCKED** (no AWS credentials or deployed stack).
- **IAM review fix:** Added `HasEmbeddingModelId` condition in `infra/template.yaml` so `AgentRunnerFn` can invoke both `BedrockModelId` and `EmbeddingModelId` when explicitly configured instead of failing with `AccessDeniedException`.

## 10. IAM & Security Review

- **`ruff check --select S core agent plugins functions scripts`:** **PASS** (after removing `assert` in `functions/event_processor/orchestrator.py`, commit `da33f18`).
- **`scripts/validate_infra.py` (P1V-009):** **PASS** — hardened to check:
  - Per-function `REPOPILOT_*` env vars (in addition to `Globals`).
  - Service-wildcard IAM actions (`s3:*`, etc., not just literal `"*"`).
  - Literal `Resource: "*"` in custom IAM statements.
  - Forbidden `secretsmanager:*` actions on `AgentRunnerFn`.
- **Historical reports:** All 7 untracked reports under `docs/audit/p1-verification/` were preserved untouched.

## 11. SQS Retry, DLQ & Idempotency Results

- **Live SQS FIFO / DLQ redrive:** **BLOCKED** (not deployed).
- **Template configuration:** `FifoQueue: true`, `ContentBasedDeduplication: false`, `VisibilityTimeout: 180` (>= 3× Lambda timeout of 60s), `maxReceiveCount: 5`, `ReportBatchItemFailures` enabled.
- **Local verification:** **PASS** — `test_lambda_handler_reports_batch_item_failure_on_downstream_error` and `test_issue_triage_uses_agent_and_action_invokers_idempotently`.

## 12. CloudWatch & SNS Observability Results

- **Live CloudWatch logs & SNS alarm delivery:** **BLOCKED** (not deployed).
- **Configured:** `Tracing: Active` (X-Ray) in `Globals.Function`, `DLQNotEmptyAlarm` targeting `AlarmsTopic`, `IncidentManagerFn` subscribed to `AlarmsTopic`, structured JSON logging with correlation IDs and secret redaction.
- **Gap noted:** No explicit `AWS::Logs::LogGroup` retention policy is configured yet; add `RetentionInDays: 14` (or `30`) before long-running deployment.

## 13. Cost Estimate (Low-Traffic Dev Sandbox)

Based strictly on configured resources in `infra/template.yaml` (no NAT Gateway, no VPC, no RDS, no provisioned DynamoDB):

- **Lambda (x86_64, 256–512 MB), HTTP API Gateway, SQS FIFO, SNS, S3:** typically **\$0–\$5/month** for low-traffic dev testing (largely within AWS Free Tier).
- **DynamoDB (`PAY_PER_REQUEST`, PITR enabled):** negligible at dev volume (PITR adds a small per-GB-month charge).
- **Amazon Bedrock (on-demand tokens):** primary variable cost depending on model choice and issue/PR volume.
- **CloudWatch Logs:** small unless log groups grow indefinitely (add retention policy).

## 14. Issues Discovered & Fixes Made

1. **`functions/event_processor/orchestrator.py` (Ruff `S101`):** Removed `assert deps.gh_write is not None` in favor of explicit `elif`/`else` (`da33f18`).
2. **`infra/template.yaml` (`AgentRunnerFn` embedding IAM bug):** Added `HasEmbeddingModelId` condition so `foundation-model/${EmbeddingModelId}` is permitted when both model IDs are configured.
3. **`scripts/validate_infra.py` (P1V-009 blind spot):** Added checks for per-function `REPOPILOT_*` env vars, service-wildcard IAM actions (`*:*`, `s3:*`), literal `Resource: "*"`, and `AgentRunnerFn` Secrets Manager prohibitions; added regression tests in `tests/unit/test_validate_infra.py`.

## 15. Remaining Blockers

1. Install AWS CLI (`aws`) and AWS SAM CLI (`sam`) on the deployment host.
2. Configure dev AWS credentials and verify `aws sts get-caller-identity` points to a non-production dev account.
3. Create Secrets Manager secrets (`repopilot/github-webhook-secret`, `repopilot/github-app-key`) in the dev account and configure a test GitHub App + test repository.
4. Run `sam validate --lint`, `sam build`, and reviewed `sam deploy --guided --stack-name repopilot-dev`.
5. Execute live Tests A–F and CloudWatch/DLQ/alarm verification against the deployed stack.
6. Optionally add explicit `AWS::Logs::LogGroup` `RetentionInDays` resources in `infra/template.yaml` to cap log storage costs.

## 16. Local Commits Created (Not Pushed)

- `93545d4` — `feat(orchestration): wire EventProcessorFn to downstream Lambda invokers`
- `008ba1f` — `feat(orchestration): wire read-only GitHub PR client in EventProcessorFn`
- `da33f18` — `fix(security): remove assert in orchestrator (ruff S101)`
- Phase 8 commit (this commit) — `fix(infra): scope EmbeddingModelId IAM and harden validate_infra`

## 17. Overall Production-Readiness Assessment

**NOT production-ready.** Local static analysis (`ruff`, `ruff format`, `mypy`, `validate_infra.py`) and automated tests (**106/106 passed**) are green, and the core security/orchestration wiring is complete in code. Live AWS dev deployment, IAM verification against real ARNs, Bedrock integration, GitHub App webhook/API E2E checks, and live failure/DLQ testing remain **BLOCKED** until AWS CLI, SAM CLI, and dev credentials are available.

---

## 18. Phase 9.1 Follow-Up — Explicit CloudWatch Log Retention & IAM Scoping

*(Historical Phase 8 findings above remain unchanged; this section records the Phase 9.1 hardening completed locally before the first AWS dev deployment.)*

- **Explicit `AWS::Logs::LogGroup` resources:** Declared 9 log groups in `infra/template.yaml` (one per Lambda) using deterministic `FunctionName: !Sub "repopilot-${Stage}-<slug>"`, `LogGroupName: !Sub "/aws/lambda/repopilot-${Stage}-<slug>"`, `DependsOn: <Fn>LogGroup`, and `LoggingConfig: { LogGroup: !Ref <Fn>LogGroup }` — preventing indefinite auto-created log retention and avoiding CloudFormation dependency cycles.
- **Retention policy:** Added `LogRetentionDays` parameter (`Type: Number`, `Default: 14`, restricted to CloudWatch-supported `AllowedValues`). Override for staging/prod via `--parameter-overrides LogRetentionDays=30` (or `90`, etc.).
- **Scoped logging IAM:** Granted each Lambda only `logs:CreateLogStream` and `logs:PutLogEvents` on `!Sub "${<Fn>LogGroup.Arn}:*"` — no `logs:*` or `arn:aws:logs:*:*:*` wildcards.
- **Static validator hardening (`scripts/validate_infra.py`):** Enforces explicit log groups for all Lambdas, exact name matching (handling `Ref`, `!Sub`/`Fn::Sub`, `!GetAtt`/`Fn::GetAtt`, and `!Join`/`Fn::Join`), valid CloudWatch retention values, `14`-day dev default, duplicate/orphan detection, and scoped logging permissions. Regression tests added in `tests/unit/test_validate_infra.py`.
- **Remaining limitation:** `sam validate --lint` and live CloudWatch log-group creation/retention verification remain **BLOCKED** until AWS CLI and SAM CLI are installed. Static validation cannot simulate full CloudFormation transform expansion or runtime log ingestion.
- **Note on `docs/audit/p1-verification/SEC-008_INFRASTRUCTURE.md`:** Preserved untouched per repository safety rules; Phase 9.1 details are recorded here instead.
