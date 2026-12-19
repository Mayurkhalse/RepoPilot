# RepoPilot — Implementation Plan

**Source of Truth:** [README.md](../README.md)  
**Date:** 2026-12-19  
**Branch Strategy:** `main` (stable) — feature work structured in atomic Conventional Commits; no remote pushes without explicit approval.

---

## 1. Repository Baseline & Pre-Existing State

At analysis start:
- Only `README.md` exists in the repository (commit `3e84978 first commit`).
- `README.md` has pre-existing uncommitted local edits (`+191 / -1` lines). These are **preserved untouched** and excluded from all commits.
- Local runtime: Python `3.11.0`, Node `v24.22.3`, installed Python packages include `pydantic 2.14.4`, `PyYAML 6.0.5`, `httpx 0.29.0`, `cryptography 51.0.1`, `numpy 2.4.6`, `pytest 9.2.0`, `tree-sitter 0.25.2`, `networkx 3.6.1`.
- Optional cloud/ML/dev packages (`boto3`, `langgraph`, `hypothesis`, `jsonschema`, `ruff`, `mypy`) are declared in `pyproject.toml` and will be documented in `TECHNICAL_DECISIONS.md`.

---

## 2. Feature-to-Component Mapping & Dependencies

| Feature | Tier | Primary Components | Dependencies |
|---|---|---|---|
| F1 Holiday mode control | MVP | `functions/session_control/handler.py`, `core/ddb.py`, `core/config.py`, `functions/timer_handler/handler.py` | F2 (webhook intake), DynamoDB, S3, GitHub permission API |
| F2 Input guardrail | MVP | `core/normalise.py`, `plugins/guards/{heuristics,ml_classifier,bedrock_guardrails}.py`, `core/ddb.py` | F1 (session/config), optional Bedrock Guardrails |
| F3 Activity log | MVP | `core/ddb.py`, `core/models.py`, `functions/event_processor/handler.py` | Foundation |
| F4 Issue triage & duplicate detection | MVP | `agent/nodes/{triage_issue,detect_duplicate,retrieve_knowledge,draft_reply}.py`, `core/bedrock.py` | F2, F3, Bedrock embeddings |
| F5 PR classification | MVP | `plugins/classifiers/rule_based.py`, `core/models.py` | GitHub PR files metadata |
| F6 PR summary & risk flags | MVP | `agent/nodes/{summarise_pr,flag_risks}.py` | F2, F5 |
| F7 Welcome-back digest | MVP | `functions/digest/handler.py`, `core/s3.py`, `core/ddb.py` | F3, F4, F5, F6, optional SNS/SES |
| F8 Policy engine | MVP | `core/policy.py`, `core/config.py` | F5, F2 verdicts, DynamoDB evidence |
| F9 Output guardrail | MVP | `plugins/output_guards/{comment_filter,action_validator}.py`, `core/rate_limit.py` | F8, DynamoDB rate counters |
| F10 Docs-PR auto-merge | MVP (gated OFF) | `functions/merge_executor/handler.py`, `functions/timer_handler/handler.py`, `plugins/actions/merge.py` | F8, F9; **master switch default `false`**, explicit maintainer approval required in initial release |
| F22 Incident policy & alerts | MVP (enforcement + alarms) / STRETCH (auto safe mode) | `core/policy.py`, `functions/incident_manager/handler.py`, `infra/template.yaml` | CloudWatch, SNS/SES |
| F23 Feedback logging | MVP (logging only) | `core/models.py`, `core/ddb.py`, `functions/session_control/handler.py` | F3 |
| F11 Dashboard | STRETCH | `dashboard/api/`, `dashboard/ui/` | Deferred until core MVP pipeline is verified |
| F12 Sandbox CI re-run | STRETCH | `sandbox/`, `infra/statemachines/verification.asl.json` | Deferred |
| F13 Generated tests | STRETCH | `agent/nodes/generate_tests.py`, `sandbox/` | Deferred |
| F14 Small-fix & medium PR merge | STRETCH | `core/policy.py` config rules | Deferred (engine supports it) |
| F15 Post-merge watcher & revert | STRETCH | `functions/post_merge_watcher/handler.py`, `plugins/actions/revert.py` | Deferred |
| F16 Repo knowledge graph | STRETCH | `plugins/knowledge/{code_parser,graphify}.py`, `functions/knowledge_indexer/handler.py` | Deferred |
| F17–F21, F23 learning | ROADMAP | Documented extension points | Deferred |

---

## 3. Phased Execution Plan

1. **Phase 0 — Analysis & Planning Docs** *(this milestone)*
   - Produce `IMPLEMENTATION_PLAN.md`, `ARCHITECTURE.md`, `FEATURE_TRACKER.md`, `TECHNICAL_DECISIONS.md`, `SECURITY_IMPLEMENTATION_PLAN.md`.
2. **Phase 1 — Foundation**
   - `pyproject.toml`, `.gitignore`, `LICENSE`, `holiday-mode.example.yml`, `CHANGELOG.md`, `Makefile`, `.github/workflows/ci.yml`, `.github/CODEOWNERS`.
   - `core/`: `errors.py`, `ids.py`, `logging.py`, `models.py`, `plugin_api.py`, `registry.py`, `config.py`, `schema/holiday-mode.schema.json`, `normalise.py`, `rate_limit.py`, `github_client.py`, `ddb.py`, `s3.py`, `bedrock.py`.
   - Unit tests for config validation, models, registry, normalisation, IDs, logging, and rate limiting.
3. **Phase 2 — GitHub Integration & Event Processing**
   - `functions/webhook_intake/handler.py` (raw body HMAC-SHA256, constant-time compare, dedupe, active session check, SQS FIFO).
   - `functions/event_processor/handler.py` (event normalisation, item upsert, activity log, screening dispatch, PR classification, policy handoff).
   - `functions/session_control/handler.py` (slash commands with collaborator permission verification).
   - Unit & security tests (forged signatures, duplicates, malformed payloads, inactive session, slash-command spoofing).
4. **Phase 3 — Input Guardrails & Trust System**
   - `plugins/guards/heuristics.py` (regex/phrases, role-play, tool-call syntax, encoded payload flags, stripped-feature signals).
   - `plugins/guards/ml_classifier.py` (pluggable adapter with fail-closed behavior; documents model license/size/CPU requirements).
   - `plugins/guards/bedrock_guardrails.py` (`ApplyGuardrail` adapter).
   - Trust-tier threshold resolver & quarantine verdict persistence.
   - `tests/fixtures/injection_samples/` (benign & malicious regression corpus) + precision/recall evaluation test & script.
5. **Phase 4 — AI Agent & Issue Triage**
   - `agent/state.py`, `agent/prompts/` (versioned prompt templates), `agent/tools.py` (read-only + proposal builders only).
   - `agent/nodes/`: `load_context.py`, `triage_issue.py`, `detect_duplicate.py`, `retrieve_knowledge.py`, `draft_reply.py`, `summarise_pr.py`, `flag_risks.py`, `build_proposals.py`.
   - `agent/graph.py` (uses LangGraph when installed; provides identical typed state-machine runner behind the same `AgentRuntime` abstraction).
   - `functions/agent_runner/handler.py`.
   - Duplicate detection with binary float32 embeddings, `text_hash`, `model_id`, cosine similarity, LLM confirmation (never auto-close).
   - Unit & integration tests (normal mode, restricted mode, grounded reply, fallback reply, no write tools present).
6. **Phase 5 — PR Intelligence, Policy Engine & Merge State Machine**
   - `plugins/classifiers/rule_based.py` (deterministic, file metadata + line counts only).
   - `core/policy.py` (pure function enforcing master switch, circuit breaker, incident level, hard floor, type rules, SHA-bound evidence, rate limits).
   - PR lifecycle state machine helper (`core/pr_state.py`) with push-resets-to-`RECEIVED`.
   - `plugins/verifiers/ci_status.py`.
   - `functions/merge_executor/handler.py` & `functions/timer_handler/handler.py` (full re-decision, veto support, `merge_policy.enabled` default `false`).
   - Property-style / invariant tests for all hard-floor rules and stale-SHA rejection.
7. **Phase 6 — Output Guardrails, Action Executor, Activity Log & Digest**
   - `plugins/output_guards/comment_filter.py` (secret patterns, URL allowlist, approval-language filter, required footer, length cap, grounded-citation fallback).
   - `plugins/output_guards/action_validator.py` (allowed actions per item type/verdict, merge evidence check).
   - `plugins/actions/{comment,label,notify,merge}.py`.
   - `functions/action_executor/handler.py` (only component executing comment/label/notify writes with audit logs).
   - `functions/digest/handler.py` (deterministic priority ordering, Markdown generation, S3 archive, GitHub issue/SNS/SES delivery adapters).
   - `infra/template.yaml` (MVP AWS SAM template with least-privilege IAM).
   - Integration tests covering full webhook -> queue -> processor -> guard -> agent -> output guard -> executor -> digest flow.

---

## 4. External Dependencies Requiring Credentials / Cloud Setup

The following integrations are implemented with real adapters and clear configuration boundaries, but cannot be verified end-to-end without external credentials:
1. **GitHub App** (App ID, private key PEM, webhook secret, dedicated test repository).
2. **AWS Account** (API Gateway, Lambda, SQS FIFO, DynamoDB, S3, EventBridge Scheduler, Secrets Manager, CloudWatch, SNS/SES).
3. **Amazon Bedrock** (model access for generation & embeddings; optional Bedrock Guardrail ID).
4. **SES Verified Email Identity** (for outbound incident & digest emails).
5. **LocalStack / Docker** (for real AWS-emulator integration tests).
6. **ML Prompt-Injection Model** (optional CPU model inside `agent_runner` container image; see `TECHNICAL_DECISIONS.md`).
