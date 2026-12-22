# RepoPilot — Render & GitHub OAuth Exact Configuration Guide

Generated from direct read-only inspection of `app/settings.py`, `app/api.py`, `app/auth.py`, `app/main.py`, `core/token_crypto.py`, and `frontend/src/lib/api/client.ts`. No secret values are printed or modified.

---

## 1. Exact OAuth & Session Flow in Code

| Step | Route / File | Behavior |
|---|---|---|
| Frontend login link | `frontend/src/lib/api/client.ts:98` | Navigates to `${NEXT_PUBLIC_API_URL}/api/auth/login?next=${encodeURIComponent(nextPath)}` |
| Login start | `GET /api/auth/login` (`app/api.py:245-261`) | Requires **both** `GITHUB_OAUTH_CLIENT_ID` and `GITHUB_OAUTH_CLIENT_SECRET` (else `503 github_oauth_not_configured`). Stores single-use CSPRNG `state` (600s TTL), redirects `302` to GitHub authorize URL (`include_scope=not GITHUB_APP_USER_AUTH_ENABLED`; default OAuth scope `read:user`). |
| Callback | `GET /api/auth/callback` (`app/api.py:264-346`) | Consumes `state` (one-time DB delete, `403` on invalid/expired). Exchanges `code` using `exchange_github_app_user_code()` if `GITHUB_APP_USER_AUTH_ENABLED=true`, else `exchange_github_oauth_code()`. Encrypts user access/refresh tokens via `TokenCipher` (`MultiFernet`). Saves session in `dashboard_sessions`. Redirects to `${DASHBOARD_ORIGIN}${safe_next_path}` and sets `HttpOnly` cookie `repopilot_session`. |
| Session check | `GET /api/auth/me` (`frontend/src/lib/api/client.ts:108`) | Reads `repopilot_session` cookie; returns `user.csrfToken` (stored in memory and sent as `X-CSRF-Token` on mutations). |
| Logout | `POST /api/auth/logout` (`app/api.py:349-363`) | Requires valid session + `X-CSRF-Token`; deletes DB session and clears `repopilot_session` with matching `path`, `httponly`, `secure`, `samesite`. |

---

## 2. Exact Environment Variables Read by the Application

| Variable | Status | Used By | Notes |
|---|---|---|---|
| `GITHUB_OAUTH_CLIENT_ID` | **Required for dashboard login** | `app/api.py:248,256,267,281,292,299` | **Yes — actively used** for both ordinary OAuth AND GitHub App user-to-server flow. |
| `GITHUB_OAUTH_CLIENT_SECRET` | **Required for dashboard login** | `app/api.py:248,267,282,293,300` | **Yes — actively used** for both flows. |
| `GITHUB_OAUTH_REDIRECT_URI` | **Required in production** | `app/api.py:95-102` | If unset while `APP_ENV=production`, returns `503 oauth_redirect_uri_not_configured`. |
| `DASHBOARD_ORIGIN` | **Required for Vercel frontend** | `app/main.py:143-150`, `app/api.py:334`, `app/auth.py` | Controls CORS `allow_origins`, Origin check, and post-login redirect base. |
| `COOKIE_SECURE` | Recommended `true` | `app/api.py:89-91` | Automatically forced `true` when `APP_ENV=production` OR `COOKIE_SAMESITE=none`. |
| `COOKIE_SAMESITE` | **Required `none` for cross-site** | `app/api.py:83-92` | Defaults to `lax`, which **blocks** cross-origin cookies between Vercel and Render. Must be `none` in production. |
| `DASHBOARD_SESSION_TTL_SECONDS` | Optional (default `86400`) | `app/settings.py:52-54` | Minimum `300` seconds. |
| `AUTH_PERMISSION_CACHE_TTL_SECONDS` | Optional (default `300`) | `app/settings.py:57-59` | Minimum `0`. |
| `GITHUB_APP_USER_AUTH_ENABLED` | Optional (default `false`) | `app/settings.py:60`, `app/api.py:254,276,290` | When `true`, uses GitHub App user-to-server flow (omits `scope=read:user`, supports private repos & token refresh). |
| `TOKEN_ENCRYPTION_KEY` | **Conditionally required** | `app/settings.py:98-99`, `app/api.py:311-313`, `core/token_crypto.py` | **Required** at startup AND callback when `GITHUB_APP_USER_AUTH_ENABLED=true` (else startup fails / `503 token_encryption_not_configured`). Optional when `false`. |
| `NOTIFICATION_WEBHOOK_URL` | Optional (default `""`) | `app/settings.py:62`, `core/notifications.py` | HTTPS URL only; empty safely skips delivery. |
| `MERGE_EXECUTOR_ENABLED` | Optional (default `false`) | `app/settings.py:80` | **Keep `false`.** When `false`, `POST .../execute` fails closed `403 merge_executor_disabled` and zero GitHub writes occur. |
| `SANDBOX_EXECUTION_ENABLED` | Optional (default `false`) | `app/settings.py:78` | **Keep `false`.** When `false`, non-syntax sandbox checks fail closed `403 sandbox_execution_disabled`. |

---

## 3. Exact Production URLs

- **GitHub OAuth / App Callback URL (`GITHUB_OAUTH_REDIRECT_URI`):**
  `https://repopilot-mff0.onrender.com/api/auth/callback`
  *(Must match the Callback URL registered in GitHub exactly.)*
- **`DASHBOARD_ORIGIN`:**
  Your exact Vercel frontend origin with **no trailing slash**, e.g. `https://<your-project>.vercel.app`.
- **Frontend Vercel build-time env vars (set in Vercel, NOT Render):**
  - `NEXT_PUBLIC_DATA_MODE=live`
  - `NEXT_PUBLIC_API_URL=https://repopilot-mff0.onrender.com`

---

## 4. Ordinary OAuth vs. GitHub App User Auth (Do You Need Both?)

**No — you only configure one pair of `GITHUB_OAUTH_CLIENT_ID` / `GITHUB_OAUTH_CLIENT_SECRET`.**

- **Recommended (single GitHub App, supports private repos):**
  1. Set `GITHUB_APP_USER_AUTH_ENABLED=true` and `TOKEN_ENCRYPTION_KEY`.
  2. Set `GITHUB_OAUTH_CLIENT_ID` and `GITHUB_OAUTH_CLIENT_SECRET` to your **existing RepoPilot GitHub App's** Client ID and Client Secret.
  3. Add `https://repopilot-mff0.onrender.com/api/auth/callback` to the GitHub App's **Callback URL** list.
  4. Code uses `exchange_github_app_user_code()` (no `scope=read:user` param) and encrypts access + refresh tokens via `MultiFernet`.
- **Alternative (plain OAuth App, public-only / no encrypted refresh tokens):**
  1. Leave `GITHUB_APP_USER_AUTH_ENABLED=false`.
  2. Set `GITHUB_OAUTH_CLIENT_ID` / `GITHUB_OAUTH_CLIENT_SECRET` from a GitHub OAuth App.

---

## 5. `TOKEN_ENCRYPTION_KEY` Format & Safe Generation

- **Format:** Standard Fernet URL-safe base64 32-byte key (44 ASCII chars). Supports zero-downtime `MultiFernet` rotation via comma-separated list: `<current_key>,<previous_key_1>` (`core/token_crypto.py:4-6`).
- **Safe generation (run locally, do NOT commit or print in chat):**
  ```powershell
  .\.venv\Scripts\python.exe -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
  ```
- **Warning:** Never replace an existing production key without keeping the previous key after a comma, or existing persisted tokens will fail decryption.

---

## 6. Missing from Your Current Render Variable List

Your current Render env var list already includes all 21 core backend variables (`APP_ENV`, `DATABASE_URL`, `AWS_*`, `OBJECT_STORAGE_BUCKET_NAME`, `GEMINI_*`, `REPOPILOT_*`, `GITHUB_APP_PRIVATE_KEY`, `GITHUB_WEBHOOK_SECRET`, `INTERNAL_TICK_SECRET`, `LOG_LEVEL`, `DB_POOL_*`, `WORKER_ENABLED`).

**Add these to Render:**
- `GITHUB_OAUTH_CLIENT_ID` *(required for login)*
- `GITHUB_OAUTH_CLIENT_SECRET` *(required for login)*
- `GITHUB_OAUTH_REDIRECT_URI=https://repopilot-mff0.onrender.com/api/auth/callback` *(required in production)*
- `DASHBOARD_ORIGIN=https://<your-vercel-domain>` *(required for CORS & redirect)*
- `COOKIE_SECURE=true` *(recommended explicit)*
- `COOKIE_SAMESITE=none` *(required for cross-origin Vercel ↔ Render cookies)*
- `GITHUB_APP_USER_AUTH_ENABLED=true` *(recommended for private repos)*
- `TOKEN_ENCRYPTION_KEY=<fernet-key>` *(required when `GITHUB_APP_USER_AUTH_ENABLED=true`)*
- `MERGE_EXECUTOR_ENABLED=false` *(recommended explicit safety default)*
- `SANDBOX_EXECUTION_ENABLED=false` *(recommended explicit safety default)*
- `NOTIFICATION_WEBHOOK_URL` *(optional, HTTPS only)*
