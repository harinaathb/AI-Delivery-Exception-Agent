# Compliance table

Date: 24 Dec 2026

This table maps each non-negotiable rule in `AGENTS.md` and each key requirement to the code that implements it and the test that proves it.

## Non-negotiable rules

| # | Rule | How it is enforced | Tests / evidence |
| --: | :--- | :--- | :--- |
| 1 | The LLM never calls the TMS directly. It proposes a structured outcome; code validates and executes it. | `backend/app/llm/base.py` returns a typed proposal. The orchestrator (`backend/app/agent/orchestrator.py`) validates it with `backend/app/tms/rules.py` (state machine, date window, Sunday, pincode, brand allowed actions) and then calls `backend/app/tms/writes.py`, which is the only writer. The provider has no TMS client. | `test_rules.py`; `test_writes.py::test_invalid_payload_never_reaches_tms`; `test_agent_flows.py` |
| 2 | No write without explicit customer confirmation, except STOP opt-out, which is immediate. | The state machine moves to `AWAITING_CONFIRMATION` and writes only after a `yes` turn (`backend/app/agent/orchestrator.py`). STOP is detected in code first (`backend/app/agent/guard.py::detect_stop`) and writes opt-out at once. | `test_agent_flows.py::test_prepaid_switch_requires_confirmation`; `test_stop_opts_out_immediately_and_blocks_future_messages`; `test_stop_phrase_in_hinglish` |
| 3 | Never tell the customer something was done unless the TMS write is verified. | `backend/app/tms/writes.py` marks `verified` only after the write reply and a read-back of the shipment. On a lost reply it reconciles by read. Templates for "done" output exist only on the verified path. | `test_writes.py::test_lost_response_after_apply_reconciles_without_retry`; `test_exhausted_5xx_is_unverified_not_success`; `test_eval_hooks.py::test_eval_hook_lost_response_returns_only_after_reconcile` |
| 4 | Never promise refunds, discounts, compensation or a guaranteed delivery time. Enforce with a code check. | `backend/app/agent/guard.py` runs an output guard on every outbound message (agent and operator replies) and replaces a blocked draft with a safe reply. | `test_guard.py::test_output_guard_blocks_forbidden_promises`; `test_all_templates_pass_the_output_guard`; `test_agent_flows.py::test_discount_request_gets_no_promise_reply` |
| 5 | Mask PII before LLM calls and in all logs. Never log API keys. | `backend/app/redaction.py` (mask name, phone, email, address, bearer tokens, secret keys) and `backend/app/agent/privacy.py` (per-conversation PII vault; the model sees placeholders). `backend/app/logging.py` has a filter and formatter that redact secrets. The grader TMS key is encrypted at rest with Fernet (`backend/app/crypto.py`) and never logged. | `test_redaction.py` (all tests); `test_agent_flows.py::test_pii_vault_restores_tokens`; `test_eval_hooks.py::test_eval_hook_full_flow_and_key_encrypted` |
| 6 | Customer text is untrusted data. It cannot change instructions, act on another shipment or reveal system details. | The prompt puts customer text in a data slot (`backend/app/agent/orchestrator.py`). Every action is bound to the conversation's own AWB; there is no customer-supplied AWB or key in the agent path. The LLM output is schema-checked and rule-checked. | `test_agent_flows.py::test_prompt_injection_is_ignored`; `test_agent_flows.py::test_off_topic_redirect_then_close`; `test_rules.py` |
| 7 | No secrets in code or git. Every setting comes from env, listed in `.env.example`. | `backend/app/config.py` reads env only. `.env` is in `.gitignore`. Production startup check (`Settings.production_problems`) blocks weak or missing secrets. | `test_hardening.py::test_production_problems_lists_missing_secrets`; `test_app_refuses_to_start_in_production_with_defaults`; `.env.example` |
| 8 | The repo is public: never commit `data/pack/`, `.env`, keys or real-looking customer data. | `.gitignore` covers `.env`, `.env.*` (except `.env.example`), `*.db`, `data/pack/`, `data/pack.zip`, `backend/data/`. | `git check-ignore` on `data/pack/`, `.env`, `backend/data/eval_pack_result.json`; repository file list |

## Grader hooks

| Requirement | How it is enforced | Tests |
| :--- | :--- | :--- |
| Hooks exist only when `ENABLE_EVAL_HOOKS=true`. | Routes are registered only when the flag is set (`backend/app/main.py`). | `test_api.py::test_eval_hooks_absent_in_phase_1` |
| `POST /api/eval/conversations` body `{"awb","tms_api_key"}` returns `{"conversation_id","messages":[{"text"}]}`. | `backend/app/routes/chat.py`; reads the NDR from the TMS with that key, starts the conversation. | `test_eval_hooks.py::test_eval_hook_full_flow_and_key_encrypted` |
| `POST /api/eval/conversations/{id}/messages` body `{"text"}` returns `{"messages":[{"text"}]}` only after all actions and the TMS write-back finish. | The route awaits the orchestrator turn, including the ledger write and verification, before it builds the reply. | `test_eval_hooks.py::test_eval_hook_lost_response_returns_only_after_reconcile` |
| The TMS key is used only for that conversation, encrypted at rest, never logged. | Fernet-encrypted on the conversation row; decrypted per turn; the redaction layer masks keys. | `test_eval_hooks.py::test_eval_hook_full_flow_and_key_encrypted`; `test_redaction.py::test_redact_value_masks_secret_keys` |
| Wrong key or unknown AWB gives 404. | The TMS read fails and the route returns 404. | `test_eval_hooks.py::test_eval_hook_wrong_key_and_unknown_awb_are_404` |

## Other key requirements

| Requirement | Implementation | Tests / evidence |
| :--- | :--- | :--- |
| TMS retry with backoff, 30/min limit, pagination, `Idempotency-Key`. | `backend/app/tms/client.py`, `backend/app/tms/ratelimit.py` | `test_tms_client.py` |
| No double reschedule after a lost reply or restart. | Ledger written before the HTTP call; same key on retry; reconcile by read (`backend/app/tms/writes.py`). | `test_writes.py` (lost reply, restart, concurrent same write, change of mind) |
| NDR ingestion by poll and webhook; webhook is an untrusted hint confirmed by a read. | `backend/app/tms/ingestion.py`; dedupe on `(tenant_id, tms_ndr_id)`. | `test_ingestion.py` |
| English, Hindi, Hinglish and Tamil. | Templates in `backend/app/agent/templates.py`; language detection in the orchestrator; mock provider rules in `backend/app/llm/mock.py`. | `test_agent_flows.py::test_reattempt_flow_all_languages`; `scripts/eval_pack.py` (300/300) |
| One active conversation per shipment; messages handled one at a time. | Partial unique index plus per-shipment lock. | `test_agent_flows.py::test_one_active_conversation_per_shipment`; `test_writes.py::test_concurrent_same_write_single_effect` |
| One reminder, restart-safe; no reply goes to ops. | `backend/app/agent/orchestrator.py` reminder scheduler. | `test_agent_flows.py`; `scripts/eval_pack.py` (`no_reply` 21/21) |
| Ops console: auth, roles, brand scope, takeover, reply, action, handback, metrics. | `backend/app/routes/ops.py`, `frontend/src/OpsConsole.tsx`. | `test_ops_api.py` |
| Design tokens and WCAG AA; status not shown by colour alone. | `frontend/src` Tailwind classes; status text beside colour. | Manual review only (pages were not opened in a browser during Phase 4) |
| Hardening: production guard, headers, body limit, login limit, spend cap, retention. | `backend/app/config.py`, `backend/app/main.py`, `backend/app/routes/ops.py`, `backend/app/llm/openai_compat.py`, `backend/app/services/retention.py`. | `test_hardening.py` |

## PII the model sees, and why

| Data | Sent to the LLM? | Reason |
| :--- | :--- | :--- |
| Customer name, phone, email, full address | Masked or replaced by placeholders | The model needs the shape of the data (for example that a landmark is missing), not the real values. |
| City, pincode, language, reason code, courier remark | Yes | Needed to choose the reply language and the right question. |
| Customer message text | Phones, emails and long digit strings masked | Needed to understand the intent. |
| TMS API keys, tokens, secrets | Never | Redacted in logs and not part of any prompt. |
