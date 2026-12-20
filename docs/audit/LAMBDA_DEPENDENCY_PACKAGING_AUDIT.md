# RepoPilot — Lambda Dependency Packaging Audit

**Audit Type:** Read-only SAM build & dependency packaging inspection  
**Date:** 2026-12-20  
**Build Inspected:** `.aws-sam/build/` (SAM CLI `1.175.0`, `python3.12`, `x86_64`)  
**Rule compliance:** Zero files modified; no deployment or AWS resource operations performed.

---

## Final Decision

**BLOCKED — DEPENDENCY PACKAGING FIX REQUIRED**

Two critical blockers were found in `.aws-sam/build/`:
1. **Zero third-party Python dependencies were packaged.** Every Lambda will crash on cold start with `ModuleNotFoundError` (e.g., `pydantic`, `pydantic_settings`, `yaml`, `httpx`, `cryptography`, `langgraph`).
2. **Each of the 9 Lambda packages is `557.80 MB` unzipped** (`556.99 MB` from `frontend/` alone), exceeding AWS Lambda's hard **250 MB unzipped deployment limit**, and leaking `docs/`, `tests/`, `.github/`, `.hypothesis/`, `.ruff_cache/`, `infra/`, `scripts/`, and audit reports into every artifact.

---

## 1. Current Packaging Architecture

- All 9 functions in `infra/template.yaml` specify:
  - `CodeUri: ../`
  - `Runtime: python3.12`
  - `Architectures: [x86_64]`
  - No `Layers`, no `Metadata`, and no `BuildMethod`.
- **Dependency manifests present:** `pyproject.toml` only. **No `requirements.txt`**, **no `uv.lock`**, **no `.samignore`**.
- Because SAM's default Python builder only installs from `requirements.txt` (in `CodeUri`), `sam build` emitted:
  > `requirements.txt file not found. Continuing the build without dependencies.`
  and copied the entire repository root verbatim into all 9 `.aws-sam/build/<Fn>/` directories.

---

## 2. Actual Third-Party Import Scan

Scanned across all `.py` files in `core/`, `agent/`, `plugins/`, and `functions/` (excluding stdlib):

- **`core/`:** `boto3`, `cryptography`, `httpx`, `pydantic`, `pydantic_settings`, `yaml` (`PyYAML`)
- **`agent/`:** `langgraph`
- **`plugins/`:** *(none — stdlib + internal `core` only)*
- **`functions/`:** `boto3`

> Note: `boto3` is pre-installed in the AWS Lambda `python3.12` runtime environment, though pinning/including compatible versions or relying on the runtime SDK should be an explicit choice. All other packages (`pydantic`, `pydantic-settings`, `PyYAML`, `httpx`, `cryptography`, `langgraph`) are **missing** from the Lambda runtime and from `.aws-sam/build/`.

---

## 3. Function-to-Dependency Mapping

All 9 Lambdas share `CodeUri: ../` and import from `core/` (so all require the core dependencies below):

| Lambda Function | Core Deps (`pydantic`, `pydantic-settings`, `PyYAML`, `httpx`, `cryptography`) | `langgraph` | `boto3` (in Lambda runtime) |
| --- | --- | --- | --- |
| `WebhookIntakeFn` | Required | Transitive? No (avoid importing `agent`) | Yes |
| `EventProcessorFn` | Required | Transitive via `orchestrator.py` → `agent` | Yes |
| `AgentRunnerFn` | Required | **Required** | Yes |
| `ActionExecutorFn` | Required | No | Yes |
| `SessionControlFn` | Required | No | Yes |
| `MergeExecutorFn` | Required | No | Yes |
| `TimerHandlerFn` | Required | No | Optional |
| `DigestFn` | Required | No | Yes |
| `IncidentManagerFn` | Required | No | Yes |

*(Optional deps in `pyproject.toml` — `onnxruntime`, `transformers`, `numpy`, and `dev` tools — are NOT required for the MVP Lambda runtime.)*

---

## 4. Artifact Pollution & Size Risks

Measured in `.aws-sam/build/WebhookIntakeFn/` (representative of all 9 duplicated packages):

- **`frontend/`: `556.99 MB`** (`node_modules/`, `.next/`, etc.) — **exceeds 250 MB Lambda limit by >2×**
- **`docs/`: `0.18 MB`** (includes security audit reports)
- **`tests/`: `0.17 MB`**
- **`functions/`: `0.11 MB`**
- **Other unwanted files:** `.github/`, `.hypothesis/`, `.ruff_cache/`, `infra/`, `scripts/`, `AUTH_AUTHZ_SECURITY_AUDIT.md`, `AWS_DEPLOYMENT_READINESS.md`, `CHANGELOG.md`, `README.md`, `Makefile`, `pyproject.toml`, `samconfig.toml`, `holiday-mode.example.yml`.
- **Total per Lambda:** **`557.80 MB`** (× 9 functions = ~5.0 GB copied locally during `sam build`).

---

## 5. Recommended Remediation (Smallest Maintainable Fix)

Use a **single root `requirements.txt`** + a **root `.samignore`** (keeps existing `CodeUri: ../` layout and `pyproject.toml` version ranges without refactoring into 9 separate build folders):

1. **Create `requirements.txt`** at repository root with only the required MVP runtime dependencies matching `pyproject.toml` (compatible with Python 3.12 / Linux `x86_64`):
   ```text
   pydantic>=2.6,<3.0
   pydantic-settings>=2.2,<3.0
   PyYAML>=6.0,<7.0
   httpx>=0.27,<1.0
   cryptography>=42.0
   tenacity>=8.2,<10.0
   langgraph>=1.0.10,<2.0
   ```
   *(Omits `dev`, `onnxruntime`, `transformers`, `numpy`, and `langchain-aws` which is not imported in active code; `boto3` is provided by the Lambda `python3.12` runtime.)*
2. **Create `.samignore`** at repository root to exclude everything except `core/`, `agent/`, `plugins/`, `functions/`, and `requirements.txt` (explicitly excluding `frontend/`, `docs/`, `tests/`, `.github/`, `.hypothesis/`, `.mypy_cache/`, `.pytest_cache/`, `.ruff_cache/`, `.venv/`, `infra/`, `scripts/`, `.aws-sam/`, `.git/`, `*.md`, `samconfig.toml`, `Makefile`, `holiday-mode.example.yml`).
3. **Build with container for native wheels (`cryptography`):**
   On Windows, `cryptography` contains compiled native binaries — run:
   ```powershell
   sam build -t infra/template.yaml --use-container
   ```
   so Linux `x86_64` `manylinux` wheels compatible with AWS Lambda `python3.12` are installed (not Windows `.pyd` files!).

---

## 6. Exact Files That Would Need Changes

1. `requirements.txt` *(new file)*
2. `.samignore` *(new file)*
3. *(Optional, no code change required now)* Consider moving `langgraph` into a shared Lambda Layer later only if package sizes or cold starts become noticeable.
