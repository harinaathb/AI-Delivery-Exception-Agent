# TMS sandbox notes

Probed live on 22 Dec 2026 against `https://d2fx6o52qv8n2b.cloudfront.net` with a self-created sandbox key (`POST /v1/sandbox/tenants`). No keys or customer data are recorded here.

## Auth and limits

- `Authorization: Bearer <key>` on every call. Missing/invalid key → 401 with `{"error":{"code","message"}}`.
- `POST /v1/sandbox/tenants {"name":"..."}` → `201 {"tenant_id","api_key","ndr_events":2000}`. Each tenant gets its own copy of the 2,000 NDR rows with its own AWB prefix (`DLV<tenant>...`) and NDR id prefix, and fresh attempt times. **The key is shown once; store it in `.env`, never in git.**
- Rate limit: docs say 30 requests/minute per key. In a tight loop the sandbox returned `429 {"error":{"code":"RATE_LIMITED","message":"Too many requests"}}` on the 18th call (earlier calls in the same minute counted). Strategy: one shared limiter per key targeting **28/minute**, honour `Retry-After` when present, back off 60 s on a 429 without it.
- Random 5xx observed: `500 {"error":{"code":"INTERNAL","message":"Upstream timeout"}}`. Safe to retry reads and keyed writes.

## Endpoints (verified shapes)

### `GET /v1/ndr?status=open|closed&page=1&per_page=50[&awb=...]`

```json
{"data":[{...ndr item...}],"page":1,"per_page":50,"total":2000,"next_page":2}
```

- `next_page` is `null` on the last page. `per_page` max observed working: 50.
- NDR item keys: `ndr_id, awb, brand, reason_code, courier_remark, attempt_no, attempted_at, payment_mode, cod_amount, customer{name,phone,preferred_language}, address{line1,city,pincode}, items[{sku,name,qty}]`.
- With `?awb=` the response is a 1-item `data` array and the item also has `"status": "open"|"closed"`. Without `?awb=` the item has no `status` field (it is implied by the filter).

### `GET /v1/shipments/{awb}`

```json
{"awb":"...","brand":"Wakefit","status":"NDR","payment_mode":"COD","cod_amount":399,
 "address":{"line1":"...","city":"...","pincode":"..."},"next_attempt":null,
 "opted_out":false,"timeline":[{"at":"...Z","event":"DELIVERY_FAILED","detail":"ADDRESS_ISSUE"}]}
```

- `status` values seen: `NDR`, `REATTEMPT_SCHEDULED`, `RTO_CONFIRMED`.
- `payment_mode` values seen: `COD`, `PREPAID_PENDING` (after the prepaid switch; `payment_link` appears at top level and in the write response).
- `next_attempt`: `null` or `{"date":"YYYY-MM-DD","slot":"morning|afternoon|evening"}`.
- `timeline[].event` values seen: `DELIVERY_FAILED`, `REATTEMPT_SCHEDULED` (detail `"<date> <slot>: <note>"`), `ADDRESS_UPDATED` (detail `"<line1>, <pincode>"`), `PAYMENT_LINK_SENT` (detail = link), `RTO_CONFIRMED` (detail = reason), `CUSTOMER_OPTED_OUT`.
- Missing shipment → 404 `{"error":{"code":"NOT_FOUND",...}}`.

### `POST /v1/shipments/{awb}/reattempt` `{"date","slot","note"}`

- Response: `{"awb","status":"REATTEMPT_SCHEDULED","next_attempt":{...},"address":{...},"payment_mode","payment_link","opted_out"}`. Note is stored in the timeline detail.
- Date rule: `422 {"error":{"code":"BAD_DATE","message":"date must be between 2026-12-22 and 2026-12-25"}}` for past dates, dates more than 3 days ahead, and (per docs) Sundays. Window is in IST; **we validate before sending** and never send invalid dates.
- Idempotency: see below.
- A write for an opted-out shipment → `409 {"error":{"code":"OPTED_OUT","message":"Customer opted out of messages"}}`.

### `POST /v1/shipments/{awb}/address` `{"line1","landmark","city","pincode"}`

- Response: the shipment snapshot (`status` stays `NDR`, `next_attempt` unchanged, `address` updated).
- `landmark` may be `null` (accepted) but the desk requires it, so we require it in our validation.
- Unserviceable pincode → `422 {"error":{"code":"NOT_SERVICEABLE","message":"We do not deliver to this pincode"}}`; nothing is written.
- Adding an address does not close the NDR and does not schedule a re-attempt by itself.

### `POST /v1/shipments/{awb}/payment-mode` `{"mode":"prepaid"}`

- Response: shipment snapshot with `payment_mode: "PREPAID_PENDING"` and `payment_link: "https://pay.dellivery.example/<awb>"`; timeline gets `PAYMENT_LINK_SENT`.
- Any other mode → `422 {"error":{"code":"BAD_MODE","message":"Only prepaid is supported"}}`.
- The link is sent by the TMS. The agent must never say payment was received.

### `POST /v1/shipments/{awb}/rto` `{"reason"}`

- Response: shipment snapshot with `status: "RTO_CONFIRMED"`; timeline gets `RTO_CONFIRMED` with detail = reason. `next_attempt` is left as it was (we do not clear it).

### `POST /v1/shipments/{awb}/opt-out` `{}`

- Response: shipment snapshot with `opted_out: true`; timeline gets `CUSTOMER_OPTED_OUT`. Later writes on that shipment return 409 `OPTED_OUT`.

### `GET /v1/pincodes/{pincode}`

```json
{"pincode":"560038","valid":true,"serviceable":true}
```

- Always `200`; check `serviceable` (and `valid`), not the HTTP status. Example: `560038` serviceable, `110001`, `600001`, `999999` not serviceable in the sandbox. The sandbox only serves a subset of real pincodes, so a `serviceable:false` answer means "not serviceable in the TMS", not "invalid format".

### `POST /v1/webhooks` `{"url"}`

- `200 {"url":"..."}`. Registers for `ndr.created` events. The payload shape is not documented; treat every webhook as an untrusted hint and confirm with a read.

### `POST /v1/sandbox/ndr` `{"reason_code","language","customer_name"}`

- `201` with a full NDR item (new `ndr_id`, `awb`, `attempted_at` = now, `courier_remark` copied from the first sample of the seed data). Useful for tests and demos.

## Idempotency behaviour (tested)

| Case | Observed | Consequence for us |
|---|---|---|
| Same key, same body, twice | One effect: a single `REATTEMPT_SCHEDULED` timeline entry; the second call returns the same response. | Safe to retry a write with the same key after a timeout/5xx. |
| Same key, **different** body | The original response is replayed; the new body is ignored (no second timeline entry). | The key must be derived from (tenant, awb, action, **payload hash**). A genuine change of mind must use a new key. |
| No key, same body, twice | Two effects (two timeline entries) and the second overwrites. | Never write without a key. |
| Different key, same body | Two timeline entries. | Dedupe is on the key only, so repeated logical requests must reuse the same key. |
| Write on an opted-out shipment | 409 `OPTED_OUT`. | Surface as a terminal validation error, not retry. |

## Quirks and cautions

- `GET /v1/pincodes/110001` is not serviceable in the sandbox. Tests must use pincodes the tenant actually serves (e.g. `560038`, `560001`, `400021`, `226010`, `110016` were served in the seed data; verify with the endpoint, never hardcode guesses).
- 500s can happen on any call, including reads. The client retries with exponential backoff + jitter.
- No `Retry-After` header was seen on the 429 in a raw request; fall back to 60 s.
- `POST /v1/shipments/{awb}/address` accepts `landmark: null`; our own validation still requires a landmark.
- RTO leaves `next_attempt` in place. Read the `status` and `opted_out` fields to determine the real state.
