# RepoPilot — Audit Summary

**Audit Type:** Read-only, evidence-based README-driven implementation & security audit  
**Date:** 2026-12-19  
**Branch / HEAD:** `main` (`99fa8a3`) — uncommitted local changes present in `README.md` and `agent/graph.py` (both preserved untouched)  
**Source of Truth:** [README.md](../../README.md) (intended product/architecture) vs repository source code (actual implementation)

---

## 1. Executive Assessment

RepoPilot has a **strong, well-factored set of MVP domain modules and security invariants** (pure deterministic policy engine, layered text normalisation and heuristic guardrails, strict Pydantic config validation, read-only agent tools with no write credentials, and 48 passing local tests).

**However, it is NOT yet deployable or runnable end-to-end in AWS.** The core logic exists as well-tested library functions, **not** as wired AWS Lambda entry points or a complete event-processing controller:

- **Deployment blocker:** `infra/template.yaml` references 4 `lambda_handler` entry points, none of which exist in `functions/*/handler.py`.
- **Plugin wiring blocker:** `pyproject.toml` registers 4 action plugin entry points pointing to non-existent modules (`plugins.actions.comment`, `label`, `notify`, `merge`), and `CommentAction`/`LabelAction` signatures do not match `core/plugin_api.py`'s `Action` protocol.
- **Orchestration gap:** `functions/event_processor/handler.py` contains helper functions only — there is no top-level processor loop connecting SQS → guardrails → agent → classifier → policy → executor.
- **Live verification gap:** Zero live AWS, Bedrock, or GitHub App tests have been executed. Real `boto3` and `httpx` client paths have 31–52% coverage (or 0% for several modules).

**Overall Readiness:** **Prototype / Core Libraries Tested — Not Production Ready.**

---

## 2. Feature Inventory Summary

Total README features audited: **23 top-level features (`F1`–`F23`)**, decomposed into subfeatures in [FEATURE_STATUS_MATRIX.md](FEATURE_STATUS_MATRIX.md).

| Audit Status | Top-Level Feature Count | Features |
|---|---:|---|
| IMPLEMENTED AND VERIFIED | 0 | — *(none verified against live AWS/GitHub)* |
| IMPLEMENTED BUT NOT FULLY VERIFIED | 3 | `F5` (PR classification), `F8` (Policy engine), `F9` (Output guardrail — minor citation gap noted) |
| PARTIALLY IMPLEMENTED | 8 | `F1` (Holiday mode control), `F2` (Input guardrail), `F3` (Activity log), `F4` (Issue triage), `F6` (PR summary/risk flags), `F7` (Welcome-back digest), `F10` (Docs-PR auto-merge gated OFF), `F22` (Incident policy), `F23` (Feedback logging — count corrected below) |
| SCAFFOLDED / PLACEHOLDER | 0 | *(deferred features are simply absent, not fake placeholders)* |
| MOCKED | 0 | *(production code uses real SDK adapters; tests use clearly labelled `InMemory*` adapters)* |
| NOT IMPLEMENTED | 0 | *(within MVP scope; all MVP modules have real core logic, though wiring is incomplete)* |
| DEFERRED AS DOCUMENTED | 11 | `F11`–`F21` (Stretch/Roadmap features correctly deferred per README & plan) |

> **Corrected count note:** `F1`–`F23` = **23 features**: 0 Verified Live, 3 Implemented But Not Fully Verified (`F5`, `F8`, `F9`), 9 Partially Implemented (`F1`, `F2`, `F3`, `F4`, `F6`, `F7`, `F10`, `F22`, `F23` logging), 11 Deferred As Documented (`F11`–`F21`; note `F23` learning analyser is also deferred while logging is MVP).

---

## 3. Automated Checks Executed (Read-Only)

| Check | Command | Result |
|---|---|---|
| Tests + coverage | `.\.venv\Scripts\python.exe -m pytest tests/unit tests/security tests/integration --cov=core --cov=agent --cov=plugins --cov=functions --cov-report=term-missing -v` | **48 passed in 2.66s**, **75% total coverage** (1619 / 2170 lines; 551 missed) |
| Ruff lint | `.\.venv\Scripts\ruff.exe check core agent plugins functions tests` | **All checks passed!** |
| Ruff format | `.\.venv\Scripts\ruff.exe format --check core agent plugins functions tests` | **63 files already formatted** |
| Mypy | `.\.venv\Scripts\mypy.exe core agent plugins functions` | **FAILED — 1 error** in uncommitted `agent/graph.py:72` (`no-any-return`) |

---

## 4. Security Findings by Severity

| Severity | Count | Findings |
|---|---:|---|
| **Critical** | 1 | `SEC-001` Missing `lambda_handler` entry points prevent deployment / runtime startup (`infra/template.yaml`) |
| **High** | 3 | `SEC-002` `get_pr_files` lacks pagination (>30 files could hide protected paths from `hard_floor.paths`), `SEC-003` `/veto` and `/release` do not mutate `MERGEJOB` / item quarantine state, `SEC-004` `CommentFilterGuard` does not enforce `has_cited_source` / `cited_paths` grounding check |
| **Medium** | 4 | `SEC-005` `detect_duplicate` ignores stored `model_id` & `text_hash` (cross-model cosine similarity risk), `SEC-006` `core/registry.py:discover_entry_points` swallows import errors instead of failing closed, `SEC-007` `RateLimiter` pre-read + increment increments counter even on rejection (skew/minor DoS), `SEC-008` `infra/template.yaml` omits `session_control`, `agent_runner`, `merge_executor`, `timer_handler`, `incident_manager`, email subscription, and S3 lifecycle rules |
| **Low** | 2 | `SEC-009` `core/schema/holiday-mode.schema.json` leaves nested objects unvalidated and unused, `SEC-010` `get_combined_ci_status` ignores legacy GitHub commit statuses |

See [SECURITY_AUDIT.md](SECURITY_AUDIT.md) for full line-level evidence and remediation guidance.

---

## 5. Major Production Blockers

1. **No AWS Lambda entry points (`lambda_handler`)** in any `functions/*/handler.py` referenced by `infra/template.yaml`.
2. **Broken action plugin entry points** in `pyproject.toml:62-66` and signature mismatch vs `core/plugin_api.py`.
3. **No top-level event processor orchestrator** (`functions/event_processor/handler.py` has helpers only).
4. **Unpaginated `get_pr_files`** in `core/github_client.py:106` (security bypass risk for PRs > 30 files).
5. **State mutations missing in `/veto` and `/release`** in `functions/session_control/handler.py:211,263`.
6. **Zero live AWS/Bedrock/GitHub verification** (all `Boto*` and `GitHubRESTClient` code paths are untested).

---

## 6. Audit Document Index

- [AUDIT_SUMMARY.md](AUDIT_SUMMARY.md)
- [FEATURE_IMPLEMENTATION_AUDIT.md](FEATURE_IMPLEMENTATION_AUDIT.md)
- [END_TO_END_WORKFLOW_AUDIT.md](END_TO_END_WORKFLOW_AUDIT.md)
- [SECURITY_AUDIT.md](SECURITY_AUDIT.md)
- [TEST_COVERAGE_AUDIT.md](TEST_COVERAGE_AUDIT.md)
- [INFRASTRUCTURE_AUDIT.md](INFRASTRUCTURE_AUDIT.md)
- [FEATURE_STATUS_MATRIX.md](FEATURE_STATUS_MATRIX.md)
- [REMEDIATION_ROADMAP.md](REMEDIATION_ROADMAP.md)
