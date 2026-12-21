# Free-Tier Deployment Guide (Render + Neon PostgreSQL + Neon Object Storage + Gemini)

Branch: `free-deployment` (AWS SAM architecture remains preserved on `aws-deployment`).

## 1. Architecture Summary

- **Backend:** Single FastAPI service (`app/main.py`) hosted on Render free tier with an in-process durable worker (`app/worker.py`).
- **Database:** Neon PostgreSQL (`db/schema.sql`, `core/postgres_store.py`) implementing the `DynamoDBStore` protocol plus a durable FIFO `jobs` queue (`core/job_queue.py`).
- **Object Storage:** Neon Object Storage (S3-compatible) via `BotoS3Store.for_neon(...)` (`core/s3.py`).
- **LLM & Embeddings:** Google Gemini REST API (`core/gemini_client.py`) with independently configurable chat and embedding models.
- **Scheduling:** External cron / GitHub Actions calling `POST /internal/tick` with `Authorization: Bearer <INTERNAL_TICK_SECRET>`.
- **Frontend:** Existing Vercel deployment (`frontend/`) remains unchanged.

## 2. Database Setup (Neon PostgreSQL)

1. Create a free PostgreSQL database in Neon.
2. Copy its connection string (`DATABASE_URL`).
3. Schema initialization (`db/schema.sql`) runs automatically and idempotently on FastAPI startup via `apply_schema(conn)`. You can also apply it manually:
   ```bash
   psql "$DATABASE_URL" -f db/schema.sql
   ```

## 3. Neon Object Storage Setup

1. Create a bucket in your Neon project (for example via `neon.ts` or the Neon Console).
2. Create an S3-compatible credential scoped to your Neon branch.
3. Configure:
   - `AWS_ENDPOINT_URL_S3`: Neon Object Storage S3 endpoint URL
   - `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY`: S3-compatible credentials
   - `AWS_REGION`: region reported by Neon Object Storage for the bucket
   - `OBJECT_STORAGE_BUCKET_NAME`: your bucket name
   - (`BotoS3Store.for_neon` explicitly requires all five settings, enables path-style addressing, sets `request_checksum_calculation="when_required"`, and disables AWS-only `ServerSideEncryption` headers.)

## 4. Google Gemini Setup

1. Create an API key in Google AI Studio.
2. Set independent models:
   - `REPOPILOT_LLM_PROVIDER=gemini`
   - `GEMINI_API_KEY`
   - `GEMINI_CHAT_MODEL` (e.g., `gemini-2.5-flash`)
   - `GEMINI_EMBEDDING_MODEL` (e.g., `text-embedding-004` or `gemini-embedding-001`)

## 5. Render Deployment

1. Connect the repository's `free-deployment` branch to Render using `render.yaml` (Blueprint).
2. Populate all `sync: false` environment variables in the Render dashboard.
3. Point your GitHub App webhook URL to `https://<your-render-service>.onrender.com/webhooks/github`.

## 6. Known Free-Tier Limitations

- Render free web services sleep after ~15 minutes idle (30–60s cold start exceeds GitHub's 10s webhook timeout). Use a periodic ping to `GET /healthz` or rely on GitHub webhook redelivery (idempotent via `DELIVERY#` + `jobs.dedup_key`).
- Single-process worker shares RAM (512 MB) and lifecycle with the web process. To scale out later, set `WORKER_ENABLED=false` on the web service and run a dedicated worker service executing `DurableJobWorker`.
- `MergeExecutor` is intentionally **not** auto-wired into `app/worker.py` yet — keep it behind a separate review milestone.
