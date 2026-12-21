# GitHub Actions Continuous Deployment (CD) — `repopilot-dev`

This document describes the manual-trigger AWS SAM deployment pipeline in [`.github/workflows/deploy-dev.yml`](../.github/workflows/deploy-dev.yml), its OIDC trust model, least-privilege IAM role design, and required manual setup in AWS and GitHub.

---

## 1. CD Architecture

```text
GitHub (manual workflow_dispatch)
  └─► GitHub Environment: `dev` (required reviewers gate)
        └─► Run tests, Ruff, Mypy, validate_infra, prepare_lambda_bundle, sam validate, sam build
              └─► Assume IAM role via GitHub OIDC (no static AWS keys)
                    └─► sam deploy -> CloudFormation stack `repopilot-dev` (us-east-1)
```

- **Target AWS account:** `202731946757`
- **Target AWS region:** `us-east-1`
- **Target CloudFormation stack:** `repopilot-dev`
- **Target GitHub repository:** `Mayurkhalse/RepoPilot`
- **Why `--no-confirm-changeset` is used:** GitHub Actions runs non-interactively; human approval is enforced *before* credentials are assumed via the `dev` GitHub Environment's required-reviewers rule.

---

## 2. Workflow Trigger & Safety Controls

- **Initial trigger:** `workflow_dispatch` **only** (no automatic `push` or `pull_request` deploys).
- **Concurrency:** `group: deploy-dev`, `cancel-in-progress: false` (prevents overlapping CloudFormation updates).
- **Explicit flags instead of `samconfig.toml` profile:** CI uses OIDC environment credentials rather than the local `profile = "repopilot"` in `samconfig.toml`.
- **Non-secret parameters:** `Stage=dev`, `LogRetentionDays=14`, `BedrockModelId=amazon.nova-pro-v1:0`, `EmbeddingModelId=amazon.titan-embed-text-v2:0`, `GitHubAppId=6313549`.
- **Secrets:** GitHub private key and webhook secret remain in AWS Secrets Manager (`repopilot/github-app-key`, `repopilot/github-webhook-secret`) and are never passed through GitHub Actions.

---

## 3. Manual Setup — AWS OIDC Provider

Verify whether the GitHub OIDC identity provider already exists in account `202731946757`:

```powershell
aws iam list-open-id-connect-providers --profile repopilot
```

If `token.actions.githubusercontent.com` is not listed, create it once:

```powershell
aws iam create-open-id-connect-provider `
  --url https://token.actions.githubusercontent.com `
  --client-id-list sts.amazonaws.com `
  --profile repopilot
```

---

## 4. Manual Setup — IAM Deployment Role

### Trust Policy (Scoped Strictly to `Mayurkhalse/RepoPilot` + `dev` Environment)

Save as `repopilot-gha-trust.json`:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Principal": {
        "Federated": "arn:aws:iam::202731946757:oidc-provider/token.actions.githubusercontent.com"
      },
      "Action": "sts:AssumeRoleWithWebIdentity",
      "Condition": {
        "StringEquals": {
          "token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
          "token.actions.githubusercontent.com:sub": "repo:Mayurkhalse/RepoPilot:environment:dev"
        }
      }
    }
  ]
}
```

### Proposed Least-Privilege Permissions Policy

Derived strictly from the resource types in `infra/template.yaml` (`HttpApi`, `DynamoDB::Table`, `S3::Bucket`, `SQS::Queue`, `Scheduler::ScheduleGroup`, `SNS::Topic`, `SNS::Subscription`, `Logs::LogGroup`, `IAM::Role`, `Serverless::Function`, `CloudWatch::Alarm`) plus SAM artifact upload (`--resolve-s3`):

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "CloudFormationStackDeploy",
      "Effect": "Allow",
      "Action": [
        "cloudformation:CreateChangeSet",
        "cloudformation:DescribeChangeSet",
        "cloudformation:ExecuteChangeSet",
        "cloudformation:DeleteChangeSet",
        "cloudformation:DescribeStacks",
        "cloudformation:DescribeStackEvents",
        "cloudformation:DescribeStackResources",
        "cloudformation:GetTemplate",
        "cloudformation:GetTemplateSummary",
        "cloudformation:ListStackResources",
        "cloudformation:UpdateStack"
      ],
      "Resource": "arn:aws:cloudformation:us-east-1:202731946757:stack/repopilot-dev/*"
    },
    {
      "Sid": "CloudFormationTransform",
      "Effect": "Allow",
      "Action": "cloudformation:CreateChangeSet",
      "Resource": "arn:aws:cloudformation:us-east-1:aws:transform/Serverless-2016-10-31"
    },
    {
      "Sid": "CloudFormationValidateTemplate",
      "Effect": "Allow",
      "Action": "cloudformation:ValidateTemplate",
      "Resource": "*"
    },
    {
      "Sid": "SamManagedArtifactBucket",
      "Effect": "Allow",
      "Action": [
        "s3:ListBucket",
        "s3:GetBucketLocation"
      ],
      "Resource": "arn:aws:s3:::aws-sam-cli-managed-default-samclisourcebucket-ewm8wpqrpicj"
    },
    {
      "Sid": "SamManagedArtifactObjects",
      "Effect": "Allow",
      "Action": [
        "s3:GetObject",
        "s3:PutObject",
        "s3:AbortMultipartUpload",
        "s3:ListMultipartUploadParts"
      ],
      "Resource": "arn:aws:s3:::aws-sam-cli-managed-default-samclisourcebucket-ewm8wpqrpicj/*"
    },
    {
      "Sid": "RepoPilotArtifactsBucketConfig",
      "Effect": "Allow",
      "Action": [
        "s3:GetBucketLocation",
        "s3:GetBucketTagging",
        "s3:GetBucketPublicAccessBlock",
        "s3:GetEncryptionConfiguration",
        "s3:GetLifecycleConfiguration",
        "s3:PutBucketTagging",
        "s3:PutBucketPublicAccessBlock",
        "s3:PutEncryptionConfiguration",
        "s3:PutLifecycleConfiguration"
      ],
      "Resource": "arn:aws:s3:::repopilot-dev-artifactsbucket-ifl7ajypchr7"
    },
    {
      "Sid": "LambdaFunctions",
      "Effect": "Allow",
      "Action": [
        "lambda:CreateFunction",
        "lambda:DeleteFunction",
        "lambda:GetFunction",
        "lambda:GetFunctionConfiguration",
        "lambda:UpdateFunctionCode",
        "lambda:UpdateFunctionConfiguration",
        "lambda:AddPermission",
        "lambda:RemovePermission",
        "lambda:GetPolicy",
        "lambda:TagResource",
        "lambda:UntagResource",
        "lambda:ListTags"
      ],
      "Resource": [
        "arn:aws:lambda:us-east-1:202731946757:function:repopilot-dev-webhook-intake",
        "arn:aws:lambda:us-east-1:202731946757:function:repopilot-dev-event-processor",
        "arn:aws:lambda:us-east-1:202731946757:function:repopilot-dev-agent-runner",
        "arn:aws:lambda:us-east-1:202731946757:function:repopilot-dev-action-executor",
        "arn:aws:lambda:us-east-1:202731946757:function:repopilot-dev-session-control",
        "arn:aws:lambda:us-east-1:202731946757:function:repopilot-dev-merge-executor",
        "arn:aws:lambda:us-east-1:202731946757:function:repopilot-dev-timer-handler",
        "arn:aws:lambda:us-east-1:202731946757:function:repopilot-dev-digest",
        "arn:aws:lambda:us-east-1:202731946757:function:repopilot-dev-incident-manager"
      ]
    },
    {
      "Sid": "LambdaCreateEventSourceMapping",
      "Effect": "Allow",
      "Action": "lambda:CreateEventSourceMapping",
      "Resource": "*",
      "Condition": {
        "StringEquals": {
          "lambda:FunctionArn": "arn:aws:lambda:us-east-1:202731946757:function:repopilot-dev-event-processor"
        }
      }
    },
    {
      "Sid": "LambdaModifyEventSourceMappings",
      "Effect": "Allow",
      "Action": [
        "lambda:UpdateEventSourceMapping",
        "lambda:DeleteEventSourceMapping"
      ],
      "Resource": "arn:aws:lambda:us-east-1:202731946757:event-source-mapping:*",
      "Condition": {
        "StringEquals": {
          "lambda:FunctionArn": "arn:aws:lambda:us-east-1:202731946757:function:repopilot-dev-event-processor"
        }
      }
    },
    {
      "Sid": "LambdaGetEventSourceMapping",
      "Effect": "Allow",
      "Action": "lambda:GetEventSourceMapping",
      "Resource": "arn:aws:lambda:us-east-1:202731946757:event-source-mapping:*",
      "Condition": {
        "StringEquals": {
          "lambda:FunctionArn": "arn:aws:lambda:us-east-1:202731946757:function:repopilot-dev-event-processor"
        }
      }
    },
    {
      "Sid": "IamRolesManage",
      "Effect": "Allow",
      "Action": [
        "iam:CreateRole",
        "iam:DeleteRole",
        "iam:GetRole",
        "iam:UpdateRole",
        "iam:UpdateAssumeRolePolicy",
        "iam:AttachRolePolicy",
        "iam:DetachRolePolicy",
        "iam:PutRolePolicy",
        "iam:DeleteRolePolicy",
        "iam:GetRolePolicy",
        "iam:ListRolePolicies",
        "iam:ListAttachedRolePolicies",
        "iam:TagRole",
        "iam:UntagRole"
      ],
      "Resource": "arn:aws:iam::202731946757:role/repopilot-dev-*"
    },
    {
      "Sid": "IamPassRoleForLambda",
      "Effect": "Allow",
      "Action": "iam:PassRole",
      "Resource": "arn:aws:iam::202731946757:role/repopilot-dev-*",
      "Condition": {
        "StringEquals": {
          "iam:PassedToService": "lambda.amazonaws.com"
        }
      }
    },
    {
      "Sid": "ApiGatewayHttpApi",
      "Effect": "Allow",
      "Action": [
        "apigateway:GET",
        "apigateway:POST",
        "apigateway:PUT",
        "apigateway:PATCH",
        "apigateway:DELETE"
      ],
      "Resource": [
        "arn:aws:apigateway:us-east-1::/apis/39339g9bd2",
        "arn:aws:apigateway:us-east-1::/apis/39339g9bd2/*"
      ]
    },
    {
      "Sid": "DynamoDbTable",
      "Effect": "Allow",
      "Action": [
        "dynamodb:DescribeTable",
        "dynamodb:CreateTable",
        "dynamodb:UpdateTable",
        "dynamodb:UpdateContinuousBackups",
        "dynamodb:DescribeContinuousBackups",
        "dynamodb:UpdateTimeToLive",
        "dynamodb:DescribeTimeToLive",
        "dynamodb:TagResource",
        "dynamodb:UntagResource",
        "dynamodb:ListTagsOfResource"
      ],
      "Resource": "arn:aws:dynamodb:us-east-1:202731946757:table/repopilot-dev"
    },
    {
      "Sid": "SqsQueues",
      "Effect": "Allow",
      "Action": [
        "sqs:GetQueueUrl",
        "sqs:GetQueueAttributes",
        "sqs:SetQueueAttributes",
        "sqs:ListQueueTags",
        "sqs:TagQueue",
        "sqs:UntagQueue"
      ],
      "Resource": [
        "arn:aws:sqs:us-east-1:202731946757:repopilot-dev-EventsQueue-vOIxNWYzWs4l.fifo",
        "arn:aws:sqs:us-east-1:202731946757:repopilot-dev-EventsDLQ-41VXShP91FQq.fifo"
      ]
    },
    {
      "Sid": "SnsTopics",
      "Effect": "Allow",
      "Action": [
        "sns:GetTopicAttributes",
        "sns:SetTopicAttributes",
        "sns:ListTagsForResource",
        "sns:TagResource",
        "sns:UntagResource",
        "sns:Subscribe"
      ],
      "Resource": [
        "arn:aws:sns:us-east-1:202731946757:repopilot-alarms-dev",
        "arn:aws:sns:us-east-1:202731946757:repopilot-digest-dev"
      ]
    },
    {
      "Sid": "SnsSubscriptions",
      "Effect": "Allow",
      "Action": [
        "sns:GetSubscriptionAttributes",
        "sns:Unsubscribe"
      ],
      "Resource": [
        "arn:aws:sns:us-east-1:202731946757:repopilot-alarms-dev",
        "arn:aws:sns:us-east-1:202731946757:repopilot-digest-dev"
      ]
    },
    {
      "Sid": "SchedulerGroups",
      "Effect": "Allow",
      "Action": [
        "scheduler:GetScheduleGroup",
        "scheduler:CreateScheduleGroup",
        "scheduler:DeleteScheduleGroup",
        "scheduler:ListTagsForResource",
        "scheduler:TagResource",
        "scheduler:UntagResource"
      ],
      "Resource": "arn:aws:scheduler:us-east-1:202731946757:schedule-group/repopilot-schedules-dev"
    },
    {
      "Sid": "CloudWatchCreateLogGroup",
      "Effect": "Allow",
      "Action": "logs:CreateLogGroup",
      "Resource": "*"
    },
    {
      "Sid": "CloudWatchLogGroupRetention",
      "Effect": "Allow",
      "Action": [
        "logs:PutRetentionPolicy",
        "logs:DeleteRetentionPolicy"
      ],
      "Resource": [
        "arn:aws:logs:us-east-1:202731946757:log-group:/aws/lambda/repopilot-dev-webhook-intake",
        "arn:aws:logs:us-east-1:202731946757:log-group:/aws/lambda/repopilot-dev-event-processor",
        "arn:aws:logs:us-east-1:202731946757:log-group:/aws/lambda/repopilot-dev-agent-runner",
        "arn:aws:logs:us-east-1:202731946757:log-group:/aws/lambda/repopilot-dev-action-executor",
        "arn:aws:logs:us-east-1:202731946757:log-group:/aws/lambda/repopilot-dev-session-control",
        "arn:aws:logs:us-east-1:202731946757:log-group:/aws/lambda/repopilot-dev-merge-executor",
        "arn:aws:logs:us-east-1:202731946757:log-group:/aws/lambda/repopilot-dev-timer-handler",
        "arn:aws:logs:us-east-1:202731946757:log-group:/aws/lambda/repopilot-dev-digest",
        "arn:aws:logs:us-east-1:202731946757:log-group:/aws/lambda/repopilot-dev-incident-manager"
      ]
    },
    {
      "Sid": "CloudWatchLogGroupTags",
      "Effect": "Allow",
      "Action": [
        "logs:TagResource",
        "logs:UntagResource",
        "logs:ListTagsForResource"
      ],
      "Resource": [
        "arn:aws:logs:us-east-1:202731946757:log-group:/aws/lambda/repopilot-dev-webhook-intake",
        "arn:aws:logs:us-east-1:202731946757:log-group:/aws/lambda/repopilot-dev-event-processor",
        "arn:aws:logs:us-east-1:202731946757:log-group:/aws/lambda/repopilot-dev-agent-runner",
        "arn:aws:logs:us-east-1:202731946757:log-group:/aws/lambda/repopilot-dev-action-executor",
        "arn:aws:logs:us-east-1:202731946757:log-group:/aws/lambda/repopilot-dev-session-control",
        "arn:aws:logs:us-east-1:202731946757:log-group:/aws/lambda/repopilot-dev-merge-executor",
        "arn:aws:logs:us-east-1:202731946757:log-group:/aws/lambda/repopilot-dev-timer-handler",
        "arn:aws:logs:us-east-1:202731946757:log-group:/aws/lambda/repopilot-dev-digest",
        "arn:aws:logs:us-east-1:202731946757:log-group:/aws/lambda/repopilot-dev-incident-manager"
      ]
    },
    {
      "Sid": "CloudWatchAlarms",
      "Effect": "Allow",
      "Action": [
        "cloudwatch:PutMetricAlarm",
        "cloudwatch:DeleteAlarms",
        "cloudwatch:TagResource",
        "cloudwatch:UntagResource",
        "cloudwatch:ListTagsForResource"
      ],
      "Resource": "arn:aws:cloudwatch:us-east-1:202731946757:alarm:repopilot-dev-DLQNotEmptyAlarm-34Xg7pDI3yA5"
    },
    {
      "Sid": "ReadOnlyDescribeListWildcard",
      "Effect": "Allow",
      "Action": [
        "logs:DescribeLogGroups",
        "cloudwatch:DescribeAlarms"
      ],
      "Resource": "*"
    }
  ]
}
```

> **Verified Inventory Notes:**
> - **SNS subscription UUID:** `00b513b2-d4f2-45f4-8106-1bf5fb487fce` (on `repopilot-alarms-dev`). Per the AWS SNS Service Authorization Reference, `sns:GetSubscriptionAttributes` and `sns:Unsubscribe` authorize against the **topic** resource ARN (`repopilot-alarms-dev` / `repopilot-digest-dev`), not the subscription ARN.
> - **Application S3 bucket:** `repopilot-dev-artifactsbucket-ifl7ajypchr7` has bucket-config actions only (no object read/write/delete granted to the deploy role).
> - **SAM-managed S3 bucket:** `aws-sam-cli-managed-default-samclisourcebucket-ewm8wpqrpicj` separates bucket-level (`s3:ListBucket`, `s3:GetBucketLocation`) from object-level (`s3:GetObject`, `s3:PutObject`).
>
> **Deliberately Excluded Destructive Permissions:**
> - `dynamodb:DeleteTable`, `s3:DeleteBucket`, `s3:DeleteObject` (on `ArtifactsBucket`), `logs:DeleteLogGroup`, `sqs:DeleteQueue`, `sns:DeleteTopic`, and `cloudformation:DeleteStack` are intentionally omitted to protect persisted state and audit logs.
> - `sqs:CreateQueue` and `sns:CreateTopic` are omitted for normal stack updates (add temporarily only if CloudFormation must create or replace a queue/topic).
>
> **Remaining Wildcard Permissions & Justifications:**
> - `cloudformation:ValidateTemplate`, `logs:CreateLogGroup`, `logs:DescribeLogGroups`, `cloudwatch:DescribeAlarms`: AWS requires `Resource: "*"` because these actions have no resource-level ARN support in the AWS Service Authorization Reference.
> - `lambda:CreateEventSourceMapping`: AWS requires `Resource: "*"` because the mapping UUID does not exist at creation time; constrained with `Condition.StringEquals["lambda:FunctionArn"]` to the exact `repopilot-dev-event-processor` function ARN.
> - `IamRolesManage` and `IamPassRoleForLambda` (`arn:aws:iam::202731946757:role/repopilot-dev-*`): retained intentionally instead of exact role names so CloudFormation-generated replacement roles remain manageable and passable when a role resource is replaced. `IamPassRoleForLambda` stays separate and restricted to `iam:PassedToService = lambda.amazonaws.com` within the `repopilot-dev-*` role namespace.
> - `LambdaModifyEventSourceMappings` and `LambdaGetEventSourceMapping` (`event-source-mapping:*`): retained so mapping replacements generating a new UUID do not break subsequent deployments; both are constrained with `Condition.StringEquals["lambda:FunctionArn"]` to `arn:aws:lambda:us-east-1:202731946757:function:repopilot-dev-event-processor` (per the AWS Lambda Service Authorization Reference, `Get`/`Update`/`DeleteEventSourceMapping` support `event-source-mapping` and `lambda:FunctionArn`).
> - `ApiGatewayHttpApi` (`/apis/39339g9bd2/*`): wildcard sub-path is required for routes, integrations, deployments, and stages under HTTP API `39339g9bd2`.

---

## 5. Manual Setup — GitHub Environment & Repository Variable

1. **Create Environment `dev`:**
   - GitHub repo → **Settings** → **Environments** → **New environment** → name: `dev`.
   - Enable **Required reviewers** and add yourself/maintainers.
   - Restrict **Deployment branches and tags** to `main` only.
2. **Add Repository Variable:**
   - GitHub repo → **Settings** → **Secrets and variables** → **Actions** → **Variables** → **New repository variable**:
     - Name: `AWS_DEPLOY_ROLE_ARN`
     - Value: `arn:aws:iam::202731946757:role/<your-github-actions-deploy-role-name>`
3. **Action pinning:** All third-party actions in `.github/workflows/deploy-dev.yml` are pinned to immutable commit SHAs (`aws-actions/configure-aws-credentials` is pinned to `7474bc4690e29a8392af63c5b98e7449536d5c3a # v4.3.1`).

---

## 6. How to Trigger, Inspect & Verify a Deployment

- **Trigger:** GitHub repo → **Actions** → **deploy-dev** → **Run workflow** → branch `main` → **Run workflow** → approve the `dev` environment gate when prompted.
- **Inspect stack after deploy:**
  ```powershell
  aws cloudformation describe-stacks `
    --stack-name repopilot-dev `
    --region us-east-1 `
    --profile repopilot `
    --query "Stacks[0].{Status:StackStatus,Updated:LastUpdatedTime}"
  ```
- **Inspect recent stack events (including failures):**
  ```powershell
  aws cloudformation describe-stack-events `
    --stack-name repopilot-dev `
    --region us-east-1 `
    --profile repopilot `
    --max-items 20
  ```

---

## 7. Recovering From a Failed Deployment

- CloudFormation automatically rolls back failed updates to the last known good state.
- If a stack is stuck in `UPDATE_ROLLBACK_FAILED`, inspect `describe-stack-events`, fix the underlying resource issue, and run `aws cloudformation continue-update-rollback --stack-name repopilot-dev --region us-east-1 --profile repopilot`.
- Never delete the stack to recover from an update failure (that deletes DynamoDB data and S3 snapshots).

---

## 8. Enabling Automatic Deployments Later (Optional)

Once manual CD runs cleanly end-to-end and branch protection is configured:
1. Add a `push` trigger filtered to `branches: [main]` in `.github/workflows/deploy-dev.yml` (or trigger via `workflow_run` on `ci` completing with `conclusion == 'success'`).
2. Keep the `dev` GitHub Environment required-reviewers gate enabled if you still want manual approval before AWS deployment.
