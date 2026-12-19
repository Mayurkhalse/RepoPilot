# RepoPilot — Backend Authentication & Authorization Security Audit

> **Scope Note (Important):** Several concepts mentioned in the audit prompt (district-level restrictions, WebAuthn credentials, dossiers, transcription history, SSE/WebSockets, FastAPI routers, vector/graph DBs) **do not exist in this repository (`RepoPilot`)**. Verified via codebase search: zero matches for `webauthn`, `district`, `transcription`, `dossier`, `websocket`, `EventSource`, `FastAPI`, or `APIRouter`.
>
> This audit covers **RepoPilot's actual backend** (AWS Lambda + API Gateway + GitHub App + DynamoDB + S3 + Bedrock + LangGraph). If you intended to audit a different backend (e.g., `ProjectEureka`), run this prompt against that repository workspace.

**Audit Date:** 2026-12-19  
**Branch / HEAD:** `main` (`765c7ff`)  
**Mode:** Read-only (no application code modified, no commits created)

---

## 1. Architecture Overview

RepoPilot is a serverless, single-agent repository maintenance pipeline with no end-user REST dashboard yet (`dashboard/` is deferred):
- **External entry point:** `POST /webhooks/github` (`WebhookIntakeFn`, HTTP API Gateway)
- **Async bus:** SQS FIFO (`EventsQueue`, ordered by `{repo_id}#{item_type}#{number}`)
- **Internal Lambdas:** `EventProcessorFn`, `AgentRunnerFn`, `ActionExecutorFn`, `SessionControlFn`, `MergeExecutorFn`, `TimerHandlerFn`, `DigestFn`, `IncidentManagerFn`
- **Persistence:** Single-table DynamoDB (`repopilot-{Stage}`), S3 (`ArtifactsBucket`)
- **Identity & AuthZ authority:** GitHub App (HMAC-SHA256 webhooks, RS256 App JWT, scoped installation tokens, Collaborator Permission API)

---

## 2. Authentication Flow

1. **Webhooks (`functions/webhook_intake/handler.py:131-249`):**
   - Extracts raw bytes (supports API Gateway base64 encoding).
   - Verifies `X-Hub-Signature-256` via HMAC-SHA256 and `hmac.compare_digest` **before** JSON decoding.
   - Deduplicates `X-GitHub-Delivery` via conditional DynamoDB `PutItem` (`DELIVERY#{guid}`, 7-day TTL).
2. **GitHub API outbound auth (`core/github_client.py:77-90, 173-204`):**
   - RS256 JWT signed with GitHub App RSA private key (`isinstance(key, rsa.RSAPrivateKey)` enforced).
   - Exchanged for short-lived, permission-scoped installation token (`mint_installation_token`).
3. **Human slash commands (`functions/session_control/handler.py:114-127`):**
   - Never trusts comment text or `author_association` alone.
   - Queries `GET /repos/{full_name}/collaborators/{sender_login}/permission` and requires `admin`, `maintain`, or `write` (fails closed on API error).
4. **Dashboard / User OAuth / WebAuthn:** **Not implemented** (deferred per README §13).

---

## 3. Authorization Flow & Identity Integrity

- **Trust tiers (`core/models.py:trust_tier_from_association`):** Derived strictly from GitHub's `author_association` (`OWNER`/`MEMBER`/`COLLABORATOR` → `trusted`; `CONTRIBUTOR` → `known`; all else → `new`).
- **Agent isolation (`agent/tools.py`, `infra/template.yaml:212-231`):** `AgentRunnerFn` holds zero GitHub secrets, zero write tokens, and zero merge/close/push/approve tools.
- **Policy boundary (`core/policy.py`):** Pure function consuming structured facts only (`PRFacts`, `Classification`, `Evidence`, `Config`, `RepoState`), enforcing master switch (`default=False`), breaker, incident level, hard floor, exact head SHA evidence binding, and rate limits.
- **Output boundary (`plugins/output_guards/comment_filter.py`, `action_validator.py`):** Blocks secrets, non-allowlisted URLs, approval language without policy decision, ungrounded citations, and spoofed fallback prefixes.
- **Veto/merge boundary (`functions/merge_executor/handler.py`):** Requires `session_active`, no `VETO#ACTIVE`, no `requires_rescreen`, exact `head_sha`, passing `decide_merge`, explicit `maintainer_ack`, and conditional `MERGE#LOCK`.

---

## 4. Complete Endpoint & Entry-Point Inventory

| Entry Point | Auth Mechanism | AuthZ Mechanism | Tenant Isolation | Status |
|---|---|---|---|---|
| `POST /webhooks/github` (`WebhookIntakeFn`) | HMAC-SHA256 raw body (`compare_digest`) | Active session check + control-command allowlist | `repo_id` from verified payload | **Secure (local verified)** |
| `EventProcessorFn` (SQS FIFO) | AWS IAM event source mapping | Incident level + session check + input guardrails | `REPO#{repo_id}`, `ITEM#{repo_id}#...` | **Partially enforced** *(no Lambda invoke client wired yet)* |
| `AgentRunnerFn` (Lambda invoke) | AWS IAM (`LambdaInvokePolicy`) | `verdict != blocked`, reads `INCIDENT#ACTIVE` | Scoped by caller `repo_id` | **Secure (read-only)** |
| `ActionExecutorFn` (Lambda invoke) | AWS IAM (`LambdaInvokePolicy`) | `CommentFilterGuard` + `ActionValidatorGuard` + `RateLimiter` + incident level | `ctx.repo_id` | **Secure (local verified)** |
| `SessionControlFn` (Lambda invoke) | AWS IAM + GitHub Permission API | Requires `admin`/`maintain`/`write`; `/veto` requires `item_type == "pr"` | `REPO#{repo_id}` | **Secure (local verified)** |
| `MergeExecutorFn` (Lambda invoke) | AWS IAM (`LambdaInvokePolicy`) | `decide_merge` + `VETO#ACTIVE` + `requires_rescreen` + `maintainer_ack` + `MERGE#LOCK` | `job.repo_id` | **Partially enforced** *(external API race window documented)* |
| `TimerHandlerFn` (EventBridge) | AWS IAM | Payload validation only | `repo_id` required | **Partially enforced** *(does not invoke downstream)* |
| `DigestFn` (EventBridge / invoke) | AWS IAM | Requires `repo_id`, `repo_full_name`, `session_id` | `SESSION#{session_id}`, `digests/{repo_id}/` | **Secure (local verified)** |
| `IncidentManagerFn` (SNS) | AWS IAM (`AlarmsTopic` SNS trigger) | Validates level `0..3` | `REPO#{repo_id}` (`global` fallback) | **Potential risk** *(see `AA-002`)* |

---

## 5. Multi-Tenant (Repository) Isolation Analysis

*(RepoPilot's equivalent of district-level isolation is **per-repository isolation** keyed by GitHub numeric `repo_id`.)*
- DynamoDB keys consistently namespace by `repo_id` (`REPO#{repo_id}`, `ITEM#{repo_id}#PR#{n}`, `RATE#{repo_id}#...`).
- S3 keys namespace by `repo_id` (`config-snapshots/{repo_id}/`, `digests/{repo_id}/`).
- `/veto` strictly requires `item_type == "pr"` so issue `#N` cannot poison PR `#N` (`P1V-003` fixed).
- **Gap (`AA-001`):** Internal Lambda handlers (`ActionExecutorFn`, `MergeExecutorFn`, `SessionControlFn`) accept `repo_id` and `installation_id` from the caller event without cross-checking that `installation_id` actually owns `repo_id` against `REPO#{repo_id} / META`.

---

## 6. AI & RAG Authorization Analysis

- **Screening before agent:** Input normalisation + guardrails always run before `run_agent_with_context()`. `blocked` items never reach the LLM.
- **No cross-repo memory leakage:** `detect_duplicate` queries strictly `PK=REPO#{repo.repo_id}, SK begins_with EMB#ISSUE#` (`agent/nodes/workflow_nodes.py:114`).
- **Citation provenance:** `CommentFilterGuard` validates canonicalized `cited_paths` against trusted `ItemContext.retrieved_paths` (`P1V-004` fixed) and forbids prefix-spoofed fallback replies.
- **Gap (`AA-003`):** `detect_duplicate` still does not validate `row["model_id"] == deps.bedrock.embedding_model_id` (tracked as `SEC-005` in P2).

---

## 7. Remediation Status & Findings Assessment

| ID | Severity | Status | File & Line | Finding & Resolution |
|---|---|---|---|---|
| `AA-001` | **Medium** | **Fixed (local verified)** | `core/ddb.py` (`verify_repo_installation_binding`), `functions/{session_control,action_executor,merge_executor}/handler.py` | Shared strongly consistent DynamoDB check verifies caller `installation_id` matches `REPO#{repo_id} / META` **before** fetching secrets or minting GitHub installation tokens. Fails closed on missing repo, missing/malformed `installation_id`, mismatch, or DDB error. Tested in `tests/security/test_auth_authz_remediation.py`. |
| `AA-002` | **Low** | **Fixed (local verified)** | `functions/event_processor/handler.py` (`get_active_incident_level`), `functions/agent_runner/handler.py` | Checks both `REPO#{repo_id} / INCIDENT#ACTIVE` and `REPO#global / INCIDENT#ACTIVE` (strongly consistent reads), returns `max(repo_level, global_level)`, and fails closed to safe mode (`2`) on malformed records. Reused by `AgentRunnerFn`. Tested in `tests/security/test_auth_authz_remediation.py`. |
| `AA-003` | **Medium** | **Fixed (local verified)** | `agent/nodes/workflow_nodes.py` (`detect_duplicate`) | Validates `model_id` match & non-empty `text_hash` on all stored embeddings; reuses cached embedding only when both `model_id` and canonicalized `text_hash` match; safely skips malformed/corrupt vector rows. Tested in `tests/security/test_auth_authz_remediation.py`. |
| `AA-004` | **Info** | **No code change required** | `functions/webhook_intake/handler.py` | GitHub webhooks do **not** provide a signed timestamp header (only `X-Hub-Signature-256`, `X-GitHub-Event`, `X-GitHub-Delivery`). Inventing a custom timestamp header would break legitimate GitHub webhooks and retries. Existing raw-body HMAC-SHA256 verification (`hmac.compare_digest`) + conditional `DELIVERY#{guid}` dedupe (7-day TTL) is the correct model for GitHub webhooks. Tested for valid, duplicate, distinct-ID, and expired-TTL redelivery in `tests/security/test_auth_authz_remediation.py`. Remaining risk: a captured webhook replayed after the 7-day TTL expires could be accepted if still matching an active session, though ordinary events remain protected by guardrails/policy/idempotency. |

---

## 8. Verification Results
- `pytest tests/unit tests/security tests/integration -v` → **94 passed in 2.92s** (0 warnings)
- `ruff check core agent plugins functions scripts tests` → **All checks passed!**
- `ruff format --check core agent plugins functions scripts tests` → **79 files already formatted**
- `mypy core agent plugins functions` → **Success: no issues found in 63 source files**
- **Remaining limitation:** Local verification uses in-memory/mock adapters; live AWS SAM + GitHub App E2E verification has not been executed.
