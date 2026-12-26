# AI Delivery Exception Agent — Multilingual Failed-Delivery Resolution

![Python](https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white)
![React](https://img.shields.io/badge/React-TypeScript-61DAFB?style=flat-square&logo=react&logoColor=black)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-4169E1?style=flat-square&logo=postgresql&logoColor=white)

An AI agent that reaches customers after a failed cash-on-delivery (COD) attempt, resolves the problem over a WhatsApp-style chat in their language, and writes the result back to the Transport Management System (TMS).

Built for **India AI Open** by **AccioJob**

Try: [Ops Console](https://ndr-rescue-frontend.onrender.com/ops) · [Backend API](https://ndr-rescue-backend.onrender.com/healthz)

> Free Render backend sleeps after 15 minutes without traffic. The first request can take about 1 minute to wake it.

## Test logins

The live demo has one account. There is no sign-up page.

| Role | Email | Password |
| :--- | :--- | :--- |
| admin | harinaath.b2024official@gmail.com | `Pqs4+JW!BWaAn=Xvpg8GGgEb` |

This is demo data only. Do not use this password anywhere else.

- **Change password:** sign in, then click **Change password** in the top bar.
- **Forgot password:** click **Forgot password?** on the sign-in page and type the recovery key set in `OPS_RESET_KEY` on the server. Without that key the form does nothing.
- **Customers** do not sign in. Each customer gets a private link `/chat/<token>` for one order.

## The Problem

Dellivery ships for 2,000 D2C brands. About 18% of COD orders fail on the first attempt, and each return to origin (RTO) costs the brand ₹150–200. Today the operations team calls customers by hand.

## What Makes It Different

| Idea | What it means |
| :--- | :--- |
| **Safe write-backs** | The LLM proposes an outcome; code validates it before anything reaches the TMS. |
| **No double reschedules** | Idempotency keys and reconciliation handle lost responses. |
| **Speaks the customer's language** | English, Hindi, Hinglish and Tamil. |
| **Human in control** | Operators can take over any conversation. |
| **Privacy first** | PII is masked in LLM prompts and logs. |

## Core Features

### 1. TMS Integration

- Receives failed-delivery (NDR) events by webhook or polling.
- Retries with backoff, respects the 30 requests/minute limit and follows pagination.

### 2. Conversation Agent

- Starts the right conversation for each failure reason.
- Collects a new slot, corrected address with pincode check, landmark, prepaid switch or RTO confirmation.
- Confirms before writing and sends one reminder if there is no reply.
- Honours `STOP` and never promises refunds or discounts.

### 3. Ops Console

- Conversation list with filters, conversation view and per-shipment timeline.
- Human takeover and metrics: contacted, resolved, rescued % and time to resolve.
- Midnight black, pure white and lime green theme.

## Architecture

```mermaid
flowchart LR
    TMS["TMS API"] -->|"NDR events"| ORC["Agent Orchestrator"]
    ORC <--> LLM["LLM Provider"]
    ORC <--> CHAT["Customer Web Chat"]
    ORC -->|"Validated, idempotent writes"| TMS
    ORC <--> DB["PostgreSQL"]
    DB <--> OPS["Ops Console"]
    OPS -->|"Takeover"| ORC
```

Detailed design: [`ARCHITECTURE.md`](ARCHITECTURE.md) and [`docs/architecture.md`](docs/architecture.md) · Evaluation: [`docs/evaluation.md`](docs/evaluation.md) · Deployment: [`docs/deployment.md`](docs/deployment.md) · Compliance: [`docs/compliance.md`](docs/compliance.md)

## Tech Stack

| Layer | Technology |
| :--- | :--- |
| Frontend | React, TypeScript, Vite, Tailwind CSS |
| Backend | Python, FastAPI, Pydantic, SQLAlchemy, Alembic |
| Database | PostgreSQL |
| AI | Gemini 2.5 Flash in production through an OpenAI-compatible API; provider-agnostic interface with a deterministic mock provider for tests |
| Testing | pytest, Playwright |
| Deployment | Render (Docker backend, static frontend), Supabase PostgreSQL, Docker Compose locally |

## Repository Structure

```text
ai-delivery-exception-agent/
|-- backend/              # API, agent, TMS client, tests, migrations
|-- frontend/             # Customer chat and ops console
|-- docs/                 # Discovery, architecture, TMS notes, phase reviews
|-- scripts/              # Data profiling, TMS probe, eval and retention tools
|-- docker-compose.yml
|-- Makefile
|-- .env.example
+-- README.md
```

## Getting Started

### Prerequisites

- Docker and Docker Compose (or Python 3.12 / 3.13 and Node 22)
- An LLM API key (optional with the mock provider)
- A TMS sandbox key

### Run locally with Docker

```bash
git clone https://github.com/harinaathb/AI-Delivery-Exception-Agent.git
cd AI-Delivery-Exception-Agent
cp .env.example .env
docker compose up --build
```

Fill in `.env` using the comments in `.env.example`. Never commit `.env`.

### Run locally without Docker (SQLite)

```bash
cd backend
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

```bash
cd frontend
npm install
npm run dev
```

Checks: `make test`, `make lint`, `make typecheck`. Migrations: `cd backend && python -m alembic upgrade head` (uses `DATABASE_URL`).

Evaluation and maintenance (run from the repository root):

```bash
python scripts/eval_pack.py               # 300-conversation eval (mock LLM, fake TMS)
python scripts/try_10_conversations.py    # 10 sample conversations
python scripts/purge_expired_data.py      # retention dry run; add --apply to delete
```

## API Reference

| Method | Endpoint | Description |
| :-: | :--- | :--- |
| `GET` | `/healthz` | Liveness probe |
| `GET` | `/readyz` | Readiness probe (checks the database) |
| `POST` | `/api/webhooks/tms` | TMS webhook hint (`X-Webhook-Token`); confirmed by a TMS read |
| `POST` | `/api/admin/ingest/poll` | Run one NDR poll now (`X-Admin-Token`) |

Customer chat (tokenised link, expires after 168 h):

| Method | Endpoint | Body | Description |
| :-: | :--- | :--- | :--- |
| `GET` | `/api/chat/{token}` | - | Conversation view with messages |
| `POST` | `/api/chat/{token}/messages` | `{"text"}` | Sends a customer message and returns the replies |

Ops console API (bearer token from `/api/auth/login`; writes also need `X-CSRF-Token`):

| Method | Endpoint | Description |
| :-: | :--- | :--- |
| `POST` | `/api/auth/login` | Sign in; returns token, CSRF token and user |
| `GET` | `/api/auth/me` | Current user |
| `POST` | `/api/auth/logout` | Sign out |
| `POST` | `/api/auth/change-password` | Change own password (needs current password + CSRF) |
| `POST` | `/api/auth/reset-password` | Set a new password with the recovery key (`OPS_RESET_KEY`) |
| `GET` | `/api/ops/conversations` | Filterable list (`state`, `brand_id`, `needs_attention`, `q`) |
| `GET` | `/api/ops/attention` | Needs-attention queue |
| `GET` | `/api/ops/conversations/{id}` | Detail with masked PII, messages, timeline, writes |
| `POST` | `/api/ops/conversations/{id}/takeover` | Take over (needs `version` or `If-Match`) |
| `POST` | `/api/ops/conversations/{id}/reply` | Operator reply (same promise check) |
| `POST` | `/api/ops/conversations/{id}/actions` | Run a validated TMS action |
| `POST` | `/api/ops/conversations/{id}/handback` | Give the conversation back to the agent |
| `GET` | `/api/ops/metrics` | Metrics with formulas (`brand_id` optional) |
| `GET`, `PUT` | `/api/ops/brands` | Per-brand config (admin edits) |

Frontend routes: `/chat/<token>` (customer chat) and `/ops` (ops console).

Test hooks, available only when `ENABLE_EVAL_HOOKS=true` (Phase 2):

| Method | Endpoint | Body | Description |
| :-: | :--- | :--- | :--- |
| `POST` | `/api/eval/conversations` | `{"awb", "tms_api_key"}` | Starts a conversation for a shipment |
| `POST` | `/api/eval/conversations/{id}/messages` | `{"text"}` | Delivers a customer message and returns the replies |

## Feature Status

Live on Render (checked 26 Dec 2026):

| Feature | Status |
| :--- | :--- |
| NDR poller from TMS sandbox | Works. 250 NDR events and 250 shipments saved. Pauses while the free backend sleeps. |
| AI chat with Gemini 2.5 Flash | Works. Tested live in English and Hinglish. |
| Rules: valid dates (IST), no Sunday, serviceable pincode, brand config, STOP in 4 languages, no promise guard | Works. Covered by unit tests. |
| Write ledger: idempotency key, retry, reconcile by read | Works in tests against a fake TMS. Not every action tested on the live sandbox. |
| Ops console: list, detail, masked PII, timeline, takeover, reply, handback, actions, attention queue, metrics, brand config | Works. |
| Change password and forgot password (recovery key) | Added 26 Dec 2026. Endpoints and build checked; form not clicked through in a browser. |
| Eval hooks (`POST /api/eval/conversations`) | On while evaluation runs (`ENABLE_EVAL_HOOKS=true`). |
| 300-conversation eval (mock LLM, fake TMS) | 300 / 300 passed. |
| Unit and API tests | 123 passed (`pytest -q`). |

Known limits:

- One login only: the admin. There is no user management page yet (the schema and checks already support an `ops_agent` role limited to brands).
- No email sending. Password reset uses a recovery key from server env.
- The console lists conversations (started chats), not raw shipments. A chat starts by TMS event, the eval hook, or the API; there is no "Start chat" button in the console.
- Free Render backend sleeps after 15 minutes without traffic, and the poller pauses while it sleeps.

## AI Usage Log

| Where | AI | Use |
| :--- | :--- | :--- |
| Runtime (customer chat) | Google Gemini 2.5 Flash, called through the OpenAI-compatible endpoint | Understands the customer reply, picks the next question or proposes a structured outcome. Code checks and executes the outcome. PII is masked before each call. |
| Runtime (tests, eval, offline) | Built-in mock provider | Deterministic replies so unit tests and the 300-chat eval run offline with no key. |
| Build time (code, tests, docs) | Freebuff coding agent | Helped write code, tests, docs and this README. Every change was reviewed and checked with tests and builds. |

The LLM never writes to the TMS directly. Prompts and rules live in `backend/app/agent/` and `backend/app/llm/`. Logs and the database contain no API keys or raw tokens. The TMS sandbox holds test data only, not real customer data.

## Acknowledgements

Problem statement provided through **India AI Open**, hosted by **AccioJob**. The pilot data pack is not included in this repository.
