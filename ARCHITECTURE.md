# Architecture

An AI agent that rescues failed cash-on-delivery (COD) deliveries. It pulls NDR
(non-delivery report) events from the Dellivery TMS, chats with the customer in
their language, validates the outcome in code, and writes it back to the TMS.
Operators watch and control every chat from an ops console.

This file gives the short view. The full design (sequences, failure modes,
state machine, security model) is in [`docs/architecture.md`](docs/architecture.md).

## Diagram

```mermaid
flowchart LR
  TMS[(Dellivery TMS sandbox<br/>REST, 30 req/min, flaky)]
  subgraph Backend[FastAPI backend on Render]
    POLL[NDR poller<br/>every 60 s, full pagination]
    HOOK[Webhook receiver<br/>untrusted hint]
    ING[Ingestion<br/>dedupe + confirm by read]
    TCL[TMS client<br/>retry, rate limiter, write ledger]
    ORCH[Conversation orchestrator<br/>state machine]
    GUARD[Safety<br/>PII mask, output guard, STOP]
    LLM[LLM provider<br/>Gemini 2.5 Flash / mock]
    SCHED[Reminder scheduler]
    API[Customer chat API<br/>+ eval hooks]
    OPSAPI[Ops API<br/>auth, takeover, actions, metrics]
  end
  DB[(Supabase PostgreSQL<br/>+ write ledger, timeline)]
  WEB[Customer web chat<br/>tokenised link]
  CONSOLE[Ops console<br/>React + TS + Vite + Tailwind]

  TMS -->|poll| POLL
  TMS -->|webhook hint| HOOK
  POLL --> ING
  HOOK --> ING
  ING --> TCL --> TMS
  ING --> DB
  ORCH --> GUARD --> LLM
  ORCH --> TCL
  ORCH --> DB
  SCHED --> ORCH
  WEB --> API --> ORCH
  CONSOLE --> OPSAPI --> ORCH
  OPSAPI --> DB
```

Key rule: **the LLM never calls the TMS.** It proposes a structured outcome.
Code checks it (valid date, serviceable pincode, brand rules) and executes it
through the TMS client and the write ledger.

## Components

| Component | Where | Job |
| :--- | :--- | :--- |
| NDR poller | `backend/app/main.py`, `backend/app/tms/ingestion.py` | Polls `GET /v1/ndr` every 60 s, follows pages, confirms each event with a read, dedupes. Runs when `ENABLE_POLLER=true`. |
| TMS client | `backend/app/tms/` | Retry with backoff, 28 req/min limiter (30 is the sandbox limit), keyed writes, reconcile by read. |
| Orchestrator | `backend/app/agent/orchestrator.py` | Conversation state machine. Starts a chat, collects the intent, confirms, executes, closes. |
| Guard + rules | `backend/app/agent/guard.py`, `backend/app/agent/rules.py` | Masks PII before every LLM call, blocks promises (refund, discount), detects STOP in 4 languages, checks dates in IST. |
| LLM provider | `backend/app/llm/` | OpenAI-compatible client for Gemini; deterministic mock for tests and offline runs. |
| Customer chat | `backend/app/routes/chat.py`, `frontend/src/ChatPage.tsx` | WhatsApp-style page at `/chat/<token>`. The token is a random 256-bit value; only its hash is stored. |
| Ops console | `backend/app/routes/ops.py`, `frontend/src/OpsConsole.tsx` | Sign in, conversation list, detail, takeover, reply, validated actions, handback, needs-attention queue, metrics, brand config, change password. |
| Reminder scheduler | `backend/app/services/` | Sends one reminder after the brand delay, then hands the chat to ops. |

## Data model

```mermaid
erDiagram
  BRANDS ||--o{ SHIPMENTS : has
  BRANDS ||--o{ USERS : "scoped to (brand_ids)"
  SHIPMENTS ||--o{ NDR_EVENTS : receives
  SHIPMENTS ||--o{ CONVERSATIONS : "one active"
  CONVERSATIONS ||--o{ MESSAGES : contains
  CONVERSATIONS ||--o{ WRITE_OPERATIONS : initiates
  SHIPMENTS ||--o{ WRITE_OPERATIONS : "written to"
  SHIPMENTS ||--o{ TIMELINE_EVENTS : logs
  OPT_OUTS ||--o{ SHIPMENTS : "matches by phone hash"
```

| Table | Purpose | Key columns |
| :--- | :--- | :--- |
| `brands` | Per-brand config | `name`, `tone`, `allowed_actions`, `languages`, `reminder_delay_minutes`, `is_active` |
| `shipments` | Local copy of a TMS shipment | `awb`, `brand_id`, `tms_status`, `payment_mode`, `cod_amount`, customer + address fields, `last_reason_code`, `opted_out` |
| `ndr_events` | One row per TMS NDR event | `tms_ndr_id` (unique per tenant), `awb`, `reason_code`, `courier_remark`, `attempt_no`, `source` |
| `conversations` | One active chat per shipment | `state`, `language`, `link_token_hash`, `link_expires_at`, `outcome_action`, `outcome_payload`, `version`, `needs_attention` |
| `messages` | Chat turns | `conversation_id`, `direction`, `sender` (customer / agent / operator / system), `text`, `language` |
| `write_operations` | Write ledger | `idempotency_key` (unique), `payload_hash`, `payload`, `status`, `attempts`, `response`, `verified_at` |
| `timeline_events` | Append-only history | `awb`, `conversation_id`, `kind`, `actor`, `summary`, `data` |
| `opt_outs` | Customer-level STOP | `phone_hash` (unique), `phone_masked`, `awb` |
| `users` | Console login | `email` (unique), `password_hash` (PBKDF2-SHA256), `role` (admin / ops_agent), `brand_ids`, `is_active` |

Every tenant-owned row carries `tenant_id`, the first 16 hex characters of
`sha256(api_key)`. The raw TMS key is never stored in the ledger.

## Main flows

**Re-attempt (happy path).** Poller stores an NDR event → orchestrator sends an
opening message in the customer's language → customer says "kal subah" → LLM
proposes `{reattempt, date, slot}` → code checks the date and brand rules →
agent asks for confirmation → customer confirms → ledger row is written before
the TMS call → `POST /reattempt` with `Idempotency-Key` → `GET /shipments/{awb}`
to verify → chat closes as `RESOLVED`.

**Lost write response.** Ledger status becomes `unknown`. The agent reads the
shipment. If the target state is there, the write is reconciled and the customer
is told it is done. If not, the agent retries with the same key. If it is still
unclear, the chat goes to ops (`needs_attention`).

**Human takeover.** `POST /takeover` does one conditional UPDATE on `version`,
so two operators cannot both win. While the chat is `HUMAN`, the agent sends
nothing and runs no LLM call. The operator replies or runs an action through the
same validation and ledger. `POST /handback` returns the chat to the agent.

**STOP / opt-out.** Code detects STOP in English, Hindi, Hinglish and Tamil. It
stores a phone hash in `opt_outs` and sends one opt-out write to the TMS. No
later message or reminder goes to that phone.

## Safety and security

- LLM output is parsed into a fixed schema. Invalid or unsafe output gets a safe
  fallback message, one retry, then a human handoff.
- Output guard blocks promises (refund, discount) on every outbound message.
- PII is masked before every LLM call and in every log line. API keys and tokens
  are never logged.
- Console auth: PBKDF2-SHA256 passwords, HMAC-signed 8-hour bearer token plus a
  CSRF value (`X-CSRF-Token`), roles `admin` and `ops_agent` with brand scoping.
- Login rate limit: 10 failures per IP + email per 15 minutes. Same limit on the
  password reset form.
- Production startup check refuses weak or missing secrets (`SESSION_SECRET`,
  `ENCRYPTION_KEY`, `PII_HASH_PEPPER`, `CORS_ORIGINS`, `OPS_ADMIN_PASSWORD`).
- Security headers, `Cache-Control: no-store` on `/api/`, request body size
  limit, daily LLM spend cap, retention purge script.

## Deployment topology

| Piece | Host | Notes |
| :--- | :--- | :--- |
| Backend (Docker) | Render free web service, Frankfurt | `render.yaml`, `backend/start.sh` runs `alembic upgrade head` then uvicorn. Sleeps after 15 min idle; first request takes about 1 min. |
| Frontend (static) | Render free static site | `npm ci && npm run build`, publish `dist`, SPA rewrite to `index.html`. `VITE_API_BASE_URL` is read at build time. |
| Database | Supabase PostgreSQL (EU West pooler) | Managed Postgres. |
| LLM | Google Gemini 2.5 Flash | OpenAI-compatible endpoint, key from env. |
| TMS | Dellivery sandbox | Fixed base URL, host allow-list. |

One backend replica: the rate limiter, scheduler and per-conversation locks are
in-process. The scale-out path is in `docs/architecture.md` §9.

## Trade-offs

| Decision | Alternative | Why |
| :--- | :--- | :--- |
| Deterministic validation around LLM output | Let the LLM call write tools | Prevents wrong dates, bad pincodes and double writes. Rule 1 of the brief. |
| Polling primary, webhook as hint | Webhook only | Webhooks drop events and are untrusted, so every hint is confirmed by a read. |
| Keyed writes + reconcile by read | Retry only on clear failure | The sandbox loses responses after applying writes. Key + read is the safe recovery. |
| Web chat with tokenised link | WhatsApp Business API | No provider approval needed; same conversation model can sit behind a gateway later. |
| In-process rate limiter + Postgres ledger | Redis limiter | One replica; the ledger must be durable in Postgres anyway. |
| Single admin account bootstrapped from env | Full user management | Pilot needs one login. The schema and role checks already support `ops_agent` scoping. |
| Recovery key for forgot-password | Email reset link | No email service in the pilot; the key lives only in server env (`OPS_RESET_KEY`). |
| SQLite in tests, Postgres in production | Postgres-only tests | Tests run offline with no Docker; models use portable types. |
| Mock LLM provider | Require a real key to run | Unit tests and the 300-chat eval must be deterministic and offline. |
