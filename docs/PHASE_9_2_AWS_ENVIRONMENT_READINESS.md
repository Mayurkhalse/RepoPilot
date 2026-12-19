# Phase 9.2 — AWS Environment Readiness Report

**Date:** 2026-12-20  
**Repository:** `C:\Users\Mayur\Desktop\NewProjects\RepoPilot`  
**Branch:** `main` (HEAD `d4f7a29`, not pushed)  
**Target Profile / Stack:** `repopilot-dev` (NO infrastructure deployed)

> [!IMPORTANT]
> No AWS resources were created or modified, no secrets were read or printed, and no live AWS/GitHub verification was claimed. Installing system-wide Windows MSI packages and configuring AWS credentials require user action on the host.

---

## 1. Installed Tool Versions & Local Environment

| Component | Status | Evidence / Version |
| --- | --- | --- |
| OS | **PASS** | `Microsoft Windows NT 10.0.26300.0` |
| Python virtualenv | **PASS** | `.venv\Scripts\python.exe` — `Python 3.11.0` |
| Docker | **PASS** | `C:\Program Files\Docker\Docker\resources\bin\docker.exe` — `Docker version 29.9.3, build 5457199` |
| `winget` | **PASS** | `C:\Users\Mayur\AppData\Local\Microsoft\WindowsApps\winget.exe` |
| AWS CLI v2 (`aws`) | **BLOCKED** | Not installed (`PATH` and standard `Program Files` paths checked) |
| AWS SAM CLI (`sam`) | **BLOCKED** | Not installed (`PATH` and standard `Program Files` paths checked) |

### Exact Installation Commands (run in an elevated PowerShell)

```powershell
# Official AWS CLI v2 installer via winget
winget install --id Amazon.AWSCLI --exact --source winget

# Official AWS SAM CLI installer via winget
winget install --id Amazon.SAM-CLI --exact --source winget
```

Official docs:
- AWS CLI v2: https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html
- AWS SAM CLI: https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/install-sam-cli.html

Reopen PowerShell after install and verify:

```powershell
aws --version
sam --version
docker --version
```

---

## 2. AWS Profile Verification Status

| Check | Status | Notes |
| --- | --- | --- |
| Existing `~/.aws/config` & `~/.aws/credentials` | **BLOCKED** | Sandbox returned `Access is denied`; run locally outside sandbox |
| Profile `repopilot-dev` | **BLOCKED** | Cannot verify until AWS CLI v2 is installed and profile configured |
| `aws sts get-caller-identity --profile repopilot-dev` | **BLOCKED** | Pending CLI install + credentials |
| `aws configure get region --profile repopilot-dev` | **BLOCKED** | Pending CLI install + credentials |
| Development account confirmation | **BLOCKED** | User must confirm non-production account before deployment |

### Secure Profile Setup (never paste keys in chat or commit them)

Preferred (IAM Identity Center / SSO):

```powershell
aws configure sso --profile repopilot-dev
```

Alternative (scoped IAM user / temporary dev credentials):

```powershell
aws configure --profile repopilot-dev
```

Then verify:

```powershell
aws sts get-caller-identity --profile repopilot-dev
aws configure get region --profile repopilot-dev
```

---

## 3. AWS Service Availability & Least-Privilege Deployment Permissions

- **Live region service availability check** (`Lambda`, `API Gateway`, `SQS FIFO`, `DynamoDB`, `S3`, `Secrets Manager`, `CloudWatch Logs`, `SNS`, `Amazon Bedrock`): **NOT TESTED** (blocked on `aws` CLI + `repopilot-dev` profile).

### Least-Privilege Deployment Permission Checklist (No `AdministratorAccess`)

The deploying IAM role/user for `repopilot-dev` needs scoped permissions for:
- **CloudFormation:** `CreateChangeSet`, `ExecuteChangeSet`, `DescribeChangeSet`, `DescribeStacks`, `DescribeStackEvents`, `GetTemplateSummary`, `DeleteChangeSet` on `arn:aws:cloudformation:<region>:<account>:stack/repopilot-dev/*`.
- **S3 (SAM artifacts + app bucket):** Manage SAM deployment bucket (`aws-sam-cli-managed-default-samclisourcebucket-*`) and `ArtifactsBucket` encryption/lifecycle/public-access-block.
- **IAM:** `CreateRole`, `DeleteRole`, `AttachRolePolicy`, `DetachRolePolicy`, `PutRolePolicy`, `DeleteRolePolicy`, `GetRole`, `PassRole` scoped to `repopilot-dev-*` roles (with a permissions boundary recommended).
- **Lambda:** Create/update/tag/delete/publish `repopilot-dev-*` functions, event source mappings, and invoke permissions.
- **API Gateway v2 (HTTP API):** Manage `WebhookApi` and its `$stage` integration.
- **DynamoDB:** Create/update/describe `repopilot-dev` table, `GSI1`, PITR, and TTL.
- **SQS:** Create/update/describe `EventsQueue` and `EventsDLQ` (FIFO).
- **SNS:** Create/update/describe `repopilot-alarms-dev`, `repopilot-digest-dev`, and optional email subscription.
- **CloudWatch Logs & Alarms:** Create/put-retention on `/aws/lambda/repopilot-dev-*` and create `DLQNotEmptyAlarm`.
- **EventBridge Scheduler:** Create/delete schedule group `repopilot-schedules-dev`.
- **Amazon Bedrock:** Read/model-access verification only for deployment; runtime invocation belongs strictly to `AgentRunnerFn`.

---

## 4. GitHub App Secrets & Template Parameters Checklist

| Secret / Parameter | Where Expected | Format / Notes | Status |
| --- | --- | --- | --- |
| `repopilot/github-webhook-secret` | AWS Secrets Manager | Random HMAC-SHA256 secret matching GitHub App webhook setting | **BLOCKED** (not yet created in dev account) |
| `repopilot/github-app-key` | AWS Secrets Manager | Full PEM RSA private key downloaded from GitHub App settings | **BLOCKED** (not yet created in dev account) |
| `GitHubAppId` | `infra/template.yaml` parameter | Numeric GitHub App ID string (not sensitive) | **BLOCKED** (awaiting dev GitHub App) |
| `Stage` | `samconfig.toml` (`dev`) | `dev` (do NOT use `prod`) | **PASS** |
| `LogRetentionDays` | `samconfig.toml` (`14`) | CloudWatch-supported integer; dev default `14` | **PASS** |
| `BedrockModelId` | Parameter (optional until set) | e.g., enabled Claude/Nova model ID in target region | **BLOCKED** (awaiting account model access) |
| `EmbeddingModelId` | Parameter (optional until set) | e.g., enabled Titan/Cohere embedding model ID in target region | **BLOCKED** (awaiting account model access) |
| `BedrockGuardrailId` / `Version` | Parameters (optional) | Defaults to `""` / `"DRAFT"` | **NOT TESTED** |
| `AlertEmail` / `SesSenderEmail` | Parameters (optional) | Leave empty or set to verified dev email | **NOT TESTED** |

Do **not** create placeholder secrets or commit `.pem` / `.env` files.

---

## 5. SAM Configuration, Validation & Build Results

| Check | Status | Details |
| --- | --- | --- |
| `samconfig.toml` | **PASS** | Created for `dev` only (`repopilot-dev`, `confirm_changeset = true`, zero secrets) |
| `python scripts/validate_infra.py` | **PASS** | Passed locally at `d4f7a29` |
| `sam validate --lint -t infra/template.yaml` | **BLOCKED** locally | `sam` CLI not installed; `d4f7a29` removed the 9 obsolete `DependsOn` entries that caused `W3005` in CI |
| `sam build -t infra/template.yaml` | **BLOCKED** | `sam` CLI not installed |

---

## 6. Pre-Deployment Cost Assessment (`repopilot-dev`)

No VPC, no NAT Gateway, no RDS, and no provisioned DynamoDB capacity are configured.

| Service | Configuration | Estimated Low-Traffic Dev Cost |
| --- | --- | --- |
| **Lambda** (9 funcs, x86_64, 256–512 MB) | On-demand | ~\$0 (within free tier) |
| **API Gateway** (`HttpApi`) | Pay-per-request | ~\$0 (within free tier) |
| **SQS FIFO** (queue + DLQ) | Pay-per-request | ~\$0 (within free tier) |
| **DynamoDB** (`repopilot-dev`) | `PAY_PER_REQUEST`, PITR on, TTL on | ~\$0–\$1/mo (PITR storage) |
| **S3** (`ArtifactsBucket`) | AES256, lifecycle 3d/30d | <\$1/mo |
| **CloudWatch Logs** | 14-day retention on all 9 log groups | <\$1/mo |
| **SNS** (2 topics) | Low volume alarms/digest | ~\$0 |
| **Secrets Manager** (2 secrets) | `github-webhook-secret`, `github-app-key` | ~\$0.80/mo (\$0.40/secret/mo) |
| **Amazon Bedrock** | On-demand tokens (model + embeddings) | **Primary variable cost** — depends on model & volume |
| **NAT Gateway** | None configured | \$0 |

---

## 7. Remaining Blockers

1. Install **AWS CLI v2** and **AWS SAM CLI** on this Windows host.
2. Configure the **`repopilot-dev`** AWS profile and confirm the account ID is non-production.
3. Verify Bedrock model access and service availability in the chosen region.
4. Create the two real dev Secrets Manager entries (`repopilot/github-webhook-secret`, `repopilot/github-app-key`).
5. Run `sam validate --lint` and `sam build` locally (or push `d4f7a29` to verify `infra-validation` in CI).

## 8. Exact Next Commands (After Blockers Are Cleared — Do NOT Deploy Until Ready)

```powershell
# 1. Validate & build
sam validate --config-env dev
sam build --config-env dev

# 2. Review changeset before approving deploy (confirm_changeset = true)
sam deploy --config-env dev --parameter-overrides `
  Stage=dev `
  LogRetentionDays=14 `
  GitHubAppId=<YOUR_DEV_APP_ID> `
  BedrockModelId=<ENABLED_MODEL_ID> `
  EmbeddingModelId=<ENABLED_EMBEDDING_MODEL_ID>
```
