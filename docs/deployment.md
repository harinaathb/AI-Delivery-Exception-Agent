# Deployment

Date: 24 Dec 2026

## Recommended shape

One small container host with HTTPS (Fly.io, Railway or Render) plus managed PostgreSQL (Neon, Supabase or RDS). Run **one backend replica**. The rate limiter, reminder scheduler, orchestrator locks and daily LLM spend counter live in the process. See "Scale out" below before you add replicas.

```text
Customer / Ops / Grader --> HTTPS reverse proxy --> backend (FastAPI, port 8000)
                                                      |
                                                      +--> PostgreSQL
                                                      +--> TMS (HTTPS)
Frontend static build (Vite dist) served by nginx or the same proxy
```

## Environment checklist

Copy `.env.example` to `.env` on the host. Never commit it.

Required in production (`ENVIRONMENT=production`):

| Variable | Note |
| :--- | :--- |
| `DATABASE_URL` | `postgresql+psycopg://USER:PASS@HOST:5432/DB`. Use SSL if your provider requires it. |
| `SESSION_SECRET` | Random, 16+ characters. Signs console tokens. |
| `ENCRYPTION_KEY` | Fernet key. Encrypts the grader's per-conversation TMS key. |
| `PII_HASH_PEPPER` | Random, 16+ characters. Do not change it after launch (opt-out hashes depend on it). |
| `CORS_ORIGINS` | Exact frontend origin(s). No `*`. |
| `TMS_ALLOWED_HOSTS` | `d2fx6o52qv8n2b.cloudfront.net` |
| `OPS_ADMIN_EMAIL`, `OPS_ADMIN_PASSWORD` | Bootstrap admin. Password 12+ characters. Change it after the first login. |

The app checks these at startup. If one is missing or weak in production, the app raises `RuntimeError("Unsafe production settings: ...")` and does not start. In other environments it logs a warning.

Set `AUTO_CREATE_TABLES=false` in production and run migrations on deploy.

Optional:

| Variable | Default | Note |
| :--- | --: | :--- |
| `OPS_RESET_KEY` | empty | Recovery key (12+ characters) for the **Forgot password?** form on the ops sign-in page. Empty disables the form. |
| `ENABLE_EVAL_HOOKS` | `false` | Turn on only while a grader runs. |
| `ENABLE_POLLER` | `false` | Turn on to poll the TMS for new NDRs. |
| `TMS_WEBHOOK_TOKEN`, `ADMIN_TOKEN` | empty | Empty means the endpoint is disabled. Use long random values. |
| `LLM_PROVIDER`, `LLM_API_KEY`, `LLM_MODEL`, `LLM_BASE_URL` | `mock` | Set for a real provider. `mock` needs no key. |
| `LLM_SPEND_CAP_USD_PER_DAY`, `LLM_COST_PER_CALL_USD` | `5`, `0.0006` | Daily cap per process. Calls above the cap fail. |
| `MAX_REQUEST_BYTES` | `1000000` | Larger bodies get 413 `PAYLOAD_TOO_LARGE`. |
| `DATA_RETENTION_DAYS` | `90` | Used by the retention script. |

## Railway (free plan)

Two services from the same GitHub repo, plus Supabase for the database.

1. Create a project at https://railway.com/ and choose **Deploy from GitHub repo** → `AI-Delivery-Exception-Agent`. Pick the region **EU West** (same region as the Supabase pooler).
2. **Backend service**: Settings → Source → Root Directory = `backend`; Railway Config File = `/backend/railway.toml`. Add the variables from `.env` (all of them; do not add `DATABASE_URL` from a local file by mistake). Set `ENVIRONMENT=production`.
3. Backend → Settings → Networking → **Generate Domain**. This is your backend URL.
4. **Frontend service**: New Service → GitHub repo → same repo. Root Directory = `frontend`; Railway Config File = `/frontend/railway.toml`. Variables: `VITE_API_BASE_URL` = backend URL. Generate a domain. This is your frontend URL.
5. Set backend `CORS_ORIGINS` = frontend URL (no `*`), then redeploy the backend.
6. Check `https://<backend>/healthz` and `https://<backend>/readyz` return 200.

The backend start command runs `alembic upgrade head`, then `uvicorn` on `$PORT`. The frontend nginx listens on `$PORT` (default 80). Railway variables that match a Dockerfile `ARG` (such as `VITE_API_BASE_URL`) are passed at build time; change it, then redeploy to rebuild.

Free plan notes: services sleep after 5–10 minutes without traffic, and the first request wakes them. Open the backend URL once before a demo. Use one backend replica.

## Render (free plan)

One blueprint file `render.yaml` at the repo root creates two services: the backend as a Docker web service and the frontend as a static site (CDN, no sleep). Database is Supabase.

1. Push this repo to GitHub.
2. In Render: **New** → **Blueprint** → pick the repo. Render reads `render.yaml` and shows two services: `ndr-rescue-backend` and `ndr-rescue-frontend`.
3. Fill the `sync: false` variables in the form:
   - Backend: `DATABASE_URL` (the Supabase pooler URL, `postgresql+psycopg://...`), `SESSION_SECRET`, `ENCRYPTION_KEY`, `PII_HASH_PEPPER`, `OPS_ADMIN_EMAIL`, `OPS_ADMIN_PASSWORD`, `TMS_API_KEY`, `LLM_API_KEY`, `CORS_ORIGINS` (use a placeholder HTTPS URL for now, for example `https://example.com`).
   - Frontend: `VITE_API_BASE_URL` (use a placeholder HTTPS URL for now, for example `https://example.com`).
4. Click **Deploy Blueprint**. Wait for both services to be live.
5. Copy the backend URL (like `https://ndr-rescue-backend-xxxx.onrender.com`) and the frontend URL (like `https://ndr-rescue-frontend-xxxx.onrender.com`).
6. Backend → **Environment** → set `CORS_ORIGINS` = frontend URL (exact origin, no trailing slash, no `*`) → save (Render redeploys).
7. Frontend → **Environment** → set `VITE_API_BASE_URL` = backend URL → save and redeploy (the value is baked into the build).
8. Check `https://<backend>/healthz` and `https://<backend>/readyz` return 200.

The backend image runs `backend/start.sh`: it runs `alembic upgrade head`, then `uvicorn` on `$PORT` (Render sets `PORT`, default 10000). The free web service sleeps after 15 minutes without traffic, and the first request wakes it (about one minute). Free web services cannot run pre-deploy commands, so migrations run in the start script.

## Deploy steps

1. Build and push the backend image from `backend/Dockerfile` (runs as non-root `appuser`) and the frontend image from `frontend/Dockerfile`. Pass `VITE_API_BASE_URL` as a build arg: it is baked into the browser bundle.
2. Run migrations: `cd backend && python -m alembic upgrade head` with `DATABASE_URL` set.
3. Start the backend: `python -m uvicorn app.main:app --host 0.0.0.0 --port 8000`. Use one worker.
4. Check probes: `/healthz` (liveness) and `/readyz` (readiness, checks the database).
5. Serve the frontend build and set `CORS_ORIGINS` to its origin. If you use one origin behind a proxy that forwards `/api`, no CORS is needed.

Locally, `docker compose up --build` does these steps: Postgres, Alembic, backend with a healthcheck, then the frontend nginx container.

## Retention job

Run the purge once a day (cron or a scheduled task) on the host or as a one-off job:

```bash
python scripts/purge_expired_data.py            # dry run, prints counts
python scripts/purge_expired_data.py --apply    # delete old messages
```

It deletes only `messages` older than `DATA_RETENTION_DAYS`. Conversations, the write ledger and the timeline stay. Point `DATABASE_URL` at the production database. The script needs the tables to exist (run migrations first).

## Backups and rollback

- Take a daily database backup (managed Postgres point-in-time recovery is enough for the pilot).
- Rollback code: redeploy the previous image tag. Migrations are forward-only in practice; `alembic downgrade 0001` is tested in CI, not against production data.
- Keep the old `.env` values. Do not rotate `PII_HASH_PEPPER` unless you also migrate the opt-out hashes.

## Scale out

With more than one backend replica:

- Set `TMS_RATE_LIMIT_PER_MINUTE` per worker so the sum stays under the TMS limit of 30/minute (for example 14 with 2 replicas).
- Run the poller, the reminder scheduler and the retention job on one instance only (a flag or a separate job).
- The write ledger is safe across processes (unique `idempotency_key`).
- The login rate limit and the daily LLM spend cap are per process. Move them to a shared store (for example Redis) before you rely on them across replicas.

## CI

`.github/workflows/ci.yml` runs on each push and pull request:

- backend: ruff, mypy, pytest, then Alembic `upgrade head` → `downgrade 0001` → `upgrade head` on SQLite and on PostgreSQL 16;
- frontend: `npm ci` and `npm run build` (typecheck + Vite build).

The PostgreSQL migration step needs the `postgres:16-alpine` service in the workflow. It was not run locally (no Docker or PostgreSQL on the build machine).
