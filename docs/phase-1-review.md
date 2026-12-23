# Phase 1 review report

Date: 23 Dec 2026 · Status: **awaiting PROCEED**

## What was built

- **Discovery**: `docs/discovery.md` (2 pages) with metrics, formulas, baselines marked [pack] or [assumed], scope, non-scope, assumptions, risks and 10 open client questions. Data profile from the pilot pack (2,000 NDR rows, 300 conversations).
- **Architecture**: `docs/architecture.md` with Mermaid component and sequence diagrams (normal flow, lost write response, human takeover, opt-out), data model, state machine, idempotency, rate limit, failure modes, security, deployment, trade-offs.
- **TMS notes**: `docs/tms-notes.md` with verified shapes, idempotency behaviour and quirks from live sandbox probes (no keys recorded).
- **Database**: 9 tables in `backend/app/models.py` (brands, shipments, ndr_events, conversations, messages, write_operations, timeline_events, opt_outs, users) and Alembic migration `backend/alembic/versions/0001_initial_schema.py`. Portable types: PostgreSQL in production, SQLite in tests.
- **TMS client** (`backend/app/tms/`): timeouts, exponential backoff with jitter on 5xx and network errors, `Retry-After` honoured, no retry on other 4xx, one priority rate limiter per API key (28/min, high priority for customer-facing calls, low for polling), full pagination.
- **Write ledger** (`backend/app/tms/writes.py`): deterministic `Idempotency-Key` from (tenant, awb, action, payload hash); row saved before the request; reused on retries and after a restart; unknown outcome reconciled by reading the shipment before any retry; a changed payload gets a new key and a new timeline entry; 4xx marks the write failed without retry; a write is reported as done only after the shipment read confirms it.
- **Ingestion** (`backend/app/tms/ingestion.py`): polling is the source of truth; webhook payloads are untrusted hints confirmed by a TMS read; both deduplicate on (tenant, tms_ndr_id); append-only timeline.
- **API** (`backend/app/main.py`): `GET /healthz`, `GET /readyz`, `POST /api/webhooks/tms` (`X-Webhook-Token`, disabled when the token is empty), `POST /api/admin/ingest/poll` (`X-Admin-Token`), request IDs, redacted JSON logs, background poller behind `ENABLE_POLLER`, startup reconciliation of pending ledger rows.
- **Security helpers**: `backend/app/redaction.py` (PII masks, log redaction, keyed phone hash) and `backend/app/logging.py` (redacting JSON logger).
- **Tests**: 73 tests with an in-memory fake TMS (`backend/tests/fake_tms.py`) that injects 500s, 429s, timeouts, multi-page results and "write applied but response lost".
- **Scaffold**: `frontend/` (React + TypeScript + Vite + Tailwind v4 placeholder page with the design tokens), `docker-compose.yml`, `backend/Dockerfile`, `frontend/Dockerfile`, `Makefile`, `.github/workflows/ci.yml`, `AGENTS.md`, updated `README.md`.

## How to run it

```bash
# Backend (SQLite, no Docker needed)
cd backend
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000

# Frontend
cd frontend
npm install
npm run dev

# Checks
make test
make lint
make typecheck

# Migrations (uses DATABASE_URL)
cd backend && python -m alembic upgrade head

# With Docker (needs a .env file: cp .env.example .env)
docker compose up --build
```

To connect a real sandbox key, create one with `POST /v1/sandbox/tenants {"name":"..."}` and put it in `.env` as `TMS_API_KEY` (never in git).

## Commands run and real output

| Command | Output |
|---|---|
| `cd backend && python -m pytest -q` | `73 passed in 3.14s` |
| `cd backend && python -m ruff check app tests` | `All checks passed!` |
| `cd backend && python -m mypy app` | `Success: no issues found in 15 source files` |
| `cd frontend && npm run build` | `✓ built in 838ms` (tsc --noEmit + vite build) |
| Alembic on SQLite: `alembic upgrade head`, `current`, `downgrade base` | `Running upgrade -> 0001`, `0001 (head)`, `Running downgrade 0001 ->` |
| Live server smoke: `uvicorn app.main:app` on 127.0.0.1:8011 | `/healthz` -> `{"status":"ok",...}`, `/readyz` -> `{"status":"ready"}`, `POST /api/eval/conversations` -> `404` (hooks off in Phase 1) |
| Vite dev server smoke | `VITE v6.4.6 ready`, `GET /` -> `200` |

Key tests for the Phase 1 gate ("lost-response test causes one write only"):

- `test_lost_response_after_apply_reconciles_without_retry`: fake TMS applies the write, then drops the response. Result: verified via shipment read, **1 POST**, **1 timeline effect**, ledger `succeeded` + `reconciled`.
- `test_lost_response_after_apply_then_500_reconciles`: same with a 500 after apply. **1 POST**, 1 effect.
- `test_500_before_apply_retries_with_same_key`: 500 before apply -> read shows nothing -> retry with the **same key** -> 1 effect.
- `test_concurrent_same_write_single_effect`: 4 parallel calls -> 1 POST, 1 effect.
- `test_change_of_mind_new_key_new_write`: new payload -> new key -> 2 writes, latest `next_attempt` wins.

## Mocked or unverified

- **All tests use the in-memory fake TMS**, not the live sandbox. The fake follows the behaviour verified in the probe, but it is not the real TMS.
- **No live TMS call was made in this session** (the earlier probe key was not saved). The API key check is confirmed only against the fake.
- **PostgreSQL was not run** (no local Postgres, Docker daemon not running). Alembic + models were tested on SQLite only. `docker compose config`/build was not run.
- **Docker images were not built.**
- **CI workflow was not run** on GitHub yet.
- **Frontend is a placeholder**, not a real UI (planned for Phase 2 and 3). I did not view it in a browser; I only checked that the build passes and the dev server returns 200.
- Email/phone customer data in tests is synthetic.

## Known gaps

- The poller, webhook and admin routes are tested through the FastAPI app, but the background poller loop itself has no test (it lives behind `ENABLE_POLLER=false`).
- The per-key rate limiter is per process. With more than one backend worker, the 28/min budget is per worker. Documented in `docs/architecture.md`; the pilot runs one replica.
- A ledger row left `unknown` after all attempts is not retried automatically by `reconcile_pending` (attempts are already at the max). It stays for ops review (Phase 3 queue); `reconcile_pending` resumes `pending`/`in_flight` rows from a crash.
- `backend/requirements.txt` lists dev/test packages in the same file as runtime packages; the production image installs all of them. Split planned in Phase 4.
- API error bodies use FastAPI's `{"detail": {...}}` shape for route-level errors.
- `data/pack/` was not committed, as required.

## Decisions needed from you

1. **Reminder delay**: assumed 60 minutes (per-brand setting). Confirm the value.
2. **Bilingual opener** for the 31% of rows without `preferred_language` (English + Hindi). Is that acceptable?
3. **"Not ordered"**: explain what was ordered, ask once, then confirm RTO if the customer still insists. Confirm this is enough.
4. **Messaging hours**: any hour after an NDR, or only 09:00–21:00 IST?
5. **LLM provider for Phase 2**: the deterministic mock provider is the default. If you want a real model, give me the provider name and add the key to `.env` (`LLM_API_KEY`, `LLM_MODEL`, `LLM_BASE_URL`); otherwise I build Phase 2 against the mock provider so everything runs without a key.
6. **TMS sandbox key**: create one and put it in `.env` as `TMS_API_KEY` if you want live probe checks during Phase 2.

Reply **PROCEED** to start Phase 2 (conversation agent, safety, grader hooks).
