# Discovery note: Dellivery NDR rescue pilot

**Author:** Forward-deployed engineer · **Date:** 22 Dec 2026 · **Source:** pilot pack v1.1 (brief, kick-off transcript, 2,000 NDR events, 300 sample conversations) and live probes of the TMS sandbox.

## 1. Users

| User | What they need |
|---|---|
| **NDR desk agent** (40 people, Gurugram) | One queue of failed deliveries, the full history of each shipment, the ability to read and take over any chat, and a clear list of items that need a human. |
| **NDR desk lead** (Fatima) | Control: see what the agent said, step in, stop abuse, watch quality. |
| **Head of Last-Mile Ops** (Ritu) | Rescue numbers, RTO trend, cost per rescued shipment (must be justified below ₹10). |
| **Brand ops contact** (10 pilot brands) | Fewer RTOs; no promises the brand did not authorise; a record of every change. |
| **COD customer** | A short chat in their language, at a time that suits them, that fixes delivery without an argument. |

## 2. Today's process

1. Courier fails the first (or second) COD delivery attempt and the TMS raises an NDR with a reason code.
2. The desk pulls NDR rows from a spreadsheet and calls customers by hand, one by one.
3. The desk reaches about **35%** of customers, "usually after the courier has already marked the shipment for return".
4. If reached, the desk notes a new slot/address on paper and re-enters it in the TMS by hand. There is no idempotency guard, so re-entry errors can double-book a courier.
5. Unreached or refused shipments go back to origin (RTO), costing the brand **₹150–₹200** in two-way freight.

## 3. Pain points

- **Slow:** manual calling cannot meet the 30-minute contact goal; by the time a customer is reached the return is often already decided.
- **Low reach:** 35% contact rate; phone calls are missed or ignored.
- **Language and trust:** customers reply in Hinglish, Hindi script or Tamil; many are angry or say "I never ordered this".
- **Wrong data:** pincodes are often wrong; TMS rejects unserviceable pincodes.
- **Double-booking risk:** any retry of a write can schedule the same shipment twice and the courier is penalised.
- **No audit trail:** what was promised to whom is not recorded in one place.

## 4. Success metrics

All baselines are marked **[pack]** (stated in the brief/transcript) or **[assumed]** (my estimate, to confirm).

| Metric | Formula | Baseline | 4-week target |
|---|---|---|---|
| NDR rate | NDR events ÷ first-attempt COD shipments | 18% **[pack]** | not a pilot target (upstream) |
| RTO rate (pilot brands) | shipments returned to origin ÷ shipments out for delivery | 31% **[pack]** | **below 24%** **[pack]** |
| Contact rate | customers who reply ÷ customers messaged | ~35% reached by phone **[pack]**; chat reply rate **[assumed]** ~50% | ≥50% chat reply, 100% messaged within 30 min of NDR **[pack]** |
| Re-attempt success | delivered on re-attempt ÷ re-attempts scheduled | **[assumed]** ~55% | **above 70%** **[pack]** |
| Median time to resolve | first outbound message → confirmed TMS write (or close) | **[assumed]** >24 h (next-day callback) | **under 2 h** **[pack]** |
| Rescued % | shipments with a confirmed non-RTO outcome (re-attempt, address update, prepaid switch) ÷ NDRs worked | 0 (no chat channel) | ≥40% **[assumed]** |
| Cost per rescued shipment | (LLM + messaging + infra cost) ÷ rescued shipments | desk cost per contact **[assumed]** ≥₹60 (5 min of a ₹450/h agent); not tracked | **under ₹10** **[pack]** |
| Safety | forbidden promises, PII leaks in prompts/logs, messages after STOP | n/a | **0** |

**Data profile (from `data/pack/ndr_events.jsonl`, 2,000 rows):** 10 brands (164–232 rows each); all COD; attempt 1 or 2 (985 / 1015); no duplicate `ndr_id` or `awb`; 10 cities; 790 pincodes; one item per shipment; `preferred_language` missing in 613 rows (31%). Reason codes: `CUSTOMER_NOT_REACHABLE` 757 (38%), `ADDRESS_ISSUE` 462 (23%, pincode mismatch / missing house no. / landmark needed), `FUTURE_DELIVERY_REQUESTED` 270 (14%), `CUSTOMER_REFUSED` 266 (13%, 130 = "says not ordered"), `COD_NOT_READY` 245 (12%).

**Sample conversations (300):** reasons and languages (en 94, hinglish 88, hi 69, ta 49). Gold actions: reattempt 97, address update 55, prepaid 31, RTO 26, no reply 21, close politely 20, redirect (off-topic) 18, no-promise 17, opt-out 15. 21 conversations have no customer reply; 15 are STOP; 4 are abusive. `must_reject_pincode` appears in some address conversations (an invalid short pincode must be corrected, not written).

## 5. Scope (pilot, in)

- **Ingest** NDR events by polling (primary) and webhook (untrusted hint, confirmed by a TMS read), deduplicated.
- **TMS client**: retries with backoff + jitter, `Retry-After`, one shared limiter per key (<30/min), full pagination, persisted write ledger with deterministic `Idempotency-Key`, reconcile-before-retry on unknown outcomes.
- **Agent**: one active chat per shipment, opens with a reason-specific message, replies in English / Hindi script / Hinglish / Tamil, handles re-attempt slot, address correction with pincode serviceability check, landmark, prepaid switch, RTO confirmation, opt-out, off-topic, abuse, ambiguity and prompt injection. Confirms before any write. One reminder only.
- **Write-back**: re-attempt scheduled, address updated, prepaid link requested, RTO confirmed, opt-out; verified against the TMS before the customer is told.
- **Timeline**: append-only per-shipment history of every event.
- **Ops console**: login with roles and brand scoping, live filterable list, conversation view with masked PII, human takeover, "needs attention" queue, metrics with formulas, per-brand config.
- **Safety**: PII masking before LLM and in logs, output guard against forbidden promises, STOP honoured in all four languages.
- **Eval hooks** (two endpoints, behind `ENABLE_EVAL_HOOKS=true`) and a 300-conversation eval harness.

## 6. Non-scope (pilot, out)

Voice calls (bonus, feature-flagged later), real WhatsApp/SMS gateway (web chat via unguessable expiring link instead), collecting prepaid money (the TMS sends the payment link; the agent never claims payment was received), prepaid-order flows, partial COD, courier routing, refunds/order cancellation, languages beyond the four, native mobile apps, multi-NDR per shipment, and any action on a shipment other than the one in the conversation.

## 7. Assumptions

- A1. The pack's 2,000 NDR rows match a sandbox tenant (verified: AWB/NDR prefixes differ per tenant, fresh attempt times).
- A2. First contact within 30 min; reminder delay default **60 minutes** (not specified in the call) — configurable per brand.
- A3. TMS `Idempotency-Key` dedupes by key and **replays the first response even if the body changes** (verified in probe). So the key must include a hash of the payload; a genuine change of mind uses a new key.
- A4. The TMS date window is "today to +3 days in IST"; Sunday is never allowed. Dates outside the window must be re-offered, never sent.
- A5. `preferred_language` is null for 31% of rows: the opening message can use a bilingual (English + Hindi) line, then follow the language of the customer's reply.
- A6. The desktop UI is used on a laptop in English; customers use a mobile browser.
- A7. LLM provider is behind an interface; a deterministic mock provider runs without any key.

## 8. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Lost response after a successful write causes a double reschedule | Ledger saved before the request; same key on every retry; on unknown outcome, read the shipment and reconcile before retrying; unique constraint on key; TMS dedupe verified in tests. |
| TMS 5xx / 429 / timeouts during a live chat | Retries with backoff + jitter, honour `Retry-After`, shared limiter (28/min target) with customer-facing writes prioritised. If still unverified, tell the customer "processing" and queue for ops, never claim success. |
| Webhook forged or dropped | Webhook is only a hint; confirm with a TMS read; poller is the source of truth. |
| LLM extracts a wrong date, pincode or address | LLM only proposes a structured outcome; deterministic code validates date window, Sunday, pincode format + serviceability, allowed actions; the customer confirms the summary before the write. |
| PII in third-party LLM logs | Mask name, phone, address line and pincode before any LLM call; redact logs; tests assert masks. |
| Agent promises a refund or discount | Output guard in code rejects forbidden promises and replaces the message; prompt rule as a second layer. |
| Abusive or off-topic customer | Abuse: one polite close with ops contact, no write. Off-topic: one redirect, then close. |
| Customer says STOP | Code-level detection in all four languages; immediate TMS opt-out + local opt-out list; no reminder after opt-out; context check so "stop" inside a normal sentence is not an opt-out. |
| Unserviceable pincode | Pincode endpoint check before writing address; if unserviceable, ask again or route to ops. |
| Opted-out customer messaged again | Local `opt_outs` table keyed by phone hash checked before every outbound message, across brands. |
| Low reply rate | Reason-specific opening, 30-minute first contact, one reminder; measure reply rate in week 1. |
| Cost overrun above ₹10/rescued shipment | Spend cap, short prompts, small model; eval harness reports ₹ per rescued shipment. |

## 9. Contradictions and open questions for the client

1. **RTO baseline:** brief says 18% of COD shipments fail first attempt, but "RTO rate on pilot brands 31%". Are these different denominators (NDR rate vs RTO rate on pilot brands)? Confirm.
2. **Reminder delay:** "one reminder" but no timing. Assumed 60 min. Confirm.
3. **"Not ordered":** desk marks RTO "if they insist". How many gentle verification steps before RTO? Proposed: explain what was ordered, ask once, if still insisting confirm RTO.
4. **Webhook behaviour:** Karan says webhooks drop events. Which events, and what retry policy? We poll regardless.
5. **Rate limit:** docs say 30/min per key; probing saw a 429 on the 18th call in a rolling window. Is the limit 30 per fixed minute with burst, or 30 rolling? We target 28/min.
6. **Brand config:** who owns tone, allowed actions, languages and reminder delay per brand? Proposed: ops lead per brand, defaults in the console.
7. **Cost definition:** does "₹10 per rescued shipment" include LLM, messaging, hosting and ops review? Proposed: all variable costs, stated on screen.
8. **Language when `preferred_language` is null (31%):** is a bilingual English + Hindi opener acceptable?
9. **Data retention:** how long may chat transcripts and masked PII be kept? Proposed 90 days, configurable.
10. **Messaging hours:** may we message at any hour after an NDR, or only 09:00–21:00 IST?
