# Phase 4 review report

Date: 24 Dec 2026 · Status: complete, awaiting review

## What was built

### Evaluation harness

- `scripts/eval_pack.py`: runs the 300 conversations of the local pack against the real orchestrator with the mock LLM provider and a fake TMS. No network. Fixed clock: Tuesday 22 Dec 2026, 11:30 IST.
- Result: **300 / 300 passed**, 224 TMS writes, 484 LLM calls. Cost estimate: USD 0.4104 (Rs 0.2 per rescued conversation), from stated assumptions.
- Two real bugs found and fixed: Tamil landmark regex in `backend/app/llm/mock.py`; Tamil abuse phrase `தொல்லை செய்யாதீர்கள்` wrongly treated as STOP in `backend/app/agent/guard.py`.
- Details: [`docs/evaluation.md`](evaluation.md).

### Hardening

- **Production guard** (`backend/app/config.py`, `backend/app/main.py`): `Settings.production_problems()`. In production the app refuses to start with missing or weak secrets (session secret, encryption key, PII pepper, `*` CORS, short admin password, empty TMS allow-list). Other environments get a warning.
- **Security headers** (`backend/app/main.py`): `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy`; `Cache-Control: no-store` on `/api/`.
- **Request size limit**: `MAX_REQUEST_BYTES` (default 1,000,000). Larger bodies get 413 `PAYLOAD_TOO_LARGE`.
- **Login rate limit** (`backend/app/routes/ops.py`): 10 failures per IP+email in 15 minutes → 429 `TOO_MANY_ATTEMPTS`.
- **LLM spend cap** (`backend/app/llm/openai_compat.py`): daily counter per process with `LLM_COST_PER_CALL_USD` and `LLM_SPEND_CAP_USD_PER_DAY`. Calls above the cap fail with `LlmError`.
- **Retention** (`backend/app/services/retention.py`, `scripts/purge_expired_data.py`): deletes `messages` older than `DATA_RETENTION_DAYS` (default 90). Dry run by default; `--apply` deletes. Conversations, ledger and timeline stay.
- **Tests** (`backend/tests/test_hardening.py`): 11 new tests for the above, plus the Tamil STOP and abuse cases. Total: 121 tests.

### Packaging, CI and deployment

- Split requirements: `backend/requirements.txt` (runtime) and `backend/requirements-dev.txt` (dev tools). `Makefile install` uses the dev file.
- Backend Docker image runs as non-root `appuser`.
- Frontend Dockerfile takes a build arg `VITE_API_BASE_URL`.
- `docker-compose.yml`: backend healthcheck; frontend waits for a healthy backend.
- CI (`.github/workflows/ci.yml`): ruff, mypy, pytest; then Alembic upgrade/downgrade/upgrade on SQLite and on PostgreSQL 16; then frontend typecheck and build.
- Docs: [`docs/compliance.md`](compliance.md), [`docs/evaluation.md`](evaluation.md), [`docs/deployment.md`](deployment.md). Updated `README.md`, `docs/architecture.md`, `.env.example`.

## How to run

```bash
# backend checks
cd backend && python -m pytest -q && python -m ruff check app tests && python -m mypy app

# frontend build
cd frontend && npm run build

# evaluation (needs the local data pack)
python scripts/eval_pack.py
python scripts/eval_pack.py --json out.json

# retention (dry run, then apply)
python scripts/purge_expired_data.py
python scripts/purge_expired_data.py --apply

# sample conversations
python scripts/try_10_conversations.py
```

## Checks run in this phase

| Check | Output |
| :--- | :--- |
| `python scripts/eval_pack.py` | 300 conversations, 300 passed, 0 failures; 224 TMS writes, 484 LLM calls; USD 0.4104 |
| `cd backend && python -m pytest -q` | `121 passed in 15.14s` |
| `python -m ruff check app tests` | `All checks passed!` |
| `python -m mypy app` | `Success: no issues found in 31 source files` |
| `cd frontend && npm run build` | `tsc --noEmit` clean; built in 1.62 s |
| `python scripts/try_10_conversations.py` | 10 scenarios, expected final states |
| `DATABASE_URL=.../backend/data/smoke.db python scripts/purge_expired_data.py` | dry run: cutoff 2026-09-25, 0 candidates, 0 deleted |

## Not verified

- **Docker**: no Docker daemon on this machine. The backend and frontend images and `docker compose up` were not built or started. Check them on a host with Docker.
- **PostgreSQL**: no local PostgreSQL. Migrations ran on SQLite only; the PostgreSQL migration job is in CI and was not run on GitHub yet.
- **CI workflow**: not run on GitHub.
- **Real LLM provider**: the eval uses the mock provider only. No live LLM key was used; real-provider behavior in each language is not measured.
- **Live TMS**: no sandbox key loaded in Phase 4. The eval uses the fake TMS.
- **Browser**: pages were not opened in a browser. No Playwright test was written.
- **Retention on an empty database**: the purge script expects the tables to exist. On a brand-new database it fails with `no such table: messages`; run migrations first.
- **Login rate limit and spend cap** are per process (in memory). They reset on restart and do not apply across replicas.

## Known gaps

- LLM spend cap is an estimate based on a fixed cost per call, not on real token counts.
- The production guard checks that secrets exist but cannot check that the TMS key or LLM key is valid.
- The README live link is still a placeholder until the app is deployed.

## Decisions needed

- Host and region for the live demo (Fly.io / Railway / Render + Neon / Supabase / RDS).
- Whether to run the demo with the mock LLM provider or with a real key.
- Whether the grader hooks stay on for the demo or only for grading.
