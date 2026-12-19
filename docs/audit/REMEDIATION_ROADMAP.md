# RepoPilot — Remediation Roadmap

Do **not** treat this as implemented — these are prioritised next steps based on verified audit findings.

---

## P0 — Critical Blockers (Resolved Locally)

| ID | Task | Status | Affected Files |
|---|---|---|---|
| `SEC-001` | Implement `lambda_handler(event, context)` entry points for all Lambdas wired in SAM | **Resolved (local)** | `functions/*/handler.py` |
| `SEC-002` | Paginate `GitHubRESTClient.get_pr_files` (`per_page=100`, follow `Link` header, fail closed at 3,000-file cap) | **Resolved (local)** | `core/github_client.py` |
| `PLUG-001` | Fix `pyproject.toml` action entry points and align `Action` protocol signature | **Resolved (local)** | `pyproject.toml`, `plugins/actions/*`, `core/registry.py` |
| `ORCH-001` | Implement top-level event-processing orchestrator in `functions/event_processor/handler.py` | **Resolved (local)** | `functions/event_processor/orchestrator.py` |

## P1 — High-Priority Functional & Security Fixes (Resolved Locally)

| ID | Task | Status | Affected Files |
|---|---|---|---|
| `SEC-003` | Make `/veto` mutate `MERGEJOB.status = "vetoed"` + persist `VETO#ACTIVE`, and `/release` update item state out of `QUARANTINED` with `requires_rescreen=True` | **Resolved (local)** | `functions/session_control/handler.py`, `functions/merge_executor/handler.py` |
| `SEC-004` | Enforce grounded-citation check (`ctx.has_cited_source` / `cited_paths` vs `retrieved_paths`) in `CommentFilterGuard` | **Resolved (local)** | `plugins/output_guards/comment_filter.py`, `core/models.py`, `functions/agent_runner/handler.py` |
| `TYPE-001` | Restore clean `mypy` typing in `agent/graph.py` | **Resolved (local)** | `agent/graph.py` |
| `SEC-008` | Add `agent_runner`, `session_control`, `merge_executor`, `timer_handler`, `incident_manager`, `AlertEmail` SNS subscription, `DigestTopic`, `ScheduleGroup`, and S3 lifecycle rules to `infra/template.yaml` | **Resolved (static validation)** | `infra/template.yaml` |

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
