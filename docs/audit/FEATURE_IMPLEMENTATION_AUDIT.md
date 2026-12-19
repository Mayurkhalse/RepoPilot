# RepoPilot — Feature Implementation Audit

Every feature from [README.md §2](../../README.md) is audited independently against actual source code. `FEATURE_TRACKER.md` was **not** trusted without direct verification.

---

## F1 — Holiday mode control `[MVP]`
- **README promise:** Start/stop via slash command, dashboard or config; defines return date; `/holiday on until YYYY-MM-DD`, `/holiday off`, `/holiday status`, `/veto`, `/approve`, `/release`.
- **Actual files:** `functions/session_control/handler.py`, `functions/timer_handler/handler.py`, `core/config.py`.
- **What works:**
  - Slash command parser (`parse_slash_command`) supports all 6 commands.
  - Permission check calls `gh_read.get_user_permission(repo_full_name, sender_login)` and fails closed if permission is not in `{"admin", "maintain", "write"}` or raises (`handler.py:114-121`).
  - `/holiday on` snapshots config JSON to S3 and writes `SESSION#` + `ACTIVE_SESSION` in DynamoDB.
  - `/holiday off` updates session status to `ended` and deletes `ACTIVE_SESSION`.
- **Gaps / defects:**
  - **No `lambda_handler`** and **not deployed** in `infra/template.yaml`.
  - `/veto` (`handler.py:211-233`) only logs events — does **not** update any `MERGEJOB` item's `status` to `"vetoed"`.
  - `/release` (`handler.py:263-279`) only logs `feedback_quarantine_released` — does **not** transition the item out of `QUARANTINED` or trigger re-screening.
  - `/holiday on` does not schedule EventBridge `session_end` timer.
  - `functions/timer_handler/handler.py` only validates timer JSON and has **0% test coverage**.
- **Tracker comparison:** `FEATURE_TRACKER.md` marks `F1` as `Tested`. **Corrected audit status:** `PARTIALLY IMPLEMENTED`.

## F2 — Input guardrail `[MVP]`
- **README promise:** Signature check, normalisation, layered injection screening (heuristics + ML + Bedrock Guardrails), trust tiers.
- **Actual files:** `functions/webhook_intake/handler.py`, `core/normalise.py`, `plugins/guards/{heuristics,ml_classifier,bedrock_guardrails,pipeline}.py`.
- **What works:**
  - Raw-body HMAC-SHA256 verification with `hmac.compare_digest` BEFORE JSON parsing (`webhook_intake/handler.py:124-131,196-205`).
  - Normalisation strips HTML comments, `<details>`, markdown link titles, long image alt text, zero-width & bidi Unicode, NFKC, base64/URL blobs, and truncates oversized text (`core/normalise.py`).
  - `HeuristicsGuard` (100% coverage) + `run_input_guardrails` trust-tier threshold pipeline with fail-closed exception handling.
  - Regression corpus (`tests/fixtures/injection_samples/corpus.json`) achieves 100% recall / 100% precision on 12 samples.
- **Gaps / defects:**
  - `plugins/guards/bedrock_guardrails.py` has **0% test coverage**.
  - `plugins/guards/ml_classifier.py` has **42% coverage** and no bundled ONNX/Transformers model (only callable adapter).
  - `core/normalise.py` does not strip/filter diff lines down to comments/string literals only (as noted in README §5.3).
  - `webhook_intake` lacks `lambda_handler`.
- **Tracker comparison:** `FEATURE_TRACKER.md` marks `F2` as `Tested`. **Corrected audit status:** `PARTIALLY IMPLEMENTED`.

## F3 — Activity log `[MVP]`
- **README promise:** Every issue/PR event during the session is recorded with a summary and status.
- **Actual files:** `core/ddb.py`, `core/models.py` (`EventKind`), `functions/event_processor/handler.py:log_activity`.
- **What works:** All README activity event kinds (including `feedback_*`) exist in `EventKind`; single-table key builders match README §8.1.
- **Gaps / defects:** Not invoked by any live `event_processor` `lambda_handler`; `BotoDynamoDBStore` is untested (52% overall file coverage).
- **Tracker comparison:** `FEATURE_TRACKER.md` marks `F3` as `Tested`. **Corrected audit status:** `PARTIALLY IMPLEMENTED`.

## F4 — Issue triage `[MVP]`
- **README promise:** Labelling, duplicate detection (embeddings), simple replies from repo knowledge.
- **Actual files:** `agent/nodes/workflow_nodes.py`, `agent/graph.py`, `agent/tools.py`, `agent/prompts/__init__.py`, `functions/agent_runner/handler.py`.
- **What works:**
  - Read-only tools only; zero write/merge/close/approve tools.
  - `triage_issue`, `detect_duplicate` (binary float32 packing, cosine similarity, LLM confirmation, never auto-closes), `retrieve_knowledge`, `draft_reply` (grounded with README fallback).
  - `blocked` verdict never reaches agent; `suspicious` forces `restricted` mode (no replies).
- **Gaps / defects:**
  - `detect_duplicate` (`workflow_nodes.py:98-167`) does **not** check whether stored `model_id` matches `deps.bedrock.embedding_model_id` or reuse cached embeddings via `text_hash`.
  - No `KnowledgeProvider` concrete implementation exists (tests inject `_FakeKnowledge`).
  - `agent/graph.py` currently has an uncommitted edit causing `mypy` failure (`line 72`), and `langgraph` is not installed locally (fallback runner used).
  - `agent_runner` is missing `lambda_handler` and `Dockerfile` / SAM entry.
- **Tracker comparison:** `FEATURE_TRACKER.md` marks `F4` as `Tested`. **Corrected audit status:** `PARTIALLY IMPLEMENTED`.

## F5 — PR classification `[MVP]`
- **README promise:** Deterministic classification (docs, small fix, medium, feature, dependency, security-sensitive, breaking) plus size and risk.
- **Actual files:** `plugins/classifiers/rule_based.py`.
- **What works:** Metadata-only, ordered rules, path-traversal normalisation, all 7 types, size & risk tiers.
- **Gaps / defects:** Upstream `core/github_client.py:get_pr_files` (`line 106`) is **unpaginated** (max 30 files/page default), which can starve the classifier of files on large PRs.
- **Corrected audit status:** `IMPLEMENTED BUT NOT FULLY VERIFIED`.

## F6 — PR summary and risk flags `[MVP]`
- **README promise:** Short summary comment with flagged concerns.
- **Actual files:** `agent/nodes/workflow_nodes.py` (`summarise_pr`, `flag_risks`, `build_proposals`).
- **What works:** Emits structured `comment` proposals with protected-path risk flags and neutral prompt rules.
- **Gaps / defects:** Not wired into a live `event_processor` → `agent_runner` → `action_executor` Lambda loop.
- **Corrected audit status:** `PARTIALLY IMPLEMENTED`.

## F7 — Welcome-back digest `[MVP]`
- **README promise:** Prioritised summary, archived in S3, posted as a GitHub issue, emailed (SES), and published to SNS.
- **Actual files:** `functions/digest/handler.py`.
- **What works:** Deterministic 6-tier priority ordering, clean Markdown rendering, S3 archival (`digests/{repo_id}/{session_id}.md`).
- **Gaps / defects:** GitHub issue creation, SES email, and SNS publishing are **not implemented** inside `generate_and_archive_digest`. No `lambda_handler`.
- **Corrected audit status:** `PARTIALLY IMPLEMENTED`.

## F8 — Policy engine `[MVP]`
- **README promise:** Pure deterministic merge eligibility function with hard-floor invariants and Hypothesis property tests.
- **Actual files:** `core/policy.py`, `core/pr_state.py`.
- **What works:** Pure function consuming structured facts only (`PRFacts`, `Classification`, `Evidence`, `Config`, `RepoState`). Enforces master switch, breaker, incident level, hard floor, type rules, exact SHA-bound evidence, and rate limit. 91% line coverage.
- **Gaps / defects:** No Hypothesis property-based tests yet (only parametrized unit tests); not called by any live Lambda handler.
- **Corrected audit status:** `IMPLEMENTED BUT NOT FULLY VERIFIED`.

## F9 — Output guardrail `[MVP]`
- **README promise:** Secret filter, URL allowlist, approval-language filter, required footer, length cap, citation check, action validator, rate limits.
- **Actual files:** `plugins/output_guards/{comment_filter,action_validator}.py`, `core/rate_limit.py`.
- **What works:** Secret patterns, URL allowlist, approval-language blocking without policy decision, max length, required footer, blocked/suspicious action checks, hourly rate caps.
- **Gaps / defects:** `CommentFilterGuard.check` (`comment_filter.py:62`) does **not** enforce the README §5.8 citation check (`ctx.has_cited_source` / `cited_paths`). `action_validator.py` has only **44% coverage**.
- **Corrected audit status:** `IMPLEMENTED BUT NOT FULLY VERIFIED`.

## F10 — Docs-PR auto-merge `[MVP — gated OFF in v1]`
- **README promise:** Gated on CI, with veto window, full re-validation, `sha`-bound merge.
- **Actual files:** `functions/merge_executor/handler.py`, `functions/timer_handler/handler.py`, `core/policy.py`.
- **What works:** `merge_policy.enabled` defaults to `False`; `require_explicit_approval=True` blocks merges without `maintainer_ack`; SHA mismatch and veto checks enforced.
- **Gaps / defects:** `merge_executor` has no `lambda_handler`, is absent from `infra/template.yaml`, and no EventBridge Scheduler veto timer creation exists. `plugins.actions.merge:MergeAction` referenced in `pyproject.toml:66` does not exist.
- **Corrected audit status:** `PARTIALLY IMPLEMENTED`.

## F22 — Incident policy and email alerts `[MVP alarms/email | STRETCH auto safe mode]`
- **Actual files:** `functions/incident_manager/handler.py`, `core/policy.py`, `infra/template.yaml`.
- **What works:** `set_incident_level` persists `INCIDENT#` and `INCIDENT#ACTIVE`; `policy.py` and `agent_runner` and `action_executor` enforce incident levels.
- **Gaps / defects:** `incident_manager/handler.py` has **0% test coverage**, no `lambda_handler`, not in `infra/template.yaml`, `AlarmsTopic` has no email subscription wired to `AlertEmail`, and no SES email sender exists.
- **Corrected audit status:** `PARTIALLY IMPLEMENTED`.

## F23 — Self-learning from maintainer feedback `[MVP logging only | ROADMAP learning]`
- **Actual files:** `core/models.py` (`EventKind.FEEDBACK_*`), `functions/session_control/handler.py`.
- **What works:** `FEEDBACK_MERGE_VETOED` and `FEEDBACK_QUARANTINE_RELEASED` are recorded on `/veto` and `/release`.
- **Gaps / defects:** Other feedback kinds (`feedback_label_corrected`, `feedback_reply_edited`, `feedback_reply_deleted`, `feedback_duplicate_rejected`) are defined in enum but never emitted. Learning analyser is deferred per README.
- **Corrected audit status:** `PARTIALLY IMPLEMENTED` (MVP logging) / `DEFERRED AS DOCUMENTED` (learning analyser).

## F11–F21 — Stretch & Roadmap Features
All properly deferred per `IMPLEMENTATION_PLAN.md` and `FEATURE_TRACKER.md`:
- `F11` Dashboard (React + Express + MongoDB Atlas) — `DEFERRED AS DOCUMENTED`
- `F12` Sandbox CI re-run (ECS Fargate + Step Functions) — `DEFERRED AS DOCUMENTED`
- `F13` Generated tests — `DEFERRED AS DOCUMENTED`
- `F14` Small-fix & medium PR merge — `DEFERRED AS DOCUMENTED` (config schema supported)
- `F15` Post-merge watcher & revert PR — `DEFERRED AS DOCUMENTED` (breaker state enforced)
- `F16` Repo knowledge graph — `DEFERRED AS DOCUMENTED` (`KnowledgeProvider` protocol defined)
- `F17`–`F21` Roadmap items — `DEFERRED AS DOCUMENTED`
