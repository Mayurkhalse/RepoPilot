# RepoPilot — Test Coverage Audit

## 1. Existing Verification Commands Executed

| Tool | Command | Result |
|---|---|---|
| Pytest + Coverage | `.\.venv\Scripts\python.exe -m pytest tests/unit tests/security tests/integration --cov=core --cov=agent --cov=plugins --cov=functions --cov-report=term-missing -v` | **48 passed in 2.66s**, **75% total coverage** (2,170 stmts, 551 missed) |
| Ruff lint | `.\.venv\Scripts\ruff.exe check core agent plugins functions tests` | **All checks passed!** |
| Ruff format | `.\.venv\Scripts\ruff.exe format --check core agent plugins functions tests` | **63 files already formatted** |
| Mypy | `.\.venv\Scripts\mypy.exe core agent plugins functions` | **1 error:** `agent/graph.py:72` (`no-any-return`) from uncommitted local edit |

## 2. Per-Module Coverage Breakdown (Exact)

| Module | Coverage | Verification Level | Key Untested Areas |
|---|---:|---|---|
| `core/models.py` | 99% | Local unit | `FileChange.changes` |
| `core/config.py` | 97% | Local unit | `load_config` missing file, malformed YAML |
| `core/logging.py` | 97% | Local unit | exception formatting branch |
| `core/policy.py` | 91% | Local unit | missing `head_sha`, rate limit, CI required fallback |
| `core/pr_state.py` | 94% | Local unit | illegal transition error |
| `core/rate_limit.py` | 93% | Local unit | `limit <= 0`, post-increment overflow |
| `core/ids.py` | 93% | Local unit | timestamp out of range, `new_correlation_id` |
| `core/normalise.py` | 79% | Local unit | URL-encoded blobs, long image alt text, NFKC |
| `core/ddb.py` | 52% | In-memory only | **Entire `BotoDynamoDBStore` (0%)** |
| `core/registry.py` | 45% | Local unit | `register`, `resolve`, `list_stage`, `discover_entry_points` |
| `core/s3.py` | 40% | In-memory only | **Entire `BotoS3Store` (0%)** |
| `core/bedrock.py` | 39% | Helper-only | **Entire `BotoBedrockClient` (0%)** |
| `core/github_client.py` | 31% | **Not tested** | **JWT signing, installation token, ALL REST methods (0%)** |
| `agent/graph.py` | 55% | Local fallback | LangGraph `StateGraph` path (not installed locally) |
| `agent/nodes/workflow_nodes.py` | 85% | Mocked Bedrock | Error/exception branches, `summarise_pr`/`flag_risks` without Bedrock |
| `plugins/guards/heuristics.py` | 100% | Local unit/security | — |
| `plugins/guards/pipeline.py` | 95% | Local unit/security | `known` tier thresholds |
| `plugins/guards/ml_classifier.py` | 42% | Local unit | Chunking & scoring predictor path |
| `plugins/guards/bedrock_guardrails.py` | **0%** | **Untested** | Entire file |
| `plugins/output_guards/comment_filter.py` | 89% | Local security | Empty comment, max length, footer helper |
| `plugins/output_guards/action_validator.py` | 44% | Local integration | `blocked`, `suspicious`, `merge`, `revert` branches |
| `plugins/verifiers/ci_status.py` | **0%** | **Untested** | Entire file |
| `plugins/classifiers/rule_based.py` | 84% | Local unit | `breaking`, `medium`, `previous_filename` rename |
| `functions/webhook_intake/handler.py` | 77% | In-memory | `BotoSQSFifoQueue`, missing headers, unsupported events |
| `functions/session_control/handler.py` | 64% | In-memory | `/veto`, `/approve`, `/release`, `/holiday status` |
| `functions/event_processor/handler.py` | 60% | In-memory | PR webhook path, `log_activity` incident/session helpers |
| `functions/action_executor/handler.py` | 65% | In-memory | Incident halt, output guard denial, rate limit denial |
| `functions/merge_executor/handler.py` | 72% | Local unit | Inactive session, vetoed, SHA mismatch, `merge_pull_request` |
| `functions/digest/handler.py` | 95% | In-memory | Empty events case |
| `functions/incident_manager/handler.py` | **0%** | **Untested** | Entire file |
| `functions/timer_handler/handler.py` | **0%** | **Untested** | Entire file |

## 3. Critical Missing Tests
1. **Hypothesis property-based tests** for `core/policy.py` (promised in README §10 & §17).
2. **`GitHubRESTClient` tests** using `httpx.MockTransport` (including pagination for `get_pr_files` once fixed, JWT RS256 signing, `mint_installation_token`).
3. **Slash commands:** `/veto`, `/approve`, `/release`, `/holiday status`, and permission API error fail-closed path.
4. **`ActionValidatorGuard`:** all `blocked`, `suspicious`, `merge` (missing/stale SHA), and `revert` denial paths.
5. **`incident_manager`, `timer_handler`, `ci_status`, `bedrock_guardrails`:** currently 0% coverage.
6. **LocalStack integration tests:** real SQS FIFO, DynamoDB, S3, and Secrets Manager calls.
7. **Live GitHub test repository E2E tests:** none executed.
