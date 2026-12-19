# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- Planning and architecture documentation (`docs/IMPLEMENTATION_PLAN.md`, `docs/ARCHITECTURE.md`, `docs/FEATURE_TRACKER.md`, `docs/TECHNICAL_DECISIONS.md`, `docs/SECURITY_IMPLEMENTATION_PLAN.md`).
- Project foundation: `pyproject.toml`, `.gitignore`, `holiday-mode.example.yml`, `.github/workflows/ci.yml`, `.github/CODEOWNERS`, `Makefile`, and shared `core/` package.
- Webhook intake (`functions/webhook_intake/`), session control (`functions/session_control/`), and event processor (`functions/event_processor/`).
- Layered input guardrails (`plugins/guards/`), trust-tier thresholds, and initial prompt-injection corpus (`tests/fixtures/injection_samples/corpus.json`).
- Read-only agent workflow (`agent/`), versioned prompts, duplicate detection via float32 embeddings, and grounded reply fallback.
- Deterministic PR classifier (`plugins/classifiers/rule_based.py`), pure policy engine (`core/policy.py`), PR lifecycle state machine (`core/pr_state.py`), CI verifier (`plugins/verifiers/ci_status.py`), merge executor (`functions/merge_executor/`), and timer router (`functions/timer_handler/`).
- Output guardrails (`plugins/output_guards/`), action executor (`functions/action_executor/`), welcome-back digest (`functions/digest/`), incident manager (`functions/incident_manager/`), and MVP SAM template (`infra/template.yaml`).
- 48 automated unit, security, and integration tests covering all implemented MVP components.

### Security
- **P1.1 (`P1V-001`):** Eliminated `Link`-header SSRF and GitHub Bearer-token exfiltration in `core/github_client.py` (exact HTTPS host/port/path validation, no userinfo/fragment, `follow_redirects=False`, 3xx rejection, canonicalized loop key, secondary rate-limit handling).
- **P1.1 (`P1V-002`):** Added conditional DynamoDB `MERGE#LOCK` claim, post-lock `VETO#ACTIVE` re-check, and `uncertain_external_outcome` lock preservation in `functions/merge_executor/handler.py`.
- **P1.1 (`P1V-003`):** Enforced `item_type == "pr"` on `/veto` (prevents issue/PR ID poisoning), in-flight merge lock warning on `/veto`, and `requires_rescreen` merge gate in `execute_merge`.
- **P1.1 (`P1V-004`):** Removed fallback-prefix bypass in `CommentFilterGuard`; added trusted `ItemContext.is_fallback_reply`, fail-closed empty `retrieved_paths`, and case-preserving `_canonical_repo_path()` validation.
- **P1.1 (`P1V-005`, `P1V-008`):** Removed in-process `BotoBedrockClient` from `EventProcessorFn`, added Lambda target env vars in `infra/template.yaml`/`RuntimeSettings`, and enforced strongly consistent `INCIDENT#ACTIVE` read in `AgentRunnerFn`.
- Raw-body HMAC-SHA256 webhook signature verification with constant-time comparison prior to JSON parsing.
- Agent holds zero GitHub write tokens and exposes zero merge/close/push/approve tools.
- Merge master switch defaults to `false`; `merge_executor` enforces explicit maintainer approval (`maintainer_ack`) in initial release.
- Fail-closed behavior enforced across input guards, output guards, permission checks, policy engine, and verifier plugins.

### Fixed
- **P1 (`SEC-002`):** Added complete GitHub PR file pagination (`per_page=100`, `Link` header parsing, loop detection, rate-limit handling, and 3,000-file fail-closed cap) in `core/github_client.py`.
- **P1 (`SEC-003`):** Persisted `/veto` (`VETO#ACTIVE` marker + `MERGEJOB.status="vetoed"` + PR state `VETOED`, enforced in `execute_merge`) and `/release` (`QUARANTINED` → `CLASSIFIED` with `verdict="suspicious"` and `requires_rescreen=True`) in `functions/session_control/handler.py`.
- **P1 (`SEC-004`):** Enforced structured grounded-citation validation (`cited_paths` vs `retrieved_paths` + `has_cited_source`, allowing explicit fallback replies) in `plugins/output_guards/comment_filter.py` and wired `run_agent_with_context` through the orchestrator.
- **P1 (`SEC-008`):** Completed `infra/template.yaml` with all 9 MVP Lambdas, `DigestTopic`, conditional `AlertEmailSubscription`, `ScheduleGroup`, S3 lifecycle rules (`bundles/` 3d, `reports/` 30d), and least-privilege IAM (`AgentRunnerFn` has zero Secrets Manager access).
- **P0-001 (`SEC-001`):** Implemented `lambda_handler(event, context)` entry points for all 4 SAM-referenced Lambdas (`webhook_intake`, `event_processor`, `action_executor`, `digest`) with lazy AWS Secrets Manager loading (`core/secrets.py`) and SQS partial batch failure reporting.
- **P0-002 (`PLUG-001`):** Added protocol-compliant action plugin modules (`plugins/actions/comment.py`, `label.py`, `notify.py`, `merge.py`) matching `pyproject.toml` entry points and `core/plugin_api.py`'s `Action` protocol. Hardened `PluginRegistry.discover_entry_points` to fail closed (`fail_closed=True`).
- **P0-003 (`ORCH-001`):** Added `functions/event_processor/orchestrator.py` connecting event routing, session/incident checks, normalisation, input guardrails, quarantine, read-only agent invocation, PR classification, CI verification, policy evaluation, idempotent action execution, CI evidence recording, and push state resets.

### Added
- Comprehensive CI/CD workflows: upgraded `.github/workflows/ci.yml` (Python 3.11/3.12 matrix, quality, mypy, unit/integration/security jobs, coverage XML artifact upload, `--cov-fail-under=75`, infra validation, `ci-gate`) and `.github/workflows/security.yml` (`pip-audit`, `gitleaks`, `ruff --select S`).
- Static SAM validator `scripts/validate_infra.py` checking Lambda handler callability, `REPOPILOT_*` env vars, and wildcard IAM actions.
- Shared fixtures in `tests/conftest.py`, adapter/plugin/timer/incident unit tests (`tests/unit/test_core_adapters.py`), session/merge/executor/digest integration tests (`tests/integration/test_session_and_pr_workflows.py`), and Hypothesis property-based security tests (`tests/security/test_security_boundaries.py`).
- CI documentation in `docs/CI_AND_TESTING.md`.
- 9 new integration & security tests in `tests/integration/test_p0_execution_foundation.py` (73 total tests passing, 86.98% coverage).

### Known Limitations
- Not yet verified against real AWS services, Amazon Bedrock, or a live GitHub App test repository.
- Deferred STRETCH/ROADMAP features: Dashboard, ECS Fargate sandbox, Step Functions verification workflow, post-merge revert watcher, and self-learning analyser.
