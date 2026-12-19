# RepoPilot — Architecture Overview

**Source of Truth:** [README.md](../README.md)

## 1. Core Architectural Principle

> **The LLM reads, classifies, summarises, and explains. It never independently makes consequential decisions and never possesses GitHub write credentials.**

Every stage is separated across explicit trust boundaries:

```
UNTRUSTED                         SCREENED                         TRUSTED
Contributor-controlled text  ──►  Normalise + Input Guardrails ──► Policy Engine + Executors
(PR/issue bodies, comments,       Verdict: clean|suspicious|blocked  Deterministic rules only
 diff strings, branch names)      Agent (NO write tokens/tools)     GitHub write token ONLY here
                                  Emits typed ActionProposals
```

## 2. MVP Pipeline Architecture

```mermaid
flowchart LR
    GH[GitHub App Webhooks] --> APIGW[API Gateway HTTP API]
    APIGW --> INTAKE[webhook_intake Lambda\nHMAC-SHA256 + dedupe]
    INTAKE --> SQS[(SQS FIFO\nrepo#type#number)]
    SQS --> PROC[event_processor Lambda]

    PROC --> DDB[(DynamoDB\nsingle table)]
    PROC --> NORM[Normalise]
    NORM --> GUARD[Input Guardrails\nheuristics + ML + Bedrock]
    GUARD -->|blocked| QUAR[Quarantine + escalate]
    GUARD -->|clean / suspicious| AGENT[agent_runner\nread-only proposals]

    PROC --> CLASS[PR Classifier\ndeterministic metadata only]
    CLASS --> POLICY[Policy Engine\npure function]
    POLICY -->|eligible + veto window| TIMER[timer_handler\nEventBridge Scheduler]
    TIMER --> MERGE[merge_executor\nre-validates all invariants]

    AGENT --> OUTG[Output Guardrails\ncomment_filter + action_validator]
    OUTG --> EXEC[action_executor\ncomments + labels + notify]
    EXEC --> GH_API[GitHub API]

    SCHED[EventBridge Scheduler] --> DIGEST[digest Lambda]
    DIGEST --> DDB
    DIGEST --> S3[(S3\nconfig snapshots, digests)]
    DIGEST --> SNSSES[SNS / SES / GitHub issue]
```

## 3. Single-Table DynamoDB Design (`repopilot`)

Primary key: `PK` (String), `SK` (String). Secondary index: `GSI1` (`GSI1PK`, `GSI1SK`). TTL attribute: `ttl`.

| Entity | PK | SK | Notes |
|---|---|---|---|
| Repo metadata | `REPO#{repo_id}` | `META` | `full_name`, `installation_id`, `default_branch` |
| Active session pointer | `REPO#{repo_id}` | `ACTIVE_SESSION` | `session_id` |
| Session | `REPO#{repo_id}` | `SESSION#{session_id}` | `status`, `started_by`, `started_at`, `back_on`, `config_s3_key` |
| Item (issue/PR) | `REPO#{repo_id}` | `ITEM#{type}#{number}` | `state`, `trust_tier`, `verdict`, `classification`, `head_sha`, `labels`, `summary`, `updated_at` |
| Activity event | `SESSION#{session_id}` | `EVT#{ulid}` | `kind`, `item_ref`, `actor`, `summary`, `decision`, `reason` |
| Guard verdict | `ITEM#{repo_id}#{type}#{number}` | `VERDICT#{ulid}` | Per-layer scores, final verdict, reasons, `fields_screened` |
| Verification record | `ITEM#{repo_id}#PR#{number}` | `VERIFY#{kind}#{head_sha}` | `status`, `detail`, `s3_report_key` |
| Maintainer ack | `ITEM#{repo_id}#PR#{number}` | `ACK#{user}` | `head_sha`, `at` |
| Merge job | `ITEM#{repo_id}#PR#{number}` | `MERGEJOB#{id}` | `status`, `veto_until`, `schedule_name`, `verified_sha`, `merge_commit_sha` |
| Issue embedding | `REPO#{repo_id}` | `EMB#ISSUE#{number}` | Binary float32 vector, `model_id`, `text_hash`, `title` |
| Webhook dedupe | `DELIVERY#{guid}` | `DELIVERY` | `received_at`, TTL 7 days |
| Rate counter | `RATE#{repo_id}#{action}` | `HOUR#{yyyymmddhh}` | `count`, TTL 2 hours |
| Circuit breaker | `REPO#{repo_id}` | `BREAKER` | `tripped_at`, `reason` |
| Incident | `REPO#{repo_id}` | `INCIDENT#{ulid}` | `trigger`, `level`, `opened_at`, `resolved_at`, `emails_sent` |
| Active incident level | `REPO#{repo_id}` | `INCIDENT#ACTIVE` | `level`, `incident_id`, `since` |

## 4. Separation of Read and Write Credentials

- `webhook_intake`: Secrets Manager (webhook secret only), DynamoDB dedupe write, SQS send.
- `event_processor`: DynamoDB read/write, SQS consume, invoke `agent_runner`, read-only GitHub installation token.
- `agent_runner`: Invoke Bedrock (+ Guardrails), DynamoDB read only. **Zero GitHub secrets, zero write tools.**
- `action_executor`: GitHub App private key (scoped to Issues/PR comments & labels), DynamoDB audit write & rate counters.
- `merge_executor`: GitHub App private key, DynamoDB read/write (master switch `merge_policy.enabled` defaults to `false`).
- `session_control`: GitHub permission check (read), DynamoDB session & ack write, S3 config snapshot write.

## 5. Deferred Extension Points (Not Provisioned in MVP)

- ECS Fargate Sandbox (`sandbox/`) and Step Functions (`VerificationWorkflow`).
- Post-merge watcher and automated revert PR Lambda (`post_merge_watcher`).
- Repo knowledge graph indexing (`knowledge_indexer`, `graphify`).
- React + Tailwind Dashboard on Amplify + Express API + MongoDB Atlas.
- Alternative agent runtime backend (e.g., Strands Agents) behind `AgentRuntime` protocol.
- Self-learning analyser (`learning_analyser`) reading `feedback_*` events.
