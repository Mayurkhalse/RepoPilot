# RepoPilot — CI/CD Testing & Quality Gates

## Workflows

### 1. `.github/workflows/ci.yml`
Triggered on `pull_request` (`main`), `push` (`main`), and `workflow_dispatch`.
- **`code-quality`:** `ruff check` and `ruff format --check` across `core`, `agent`, `plugins`, `functions`, `scripts`, and `tests`.
- **`type-check`:** `mypy core agent plugins functions`.
- **`unit-tests`:** Python `3.11` & `3.12` matrix running `pytest` with coverage XML output, artifact upload (`coverage-xml`), and `--cov-fail-under=75`.
- **`integration-tests`:** `pytest tests/integration -m "integration and not live and not aws"`.
- **`security-tests`:** `pytest tests/security -m "security and not live and not aws"`.
- **`config-schema`:** Validates `holiday-mode.example.yml` via `core.config.load_config`.
- **`infra-validation`:** Runs `scripts/validate_infra.py` (verifies Lambda `Handler` callability, `REPOPILOT_*` env vars, and zero wildcard IAM actions) and `sam validate --lint -t infra/template.yaml`.
- **`ci-gate`:** Required final aggregator job that fails if any upstream job fails or is cancelled.

### 2. `.github/workflows/security.yml`
Triggered on `pull_request` (`main`), `push` (`main`), weekly schedule (`0 6 * * 1`), and `workflow_dispatch`.
- **`dependency-audit`:** `pip-audit --strict`.
- **`secret-scan`:** `gitleaks/gitleaks-action@v2` over full history.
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
