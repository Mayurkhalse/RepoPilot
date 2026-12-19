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
| F1 | Holiday mode control (`/holiday on/off/status`, `/veto`, `/approve`, `/release`) | MVP | Not started | Slash commands + session store + permission check |
| F2 | Input guardrail (HMAC, normalisation, heuristics, ML adapter, Bedrock Guardrails, trust tiers) | MVP | Not started | Layered screening + attack corpus |
| F3 | Activity log (DynamoDB event recording) | MVP | Not started | All MVP event kinds + feedback event kinds |
| F4 | Issue triage (classification, labels, duplicate detection, grounded replies) | MVP | Not started | Embeddings + cosine similarity + LLM confirmation |
| F5 | PR classification (deterministic metadata-only) | MVP | Not started | All 7 types + size/risk tiers |
| F6 | PR summary and risk flags | MVP | Not started | Structured read-only agent output |
| F7 | Welcome-back digest (prioritised Markdown, S3 archive, GitHub/SNS/SES delivery) | MVP | Not started | Deterministic ordering |
| F8 | Policy engine (pure function, hard floor, SHA-bound evidence, rate limits) | MVP | Not started | Property/invariant tests |
| F9 | Output guardrail (`comment_filter`, `action_validator`, rate limits) | MVP | Not started | Secret/URL/approval filters + required footer |
| F10 | Docs-PR auto-merge (veto window, re-validation, `sha`-bound merge) | MVP | Not started | Master switch OFF by default; requires maintainer approval in v1 |
| F22 | Incident policy and email alerts | MVP / STRETCH | Not started | Operating levels 0–3 enforcement + SNS/SES adapter |
| F23 | Feedback logging (data capture only) | MVP | Not started | Event kinds recorded for future learning |
| F11 | Dashboard (React + Express + MongoDB Atlas) | STRETCH | Deferred | Post-MVP per specification |
| F12 | Sandbox CI re-run (ECS Fargate + Step Functions) | STRETCH | Deferred | Documented extension point |
| F13 | Generated tests (base vs head execution) | STRETCH | Deferred | Documented extension point |
| F14 | Small-fix and medium PR auto-merge | STRETCH | Deferred | Config rules supported in policy engine; kept disabled |
| F15 | Post-merge watcher and revert PR | STRETCH | Deferred | Circuit breaker state supported in policy engine |
| F16 | Repo knowledge graph (`code_parser` / optional `graphify`) | STRETCH | Deferred | `KnowledgeProvider` protocol defined in foundation |
| F17 | Full architecture understanding | ROADMAP | Deferred | Future scope |
| F18 | Documentation generation | ROADMAP | Deferred | Future scope |
| F19 | Repository health score | ROADMAP | Deferred | Future scope |
| F20 | Contributor reputation and trust scores | ROADMAP | Deferred | Future scope |
| F21 | Multi-language sandbox & other forges | ROADMAP | Deferred | Future scope |
| F23-L | Self-learning analyser from feedback | ROADMAP | Deferred | Only logging ships in MVP |
