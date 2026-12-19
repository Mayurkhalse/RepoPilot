# RepoPilot — CI/CD Testing & Quality Gates

## Workflows (Option A — Separate Workflows + Branch Protection)

`ci.yml` and `security.yml` remain independent so scheduled weekly security scans do not require running the full test matrix. Configure **GitHub branch protection on `main`** to require all of these status checks:
- From `ci.yml`: **`ci-gate`** (which strictly requires every upstream job to have result `=== "success"`, rejecting `failure`, `cancelled`, and `skipped`)
- From `security.yml`: **`dependency-audit`**, **`secret-scan`**, **`static-security-lint`**

### 1. `.github/workflows/ci.yml`
Triggered on `pull_request` (`main`), `push` (`main`), and `workflow_dispatch`.
- **`code-quality`:** `ruff check` and `ruff format --check` across `core`, `agent`, `plugins`, `functions`, `scripts`, and `tests`.
- **`type-check`:** `mypy core agent plugins functions`.
- **`unit-tests`:** Python `3.11` & `3.12` matrix running `pytest tests/unit -m "not live and not aws"` (uploads `.coverage.unit` on 3.12).
- **`integration-tests`:** `pytest tests/integration -m "not live and not aws"` (uploads `.coverage.integration`).
- **`security-tests`:** `pytest tests/security -m "not live and not aws"` (uploads `.coverage.security`).
- **`coverage-report`:** Combines `.coverage.unit`, `.coverage.integration`, and `.coverage.security`, enforces `--fail-under=75`, and uploads `coverage.xml`.
- **`config-schema`:** Validates `holiday-mode.example.yml` via `core.config.load_config`.
- **`infra-validation`:** Runs `scripts/validate_infra.py` (verifies Lambda `Handler` callability, `REPOPILOT_*` env vars, and zero wildcard IAM actions) and `sam validate --lint -t infra/template.yaml`.
- **`ci-gate`:** Required aggregator job (`if: always()`) that fails if **any** upstream job is not strictly `success`.

### 2. `.github/workflows/security.yml`
Triggered on `pull_request` (`main`), `push` (`main`), weekly schedule (`0 6 * * 1`), and `workflow_dispatch`.
- **`dependency-audit`:** `python scripts/audit_deps.py` (wraps `pip-audit --skip-editable --format json` with review-dated package+version exceptions for upstream-unfixed `orjson 3.13.0` advisories).
- **`secret-scan`:** SHA-pinned `gitleaks/gitleaks-action` over full history.
- **`static-security-lint`:** `ruff check --select S`.

## Pytest Markers

Defined in `pyproject.toml`:
- `unit` — fast isolated unit tests
- `integration` — cross-component tests with controlled doubles
- `security` — security boundary, auth, guardrail, and Hypothesis property tests
- `slow` — slower checks
- `aws` — requires AWS/LocalStack (excluded by default in CI)
- `live` — requires live GitHub App / Bedrock credentials (excluded by default in CI)

## Local CI Commands (`.venv`)

```powershell
.\.venv\Scripts\ruff.exe check core agent plugins functions scripts tests
.\.venv\Scripts\ruff.exe format --check core agent plugins functions scripts tests
.\.venv\Scripts\mypy.exe core agent plugins functions
.\.venv\Scripts\python.exe scripts/validate_infra.py
.\.venv\Scripts\python.exe -m pytest tests/unit tests/security tests/integration --cov=core --cov=agent --cov=plugins --cov=functions --cov-report=term-missing --cov-fail-under=75 -v
```
