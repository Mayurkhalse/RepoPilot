# RepoPilot — API Reference (Dashboard REST API)

All `/api/*` routes (except `/api/auth/login` and `/api/auth/callback`) require a valid `HttpOnly` `repopilot_session` cookie. Every mutation (`POST`, `PUT`, `DELETE`) also requires the matching `X-CSRF-Token` header returned by `GET /api/auth/me`.

| Method | Path | Auth / Scope | Purpose |
|---|---|---|---|
| `GET` | `/healthz` | Public | Liveness, DB connectivity, worker status, env |
| `POST` | `/webhooks/github` | HMAC `X-Hub-Signature-256` | GitHub webhook intake & atomic durable enqueue |
| `POST` | `/internal/tick` | `Authorization: Bearer <INTERNAL_TICK_SECRET>` | Lease recovery & expired row purge |
| `GET` | `/api/auth/login` | Public | Start GitHub OAuth flow with DB-backed one-time `state` |
| `GET` | `/api/auth/callback` | One-time OAuth `state` | Exchange code, create server session, set `HttpOnly` cookie |
| `POST` | `/api/auth/logout` | User + CSRF | Delete session and clear cookie |
| `GET` | `/api/auth/me` | User | Return sanitized user profile + `csrfToken` (no OAuth token) |
| `GET` | `/api/repos` | User | List bound repositories accessible to the user |
| `GET` | `/api/repos/{repo_id}` | Repo Read | Repository summary |
| `GET` | `/api/repos/{repo_id}/status` | Repo Read | Worker, session, incident, breaker, queue health counts |
| `GET` | `/api/repos/{repo_id}/session` | Repo Read | Current holiday session & integration readiness flags |
| `POST` | `/api/repos/{repo_id}/session` | Repo Admin/Maintain + CSRF | Start/stop/status (idempotent, concurrent-safe, atomic digest claim on stop) |
| `GET` | `/api/repos/{repo_id}/activity` | Repo Read | Paginated `EVT#` activity log (`limit`, `offset`, `kind`) |
| `GET` | `/api/repos/{repo_id}/pull-requests` | Repo Read | Paginated normalized PR list (`limit`, `offset`, `total`) |
| `GET` | `/api/repos/{repo_id}/pull-requests/{pr_number}` | Repo Read | Detailed normalized PR view (`mergeExecutionEnabled: false`) |
| `POST` | `/api/repos/{repo_id}/prs/{pr_number}/approve` | Repo Write + CSRF | Validate PR/live SHA & persist `ACK#` (`approved_at` & `at`) |
| `POST` | `/api/repos/{repo_id}/prs/{pr_number}/veto` | Repo Write + CSRF | Verify PR, check `MERGE#LOCK`, veto `MERGEJOB#`, log activity |
| `GET` | `/api/repos/{repo_id}/issues` | Repo Read | Paginated normalized issue triage list (`limit`, `offset`, `total`) |
| `GET` | `/api/repos/{repo_id}/issues/{issue_number}` | Repo Read | Normalized issue detail |
| `GET` | `/api/repos/{repo_id}/quarantine` | Repo Read | Paginated normalized quarantined items (`limit`, `offset`, `total`) |
| `POST` | `/api/repos/{repo_id}/quarantine/{item_id}/decision` | Repo Admin (release) / Write (reject) + CSRF | Verify `QUARANTINED`, release (`requires_rescreen=true`) or reject, log activity |
| `GET` | `/api/repos/{repo_id}/policy` | Repo Read | Read validated `Config` (`POLICY#CURRENT` or snapshot) |
| `PUT` | `/api/repos/{repo_id}/policy` | Repo Admin/Maintain + CSRF | Validate with `core.config.Config`, sanitized `422` errors, persist & snapshot |
| `GET` | `/api/repos/{repo_id}/digests` | Repo Read | Paginated list of welcome-back digests (`limit`, `offset`, `total`) |
| `POST` | `/api/repos/{repo_id}/digests/{session_id}` | Repo Admin/Maintain + CSRF | Generate digest with atomic `if_not_exists` claim |
| `GET` | `/api/repos/{repo_id}/incidents` | Repo Read | Current active incident & paginated history (`limit`, `offset`, `total`) |
| `POST` | `/api/repos/{repo_id}/incidents` | Repo Write (escalate) / Admin (clear/lower) + CSRF | Set/clear incident level (`0–3`) with actor & reason |
