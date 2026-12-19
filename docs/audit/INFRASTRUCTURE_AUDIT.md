# RepoPilot — Infrastructure Audit

**Audited file:** [infra/template.yaml](../../infra/template.yaml)  
**Comparison baseline:** [README.md §15](../../README.md) and actual Python modules in `functions/`

---

## 1. Lambda Resource Comparison

| Lambda Module | Exists in Code? | `lambda_handler` Defined? | Present in `infra/template.yaml`? | Status |
|---|---|---|---|---|
| `functions/webhook_intake/handler.py` | Yes | **NO** | Yes (`WebhookIntakeFn`) | **Broken** (`HandlerNotFound`) |
| `functions/event_processor/handler.py` | Yes (helpers only) | **NO** | Yes (`EventProcessorFn`) | **Broken** (`HandlerNotFound`) |
| `functions/action_executor/handler.py` | Yes | **NO** | Yes (`ActionExecutorFn`) | **Broken** (`HandlerNotFound`) |
| `functions/digest/handler.py` | Yes | **NO** | Yes (`DigestFn`) | **Broken** (`HandlerNotFound`) |
| `functions/agent_runner/handler.py` | Yes | **NO** | **NO** | Missing from stack |
| `functions/session_control/handler.py` | Yes | **NO** | **NO** | Missing from stack |
| `functions/merge_executor/handler.py` | Yes | **NO** | **NO** | Missing from stack |
| `functions/timer_handler/handler.py` | Yes | **NO** | **NO** | Missing from stack |
| `functions/incident_manager/handler.py` | Yes | **NO** | **NO** | Missing from stack |

## 2. Missing AWS Resources & Wiring in `infra/template.yaml`
1. **No `AWS::SNS::Subscription`** wiring `AlertEmail` parameter to `AlarmsTopic` (`AlertEmail` parameter is declared at lines 18–20 but never referenced!).
2. **No dedicated `DigestTopic`** (`DigestFn` is granted publish permission on `AlarmsTopic` instead of a digest topic).
3. **No `AWS::Scheduler::Schedule` / `ScheduleGroup`** or IAM `scheduler:*` role for `session_end` or `veto_expiry` timers.
4. **No `AWS::Bedrock::Guardrail`** resource (even though `REPOPILOT_BEDROCK_GUARDRAIL_ID` is used in `core/config.py:307`).
5. **No S3 lifecycle rules** (`bundles/` 3 days, `reports/` 30 days) or access logging on `ArtifactsBucket`.
6. **No `AWS::SecretsManager::Secret`** placeholder declarations or documented ARN suffixes.
7. **No `AWS::Budgets::Budget`** cost alarm (README §15–§16).
8. **Missing IAM on `EventProcessorFn`:** Only has `DynamoDBCrudPolicy`. Cannot invoke `agent_runner`, read GitHub App read-only secret, or call `action_executor`.
9. **No SAM `pyproject.toml` / `Requirements` packaging note:** `CodeUri: ../` zips the entire repo including `.venv/`, `tests/`, `docs/` unless excluded via `.samignore` or a `requirements.txt` inside SAM build.

## 3. Broken Package Entry Points (`pyproject.toml:62-66`)
```toml
[project.entry-points."repopilot.plugins.actions"]
comment = "plugins.actions.comment:CommentAction"   # DOES NOT EXIST (lives in executors.py)
label   = "plugins.actions.label:LabelAction"       # DOES NOT EXIST (lives in executors.py)
notify  = "plugins.actions.notify:NotifyAction"     # DOES NOT EXIST
merge   = "plugins.actions.merge:MergeAction"       # DOES NOT EXIST
```
Additionally, `CommentAction.execute` and `LabelAction.execute` in `plugins/actions/executors.py` accept 4 arguments `(repo_full_name, number, proposal, gh)` instead of the `Action` protocol's 2 arguments `(proposal, gh)` defined in `core/plugin_api.py:67`.

## 4. Environment Variables Gap
`infra/template.yaml` sets `REPOPILOT_*` globals properly for DynamoDB, S3, SQS, Bedrock, and `REPOPILOT_REQUIRE_EXPLICIT_MERGE_APPROVAL: "true"`, but omits:
- `REPOPILOT_SNS_TOPIC_ARN`
- `REPOPILOT_SES_SENDER_EMAIL`
- `REPOPILOT_BEDROCK_GUARDRAIL_ID`
- `REPOPILOT_BEDROCK_GUARDRAIL_VERSION`
