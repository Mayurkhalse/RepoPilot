# Lambda Dependency Packaging Remediation

**Date:** 2026-12-20  
**Related Audit:** `docs/audit/LAMBDA_DEPENDENCY_PACKAGING_AUDIT.md`  
**Scope:** Root `requirements.txt` and `.samignore` only. No IAM, application, or deployment changes.

---

## 1. Original Packaging Failures

1. **Missing dependencies:** No `requirements.txt` existed at repo root, so `sam build` skipped dependency installation (`requirements.txt file not found. Continuing the build without dependencies.`).
2. **Oversized polluted artifacts:** All 9 Lambda build folders contained **`557.80 MB` unzipped** (`556.99 MB` from `frontend/`), exceeding AWS Lambda's 250 MB hard limit and leaking `docs/`, `tests/`, `.github/`, caches, and audit reports.

## 2. Changes Implemented

1. **`requirements.txt`** (bounded MVP runtime dependencies matching `pyproject.toml`, Python 3.12 / Linux `x86_64`):
   - `pydantic>=2.6,<3.0`
   - `pydantic-settings>=2.2,<3.0`
   - `PyYAML>=6.0,<7.0`
   - `httpx>=0.27,<1.0`
   - `cryptography>=42.0,<47.0`
   - `tenacity>=8.2,<10.0`
   - `langgraph>=1.0.10,<2.0`
   - Omits dev, ML (`onnxruntime`, `transformers`, `numpy`), and unused `langchain-aws`; `boto3` is provided by the AWS Lambda `python3.12` runtime.
2. **`.samignore`** (excludes non-runtime files from every Lambda package):
   - Excludes `frontend/`, `docs/`, `tests/`, `infra/`, `scripts/`, `.git/`, `.github/`, `.aws-sam/`, `.venv/`, caches, `*.md`, `*.pem`, `*.key`, `.env*`, `samconfig.toml`, `Makefile`, `pyproject.toml`, and `holiday-mode.example.yml`.

## 3. Local Verification Executed

- `ruff check core agent plugins functions scripts tests` — **PASS**
- `ruff format --check core agent plugins functions scripts tests` — **PASS** (86 files)
- `mypy core agent plugins functions` — **PASS** (64 source files)
- `python scripts/validate_infra.py` — **PASS**
- `pytest tests/unit/test_validate_infra.py tests/integration/test_p0_execution_foundation.py -v` — **15 passed in 1.50s**

## 4. Remaining Verification Required (in terminal with SAM CLI `1.175.0`)

`sam` CLI is not available in this agent shell, so `sam build -t infra/template.yaml --use-container` was **NOT** rerun here. Run in your terminal with Docker running:

```powershell
Remove-Item -Recurse -Force .aws-sam -ErrorAction SilentlyContinue
sam build -t infra/template.yaml --use-container
```

Then verify each of the 9 `.aws-sam/build/<Fn>/` directories is well below **250 MB**, contains `pydantic`, `pydantic_settings`, `yaml`, `httpx`, `cryptography`, `langgraph`, `core/`, `agent/`, `plugins/`, `functions/`, and does **not** contain `frontend/`, `docs/`, `tests/`, `.env`, or `*.pem`.

## 5. Final Decision

**BLOCKED — CONTAINER REBUILD VERIFICATION PENDING** (`requirements.txt` and `.samignore` are in place and all local checks pass, pending execution of `sam build -t infra/template.yaml --use-container` in your terminal to confirm final artifact sizes and Linux `x86_64` wheels).
