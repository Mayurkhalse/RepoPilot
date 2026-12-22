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
| `POST` | `/api/repos/{repo_id}/incidents` | Repo Write (escalate) / Admin (clear/lower) + CSRF | Set/clear incident level (`0–3`) with actor, reason & optional webhook alert |
| `GET` | `/api/repos/{repo_id}/approvals` | Repo Read | Paginated open PR approval requests with SHA, CI, verdict, approvals, veto state |
| `GET` | `/api/repos/{repo_id}/jobs` | Repo Read | Paginated repo-scoped durable PG job/DLQ history & queue stats |
| `GET` | `/api/repos/{repo_id}/notifications` | Repo Read | Paginated notification delivery history & `webhookConfigured` status |
| `GET` | `/api/repos/{repo_id}/notifications/preferences` | Repo Read | Read persisted notification preferences for repository |
| `PUT` | `/api/repos/{repo_id}/notifications/preferences` | Repo Admin/Maintain + CSRF | Update persisted notification preferences |
| `GET` | `/api/repos/{repo_id}/scheduler/runs` | Repo Admin/Maintain | Recent `/internal/tick` execution history (`scope: "system"`) |
| `POST` | `/api/repos/{repo_id}/intelligence/scan` | Repo Write + CSRF | Run AST/import graph, architecture, docs & health scan |
| `GET` | `/api/repos/{repo_id}/intelligence/architecture` | Repo Read | Knowledge graph nodes/edges, cycles, coupling hotspots |
| `GET` | `/api/repos/{repo_id}/intelligence/docs` | Repo Read | Undocumented public symbols & source-grounded suggestions |
| `GET` | `/api/repos/{repo_id}/intelligence/health` | Repo Read | Formula-backed health metrics & snapshot history |
| `GET` | `/api/repos/{repo_id}/intelligence/contributors` | Repo Read | Neutral, non-ranking collaboration context |
| `GET` | `/api/repos/{repo_id}/intelligence/languages` | Repo Read | Detected languages, verification adapters & forge status |
| `GET`/`POST` | `/api/repos/{repo_id}/intelligence/sandbox-runs` | Read / Admin + CSRF | Isolated allowlisted sandbox verification runs & history |
| `GET`/`POST` | `/api/repos/{repo_id}/intelligence/generated-tests` | Read / Write + CSRF | Syntax-validated, non-destructive test proposals |
| `GET`/`POST` | `/api/repos/{repo_id}/intelligence/post-merge` | Read / Write + CSRF | Post-merge correlation & approval-gated revert proposals (`/evaluate`) |
| `GET`/`POST` | `/api/repos/{repo_id}/intelligence/feedback` | Read / Write + CSRF | Advisory-only maintainer feedback signals & aggregation |
