-- RepoPilot PostgreSQL Schema (free-deployment branch)
-- Preserves DynamoDBStore single-table semantics (M1-M4) and adds a durable FIFO job queue.

CREATE TABLE IF NOT EXISTS schema_migrations (
    version    text PRIMARY KEY,
    applied_at timestamptz NOT NULL DEFAULT NOW()
);

-- Single-table-compatible item store mirroring DynamoDBStore contract.
-- COLLATE "C" guarantees DynamoDB/Python UTF-8 byte ordering (critical for ULID VERDICT# keys).
CREATE TABLE IF NOT EXISTS kv_items (
    pk         text COLLATE "C" NOT NULL,
    sk         text COLLATE "C" NOT NULL,
    data       jsonb NOT NULL,
    expires_at timestamptz NULL,
    PRIMARY KEY (pk, sk)
);

CREATE INDEX IF NOT EXISTS idx_kv_items_expires
    ON kv_items (expires_at)
    WHERE expires_at IS NOT NULL;

-- Atomic hourly rate-limit counters with TTL reset semantics.
CREATE TABLE IF NOT EXISTS counters (
    pk         text COLLATE "C" NOT NULL,
    sk         text COLLATE "C" NOT NULL,
    count      bigint NOT NULL,
    expires_at timestamptz NOT NULL,
    PRIMARY KEY (pk, sk)
);

CREATE INDEX IF NOT EXISTS idx_counters_expires
    ON counters (expires_at);

-- Durable FIFO job queue replacing SQS FIFO + EventsDLQ.
-- Head-of-line ordering is enforced per group_key both in claim SQL and via partial unique index.
CREATE TABLE IF NOT EXISTS jobs (
    id           bigserial PRIMARY KEY,
    dedup_key    text NOT NULL UNIQUE,
    group_key    text NOT NULL,
    payload      jsonb NOT NULL,
    status       text NOT NULL CHECK (status IN ('pending', 'running', 'done', 'dead')),
    attempts     int NOT NULL DEFAULT 0,
    max_attempts int NOT NULL DEFAULT 5,
    run_after    timestamptz NOT NULL DEFAULT NOW(),
    lease_until  timestamptz NULL,
    locked_by    text NULL,
    last_error   text NULL,
    created_at   timestamptz NOT NULL DEFAULT NOW(),
    updated_at   timestamptz NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_jobs_group_pending
    ON jobs (group_key, id)
    WHERE status IN ('pending', 'running');

CREATE INDEX IF NOT EXISTS idx_jobs_running_lease
    ON jobs (lease_until)
    WHERE status = 'running';

-- Database-level invariant: at most one running job per FIFO group_key.
CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_one_running_per_group
    ON jobs (group_key)
    WHERE status = 'running';

INSERT INTO schema_migrations (version)
VALUES ('0001_initial_free_deployment')
ON CONFLICT (version) DO NOTHING;

-- Dashboard authentication sessions and one-time OAuth CSRF state tokens (0002_dashboard_auth).
CREATE TABLE IF NOT EXISTS oauth_states (
    state          text PRIMARY KEY,
    redirect_after text NOT NULL DEFAULT '/',
    expires_at     timestamptz NOT NULL,
    created_at     timestamptz NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_oauth_states_expires
    ON oauth_states (expires_at);

CREATE TABLE IF NOT EXISTS dashboard_sessions (
    session_id          text PRIMARY KEY,
    github_user_id      bigint NOT NULL,
    github_login        text NOT NULL,
    avatar_url          text NOT NULL DEFAULT '',
    csrf_token          text NOT NULL,
    repo_permissions    jsonb NOT NULL DEFAULT '{}'::jsonb,
    expires_at          timestamptz NOT NULL,
    created_at          timestamptz NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_dashboard_sessions_expires
    ON dashboard_sessions (expires_at);

CREATE INDEX IF NOT EXISTS idx_dashboard_sessions_user
    ON dashboard_sessions (github_user_id);

INSERT INTO schema_migrations (version)
VALUES ('0002_dashboard_auth')
ON CONFLICT (version) DO NOTHING;

-- Operational automation milestone (0003_operational_automation).
-- Encrypted GitHub App user-to-server tokens (never plaintext).
ALTER TABLE dashboard_sessions
    ADD COLUMN IF NOT EXISTS github_access_token_enc text NOT NULL DEFAULT '';
ALTER TABLE dashboard_sessions
    ADD COLUMN IF NOT EXISTS github_refresh_token_enc text NOT NULL DEFAULT '';
ALTER TABLE dashboard_sessions
    ADD COLUMN IF NOT EXISTS token_expires_at timestamptz NULL;
ALTER TABLE dashboard_sessions
    ADD COLUMN IF NOT EXISTS refresh_token_expires_at timestamptz NULL;

CREATE TABLE IF NOT EXISTS notification_preferences (
    repo_id                  text PRIMARY KEY,
    digest_issue_enabled     boolean NOT NULL DEFAULT false,
    digest_webhook_enabled   boolean NOT NULL DEFAULT true,
    incident_webhook_enabled boolean NOT NULL DEFAULT true,
    approval_webhook_enabled boolean NOT NULL DEFAULT true,
    updated_by               text NOT NULL DEFAULT '',
    updated_at               timestamptz NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS notification_deliveries (
    id          bigserial PRIMARY KEY,
    repo_id     text NOT NULL,
    channel     text NOT NULL,
    event_kind  text NOT NULL,
    dedup_key   text NOT NULL UNIQUE,
    target      text NOT NULL DEFAULT '',
    status      text NOT NULL CHECK (status IN ('pending', 'sent', 'failed')),
    attempts    int NOT NULL DEFAULT 1,
    last_error  text NULL,
    created_at  timestamptz NOT NULL DEFAULT NOW(),
    updated_at  timestamptz NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_notification_deliveries_repo_created
    ON notification_deliveries (repo_id, created_at DESC, id DESC);

CREATE TABLE IF NOT EXISTS scheduler_runs (
    id          bigserial PRIMARY KEY,
    task_name   text NOT NULL,
    status      text NOT NULL CHECK (status IN ('running', 'ok', 'failed')),
    started_at  timestamptz NOT NULL DEFAULT NOW(),
    finished_at timestamptz NULL,
    summary     jsonb NOT NULL DEFAULT '{}'::jsonb,
    error       text NULL
);

CREATE INDEX IF NOT EXISTS idx_scheduler_runs_started
    ON scheduler_runs (started_at DESC, id DESC);

CREATE INDEX IF NOT EXISTS idx_jobs_group_status_created
    ON jobs (group_key, status, created_at DESC);

INSERT INTO schema_migrations (version)
VALUES ('0003_operational_automation')
ON CONFLICT (version) DO NOTHING;
