# RepoPilot — Testing Guide

This guide documents RepoPilot's reusable test modes on the `free-deployment` branch. All commands assume the project virtual environment (`.\.venv\Scripts\python.exe`).

## 1. Test Modes

| Mode | Command | Touches Production? | Credentials Needed |
|---|---|---|---|
| **Local Regression (CI default)** | `.\.venv\Scripts\python.exe -m pytest -q` | No | None |
| **Security Regression (M1–M4 + Guardrails)** | `.\.venv\Scripts\python.exe -m pytest tests/security/ -v` | No | None |
| **E2E Local Suite (Phase A + Webhooks)** | `.\.venv\Scripts\python.exe -m pytest tests/e2e/ -v` | No | None (`live` excluded by default) |
| **Backend Integration (Adapters)** | `.\.venv\Scripts\python.exe -m pytest tests/unit/test_free_deployment_adapters.py tests/integration/test_backend_integration.py -v` | No | None |
| **Production Smoke (Read-only opt-in)** | `.\.venv\Scripts\python.exe -m pytest -m live tests/e2e/test_production_smoke.py -v` | Read-only `/healthz` only | None (override URL with `REPOPILOT_PROD_URL`) |

## 2. Static Analysis & Formatting

```powershell
.\.venv\Scripts\ruff.exe check core agent plugins functions scripts tests app
.\.venv\Scripts\ruff.exe format --check core agent plugins functions scripts tests app
.\.venv\Scripts\mypy.exe core agent plugins functions scripts app
```

## 3. Environment Variables (Names Only)

- **Required in production:** `DATABASE_URL`, `AWS_ENDPOINT_URL_S3`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_REGION`, `OBJECT_STORAGE_BUCKET_NAME`, `REPOPILOT_LLM_PROVIDER`, `GEMINI_API_KEY`, `GEMINI_CHAT_MODEL`, `GEMINI_EMBEDDING_MODEL`, `REPOPILOT_GITHUB_APP_ID`, `GITHUB_APP_PRIVATE_KEY`, `GITHUB_WEBHOOK_SECRET`, `INTERNAL_TICK_SECRET`.
- **Optional (recommended for self-bot loop prevention):** `REPOPILOT_BOT_LOGIN` (e.g., `repopilotdev-rbac[bot]`).
- **Optional for smoke test:** `REPOPILOT_PROD_URL` (defaults to `https://repopilot-mff0.onrender.com`).

## 4. Safety Rules for Production E2E

- Use `Mayurkhalse/repopilot-test` exclusively.
- Never merge test PRs or enable `MergeExecutor`.
- Always deactivate campaign holiday sessions with `/holiday off` when finished.
- Never pass secrets on the command line or print `.env` values.
