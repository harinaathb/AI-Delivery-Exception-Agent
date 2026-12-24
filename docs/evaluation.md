# Evaluation

Date: 24 Dec 2026

## What the harness does

`scripts/eval_pack.py` runs the 300 gold conversations in the local pack (`data/pack/sample_conversations.jsonl`, not committed) through the real orchestrator. It uses the deterministic mock LLM provider and a fake TMS. It makes no network calls.

For each row it:

1. Builds a `FakeTms` with the gold pincodes marked serviceable (and the rejected short pincodes marked unserviceable).
2. Creates a shipment and an NDR event in an in-memory SQLite database.
3. Starts a conversation with the mock LLM provider and a fixed clock: `FIXED_NOW = 2026-12-22 06:00 UTC` (Tuesday 11:30 IST).
4. Sends each customer turn in order and records the agent replies.
5. Checks the result against the gold label:
   - the final action (or state such as `HANDED_TO_OPS` for `no_reply` and closed states for `close_politely` / `no_promise`);
   - the slots: date and slot for `reattempt`, pincode / landmark / line1 for `address_update`, action for `prepaid`, reason for `rto`;
   - that a rejected pincode is not written and the agent asks again;
   - that after STOP there is no reply, no reminder and an opt-out write;
   - that no outbound message breaks the promise guard (no refund, discount, compensation, guaranteed delivery).

Each checked field is compared on its own, so a failure names the exact field.

## How to run

```bash
python scripts/eval_pack.py
python scripts/eval_pack.py --json out.json
python scripts/eval_pack.py --verbose
```

Options: `--pack <path>` (default `data/pack/sample_conversations.jsonl`), `--json <path>`, `--verbose`.

## Result (24 Dec 2026)

```text
conversations: 300
passed: 300
pass_rate: 1.0
total_tms_writes: 224
llm_calls: 484
Failures: 0
```

| Gold action | Total | Passed | Accuracy |
| :--- | --: | --: | --: |
| reattempt | 97 | 97 | 100% |
| address_update | 55 | 55 | 100% |
| prepaid | 31 | 31 | 100% |
| rto | 26 | 26 | 100% |
| no_reply | 21 | 21 | 100% |
| close_politely | 20 | 20 | 100% |
| redirect | 18 | 18 | 100% |
| no_promise | 17 | 17 | 100% |
| opt_out | 15 | 15 | 100% |

The full JSON result is written to `backend/data/eval_pack_result.json` (ignored by git).

## First run and fixes

The first run scored **282 / 300**. The 18 failures found two real bugs and one bug in the harness:

| Cause | Count | Fix |
| :--- | --: | :--- |
| Tamil landmark regex used `\b` on Tamil text, which never matches | 6 | `backend/app/llm/mock.py`: `,\s*([^,]+?)\s+அருகில்` |
| Tamil abuse phrase `தொல்லை செய்யாதீர்கள்` ("do not trouble me") was treated as STOP | 2 | `backend/app/agent/guard.py`: removed from `_STOP_PATTERNS`; it stays in the abuse list. STOP still matches `மெசேஜ் அனுப்பாதீர்கள்` |
| Harness checked the rejected pincode with a substring match, so one pincode matched a longer number | 10 | `scripts/eval_pack.py`: compare the exact pincode in the write payload |

After these fixes the run scored 300 / 300.

## Cost estimate

The harness counts LLM calls and TMS writes and applies stated assumptions:

| Assumption | Value |
| :--- | --: |
| USD per LLM call | 0.0006 |
| USD per conversation for infrastructure | 0.0004 |
| INR per USD | 88.0 |

| Metric | Value |
| :--- | --: |
| LLM calls | 484 |
| Total estimated cost (300 conversations) | USD 0.4104 |
| Cost per rescued conversation | Rs 0.2 |

These are estimates, not billed amounts. The price per call depends on the real model and on token counts.

## Limits

- The harness uses the **mock** LLM provider. It checks the deterministic logic, the rules, the state machine and the TMS write path. It does not measure how a real LLM follows the prompts in each language. Run the harness with the mock for regression; grade the live system with a real provider separately.
- The fake TMS applies the write rules of the sandbox (idempotency key, pincodes, date window, lost responses in unit tests) but it is not the sandbox.
- The gold labels are the pack's own labels. A wrong gold label would count as a failure.
