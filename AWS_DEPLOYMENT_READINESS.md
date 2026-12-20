# RepoPilot — AWS Deployment Readiness Audit

**Audit Type:** Strictly read-only pre-deployment inspection  
**Date:** 2026-12-20  
**HEAD Commit:** `1e73f72` (`main`)  
**Requested AWS Profile:** `repopilot`  
**Rule compliance:** Zero existing files modified; no AWS resources created; no IAM policies or secrets changed; no credentials exposed; no commits or pushes created.

---

## Final Decision

**BLOCKED** — Exact blockers:
1. **`aws` CLI is not installed** on this machine (cannot verify profile `repopilot`, caller identity, Bedrock model access, or Secrets Manager).
2. **`sam` CLI is not installed** on this machine (cannot run `sam validate --lint` or `sam build`).
3. **Profile name mismatch in `samconfig.toml`:** `samconfig.toml:6` sets `profile = "repopilot-dev"`, which does not match the requested profile `repopilot`.
4. **Required manual Secrets Manager secrets not verified:** `repopilot/github-webhook-secret` and `repopilot/github-app-key`.
5. **Required runtime parameters unset in `samconfig.toml`:** `GitHubAppId`, `BedrockModelId`, and `EmbeddingModelId` all default to `""` in `infra/template.yaml` (leaving `BedrockModelId`/`EmbeddingModelId`/`BedrockGuardrailId` empty also activates `foundation-model/*` and `guardrail/*` IAM wildcard fallbacks on `AgentRunnerFn`).

---

## 1. AWS Resources SAM Will Create (`infra/template.yaml`)

- **API Gateway v2:** `WebhookApi` (`AWS::Serverless::HttpApi`, stage `${Stage}`) — intentionally public `POST /webhooks/github` protected by HMAC-SHA256 raw-body signature check.
- **DynamoDB:** `RepoPilotTable` (`repopilot-${Stage}`, `PAY_PER_REQUEST`, `GSI1`, PITR enabled, TTL on `ttl`).
- **S3:** `ArtifactsBucket` (AES256 SSE, all 4 public-access-block flags `true`, lifecycle rules `bundles/` 3d, `reports/` 30d).
- **SQS FIFO:** `EventsDLQ` (14d retention) and `EventsQueue` (14d retention, `ContentBasedDeduplication: false`, `VisibilityTimeout: 180`, `maxReceiveCount: 5`).
- **Scheduler:** `ScheduleGroup` (`repopilot-schedules-${Stage}`).
- **SNS:** `AlarmsTopic` (`repopilot-alarms-${Stage}`), `DigestTopic` (`repopilot-digest-${Stage}`), optional `AlertEmailSubscription` (only if `AlertEmail != ""`).
- **CloudWatch Logs (9 explicit log groups, `RetentionInDays: !Ref LogRetentionDays`, default `14`):** one `/aws/lambda/repopilot-${Stage}-<slug>` per Lambda.
- **CloudWatch Alarm:** `DLQNotEmptyAlarm` (`ApproximateNumberOfMessagesVisible >= 1` → `AlarmsTopic`).
- **Lambda Functions (9, `python3.12`, `x86_64`, X-Ray `Tracing: Active`):**
  1. `WebhookIntakeFn` (`256 MB`, `30s`)
  2. `EventProcessorFn` (`256 MB`, `60s`, SQS `BatchSize: 1`, `ReportBatchItemFailures`)
  3. `AgentRunnerFn` (`512 MB`, `60s`)
  4. `ActionExecutorFn` (`256 MB`, `30s`)
  5. `SessionControlFn` (`256 MB`, `30s`)
  6. `MergeExecutorFn` (`256 MB`, `30s`)
  7. `TimerHandlerFn` (`256 MB`, `30s`)
  8. `DigestFn` (`256 MB`, `30s`)
  9. `IncidentManagerFn` (`256 MB`, `30s`, SNS trigger from `AlarmsTopic`)

---

## 2. Deployment IAM Permissions Needed (Temporary IAM User)

Scoped strictly to `repopilot-dev` (no `AdministratorAccess` required):
- **CloudFormation:** `CreateChangeSet`, `ExecuteChangeSet`, `DescribeChangeSet`, `DescribeStacks`, `DescribeStackEvents`, `GetTemplateSummary`, `DeleteChangeSet`.
- **S3:** SAM managed artifacts bucket + `ArtifactsBucket` lifecycle/encryption/public-access-block management.
- **IAM:** `CreateRole`, `DeleteRole`, `GetRole`, `PutRolePolicy`, `DeleteRolePolicy`, `AttachRolePolicy`, `DetachRolePolicy`, `PassRole` scoped to `repopilot-dev-*`.
- **Lambda, API Gateway v2, DynamoDB, SQS, SNS, CloudWatch Logs/Alarms, EventBridge Scheduler:** create/update/describe/tag/delete scoped to stack resources.

---

## 3. Runtime IAM Permissions Review

- **`WebhookIntakeFn`:** DDB read/write, SQS send, `secretsmanager:GetSecretValue` (`github-webhook-secret*`), scoped CloudWatch Logs.
- **`EventProcessorFn`:** DDB CRUD, S3 read, `lambda:InvokeFunction` on `AgentRunnerFn`/`ActionExecutorFn`/`SessionControlFn`, `secretsmanager:GetSecretValue` (`github-app-key*`, read-only GitHub token minting), scoped CloudWatch Logs.
- **`AgentRunnerFn`:** DDB read-only, Bedrock (`InvokeModel`, `Converse`, `ApplyGuardrail`), scoped CloudWatch Logs. **Zero GitHub secrets or write permissions.**
- **`ActionExecutorFn` / `MergeExecutorFn`:** DDB CRUD, `secretsmanager:GetSecretValue` (`github-app-key*`), scoped CloudWatch Logs.
- **`SessionControlFn`:** DDB CRUD, S3 write, `secretsmanager:GetSecretValue` (`github-app-key*`), scoped CloudWatch Logs.
- **`TimerHandlerFn`:** DDB read, scoped CloudWatch Logs.
- **`DigestFn`:** DDB read, S3 write, SNS publish (`DigestTopic`), scoped CloudWatch Logs. (No `ses:SendEmail` permission.)
- **`IncidentManagerFn`:** DDB CRUD, scoped CloudWatch Logs.

---

## 4. Parameters, Unused Items & Secrets

- **Manual secrets required before runtime:**
  - `repopilot/github-webhook-secret` (raw HMAC secret matching GitHub App webhook configuration)
  - `repopilot/github-app-key` (PEM RSA private key from GitHub App settings)
- **Required parameters for live functionality:** `GitHubAppId`, `BedrockModelId`, `EmbeddingModelId`.
- **Unused / optional parameters:** `SesSenderEmail` is passed globally (`REPOPILOT_SES_SENDER_EMAIL`), though `DigestFn` has no SES sending code or `ses:SendEmail` policy yet. `BedrockGuardrailId` / `BedrockGuardrailVersion` are optional (`BedrockGuardrailsGuard` is not wired in active runtime code).
- **Region consistency:** `samconfig.toml` sets `region = "us-east-1"`, matching `core/config.py`'s default `us-east-1`. Live Bedrock model availability in `us-east-1` could **not** be verified without `aws` CLI.

---

## 5. Security & Public Exposure Check

- **Public endpoint:** Only `WebhookApi` (`POST /webhooks/github`) is public, which is required for GitHub webhooks and guarded by raw-body HMAC-SHA256 verification + delivery deduplication.
- **S3 / DynamoDB:** S3 blocks all public access with AES256 SSE; DynamoDB is private with PITR enabled.
- **SQS:** `EventsQueue`/`EventsDLQ` rely on default settings (no explicit KMS/SSE property declared).
- **Secrets in repo:** `.gitignore` ignores `.env`, `.env.*`, `*.pem`, `*.key`, `secrets.json`, `samconfig.toml.local`, and `.aws-sam/`. `samconfig.toml` contains zero secrets.

---

## 6. Cost Assessment

No NAT Gateway, VPC, RDS, or provisioned DynamoDB capacity exists:
- **Near-free tier at low dev volume:** Lambda, HTTP API Gateway, SQS FIFO, SNS, S3 (3d/30d lifecycle), CloudWatch Logs (14d retention).
- **Fixed small costs:** Secrets Manager (~$0.40/secret/mo × 2 = ~$0.80/mo) and DynamoDB PITR storage (small per-GB-mo).
- **Primary variable cost:** Amazon Bedrock on-demand tokens (`BedrockModelId` + `EmbeddingModelId`).

---

## 7. Next Steps to Unblock `READY FOR BUILD`

1. Install AWS CLI v2 and AWS SAM CLI on this Windows machine.
2. Confirm whether the profile should be `repopilot` or `repopilot-dev` and align `samconfig.toml` (or pass `--profile repopilot`).
3. Verify `aws sts get-caller-identity --profile repopilot` points to a non-production dev account.
4. Create `repopilot/github-webhook-secret` and `repopilot/github-app-key` in Secrets Manager in `us-east-1`.
5. Run `sam validate --lint -t infra/template.yaml` and `sam build -t infra/template.yaml` before reviewing a `sam deploy` changeset.
