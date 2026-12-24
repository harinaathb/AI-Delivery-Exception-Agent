# Architecture

Status: **Phase 4** (Phase 1 discovery/scaffold/TMS/ingestion, Phase 2 conversation agent with safety and grader hooks, Phase 3 ops console with auth, takeover and metrics, Phase 4 hardening, evaluation, deployment and compliance). See [`docs/compliance.md`](compliance.md), [`docs/evaluation.md`](evaluation.md) and [`docs/deployment.md`](deployment.md).

## 1. Components

```mermaid
flowchart LR
  TMS[(Dellivery TMS sandbox<br/>REST, 30 req/min, flaky)]
  subgraph Backend[FastAPI backend]
    POLL[NDR poller<br/>every 60s, full pagination]
    HOOK[Webhook receiver<br/>untrusted hint]
    ING[Ingestion service<br/>dedupe + confirm by read]
    TCL[TMS client<br/>retry/backoff, limiter, ledger, reconcile]
    ORCH[Conversation orchestrator<br/>state machine]
    GUARD[Safety: PII mask, output guard, STOP]
    LLM[LLM provider interface<br/>real | deterministic mock]
    SCHED[Reminder scheduler<br/>restart-safe]
    API[Customer chat API<br/>+ grader hooks]
    OPSAPI[Ops API<br/>auth, takeover, metrics]
  end
  DB[(PostgreSQL<br/>+ write ledger, timeline)]
  WEB[Customer web chat<br/>WhatsApp-style, tokenised link]
  CONSOLE[Ops console<br/>React + TS + Vite + Tailwind]

  TMS -->|poll| POLL
  TMS -->|ndr.created webhook| HOOK
  POLL --> ING
  HOOK --> ING
  ING --> TCL
  ING --> DB
  ORCH --> GUARD --> LLM
  ORCH --> TCL
  TCL <-->|keyed writes, reads| TMS
  TCL --> DB
  ORCH --> DB
  SCHED --> ORCH
  WEB --> API --> ORCH
  CONSOLE --> OPSAPI --> ORCH
  OPSAPI --> DB
```

Key rule: **the LLM never calls the TMS.** It proposes a structured outcome. Deterministic code validates and executes it through the TMS client and the write ledger.

## 2. Sequence: normal flow (re-attempt)

```mermaid
sequenceDiagram
  participant TMS
  participant Poll as Poller / Webhook
  participant DB
  participant Agent
  participant Cust as Customer (web chat)
  participant Guard as Validation + TMS client
  TMS->>Poll: NDR event (poll page / webhook hint)
  Poll->>TMS: GET /v1/ndr?awb= (confirm)
  Poll->>DB: upsert shipment + ndr_event (dedupe) + timeline
  Agent->>Cust: opening message (reason-specific, masked PII)
  Cust->>Agent: "kal subah bhej do"
  Agent->>Guard: propose {action: reattempt, day_offset: 1, slot: morning}
  Guard-->>Agent: valid? (date window IST, not Sunday, brand allows)
  Agent->>Cust: summary + "confirm?"
  Cust->>Agent: "haan sahi hai"
  Agent->>DB: write_operation (pending, Idempotency-Key = hash(tenant,awb,action,payload)) BEFORE request
  Agent->>TMS: POST /reattempt (Idempotency-Key)
  TMS-->>Agent: 200 {status: REATTEMPT_SCHEDULED, next_attempt}
  Agent->>TMS: GET /shipments/{awb} (verify)
  Agent->>DB: write_operation = verified; timeline (write_verified)
  Agent->>Cust: "Done, aapka parcel kal morning aayega."
```

## 3. Sequence: lost write response

```mermaid
sequenceDiagram
  participant Agent
  participant DB
  participant TMS
  Agent->>DB: insert write_operation(status=pending, key=K, payload)
  Agent->>TMS: POST write (Idempotency-Key: K)
  TMS-->>TMS: write applied (timeline updated)
  TMS--xAgent: 500 / timeout / connection reset (response lost)
  Agent->>DB: status=unknown, attempts+1, timeline write_unverified
  Agent->>TMS: GET /shipments/{awb} (reconcile by read)
  alt shipment matches intended outcome
    Agent->>DB: status=reconciled (reuse stored response shape)
    Agent->>Agent: tell the customer it is done (verified)
  else not applied
    Agent->>TMS: POST write again with the SAME key K
    TMS-->>Agent: 200 (applied once, or replayed if first attempt had actually applied)
    Agent->>TMS: GET /shipments/{awb} (verify)
    Agent->>DB: status=verified
  else read also fails / still ambiguous
    Agent->>DB: status=unknown, needs_attention=true
    Agent->>Agent: tell customer "request is being processed"; queue for ops review
  end
```

Guarantee: no double reschedule. The key is derived from the payload, saved before the request, reused on every retry (including after a restart). The TMS verified that a repeated key with the same body causes one effect. A genuine change of mind produces a new payload, hence a new key, and a new timeline entry.

## 4. Sequence: human takeover

```mermaid
sequenceDiagram
  participant Op as Ops agent (console)
  participant API as Ops API
  participant DB
  participant Agent as Orchestrator
  participant Cust as Customer
  Op->>API: POST /conversations/{id}/takeover (If-Match version)
  API->>DB: atomic UPDATE state=HUMAN, operator_id, version+1 (only if not closed)
  DB-->>API: row updated (one winner)
  API->>DB: timeline event takeover
  Agent-->>Agent: next customer message sees HUMAN → does not reply, no LLM call
  Cust->>API: message
  API->>DB: store message (sender=customer), notify ops
  Op->>API: reply / run validated action (same ledger, same key)
  Op->>API: POST /handback
  API->>DB: state restored, version+1, timeline handback
```

Rules: takeover is a single conditional UPDATE, so two operators cannot both take over. While in `HUMAN`, the agent never sends a message or runs a reminder. Actions run from the console go through the same validation + ledger as agent actions. Every operator reply and action is written to the timeline with the operator id.

## 5. Sequence: STOP / opt-out

```mermaid
sequenceDiagram
  participant Cust as Customer
  participant API
  participant Det as STOP detector (code, 4 languages, context check)
  participant DB
  participant TMS
  Cust->>API: "STOP" / "बंद करो" / "வேண்டாம்" / "mat bhejo"
  API->>Det: check
  Det-->>API: opt_out (or not, if part of an ordinary sentence)
  API->>DB: insert opt_outs(phone_hash) (idempotent)
  API->>DB: write_operation key=hash(tenant,awb,opt_out,{})
  API->>TMS: POST /opt-out (Idempotency-Key)
  TMS-->>API: 200 {opted_out: true}
  API->>DB: conversation closed (OPTED_OUT), cancel reminder, timeline
  API->>Cust: one short confirmation ("You will not get more messages.")
  Note over API: Any later inbound message → no reply, no reminder.<br/>Before every outbound message, check opt_outs by phone hash.
```

STOP is the only write that happens without a confirmation step. It is immediate and persists across future conversations for that customer.

## 6. Data model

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
  CUSTOMERS_OPTOUT ||--o{ SHIPMENTS : "matches by phone hash"
```

| Table | Purpose | Key columns |
|---|---|---|
| `brands` | per-brand config | `id`, `name`, `tone`, `allowed_actions` (JSON), `languages` (JSON), `reminder_delay_minutes`, `is_active` |
| `shipments` | local mirror of TMS shipment | `id`, `tenant_id`, `awb`, `brand_id`, `tms_status`, `payment_mode`, `cod_amount`, `customer_name`, `customer_phone`, `preferred_language`, `address_line1`, `city`, `pincode`, `landmark`, `next_attempt_date`, `next_attempt_slot`, `opted_out`, `last_reason_code`, `raw` JSON, `synced_at` |
| `ndr_events` | one row per TMS NDR event | `id`, `tenant_id`, `tms_ndr_id` (unique with tenant), `awb`, `reason_code`, `courier_remark`, `attempt_no`, `attempted_at`, `status`, `source` (`poll`/`webhook`), `raw` JSON, `received_at` |
| `conversations` | one active chat per shipment | `id` (uuid), `tenant_id`, `shipment_id`, `awb`, `brand_id`, `state`, `language`, `link_token_hash`, `link_expires_at`, `outcome_action`, `outcome_payload` JSON, `outcome_confirmed_at`, `reminder_due_at`, `reminder_sent_at`, `needs_attention`, `assigned_operator_id`, `version`, `closed_reason`, timestamps |
| `messages` | chat turns | `id`, `conversation_id`, `direction` (`in`/`out`), `sender` (`customer`/`agent`/`operator`/`system`), `text`, `language`, `meta` JSON, `created_at` |
| `write_operations` | the write ledger | `id`, `tenant_id`, `awb`, `action`, `idempotency_key` (unique), `payload_hash`, `payload` JSON, `status` (`pending`/`in_flight`/`succeeded`/`failed`/`unknown`/`unsupported`), `attempts`, `http_status`, `response` JSON, `last_error`, `verified_at`, `reconciled_at` |
| `timeline_events` | append-only history | `id`, `tenant_id`, `awb`, `conversation_id`, `kind`, `actor`, `summary`, `data` JSON, `created_at` (no update/delete API; hash chain not required) |
| `opt_outs` | customer-level opt-out | `id`, `phone_hash` (unique), `phone_masked`, `reason`, `source`, `awb`, `conversation_id`, `created_at` |
| `users` | console login | `id`, `email` (unique), `password_hash`, `role` (`admin`/`ops_agent`), `brand_ids` JSON, `is_active`, `created_at` |

Cross-cutting: every tenant-owned row carries `tenant_id` = first 16 hex chars of `sha256(api_key)`, so the same AWB under two sandbox keys never collides and the raw key is never stored in the ledger.

## 7. Conversation state machine (Phase 2 builds on this)

```
NEW ──opening sent──▶ AWAITING_REPLY
AWAITING_REPLY ──customer message──▶ COLLECTING ──(intent complete)──▶ AWAITING_CONFIRMATION
COLLECTING ──ambiguous/partial──▶ COLLECTING (ask one clarifying question)
AWAITING_CONFIRMATION ──yes──▶ EXECUTING ──verified──▶ RESOLVED
AWAITING_CONFIRMATION ──no/change──▶ COLLECTING
EXECUTING ──unverified──▶ PENDING_OPS (needs_attention)
AWAITING_REPLY ──reminder delay──▶ REMINDER_SENT ──no reply──▶ HANDED_TO_OPS
any active state ──STOP──▶ OPTED_OUT (terminal)
any active state ──operator takeover──▶ HUMAN (operator) ──handback──▶ previous state
any active state ──abuse──▶ CLOSED_POLITELY; ──refusal confirmed──▶ RTO_CONFIRMED
AWAITING_REPLY/COLLECTING ──customer refuses──▶ AWAITING_CONFIRMATION (RTO)
```

One active conversation per shipment (partial unique index planned in Phase 2). Messages of one conversation are processed one at a time with a per-conversation lock. Outcomes: `reattempt {date, slot}`, `address_update {line1, landmark, city, pincode}`, `prepaid`, `rto {reason}`, `opt_out`, `escalate_human`.

## 8. Idempotency design

- `payload_hash = sha256(canonical_json(payload))`.
- `idempotency_key = "idem_" + sha256(f"{tenant_id}|{awb}|{action}|{payload_hash}").hexdigest()[:40]`.
- Ledger row written in its own transaction **before** the HTTP request, with the key. Unique index on `idempotency_key`.
- Per-key in-process `asyncio.Lock` so concurrent duplicate calls wait; the loser reads the finished row and returns the stored response without a second HTTP call (works across processes too through the unique constraint + a "recently in_flight" check).
- Same key always sent on retry, including after a process restart (the row persists).
- Outcome lookup: success = 2xx. Validation failure = 4xx other than 408/409-OPTED_OUT/429 → terminal `failed`, no retry, no claim of success. `409 OPTED_OUT` → terminal, mark shipment opted out.
- If attempts are exhausted with 5xx/timeout: status `unknown`. Reconcile by reading the shipment:
  - reattempt → `next_attempt == {date, slot}` and/or a `REATTEMPT_SCHEDULED` entry with matching detail;
  - address → current address equals target (all four fields);
  - prepaid → `payment_mode == PREPAID_PENDING`;
  - rto → `status == RTO_CONFIRMED`;
  - opt_out → `opted_out == true`.
  If it matches → mark `succeeded` (reconciled), tell the customer. If not → retry with the same key (safe: TMS dedupes). If still unknown → `unknown`, `needs_attention`, tell the customer it is being processed.
- Change of mind: payload differs → new payload hash → new key → new write, logged as a separate timeline entry; the TMS keeps the latest `next_attempt`.

## 9. Rate-limit strategy

- One `PriorityRateLimiter` per API key (single process; for multiple workers the limit is enforced per worker at `28 / workers` or moved to a shared store later; documented trade-off).
- Sliding 60 s window, limit 28 (2 below the documented 30) to leave headroom for the grader key and clock skew.
- Two priorities: `high` for customer-facing chat actions and verifications, `low` for polling, ingestion and backfills. High-priority waiters are served first; low-priority requests yield while a high-priority waiter is queued.
- A 429 sets a shared cooldown on that key until `Retry-After` (or 60 s if the header is missing) and does not consume an attempt as a failure in a tight loop.
- Poller is paced: a full 2,000-row ingest at 50/page = 40 calls ≈ 1.5 windows (~90 s), and it runs at low priority so live chats are never blocked.

## 10. Failure modes

| Failure | Detection | Response |
|---|---|---|
| TMS 5xx / timeout on read | exception / status | exponential backoff + full jitter (base 0.5 s, cap 8 s, 4 attempts); then surface `TmsUnavailable` |
| TMS 429 | status + `Retry-After` | shared cooldown, retry after wait, counts toward limiter |
| TMS 4xx validation | status | no retry; map to `TmsValidationError(code)`; re-ask the customer or hand to ops |
| Write response lost | timeout / 5xx after send | ledger `unknown` → reconcile by read → retry same key if not applied → else ops queue |
| Webhook forged / replayed | unknown AWB, read mismatch | ignore hint, log, rely on poller |
| Duplicate NDR from poll + webhook | unique `(tenant_id, tms_ndr_id)` | insert-or-ignore; one timeline entry |
| DB down | health check | `/readyz` 503; requests fail closed |
| LLM timeout / invalid JSON (Phase 2) | provider error / schema error | safe fallback message, retry once, then human handoff |
| Process restart mid-write | ledger row `pending`/`unknown` at startup | startup reconciliation job resumes from the ledger with the same key |

## 11. Security model (Phase 1 baseline; Phase 4 audit)

- Secrets only from env; `.env` never committed; `.env.example` documents each variable.
- `tms_api_key` supplied to the grader hook is encrypted at rest with Fernet (`ENCRYPTION_KEY`), used only for that conversation, never logged or returned (Phase 2).
- Customer chat link: random 256-bit token, only its SHA-256 stored, expiring (Phase 2).
- Console: PBKDF2-SHA256 password hashes, HMAC-signed bearer token (8 h) with a CSRF value, header `Authorization` + `X-CSRF-Token` (chosen over cookies because the dev frontend and API run on different ports), roles `admin`/`ops_agent`, brand scoping on every query (Phase 3).
- PII masking layer before every LLM call and in every log line; API keys and tokens never logged.
- Webhook payloads are untrusted; confirm with a read; no fields from the webhook are trusted.
- SSRF: the TMS base URL is fixed from config; the webhook URL is not fetched by us. Grader hooks are limited to the sandbox TMS host.
- Output guard for forbidden promises runs in code on every outbound message (Phase 2).
- Phase 4 hardening: production startup check (`Settings.production_problems`), security headers (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy`), `Cache-Control: no-store` on `/api/`, request body limit (`MAX_REQUEST_BYTES` → 413 `PAYLOAD_TOO_LARGE`), login rate limit (10 failures per IP+email per 15 min), daily LLM spend cap, and message retention purge (`scripts/purge_expired_data.py`, default 90 days).

## 12. Deployment topology

```mermaid
flowchart LR
  U[Customer mobile browser] -->|HTTPS| P[Reverse proxy / host]
  O[Ops laptop] -->|HTTPS| P
  P --> A[Backend container<br/>FastAPI + poller + scheduler]
  A --> DB[(Managed PostgreSQL)]
  A -->|HTTPS| TMS[TMS]
  P --> S[Frontend static build<br/>React/Vite]
```

- Local: `docker compose up` runs Postgres + backend + frontend build. Without Docker, `make dev` runs the backend on SQLite and the Vite dev server.
- Production recommendation (Phase 4): one small container host with HTTPS (Fly.io / Railway / Render) plus managed Postgres (Neon/Supabase/RDS); single backend replica so the in-process limiter, scheduler and orchestrator locks are exact; scale-out path is documented.
- Migrations run on deploy with Alembic; `/healthz` and `/readyz` for probes; graceful shutdown cancels poller, scheduler and in-flight tasks.

## 13. Trade-offs and rejected alternatives

| Decision | Rejected alternative | Why |
|---|---|---|
| Python + FastAPI + Postgres + React | Node/Next single stack | Matches team's stated preference; typed Pydantic schemas for LLM structured output; easy deterministic tests. |
| In-process limiter + ledger in Postgres | Redis-based distributed limiter | One backend replica in the pilot; fewer moving parts; ledger must be durable in Postgres anyway. Scale-out path documented. |
| Polling primary, webhook as hint | Webhook only | Karan: webhooks drop events; untrusted payloads need confirmation anyway. |
| Deterministic validation around LLM output | Let the LLM call tools that write | Non-negotiable rule 1; prevents wrong dates, unserviceable pincodes and double writes. |
| Web chat with tokenised link | WhatsApp Business API / SMS gateway | No provider account or approval needed in 5 days; same conversation model can sit behind a real gateway later. |
| SQLite in tests, Postgres in prod | Postgres-only tests | No local Postgres/Docker daemon in the build environment; models use portable types; CI runs Postgres too. |
| Keyed writes + reconcile by read | Retry only on clear failures | The TMS loses responses after applying writes; key + read is the only safe recovery. |
| `tenant_id` = hash of API key | Store raw API key in ledger | Never store or log keys; the hash still separates sandbox tenants. |
| Reminder delay default 60 min | No default until client answers | Needed to build; flagged as an assumption and configurable per brand. |
| Mock LLM provider | Require a real key to run | Everything must run and be tested without credentials. |
