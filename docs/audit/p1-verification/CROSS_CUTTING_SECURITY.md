# RepoPilot — Cross-Cutting Security Review

Traces how `SEC-002`, `SEC-003`, `SEC-004`, and `SEC-008` interact across end-to-end execution paths.

| # | Cross-Cutting Question | Finding |
|---|---|---|
| 1 | Can incomplete PR file data bypass classification? | **Yes, via `P1V-001` (`Link` header SSRF/redirect)** — malformed/untrusted `Link` URL could steal tokens; pagination cap (30 pages) itself fails closed correctly. |
| 2 | Can a veto be bypassed concurrently? | **Yes (`P1V-002`)** — TOCTOU between `VETO#ACTIVE` read and GitHub `merge_pull_request`. Also **`P1V-003`**: issuing `/veto` on issue `#N` corrupts PR `#N`. |
| 3 | Can a released quarantined item be merged without re-screening? | **Partially mitigated:** `/release` sets `verdict="suspicious"` (blocked by `hard_floor.verdict`), **but `requires_rescreen=True` is never checked** anywhere downstream (`P1V-003`). |
| 4 | Can a fabricated citation reach GitHub? | **Yes (`P1V-004`)** — prepending `"A maintainer will look at this after "` bypasses citation checks; empty `ctx.retrieved_paths` with `has_cited_source=True` also skips fabricated-path verification. |
| 5 | Can `EventProcessorFn` silently fail to enforce controls in AWS? | **Yes (`P1V-005`)** — lacks Bedrock IAM for its in-process `BotoBedrockClient` and lacks `gh_read`/`gh_write` clients, causing all AWS PR/slash/action paths to fail closed or error. |
| 6 | Can `AgentRunnerFn` bypass incident-level halt if caller passes `incident_level=0`? | **Yes (`P1V-008`)** — `agent_runner.lambda_handler` trusts caller input instead of reading `INCIDENT#ACTIVE` from DynamoDB. |
| 7 | Can one GitHub installation access another repo's data? | **No confirmed bug** — all DynamoDB keys are namespaced by `REPO#{repo_id}` or `ITEM#{repo_id}#...`, except note `item_type` bug in `/veto` (`P1V-003`) affects same repo issue#N vs pr#N. |
| 8 | Does `AgentRunnerFn` hold any GitHub write secrets? | **No — verified clean** in `infra/template.yaml` and `agent/tools.py`. |
