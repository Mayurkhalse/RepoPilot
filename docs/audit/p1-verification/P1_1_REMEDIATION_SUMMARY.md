# RepoPilot — P1.1 Security Hardening Summary

**Date:** 2026-12-19  
**Base Commit:** `418df70`  
**Status:** All 5 critical/high P1 verification findings (`P1V-001`–`P1V-005`) plus `P1V-007` and `P1V-008` fixed at their root causes and verified locally (**90 tests passing**, `ruff` clean, `mypy` clean, `scripts/validate_infra.py` passing).  
*Original independent P1 verification reports in this directory are preserved untouched as historical audit evidence.*

---

## Resolved Findings

| ID | Severity | Root Cause | Exact Fix | Verification |
|---|---|---|---|---|
| `P1V-001` | **CRITICAL** | `_parse_next_link` accepted arbitrary `http`/`https` hosts, ports, userinfo, and paths while sending `Authorization: Bearer` | Strict `_validate_next_url()` (HTTPS only, exact configured hostname & port, exact `/repos/{owner}/{repo}/pulls/{n}/files` path, no userinfo/fragment), `follow_redirects=False` + 3xx rejection, canonicalized loop key, secondary rate-limit check (`403` + `retry-after`) in `core/github_client.py` | 8 parametrized SSRF/redirect tests in `tests/security/test_p1_1_hardening.py` |
| `P1V-002` | **HIGH** | TOCTOU race between `VETO#ACTIVE` read and `gh_write.merge_pull_request()` | Conditional `MERGE#LOCK` claim (`if_not_exists=True`) + post-lock `VETO#ACTIVE` re-check + `uncertain_external_outcome` lock preservation on external merge failures in `functions/merge_executor/handler.py`; `/veto` warns if a merge lock is already in flight | Contended-lock & uncertain-failure tests in `tests/security/test_p1_1_hardening.py` |
| `P1V-003` | **HIGH** | `/veto` lacked `item_type == "pr"` check (issue `#N` could poison PR `#N`) and `requires_rescreen=True` was never enforced | Rejected `/veto` when `item_type != "pr"` in `functions/session_control/handler.py`; enforced `requires_rescreen` gate (`rescreen_required`) in `functions/merge_executor/handler.py` | Issue/PR collision & rescreen-gate tests in `tests/security/test_p1_1_hardening.py` |
| `P1V-004` | **HIGH** | Fallback-prefix spoofing (`startswith`), skipped validation when `retrieved_paths == []`, and raw path string matching | Removed prefix bypass; added explicit trusted `ItemContext.is_fallback_reply`; required non-empty canonical `retrieved_paths` when not fallback; added `_canonical_repo_path()` (NFKC, `unquote`, backslash→slash, reject null/abs/dir/`..`, preserve case) in `plugins/output_guards/comment_filter.py` | Prefix-spoof, empty-retrieval, traversal, URL-encoded, dir, and case-mismatch tests |
| `P1V-005` + `P1V-008` | **HIGH / MED** | `EventProcessorFn` instantiated `BotoBedrockClient` in-process without Bedrock IAM; `AgentRunnerFn` trusted caller `incident_level` | Removed `BotoBedrockClient` from `functions/event_processor/handler.py`; wired `REPOPILOT_AGENT_RUNNER_FN`, `REPOPILOT_ACTION_EXECUTOR_FN`, `REPOPILOT_SESSION_CONTROL_FN` in `core/config.py` and `infra/template.yaml`; `AgentRunnerFn` reads `INCIDENT#ACTIVE` directly (`max(caller, active)`) | Source boundary assertion + incident-level override test |

---

## Remaining Limitations (Honest Disclosure)

- DynamoDB conditional locks prevent concurrent RepoPilot workers and expose in-flight merges to `/veto`, **but cannot make an external GitHub REST merge call atomically transactional with DynamoDB**. Uncertain external failures retain the lock for reconciliation.
- Live AWS SAM deploy, DynamoDB/SQS/Bedrock runtime execution, `sam validate --lint`, `actionlint`, and live GitHub App E2E verification remain pending.
- P2 backlog items (`SEC-005`, `SEC-007`, `DIGEST-001`, etc.) were intentionally not started.
