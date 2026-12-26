# AI Delivery Exception Agent — Multilingual Failed-Delivery Resolution

![Python](https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white)
![React](https://img.shields.io/badge/React-TypeScript-61DAFB?style=flat-square&logo=react&logoColor=black)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-4169E1?style=flat-square&logo=postgresql&logoColor=white)

An AI agent that reaches customers after a failed cash-on-delivery (COD) attempt, resolves the problem over a WhatsApp-style chat in their language, and writes the result back to the Transport Management System (TMS).

Built for **India AI Open** by **AccioJob**

Try: [Ops Console](https://ndr-rescue-frontend.onrender.com/ops) · [Backend API](https://ndr-rescue-backend.onrender.com/healthz)

> Free Render backend sleeps after 15 minutes without traffic. The first request can take about 1 minute to wake it.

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

- Live shipment list with filters, conversation view and per-shipment timeline.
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

Detailed design: [`docs/architecture.md`](docs/architecture.md) · Evaluation: [`docs/evaluation.md`](docs/evaluation.md) · Deployment: [`docs/deployment.md`](docs/deployment.md) · Compliance: [`docs/compliance.md`](docs/compliance.md)

## Tech Stack

| Layer | Technology |
| :--- | :--- |
| Frontend | React, TypeScript, Vite, Tailwind CSS |
| Backend | Python, FastAPI, Pydantic, SQLAlchemy, Alembic |
| Database | PostgreSQL |
| AI | Provider-agnostic LLM interface with a mock provider |
| Testing | pytest, Playwright |
| Deployment | Docker Compose |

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

## Acknowledgements

Problem statement provided through **India AI Open**, hosted by **AccioJob**. The pilot data pack is not included in this repository.
