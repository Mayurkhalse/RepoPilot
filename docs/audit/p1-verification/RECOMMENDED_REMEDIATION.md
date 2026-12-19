# RepoPilot — Recommended Remediation Plan (Post P1 Audit)

Ordered strictly by security risk. **Do not proceed to P2 until `P1V-001`–`P1V-005` are resolved.**

| Priority | ID | Severity | File(s) | Exact Fix |
|---|---|---|---|---|
| 1 | `P1V-001` | **CRITICAL** | `core/github_client.py` | Validate `Link` `rel="next"` URL matches `base_url` scheme (https), exact host (`netloc`), exact path `/repos/{full_name}/pulls/{number}/files`, no userinfo/fragment. Set `follow_redirects=False` explicitly. |
| 2 | `P1V-004` | **HIGH** | `plugins/output_guards/comment_filter.py` | Remove `startswith("A maintainer will look at this after ")` bypass (exact match `ctx.fallback_reply` only); fail closed when `has_cited_source=True` and `retrieved_paths=[]`; canonicalize paths with `posixpath.normpath`. |
| 3 | `P1V-002` | **HIGH** | `functions/merge_executor/handler.py`, `functions/session_control/handler.py`, `core/ddb.py` | Add DynamoDB `TransactWriteItems` conditional claim (`attribute_not_exists(VETO#ACTIVE)` + `MERGEJOB.status = "awaiting_veto"` → `"merging"`) before calling GitHub merge API. |
| 4 | `P1V-003` | **HIGH** | `functions/session_control/handler.py`, `functions/event_processor/orchestrator.py` | Reject `/veto` when `item_type != "pr"`; make `/veto` atomic with `TransactWriteItems`; enforce `requires_rescreen` in orchestrator & policy. |
| 5 | `P1V-005` | **HIGH** | `functions/event_processor/handler.py` | Invoke `AgentRunnerFn`, `ActionExecutorFn`, and `SessionControlFn` via Lambda invoke API instead of instantiating `BotoBedrockClient` in-process without IAM. |
| 6 | `P1V-008` | **MEDIUM** | `functions/agent_runner/handler.py` | Read `INCIDENT#ACTIVE` directly from DynamoDB (consistent read) and take `max(caller_level, active_level)`. |
| 7 | `P1V-007` | **MEDIUM** | `core/github_client.py` | Detect secondary rate limits (`403` + `retry-after`); canonicalize query parameter order in `seen_urls`. |
| 8 | `P1V-006` | **MEDIUM** | `infra/template.yaml` | Scope `AgentRunnerFn` Bedrock ARNs to `!Ref BedrockModelId` / `!Ref BedrockGuardrailId` when set; add `ses:SendEmail` only when SES digest delivery is implemented. |
| 9 | `P1V-009` | **LOW** | `scripts/validate_infra.py` | Add IAM-action vs client-import drift warnings. |
| 10 | `P1V-010` | **LOW** | `infra/template.yaml` | Defer `TimerHandlerFn` `LambdaInvokePolicy` until `timer_handler` actually invokes `MergeExecutorFn` / `DigestFn`. |
