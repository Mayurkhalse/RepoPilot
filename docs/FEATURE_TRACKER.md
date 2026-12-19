# RepoPilot — Feature Tracker

Status legend:
- **Not started** — No implementation exists yet.
- **In progress** — Actively being implemented.
- **Implemented** — Real code exists and is connected to interfaces.
- **Tested** — Automated unit/security/integration tests pass.
- **Verified end-to-end** — Verified against real AWS and a dedicated GitHub test repository.
- **Deferred** — Intentionally postponed per README tier / MVP scope.

| ID | Feature | Tier | Status | Notes / Verification Gap |
|---|---|---|---|---|
| F1 | Holiday mode control (`/holiday on/off/status`, `/veto`, `/approve`, `/release`) | MVP | Tested | Persistent `/veto` (`VETO#ACTIVE` + `MERGEJOB`) and `/release` (`requires_rescreen=True`) verified locally; needs live GitHub/DynamoDB E2E |
| F2 | Input guardrail (HMAC, normalisation, heuristics, ML adapter, Bedrock Guardrails, trust tiers) | MVP | Tested | 100% recall/precision on initial corpus; fail-closed verified; needs real ML model container & Bedrock Guardrail E2E |
| F3 | Activity log (DynamoDB event recording) | MVP | Tested | Single-table key builders + `BotoDynamoDBStore` + orchestrator integration verified locally |
| F4 | Issue triage (classification, labels, duplicate detection, grounded replies) | MVP | Tested | Float32 embeddings, cosine similarity, fallback reply, no auto-close verified with injected fakes |
| F5 | PR classification (deterministic metadata-only) | MVP | Tested | All 7 types, size/risk tiers, traversal paths, and paginated `get_pr_files` verified locally |
| F6 | PR summary and risk flags | MVP | Tested | Structured read-only proposals verified |
| F7 | Welcome-back digest (prioritised Markdown, S3 archive, GitHub/SNS/SES delivery) | MVP | Tested | Deterministic priority ordering + S3 archive verified; SES/SNS/GitHub posting pending cloud creds |
| F8 | Policy engine (pure function, hard floor, SHA-bound evidence, rate limits) | MVP | Tested | Hard-floor invariants, stale SHA, monotonicity verified |
| F9 | Output guardrail (`comment_filter`, `action_validator`, rate limits) | MVP | Tested | Secret/URL/approval filters, required footer, rate caps, action plugins, and grounded citation enforcement (`SEC-004`) verified locally |
| F10 | Docs-PR auto-merge (veto window, re-validation, `sha`-bound merge) | MVP | Tested | Master switch OFF by default; `require_explicit_approval=True` enforced in v1 |
| F22 | Incident policy and email alerts | MVP / STRETCH | Implemented | Operating levels 0–3 persistence & enforcement implemented; SNS/SES alarm wiring in `infra/template.yaml` pending AWS deploy |
| F23 | Feedback logging (data capture only) | MVP | Tested | `feedback_*` event kinds recorded on `/veto` and `/release` |
| F11 | Dashboard (React + Express + MongoDB Atlas) | STRETCH | Deferred | Post-MVP per specification |
| F12 | Sandbox CI re-run (ECS Fargate + Step Functions) | STRETCH | Deferred | Documented extension point |
| F13 | Generated tests (base vs head execution) | STRETCH | Deferred | Documented extension point |
| F14 | Small-fix and medium PR auto-merge | STRETCH | Deferred | Supported in policy engine config; kept disabled |
| F15 | Post-merge watcher and revert PR | STRETCH | Deferred | Circuit breaker state enforced in policy engine |
| F16 | Repo knowledge graph (`code_parser` / optional `graphify`) | STRETCH | Deferred | `KnowledgeProvider` protocol defined |
| F17 | Full architecture understanding | ROADMAP | Deferred | Future scope |
| F18 | Documentation generation | ROADMAP | Deferred | Future scope |
| F19 | Repository health score | ROADMAP | Deferred | Future scope |
| F20 | Contributor reputation and trust scores | ROADMAP | Deferred | Future scope |
| F21 | Multi-language sandbox & other forges | ROADMAP | Deferred | Future scope |
| F23-L | Self-learning analyser from feedback | ROADMAP | Deferred | Only logging ships in MVP |
