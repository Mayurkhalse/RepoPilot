# RepoPilot — Remediation Roadmap

Do **not** treat this as implemented — these are prioritised next steps based on verified audit findings.

---

## P0 — Critical Blockers (Must Fix Before Any Deployment)

| ID | Task | Affected Files | Acceptance Criteria |
|---|---|---|---|
| `SEC-001` | Implement `lambda_handler(event, context)` entry points for all Lambdas wired in SAM | `functions/*/handler.py` | Each Lambda invokes its real handler using Secrets Manager & `Boto*` adapters; `sam local invoke` succeeds |
| `SEC-002` | Paginate `GitHubRESTClient.get_pr_files` (`per_page=100`, follow `Link` header, fail closed at 3,000-file cap) | `core/github_client.py` | Unit test with mocked 2-page response detects protected file on page 2 |
| `PLUG-001` | Fix `pyproject.toml` action entry points and align `Action` protocol signature | `pyproject.toml`, `plugins/actions/executors.py`, `core/plugin_api.py` | `PluginRegistry.discover_entry_points("actions")` loads cleanly with zero errors |
| `ORCH-001` | Implement top-level event-processing orchestrator in `functions/event_processor/handler.py` | `functions/event_processor/handler.py` | SQS record flows through session check → incident level → input guard → quarantine or agent → classifier/policy → executor |

## P1 — High-Priority Functional & Security Fixes

| ID | Task | Affected Files | Acceptance Criteria |
|---|---|---|---|
| `SEC-003` | Make `/veto` mutate `MERGEJOB.status = "vetoed"` and `/release` update item state out of `QUARANTINED` | `functions/session_control/handler.py` | Dedicated unit tests assert DDB state mutation and subsequent `execute_merge` refusal |
| `SEC-004` | Enforce grounded-citation check (`ctx.has_cited_source` / `cited_paths`) in `CommentFilterGuard` | `plugins/output_guards/comment_filter.py` | Issue reply without citation is denied unless it equals the configured fallback reply |
| `TYPE-001` | Restore clean `mypy` typing in `agent/graph.py` (resolve uncommitted regression on line 72) | `agent/graph.py` | `mypy core agent plugins functions` exits 0 |
| `SEC-008` | Add `agent_runner`, `session_control`, `merge_executor`, `timer_handler`, `incident_manager`, `AlertEmail` SNS subscription, `DigestTopic`, and S3 lifecycle rules to `infra/template.yaml` | `infra/template.yaml` | `sam validate --lint` passes and all Lambdas have least-privilege IAM |

## P2 — Incomplete MVP Features & Test Coverage

| ID | Task | Affected Files | Acceptance Criteria |
|---|---|---|---|
| `SEC-005` | Check `model_id` and cache via `text_hash` in `detect_duplicate` | `agent/nodes/workflow_nodes.py` | Test proves mismatched `model_id` vectors are skipped; identical `text_hash` avoids re-embedding |
| `SEC-006` | Fail closed in `PluginRegistry.discover_entry_points` for required guard/verifier stages | `core/registry.py` | Broken plugin import raises `PluginError` when required |
| `SEC-007` | Replace pre-read + increment in `RateLimiter` with atomic DynamoDB conditional update | `core/rate_limit.py` | Rejected requests do not increment the counter |
| `DIGEST-001` | Wire GitHub issue posting, SNS publish, and SES email into `functions/digest/handler.py` | `functions/digest/handler.py` | Unit tests verify delivery calls and failure logging |
| `TEST-001` | Add Hypothesis property-based tests for `core/policy.py` | `tests/unit/test_policy_and_classifier.py` | 100+ generated cases prove hard-floor & SHA invariants |
| `TEST-002` | Add unit tests for `incident_manager`, `timer_handler`, `ci_status`, `bedrock_guardrails`, `action_validator`, and `GitHubRESTClient` (via `httpx.MockTransport`) | `tests/unit/`, `tests/security/` | Total coverage ≥ 85%, zero 0%-coverage modules |

## P3 — Improvements & Open-Source Polish

| ID | Task | Affected Files | Acceptance Criteria |
|---|---|---|---|
| `SEC-009` | Complete `core/schema/holiday-mode.schema.json` and validate `holiday-mode.example.yml` in CI | `core/schema/holiday-mode.schema.json`, `.github/workflows/ci.yml` | CI step fails on schema drift |
| `SEC-010` | Support legacy `/commits/{sha}/status` fallback in `get_combined_ci_status` | `core/github_client.py` | Repos using commit statuses evaluate accurately |
| `DOCS-001` | Add `LICENSE` (Apache-2.0), `CONTRIBUTING.md`, and `SECURITY.md` | repo root | Root open-source metadata complete |
| `TRACK-001` | Sync `docs/FEATURE_TRACKER.md` statuses with this audit | `docs/FEATURE_TRACKER.md` | No feature overstated as tested/complete without wiring |
