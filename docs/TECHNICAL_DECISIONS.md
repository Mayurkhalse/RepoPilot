# RepoPilot — Technical Decisions & Inconsistency Analysis

**Date:** 2026-12-19

This document records architectural inconsistencies, missing implementation details, questioned assumptions, and key engineering decisions discovered while reviewing [README.md](../README.md).

---

## TD-001: Python Version Compatibility (`>=3.11` vs `3.12`)
- **README states:** Python 3.12 in prerequisites and CI.
- **Observed locally:** Python `3.11.0`.
- **Decision:** Target `requires-python = ">=3.11"` in `pyproject.toml`, keep code compatible with both 3.11 and 3.12, and keep CI pinned to Python 3.12.
- **Consequences:** Local tests execute cleanly without requiring a system Python upgrade; CI still validates on 3.12.

## TD-002: Missing `build_proposals` and `event_processor` Schema Details
- **Observation:** README §12 lists `build_proposals` in the Mermaid graph, while §4's file tree omits `agent/nodes/build_proposals.py` and includes `compose_digest.py`.
- **Decision:** Implement `agent/nodes/build_proposals.py` as a dedicated deterministic node that converts validated structured outputs into typed `ActionProposal` objects (enforcing restricted mode). Keep digest composition in `functions/digest/handler.py` using deterministic ordering.
- **Consequences:** Cleaner separation between LLM inference and proposal assembly; impossible for an LLM call in `build_proposals` to invent arbitrary tool calls.

## TD-003: Agent Runtime Abstraction (LangGraph + Zero-Dependency Fallback Runner)
- **README states:** Use LangGraph (§12); keep Strands Agents as a future roadmap option.
- **Observation:** `langgraph` is not currently installed in the local Python environment and sandboxed execution has no network access to install it during offline runs.
- **Decision:** Define an `AgentRuntime` protocol in `agent/graph.py`. When `langgraph` is installed, compile and execute a real `StateGraph(AgentState)`. When `langgraph` is absent in a lightweight local environment, execute the exact same typed node sequence via an explicit sequential graph runner with identical state transitions and error handling.
- **Consequences:** Preserves LangGraph as the primary implementation without silently replacing it, while keeping every node and workflow fully testable locally.

## TD-004: ML Prompt-Injection Classifier Selection (`guards/ml_classifier.py`)
- **README states:** Open-source prompt-injection classifier running on CPU inside the `agent_runner` container; verify license, size, and CPU suitability before committing.
- **Evaluation:**
  - Candidate: `protectai/deberta-v3-base-prompt-injection-v2` (Apache-2.0 license, ~738 MB fp32 / ~185 MB quantized ONNX, CPU inference viable in container Lambda with ~2–3 GB memory).
  - Risk: Exceeds Lambda zip limit (must be container image); cold start adds several seconds; not installed locally.
- **Decision:** Implement a real `MLClassifierGuard` plugin accepting an injected/configured inference callable or ONNX/Transformers model path, defaulting to fail-closed behavior (`suspicious` with reason `ml_model_unavailable`) when explicitly marked required, or graceful skip-with-audit-log when configured as optional (`required=false`). Do **not** fake ML scores.
- **Consequences:** No fabricated scores, clear deployment requirements, license-verified model recommendation documented.

## TD-005: AWS Service Abstraction & Local Testing
- **README states:** Use DynamoDB, S3, SQS, Bedrock, Secrets Manager, SNS/SES via AWS SDK.
- **Observation:** `boto3` is not installed in the local Python environment.
- **Decision:** Implement `core/ddb.py`, `core/s3.py`, `core/bedrock.py` with:
  1. Real `boto3` client integration (lazy-imported so imports succeed without `boto3` installed).
  2. Explicit storage/client protocols (`DynamoDBStore`, `ObjectStore`, `BedrockClient`) so unit and integration tests can use clearly labelled in-memory test adapters without simulating fake cloud responses in production code.
- **Consequences:** Production code uses real AWS APIs; local unit/integration test suites run fast and deterministically.

## TD-006: Auto-Merge Safety Restriction for Initial Release
- **README states:** F10 (docs-PR auto-merge) is MVP with `merge_policy.enabled: false` by default.
- **Task constraint:** Do not perform automatic GitHub merges in the initial working release; require explicit maintainer approval before any actual merge.
- **Decision:** Keep `merge_policy.enabled = False` by default and implement `merge_executor` with a hard safety gate (`require_explicit_approval: bool = True` default) plus complete eligibility calculation, veto window handling, `sha`-bound verification, and state machine transitions.
- **Consequences:** Full auto-merge architecture remains intact and testable without risking unintended merges on real repositories.

## TD-007: Duplicate Detection Model & `text_hash`
- **README states:** Binary float32 embeddings stored as `EMB#ISSUE#{number}` with `text_hash`, `model_id`, and `title`.
- **Decision:** Encode vectors using Python `struct.pack('<' + 'f'*len(v), *v)` (compact, deterministic, zero extra dependencies) and compute `text_hash = sha256(normalised_text)`. Use `numpy` if available, else pure-Python cosine similarity.
- **Consequences:** Compact storage under DynamoDB 400 KB limit, deterministic cache invalidation when text or `model_id` changes.

## TD-008: README Pre-Existing Changes
- **Observation:** `README.md` has uncommitted local edits from the user (`+191 / -1` lines).
- **Decision:** Never modify, reset, or stage `README.md` in any commit.
