# Phase 3 review report

Date: 24 Dec 2026 · Status: complete, awaiting review

## What was built

- **Ops API** (`backend/app/routes/ops.py`):
  - Auth: `POST /api/auth/login`, `GET /api/auth/me`, `POST /api/auth/logout`. PBKDF2-SHA256 password hashes. HMAC-signed bearer token (8 h) that carries a CSRF value. State-changing calls also need `X-CSRF-Token`.
  - Roles: `admin` (all brands, edits brand config) and `ops_agent` (only its `brand_ids`). Every query and write checks brand scope.
  - Bootstrap admin: set `OPS_ADMIN_EMAIL` and `OPS_ADMIN_PASSWORD`; the user is created at startup when missing.
  - Live list: `GET /api/ops/conversations` with filters `state`, `brand_id`, `needs_attention`, `q`.
  - Conversation view: masked PII for name, phone, address and message text; messages, timeline and TMS writes.
  - Human takeover: conditional UPDATE on `version` (body `version` or `If-Match`), so only one operator wins. Closed conversations return 409 `CLOSED`; already-taken returns 409 `ALREADY_TAKEN`.
  - Operator reply: passes the same forbidden-promise check. Operator action: same payload validation, same idempotency key and ledger. Handback restores the previous state and resets the reminder.
  - Needs-attention queue: `GET /api/ops/attention`.
  - Metrics: `GET /api/ops/metrics` with `totals`, `by_state` and `definitions` (formulas). Examples: contact rate = replied / messaged; rescued = verified non-RTO TMS write; rescued rate = rescued / NDRs worked; median time to resolve = first outbound message to verified write.
  - Brand config: `GET /api/ops/brands`, `PUT /api/ops/brands/{id}` (tone, allowed actions, languages, reminder delay, active flag).
- **Ops console UI** (`frontend/src/OpsConsole.tsx`):
  - `/ops` route: sign in, tabs for Conversations, Needs attention, Metrics and Brands.
  - Filters for state, brand and AWB; conversation panel with messages, timeline, TMS writes; Take over, Reply, Run action, Hand back.
  - Status shown with text, not colour alone. Black text on lime. Red used only for errors and the attention notice.
- **Customer chat UI** (`frontend/src/ChatPage.tsx`): `/chat/<token>`, polls for new messages every 4 s, disabled input when the chat is closed.
- **Docker SPA fallback**: `frontend/nginx.conf` sends unknown paths to `index.html`, so `/ops` and `/chat/<token>` work on refresh.

## Checks run

| Check | Output |
|---|---|
| `cd frontend && npm run build` | `tsc --noEmit` clean; `dist/index.html`, CSS and JS built in 1.42 s |
| Dev server: `GET /ops`, `GET /chat/abc` on 127.0.0.1:5173 | `200` for both |
| Live API smoke on 127.0.0.1:8011 (SQLite) | `/healthz` -> `ok`; login -> admin token; `/api/ops/conversations` -> `{"items":[]}`; metrics -> 0 NDRs with definitions; `/api/ops/brands` -> empty; bad chat token -> `404`; CORS preflight with `Authorization` -> `200` |
| `cd backend && python -m pytest -q` | `110 passed` (includes ops API tests) |

## Not verified

- I did not view the pages in a browser. I checked the build, the HTML 200 responses and the API calls by curl only. Check the layout and the click-through yourself: sign in with the bootstrap admin, open a conversation, take over, reply, run an action.
- The console was not tested against real data (no TMS key loaded, empty database).
- No browser end-to-end (Playwright) test was written or run.
- Docker images were not built.
- CORS uses header auth (not cookies) because the Vite dev server and API run on different ports. In production, put the frontend and API behind one origin or set `CORS_ORIGINS`.
- `ops_agent` users are not created by the UI. Create them in the database (password hashes use `app.auth.hash_password`).
