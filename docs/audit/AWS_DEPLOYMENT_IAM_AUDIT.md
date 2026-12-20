# RepoPilot — AWS Deployment IAM Permissions Audit

**Audit Type:** Read-only least-privilege IAM permissions matrix  
**Date:** 2026-12-20  
**Target Stack:** `repopilot-dev` (`us-east-1`, profile `repopilot`)  
**Command Scoped:** `sam deploy --no-execute-changeset` (using `samconfig.toml` with `resolve_s3 = true`, `capabilities = "CAPABILITY_IAM"`)  
**Rule compliance:** Zero existing files modified; no AWS resources, policies, or secrets created/changed; no deployment executed.

---

## 1. Key Distinction: `--no-execute-changeset` vs Full Deploy

Running `sam deploy --no-execute-changeset` with `resolve_s3 = true`:
- **Immediately executes:** SAM-managed S3 deployment bucket lookup/creation, artifact ZIP upload, `cloudformation:GetTemplateSummary`, `cloudformation:CreateChangeSet`, `cloudformation:DescribeChangeSet`, and `cloudformation:DescribeStacks`.
- **Evaluated during changeset execution (needed when you approve/apply):** Provisioning all resources defined in `infra/template.yaml` (IAM roles, Lambdas, API Gateway v2, DynamoDB, S3, SQS, SNS, CloudWatch Logs/Alarms, EventBridge Scheduler).

---

## 2. Deploying IAM User Permission Matrix

Replace `<ACCT>` with your dev AWS account ID.

| Service | Exact IAM Action(s) | Resource Type / ARN Scope | Phase | Owner | Required By |
| --- | --- | --- | --- | --- | --- |
| **CloudFormation** | `cloudformation:CreateChangeSet`, `DescribeChangeSet`, `DescribeStacks`, `DescribeStackEvents`, `GetTemplateSummary`, `ListStackResources` | `arn:aws:cloudformation:us-east-1:<ACCT>:stack/repopilot-dev/*` and `arn:aws:cloudformation:us-east-1:aws:transform/Serverless-2016-10-31` | `--no-execute-changeset`, Update | Deployer | SAM / CFN |
| **CloudFormation** | `cloudformation:ExecuteChangeSet`, `DeleteChangeSet`, `DeleteStack` | `arn:aws:cloudformation:us-east-1:<ACCT>:stack/repopilot-dev/*` | Apply / Delete | Deployer | SAM / CFN |
| **S3 (SAM artifacts)** | `s3:CreateBucket`, `ListBucket`, `GetBucketLocation`, `PutBucketEncryption`, `PutBucketPublicAccessBlock`, `PutBucketPolicy`, `PutBucketVersioning`, `PutLifecycleConfiguration`, `GetObject`, `PutObject` | `arn:aws:s3:::aws-sam-cli-managed-default-samclisourcebucket-*` and `.../*` | `--no-execute-changeset`, Update | Deployer | SAM (`resolve_s3 = true`) |
| **S3 (`ArtifactsBucket`)** | `s3:CreateBucket`, `DeleteBucket`, `PutEncryptionConfiguration`, `PutBucketPublicAccessBlock`, `PutLifecycleConfiguration`, `GetBucket*`, `PutBucketTagging` | `arn:aws:s3:::repopilot-dev-artifactsbucket-*` | Apply / Update / Delete | Deployer | CFN |
| **IAM (Lambda roles)** | `iam:CreateRole`, `DeleteRole`, `GetRole`, `TagRole`, `UntagRole`, `AttachRolePolicy`, `DetachRolePolicy`, `PutRolePolicy`, `DeleteRolePolicy`, `GetRolePolicy`, `PassRole` | `arn:aws:iam::<ACCT>:role/repopilot-dev-*` *(pass strictly to `lambda.amazonaws.com`)* | Apply / Update / Delete | Deployer | CFN (`CAPABILITY_IAM`) |
| **Lambda** | `lambda:CreateFunction`, `DeleteFunction`, `GetFunction`, `GetFunctionConfiguration`, `UpdateFunctionCode`, `UpdateFunctionConfiguration`, `AddPermission`, `RemovePermission`, `TagResource`, `UntagResource`, `CreateEventSourceMapping`, `DeleteEventSourceMapping`, `GetEventSourceMapping`, `UpdateEventSourceMapping` | `arn:aws:lambda:us-east-1:<ACCT>:function:repopilot-dev-*` | Apply / Update / Delete | Deployer | CFN / SAM |
| **API Gateway v2** | `apigateway:POST`, `GET`, `PATCH`, `PUT`, `DELETE` | `arn:aws:apigateway:us-east-1::/apis` and `/apis/*` | Apply / Update / Delete | Deployer | CFN (`WebhookApi`) |
| **DynamoDB** | `dynamodb:CreateTable`, `DeleteTable`, `DescribeTable`, `UpdateTable`, `UpdateTimeToLive`, `DescribeTimeToLive`, `UpdateContinuousBackups`, `DescribeContinuousBackups`, `TagResource`, `UntagResource`, `ListTagsOfResource` | `arn:aws:dynamodb:us-east-1:<ACCT>:table/repopilot-dev` | Apply / Update / Delete | Deployer | CFN (`RepoPilotTable`) |
| **SQS** | `sqs:CreateQueue`, `DeleteQueue`, `GetQueueAttributes`, `SetQueueAttributes`, `GetQueueUrl`, `TagQueue`, `UntagQueue`, `ListQueueTags` | `arn:aws:sqs:us-east-1:<ACCT>:repopilot-dev-*` | Apply / Update / Delete | Deployer | CFN (`EventsQueue`, `EventsDLQ`) |
| **SNS** | `sns:CreateTopic`, `DeleteTopic`, `GetTopicAttributes`, `SetTopicAttributes`, `TagResource`, `UntagResource`, `Subscribe`, `Unsubscribe`, `GetSubscriptionAttributes` | `arn:aws:sns:us-east-1:<ACCT>:repopilot-alarms-dev`, `repopilot-digest-dev` | Apply / Update / Delete | Deployer | CFN |
| **CloudWatch Logs** | `logs:CreateLogGroup`, `DeleteLogGroup`, `DescribeLogGroups`, `PutRetentionPolicy`, `TagResource`, `UntagResource` | `arn:aws:logs:us-east-1:<ACCT>:log-group:/aws/lambda/repopilot-dev-*` | Apply / Update / Delete | Deployer | CFN (9 log groups) |
| **CloudWatch Alarms** | `cloudwatch:PutMetricAlarm`, `DeleteAlarms`, `DescribeAlarms`, `TagResource`, `UntagResource` | `arn:aws:cloudwatch:us-east-1:<ACCT>:alarm:repopilot-dev-*` | Apply / Update / Delete | Deployer | CFN (`DLQNotEmptyAlarm`) |
| **EventBridge Scheduler** | `scheduler:CreateScheduleGroup`, `GetScheduleGroup`, `DeleteScheduleGroup`, `TagResource`, `UntagResource` | `arn:aws:scheduler:us-east-1:<ACCT>:schedule-group/repopilot-schedules-dev` | Apply / Update / Delete | Deployer | CFN (`ScheduleGroup`) |
| **Secrets Manager** | *(None required for deployment)* — secrets are created manually out-of-band | `repopilot/github-webhook-secret`, `repopilot/github-app-key` | Pre-deploy (manual) | Operator | Runtime only |
| **Bedrock** | *(None required for deployment)* — model ARNs are referenced only in `AgentRunnerFn`'s IAM policy | `amazon.nova-pro-v1:0`, `amazon.titan-embed-text-v2:0` | Runtime only | `AgentRunnerFn` | Runtime only |

> **X-Ray Tracing note:** `Globals.Function.Tracing: Active` causes SAM to attach `AWSXRayDaemonWriteAccess` to each Lambda execution role during deployment (covered by `iam:AttachRolePolicy`).

---

## 3. Lambda Execution Role Runtime Permissions (No Deployment Permissions)

| Function | Exact Runtime Permissions (`infra/template.yaml`) |
| --- | --- |
| `WebhookIntakeFn` | DynamoDB Read+Write (`RepoPilotTable`), SQS Send (`EventsQueue`), `secretsmanager:GetSecretValue` (`repopilot/github-webhook-secret*`), `logs:CreateLogStream`/`PutLogEvents` (own log group) |
| `EventProcessorFn` | DynamoDB CRUD (`RepoPilotTable`), S3 Read (`ArtifactsBucket`), `lambda:InvokeFunction` (`AgentRunnerFn`, `ActionExecutorFn`, `SessionControlFn`), `secretsmanager:GetSecretValue` (`repopilot/github-app-key*`), scoped logs |
| `AgentRunnerFn` | DynamoDB Read (`RepoPilotTable`), **`bedrock:InvokeModel` strictly on `amazon.nova-pro-v1:0` and `amazon.titan-embed-text-v2:0`**, scoped logs (**zero GitHub secrets, zero write permissions**) |
| `ActionExecutorFn` | DynamoDB CRUD (`RepoPilotTable`), `secretsmanager:GetSecretValue` (`repopilot/github-app-key*`), scoped logs |
| `SessionControlFn` | DynamoDB CRUD (`RepoPilotTable`), S3 Write (`ArtifactsBucket`), `secretsmanager:GetSecretValue` (`repopilot/github-app-key*`), scoped logs |
| `MergeExecutorFn` | DynamoDB CRUD (`RepoPilotTable`), `secretsmanager:GetSecretValue` (`repopilot/github-app-key*`), scoped logs |
| `TimerHandlerFn` | DynamoDB Read (`RepoPilotTable`), scoped logs |
| `DigestFn` | DynamoDB Read (`RepoPilotTable`), S3 Write (`ArtifactsBucket`), SNS Publish (`DigestTopic`), scoped logs |
| `IncidentManagerFn` | DynamoDB CRUD (`RepoPilotTable`), scoped logs |

---

## 4. SAM-Managed Additional Resources & Notes

- **SAM managed deployment stack (`aws-sam-cli-managed-default`):** Because `samconfig.toml` sets `resolve_s3 = true`, SAM creates/updates a helper CloudFormation stack `aws-sam-cli-managed-default` with an S3 bucket (`aws-sam-cli-managed-default-samclisourcebucket-*`) on the first deploy. Grant the deployer `cloudformation:*Stack` permissions on `stack/aws-sam-cli-managed-default/*` (or pre-create a dedicated S3 artifact bucket and pass `--s3-bucket <bucket>` to avoid creating the helper stack).
- **CloudFormation service role:** None is configured; SAM deploys using the caller's temporary IAM user credentials.
- **Zero Bedrock wildcards:** Both `foundation-model/*` and `guardrail/*` have been removed from `infra/template.yaml`.
