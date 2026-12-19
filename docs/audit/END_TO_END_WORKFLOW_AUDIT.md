# RepoPilot — End-to-End Workflow Audit

Each workflow promised in [README.md](../../README.md) is traced from entry point to final outcome against the actual code.

---

## Workflow 1: GitHub Webhook Processing

**Expected (README §5.1–§5.2):**
`API Gateway → webhook_intake.lambda_handler → HMAC verify → DDB dedupe → active session check → SQS FIFO → event_processor.lambda_handler → normalise → input guard → quarantine / agent`

**Actual Execution Path:**
- `functions/webhook_intake/handler.py:handle_webhook` implements steps 1–6 completely (tested locally via `InMemoryDynamoDBStore` and `InMemorySQSFifoQueue`).
- **Break 1:** `infra/template.yaml:119` references `functions.webhook_intake.handler.lambda_handler` — **does not exist**.
- **Break 2:** `infra/template.yaml:143` references `functions.event_processor.handler.lambda_handler` — **does not exist**.
- **Break 3:** `functions/event_processor/handler.py` exposes helper functions only; no orchestrator function ties SQS record decoding → session/incident check → `run_input_guardrails` → `upsert_item_state` → `run_agent` / quarantine together.

**Status:** **NOT WIRED END-TO-END** (components tested individually and manually glued in `tests/integration/test_end_to_end_pipeline.py`).

---

## Workflow 2: Issue Triage

**Expected (README §5.4, §5.9, §12):**
`Issue event → normalise → input guardrails → agent_runner (triage → detect_duplicate → retrieve_knowledge → draft_reply → build_proposals) → output guardrails → action_executor → GitHub comment/label`

**Actual Execution Path:**
- Every stage function exists and passes in `tests/integration/test_end_to_end_pipeline.py` using `_FakeGH`, `_FakeBedrock`, and `_FakeKnowledge`.
- **Break 1:** No `lambda_handler` for `agent_runner` or `action_executor`.
- **Break 2:** No concrete `KnowledgeProvider` implementation exists yet (`retrieve_knowledge` returns empty without an injected provider, falling back to `fallback_reply`).
- **Break 3:** `CommentFilterGuard` does not enforce the README §5.8 citation check on replies.
- **Break 4:** `detect_duplicate` does not check `model_id` / `text_hash` consistency before comparing vectors.

**Status:** **WORKS IN-PROCESS WITH FAKES; NOT WIRED FOR CLOUD RUNTIME.**

---

## Workflow 3: Pull Request Evaluation & Merge Gate

**Expected (README §5.5, §5.12, §9, §10):**
`PR event → RuleBasedClassifier → decide_merge → CIStatusVerifier → veto EventBridge Scheduler timer → timer_handler → merge_executor (re-decide + maintainer_ack + expected_sha merge)`

**Actual Execution Path:**
- `RuleBasedClassifier.classify`, `decide_merge`, `CIStatusVerifier.verify`, `PRLifecycleState`, `route_timer_event`, and `execute_merge` all exist as separate modules.
- **Break 1:** `core/github_client.py:106` `get_pr_files` does **not** paginate (only fetches first page, default 30 files).
- **Break 2:** No orchestrator invokes `RuleBasedClassifier` → `CIStatusVerifier` → `decide_merge` → EventBridge Scheduler.
- **Break 3:** `timer_handler` (`functions/timer_handler/handler.py`) only validates the JSON payload and does not invoke `merge_executor` or `digest`.
- **Break 4:** `merge_executor` is missing `lambda_handler` and is not in `infra/template.yaml`.

**Status:** **DISCONNECTED LIBRARIES; SAFETY INVARIANTS TESTED.**

---

## Workflow 4: Session Control (Slash Commands)

**Expected (README §5.16):**
`GitHub issue_comment → webhook_intake (control bypass) → event_processor → session_control (permission API check) → DynamoDB/S3 update`

**Actual Execution Path:**
- `webhook_intake` correctly allows `/holiday`, `/veto`, `/approve`, and `/release` comments through even when no holiday session is active (`webhook_intake/handler.py:157-166`).
- `session_control.handle_slash_command` verifies GitHub collaborator permission (`handler.py:114-121`) before running any command.
- **Break 1:** Not connected to `event_processor` or `infra/template.yaml`.
- **Break 2:** `/veto` does not mutate `MERGEJOB` status in DynamoDB.
- **Break 3:** `/release` does not mutate item state out of `QUARANTINED` or re-queue screening.
- **Break 4:** `/holiday on` does not schedule a `session_end` EventBridge timer.

**Status:** **PARTIALLY IMPLEMENTED; NOT WIRED.**

---

## Workflow 5: Welcome-Back Digest Generation

**Expected (README §5.15):**
`EventBridge Scheduler / /holiday off → digest.lambda_handler → DynamoDB query → priority render → S3 archive → GitHub issue + SNS + SES delivery`

**Actual Execution Path:**
- `functions/digest/handler.py:generate_and_archive_digest` queries DynamoDB, sorts by 6-tier priority, renders Markdown, and writes to S3.
- **Break 1:** Missing `lambda_handler`.
- **Break 2:** No GitHub issue creation, SNS publish, or SES email send implementation.
- **Break 3:** No EventBridge Scheduler trigger in `infra/template.yaml`.

**Status:** **CORE RENDER/ARCHIVE TESTED; DELIVERY & TRIGGER MISSING.**
