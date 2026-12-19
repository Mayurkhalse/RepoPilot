# RepoPilot — Master Feature Status Matrix

| Feature ID | Feature / Subfeature | Expected (README) | Actual (Codebase) | Test Evidence | Corrected Status | Severity |
|---|---|---|---|---|---|---|
| F1.1 | `/holiday on/off/status` | Start/stop/status session + S3 snapshot | Implemented in `session_control/handler.py` | Unit (in-memory) | PARTIALLY IMPLEMENTED | P1 |
| F1.2 | `/veto` | Cancel pending auto-merge job | Logs events only; **does not mutate `MERGEJOB`** | **None** | PARTIALLY IMPLEMENTED | **High** |
| F1.3 | `/approve` | Record `maintainer_ack` bound to SHA | Writes `ACK#` item in DDB | **None** | PARTIALLY IMPLEMENTED | P2 |
| F1.4 | `/release` | Release quarantined item + re-screen | Logs event only; **does not update item state** | **None** | PARTIALLY IMPLEMENTED | **High** |
| F1.5 | Maintainer permission check | GitHub API write/maintain/admin | Calls `get_user_permission`, fails closed | Security (fake GH) | IMPLEMENTED BUT NOT FULLY VERIFIED | — |
| F2.1 | Webhook HMAC-SHA256 | Raw body constant-time compare | `verify_github_signature` before JSON parse | Security tests pass | IMPLEMENTED BUT NOT FULLY VERIFIED | — |
| F2.2 | Delivery deduplication | DDB conditional `PutItem` TTL 7d | Implemented in `webhook_intake/handler.py` | Security (in-memory) | IMPLEMENTED BUT NOT FULLY VERIFIED | — |
| F2.3 | Text normalisation | HTML, `<details>`, Unicode, base64/URL | Implemented in `core/normalise.py` (79% cov) | Unit tests pass | IMPLEMENTED BUT NOT FULLY VERIFIED | — |
| F2.4 | Heuristics guard | Phrase + stripped-feature scoring | `HeuristicsGuard` (100% cov) | Corpus 12/12 | IMPLEMENTED BUT NOT FULLY VERIFIED | — |
| F2.5 | ML classifier guard | CPU model inside container image | Callable adapter only; fail-closed if required | Partial (42% cov) | PARTIALLY IMPLEMENTED | P2 |
| F2.6 | Bedrock Guardrails | `ApplyGuardrail` API | Implemented in `bedrock_guardrails.py` | **0% coverage** | PARTIALLY IMPLEMENTED | P2 |
| F3 | Activity log | Record all events in DDB | `EventKind` + `log_activity` helper | Integration (in-memory) | PARTIALLY IMPLEMENTED | P2 |
| F4.1 | Issue classification & labels | LLM JSON classification | `triage_issue` with allowlisted labels | Unit (fake Bedrock) | PARTIALLY IMPLEMENTED | P2 |
| F4.2 | Duplicate detection | Embeddings + cosine + LLM confirm | Implemented; **ignores `model_id`/`text_hash`** | Unit (fake Bedrock) | PARTIALLY IMPLEMENTED | **Medium** |
| F4.3 | Grounded issue replies | Cite retrieved docs or fallback | Implemented; no concrete `KnowledgeProvider` | Unit (fake knowledge) | PARTIALLY IMPLEMENTED | P2 |
| F5 | PR classification | Deterministic metadata-only 7 types | `RuleBasedClassifier` (84% cov) | Unit tests pass | IMPLEMENTED BUT NOT FULLY VERIFIED | **High** *(upstream pagination)* |
| F6 | PR summary & risk flags | Read-only neutral summary + risks | `summarise_pr` + `flag_risks` | Unit (fake Bedrock) | PARTIALLY IMPLEMENTED | P2 |
| F7 | Welcome-back digest | Priority MD + S3 + GH/SNS/SES | Render + S3 archive only; **no GH/SNS/SES** | Integration (in-memory) | PARTIALLY IMPLEMENTED | P2 |
| F8 | Policy engine | Pure function + Hypothesis tests | `core/policy.py` (91% cov); no Hypothesis yet | Parametrized tests | IMPLEMENTED BUT NOT FULLY VERIFIED | P2 |
| F9.1 | Comment filter | Secrets, URLs, approval, footer, cite | **Missing citation enforcement** | Security tests pass | PARTIALLY IMPLEMENTED | **High** |
| F9.2 | Action validator | Allowed kinds per verdict/type | Implemented (`action_validator.py`, 44% cov) | Partial integration | PARTIALLY IMPLEMENTED | P2 |
| F9.3 | Rate limiter | Hourly DDB counters | Fails closed; pre-read increment skew | Unit (in-memory) | IMPLEMENTED BUT NOT FULLY VERIFIED | **Medium** |
| F10 | Docs-PR auto-merge | Veto window + re-decision + `sha` | Gated OFF + explicit approval; no timer/handler | Unit only | PARTIALLY IMPLEMENTED | P1 |
| F11 | Dashboard | React + Express + MongoDB | Not built | N/A | DEFERRED AS DOCUMENTED | — |
| F12 | Sandbox CI re-run | ECS Fargate + Step Functions | Not built | N/A | DEFERRED AS DOCUMENTED | — |
| F13 | Generated tests | Base vs head execution | Not built | N/A | DEFERRED AS DOCUMENTED | — |
| F14 | Small-fix/medium merge | Configurable stricter rules | Supported in config/policy; disabled | Policy tests | DEFERRED AS DOCUMENTED | — |
| F15 | Post-merge watcher & revert | CI watch + revert + breaker | Breaker enforced in policy only | Policy test | DEFERRED AS DOCUMENTED | — |
| F16 | Repo knowledge graph | Tree-sitter / optional Graphify | `KnowledgeProvider` protocol only | N/A | DEFERRED AS DOCUMENTED | — |
| F17–F21 | Roadmap features | Future scope | Not built | N/A | DEFERRED AS DOCUMENTED | — |
| F22 | Incident policy & alerts | Levels 0–3 + SNS/SES email | `incident_manager` (0% cov), no email Sub | **0% coverage** | PARTIALLY IMPLEMENTED | P2 |
| F23 | Feedback logging / learning | Log feedback (MVP); learn (roadmap) | Only veto/release feedback logged | Indirect | PARTIALLY IMPLEMENTED | P3 |
| INFRA | AWS SAM & entry points | Deployable Lambdas & IAM | **0/4 `lambda_handler`s exist; 5 Lambdas omitted** | Not deployed | PARTIALLY IMPLEMENTED | **Critical** |
| PLUG | Entry-point discovery | `pyproject.toml` action plugins | **4 broken entry points; signature mismatch** | Untested | PARTIALLY IMPLEMENTED | **Critical** |
