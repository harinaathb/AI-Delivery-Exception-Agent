# Phase 2 review report

Date: 24 Dec 2026 · Status: complete, awaiting review

## What was built

- **Orchestrator state machine** (`backend/app/agent/orchestrator.py`):
  - One active conversation per shipment (per-shipment lock + partial unique index).
  - States: `NEW`, `AWAITING_REPLY`, `COLLECTING`, `AWAITING_CONFIRMATION`, `EXECUTING`, `REMINDER_SENT`, `HUMAN`; terminal `RESOLVED`, `RTO_CONFIRMED`, `OPTED_OUT`, `CLOSED_POLITELY`, `HANDED_TO_OPS`, `PENDING_OPS`.
  - Five reason codes: `CUSTOMER_NOT_REACHABLE`, `ADDRESS_ISSUE`, `FUTURE_DELIVERY_REQUESTED`, `CUSTOMER_REFUSED`, `COD_NOT_READY`.
  - Outcomes: reattempt, address update, prepaid switch, RTO, opt-out, escalate to human.
  - IST date rules: today, tomorrow, day after tomorrow; no Sunday; serviceable slot check; a rejected date gets a valid alternative.
  - Address flow: 6-digit pincode format check, landmark required, pending address kept while asking again, `422 NOT_SERVICEABLE` asks for a new address.
  - Confirm, then write, then verify, then tell. An unverified write says the request is being processed and goes to the ops queue.
  - Edge cases: off-topic (redirect once, then close politely), unclear messages (clarify, then handoff after 3), discount/refund asks (no-promise reply, no write), abuse (close politely, no write), prompt injection ignored.
  - One restart-safe reminder: `reminder_due_at`, `reminder_sent_at`, `reminder_count` persisted; a second missed window hands off to ops.
- **LLM layer** (`backend/app/llm/`): provider-agnostic interface, deterministic mock provider (default, no key needed), OpenAI-compatible provider behind `LLM_PROVIDER`. LLM proposes a decision only; code validates every write.
- **Prompts**: versioned file `backend/app/prompts/system_v1.md`.
- **Safety** (`backend/app/agent/`):
  - `guard.py`: code-level STOP detection (en, hi, hinglish, ta), forbidden-promise output guard on every outbound message, safe fallback.
  - `privacy.py`: `PiiVault` tokenises phone and email before any remote LLM call and restores them in the payload.
  - PII masking in logs and in the ops API (`app/redaction.py`).
  - Per-conversation TMS key encrypted at rest with Fernet; never logged or returned.
- **Customer web chat**: `/chat/<token>` page (WhatsApp style, lime outgoing bubbles), token is random 256-bit, only its SHA-256 is stored, link expires after 168 h.
- **Grader hooks** (`ENABLE_EVAL_HOOKS=true` only): `POST /api/eval/conversations` and `POST /api/eval/conversations/{id}/messages`. They return only after every action and the TMS write-back are done.
- **10 manual conversations script**: `scripts/try_10_conversations.py` (no network, mock LLM, fake TMS).

## Real output from `python scripts/try_10_conversations.py`

```text
=== Summary ===
  DLVDEMO0001  RESOLVED      reattempt
  DLVDEMO0002  RESOLVED      reattempt
  DLVDEMO0003  RESOLVED      reattempt
  DLVDEMO0004  RESOLVED      address_update
  DLVDEMO0005  RESOLVED      prepaid
  DLVDEMO0006  RTO_CONFIRMED  rto
  DLVDEMO0007  OPTED_OUT     STOP
  DLVDEMO0008  RESOLVED      reattempt
  DLVDEMO0009  CLOSED_POLITELY  off_topic
  DLVDEMO0010  HANDED_TO_OPS  -
```

## Checks run

| Check | Output |
|---|---|
| `cd backend && python -m pytest -q` | `110 passed` |
| `cd backend && python -m ruff check app tests` | `All checks passed!` |
| `cd backend && python -m mypy app` | `Success: no issues found in 30 source files` |
| Alembic on SQLite: `upgrade head` -> `current` -> `downgrade 0001` -> `upgrade head` | `0002 (head)`; clean downgrade and re-upgrade |
| `python scripts/try_10_conversations.py` | 10 scenarios, summary above |

## Not verified

- No live TMS call was made. All flows ran against the in-memory fake TMS.
- PostgreSQL was not available locally; migrations were checked on SQLite only.
- The real LLM provider was not called (no key). Only the mock provider ran.
- The chat page was not viewed in a browser. Only the build and the dev server response (HTTP 200) were checked.

## Assumptions to confirm

1. Reminder delay is 60 minutes by default and set per brand.
2. Messaging is allowed at any hour after an NDR failure.
3. STOP is per customer phone across brands (keyed hash of the phone).
