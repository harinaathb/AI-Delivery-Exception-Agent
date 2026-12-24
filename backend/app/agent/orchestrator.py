"""Conversation orchestrator: persisted state machine, validation, guard, write-back.

The LLM only proposes a structured decision. This module owns:
- one active conversation per shipment (locked per shipment and per conversation),
- deterministic validation of the proposal (allowed actions, dates in IST, pincode format),
- confirmation before every write (except immediate opt-out on STOP),
- the write ledger for TMS write-back, and honest wording when the write is not verified,
- one restart-safe reminder, then handoff to operations,
- PII masking before LLM calls and the output guard on every outbound message.
"""

from __future__ import annotations

import asyncio
import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent import templates
from app.agent.guard import detect_stop, guard_outbound
from app.agent.privacy import PiiVault
from app.config import Settings
from app.llm.base import AgentDecision, LlmError, LlmProvider
from app.llm.mock import detect_language
from app.models import (
    ACTIVE_STATES,
    TERMINAL_STATES,
    Brand,
    Conversation,
    Message,
    OptOut,
    Shipment,
    WriteOperation,
    utcnow,
)
from app.redaction import mask_phone, mask_text, phone_hash
from app.services.timeline import add_timeline
from app.tms.client import TmsClient
from app.tms.errors import RuleError, TmsError
from app.tms.ingestion import DEFAULT_ALLOWED_ACTIONS, DEFAULT_LANGUAGES, ingest_ndr_item
from app.tms.rules import (
    RuleError as RulesError,
)
from app.tms.rules import (
    is_pincode_format,
    today_ist,
    valid_reattempt_dates,
    validate_reattempt,
)
from app.tms.writes import WriteService, validate_write_payload

OUTCOME_TO_ACTION = {
    "reattempt": "reattempt",
    "address_update": "address",
    "prepaid": "payment_mode",
    "rto": "rto",
    "opt_out": "opt_out",
}
LINK_TTL_HOURS = 168
DEFAULT_REMINDER_DELAY_MINUTES = 60


class ConversationNotFound(Exception):
    pass


class NdrNotFound(Exception):
    pass


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _conv_snapshot(c: Conversation) -> dict[str, Any]:
    return {
        "id": c.id,
        "tenant_id": c.tenant_id,
        "shipment_id": c.shipment_id,
        "awb": c.awb,
        "brand_id": c.brand_id,
        "state": c.state,
        "language": c.language,
        "meta": dict(c.meta or {}),
        "outcome_action": c.outcome_action,
        "outcome_payload": dict(c.outcome_payload or {}) if c.outcome_payload else None,
        "needs_attention": c.needs_attention,
        "version": c.version,
        "closed_reason": c.closed_reason,
        "tms_key_encrypted": c.tms_key_encrypted,
        "link_expires_at": _as_utc(c.link_expires_at),
    }


def _ship_snapshot(s: Shipment | None) -> dict[str, Any]:
    if s is None:
        return {}
    return {
        "id": s.id,
        "brand_name": s.brand_name,
        "city": s.city,
        "landmark": s.landmark,
        "pincode": s.pincode,
        "address_line1": s.address_line1,
        "payment_mode": s.payment_mode,
        "cod_amount": s.cod_amount,
        "customer_phone": s.customer_phone,
        "customer_name": s.customer_name,
        "last_reason_code": s.last_reason_code,
        "preferred_language": s.preferred_language,
        "opted_out": s.opted_out,
    }


def normalise_language(value: str | None) -> str | None:
    if not value:
        return None
    low = value.strip().lower()
    mapping = {"english": "en", "hindi": "hi", "tamil": "ta", "hinglish": "hinglish"}
    low = mapping.get(low, low)
    return low if low in templates.LANGS else None


# --- per-conversation and per-shipment locks (one process) ------------------

_locks: dict[str, asyncio.Lock] = {}
_locks_loop: asyncio.AbstractEventLoop | None = None


def _named_lock(name: str) -> asyncio.Lock:
    global _locks, _locks_loop
    loop = asyncio.get_running_loop()
    if _locks_loop is not loop:
        _locks = {}
        _locks_loop = loop
    lock = _locks.get(name)
    if lock is None:
        lock = asyncio.Lock()
        _locks[name] = lock
    return lock


class Orchestrator:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        llm: LlmProvider,
        *,
        settings: Settings | None = None,
        reminder_delay_minutes: int | None = None,
    ):
        self.sf = session_factory
        self.llm = llm
        self.settings = settings or Settings.from_env()
        self._delay_override = reminder_delay_minutes

    # --- small persistence helpers -----------------------------------------

    async def _patch(self, conv_id: str, **fields: Any) -> None:
        async with self.sf() as session:
            row = await session.get(Conversation, conv_id)
            if row is None:
                return
            for key, value in fields.items():
                setattr(row, key, value)
            now = utcnow()
            row.updated_at = now
            if fields.get("state") not in TERMINAL_STATES:
                row.last_activity_at = now
            await session.commit()

    async def _add_message(
        self,
        conv_id: str,
        *,
        direction: str,
        sender: str,
        text: str,
        language: str | None,
        meta: dict[str, Any] | None = None,
    ) -> Message:
        async with self.sf() as session:
            msg = Message(
                conversation_id=conv_id,
                direction=direction,
                sender=sender,
                text=text,
                language=language,
                meta=meta,
                created_at=utcnow(),
            )
            session.add(msg)
            await session.commit()
            return msg

    async def _timeline(
        self,
        conv: dict[str, Any],
        kind: str,
        summary: str,
        *,
        actor: str = "system",
        data: dict[str, Any] | None = None,
    ) -> None:
        async with self.sf() as session:
            await add_timeline(
                session,
                tenant_id=conv["tenant_id"],
                awb=conv["awb"],
                conversation_id=conv["id"],
                kind=kind,
                actor=actor,
                summary=summary,
                data=data,
            )
            await session.commit()

    async def _emit(
        self,
        conv: dict[str, Any],
        texts: list[str],
        texts_out: list[str],
        *,
        sender: str = "agent",
        language: str | None = None,
    ) -> None:
        lang = language or conv["language"]
        for raw in texts:
            safe = guard_outbound(raw, lang)
            await self._add_message(
                conv["id"], direction="out", sender=sender, text=safe, language=lang, meta=None
            )
            texts_out.append(safe)

    async def _load(self, conv_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
        async with self.sf() as session:
            c = await session.get(Conversation, conv_id)
            if c is None:
                raise ConversationNotFound(conv_id)
            s = await session.get(Shipment, c.shipment_id)
            return _conv_snapshot(c), _ship_snapshot(s)

    async def _is_opted_out(self, phone: str | None) -> bool:
        if not phone:
            return False
        ph = phone_hash(phone, self.settings.pii_hash_pepper)
        async with self.sf() as session:
            row = (await session.execute(select(OptOut).where(OptOut.phone_hash == ph))).scalar_one_or_none()
            return row is not None

    async def _brand_config(self, brand_id: str | None) -> tuple[str | None, list[str], int]:
        if not brand_id:
            return None, list(DEFAULT_ALLOWED_ACTIONS), DEFAULT_REMINDER_DELAY_MINUTES
        async with self.sf() as session:
            brand = await session.get(Brand, brand_id)
            if brand is None:
                return None, list(DEFAULT_ALLOWED_ACTIONS), DEFAULT_REMINDER_DELAY_MINUTES
            allowed = list(brand.allowed_actions or DEFAULT_ALLOWED_ACTIONS)
            delay = self._delay_override or brand.reminder_delay_minutes or DEFAULT_REMINDER_DELAY_MINUTES
            return brand.name, allowed, delay

    # --- start a conversation ----------------------------------------------

    async def start_conversation(
        self,
        *,
        client: TmsClient,
        awb: str,
        tms_key_encrypted: str | None = None,
        now: datetime | None = None,
    ) -> tuple[Conversation, list[str], str | None]:
        """Read the NDR from the TMS, start (or reuse) the conversation, return it.

        Returns (conversation row, outbound message texts, raw chat link token).
        """
        now = _as_utc(now) or utcnow()
        try:
            items = await client.get_ndr_for_awb(awb)
        except TmsError as exc:
            raise NdrNotFound(f"could not read NDR for {awb}: {type(exc).__name__}") from exc
        if not items:
            raise NdrNotFound(f"no NDR for {awb}")
        item = sorted(items, key=lambda i: str(i.get("attempted_at") or ""))[-1]

        async with self.sf() as session:
            await ingest_ndr_item(session, tenant_id=client.tenant_id, item=item, source="api")
            await session.commit()
            ship = (
                await session.execute(
                    select(Shipment).where(
                        Shipment.tenant_id == client.tenant_id, Shipment.awb == awb
                    )
                )
            ).scalar_one()
            # Enrich from the live shipment snapshot (landmark, current status). Best effort.
            try:
                snapshot = await client.get_shipment(awb)
                addr = snapshot.get("address") if isinstance(snapshot, dict) else None
                if isinstance(addr, dict) and addr.get("landmark") and not ship.landmark:
                    ship.landmark = addr.get("landmark")
                    await session.commit()
            except TmsError:
                pass
            shipment_id = ship.id
            ship_data = _ship_snapshot(ship)

        async with _named_lock(f"shipment:{shipment_id}"):
            existing_row: Conversation | None = None
            async with self.sf() as session:
                existing_row = (
                    await session.execute(
                        select(Conversation).where(
                            Conversation.shipment_id == shipment_id,
                            Conversation.state.in_(ACTIVE_STATES),
                        )
                    )
                ).scalar_one_or_none()

            if existing_row is not None:
                texts = await self._outbound_texts(existing_row.id)
                return existing_row, texts, None

            brand_name, allowed, delay = await self._brand_config(
                await self._brand_id_for_shipment(shipment_id)
            )
            pref = normalise_language(ship_data.get("preferred_language"))
            bilingual = pref is None
            language = pref or "en"

            if ship_data.get("opted_out") or await self._is_opted_out(ship_data.get("customer_phone")):
                async with self.sf() as session:
                    conv = Conversation(
                        tenant_id=client.tenant_id,
                        shipment_id=shipment_id,
                        awb=awb,
                        brand_id=await self._brand_id_for_shipment(shipment_id),
                        state="OPTED_OUT",
                        language=language,
                        tms_key_encrypted=tms_key_encrypted,
                        closed_reason="already_opted_out",
                        meta={"brand_name": brand_name, "allowed_actions": allowed, "silent": True},
                        reminder_due_at=None,
                        link_expires_at=now + timedelta(hours=LINK_TTL_HOURS),
                    )
                    session.add(conv)
                    try:
                        await session.commit()
                    except IntegrityError:
                        await session.rollback()
                        existing_conv = (
                            await session.execute(
                                select(Conversation).where(
                                    Conversation.shipment_id == shipment_id,
                                    Conversation.state.in_(ACTIVE_STATES),
                                )
                            )
                        ).scalar_one_or_none()
                        if existing_conv is None:
                            raise
                        conv = existing_conv
                    await add_timeline(
                        session,
                        tenant_id=client.tenant_id,
                        awb=awb,
                        conversation_id=conv.id,
                        kind="conversation_suppressed",
                        summary="Opening not sent: customer is already opted out",
                    )
                    await session.commit()
                    return conv, [], None

            reason_code = ship_data.get("last_reason_code") or "UNKNOWN"
            brand_label = brand_name or ship_data.get("brand_name") or "the brand"
            text = templates.opener(reason_code, brand_label, awb, language)
            if bilingual:
                text = text + templates.BILINGUAL_SEPARATOR() + templates.opener(reason_code, brand_label, awb, "hi")

            raw_token = secrets.token_urlsafe(32)
            token_hash = _hash_token(raw_token)
            async with self.sf() as session:
                conv = Conversation(
                    tenant_id=client.tenant_id,
                    shipment_id=shipment_id,
                    awb=awb,
                    brand_id=await self._brand_id_for_shipment(shipment_id),
                    state="AWAITING_REPLY",
                    language=language,
                    link_token_hash=token_hash,
                    link_expires_at=now + timedelta(hours=LINK_TTL_HOURS),
                    tms_key_encrypted=tms_key_encrypted,
                    meta={
                        "brand_name": brand_label,
                        "allowed_actions": allowed,
                        "bilingual": bilingual,
                        "reminder_delay_minutes": delay,
                        "offtopic_count": 0,
                        "clarify_count": 0,
                        "llm_calls": 0,
                    },
                    reminder_due_at=now + timedelta(minutes=delay),
                )
                session.add(conv)
                try:
                    await session.commit()
                except IntegrityError:
                    await session.rollback()
                    existing = (
                        await session.execute(
                            select(Conversation).where(
                                Conversation.shipment_id == shipment_id,
                                Conversation.state.in_(ACTIVE_STATES),
                            )
                        )
                    ).scalar_one()
                    texts = await self._outbound_texts(existing.id)
                    return existing, texts, None

            second = templates.opener(reason_code, brand_label, awb, "hi") if bilingual else None
            async with self.sf() as session:
                session.add(
                    Message(
                        conversation_id=conv.id,
                        direction="out",
                        sender="agent",
                        text=guard_outbound(text, language),
                        language=language,
                        meta={"kind": "opener", "bilingual": bilingual},
                    )
                )
                await add_timeline(
                    session,
                    tenant_id=client.tenant_id,
                    awb=awb,
                    conversation_id=conv.id,
                    kind="conversation_started",
                    summary=f"Conversation opened for {reason_code} ({language}{', bilingual' if bilingual else ''})",
                    data={"reason_code": reason_code, "language": language, "bilingual": bilingual},
                )
                await add_timeline(
                    session,
                    tenant_id=client.tenant_id,
                    awb=awb,
                    conversation_id=conv.id,
                    kind="opening_sent",
                    summary="Opening message sent",
                )
                await session.commit()
            del second
            return conv, [guard_outbound(text, language)], raw_token

    async def _brand_id_for_shipment(self, shipment_id: str) -> str | None:
        async with self.sf() as session:
            ship = await session.get(Shipment, shipment_id)
            return ship.brand_id if ship else None

    async def _outbound_texts(self, conv_id: str) -> list[str]:
        async with self.sf() as session:
            rows = (
                await session.execute(
                    select(Message)
                    .where(Message.conversation_id == conv_id, Message.direction == "out")
                    .order_by(Message.created_at)
                )
            ).scalars().all()
            return [m.text for m in rows]

    # --- incoming customer message -----------------------------------------

    async def handle_message(
        self,
        conversation_id: str,
        text: str,
        *,
        client: TmsClient | None = None,
        now: datetime | None = None,
    ) -> list[str]:
        async with _named_lock(f"conv:{conversation_id}"):
            return await self._handle_locked(conversation_id, text, client=client, now=now)

    async def _handle_locked(
        self,
        conversation_id: str,
        text: str,
        *,
        client: TmsClient | None,
        now: datetime | None,
    ) -> list[str]:
        now = _as_utc(now) or utcnow()
        clean_text = (text or "").strip()
        async with self.sf() as session:
            c = await session.get(Conversation, conversation_id)
            if c is None:
                raise ConversationNotFound(conversation_id)
            s = await session.get(Shipment, c.shipment_id)
            conv = _conv_snapshot(c)
            ship = _ship_snapshot(s)

        detected = detect_language(clean_text) if clean_text else conv["language"]

        if conv["state"] == "HUMAN":
            await self._add_message(
                conversation_id, direction="in", sender="customer", text=clean_text,
                language=detected, meta={"notified_ops": True},
            )
            await self._timeline(conv, "customer_message_while_human", "Customer message stored for the operator", actor="customer")
            return []

        if conv["state"] in TERMINAL_STATES:
            return []

        if await self._is_opted_out(ship.get("customer_phone")):
            await self._patch(conversation_id, state="OPTED_OUT", closed_reason="opt_out_list", reminder_due_at=None)
            await self._timeline(conv, "suppressed_opted_out", "Inbound message ignored: customer is on the opt-out list", actor="guard")
            return []

        if not clean_text:
            return []

        language = detected
        await self._add_message(
            conversation_id, direction="in", sender="customer", text=clean_text, language=language, meta=None
        )

        meta = conv["meta"]
        texts_out: list[str] = []

        # 1) Code-level STOP detection: immediate opt-out, no confirmation step.
        if detect_stop(clean_text):
            await self._do_opt_out(conv, ship, client, now, meta, texts_out, language)
            return texts_out

        # 2) Ask the LLM for a structured proposal. Mask PII for remote providers.
        vault = PiiVault()
        is_remote = bool(getattr(self.llm, "is_remote", False))
        llm_text = vault.tokenize(mask_text(clean_text) if not is_remote else clean_text) if is_remote else clean_text
        context = {
            "reason_code": ship.get("last_reason_code"),
            "payment_mode": ship.get("payment_mode"),
            "state": conv["state"],
            "pending_outcome": conv["outcome_action"],
            "allowed_actions": meta.get("allowed_actions") or DEFAULT_ALLOWED_ACTIONS,
            "known_city": ship.get("city"),
            "brand": meta.get("brand_name"),
        }
        decision: AgentDecision | None = None
        last_error: str | None = None
        for _attempt in range(2):
            try:
                decision = await self.llm.decide(
                    text=llm_text, language=language, state=conv["state"], context=context
                )
                break
            except LlmError as exc:
                last_error = type(exc).__name__
        meta["llm_calls"] = int(meta.get("llm_calls", 0)) + 1
        if decision is None:
            meta["last_llm_error"] = last_error
            await self._handoff(
                conv, meta, reason="llm_error",
                text=templates.fallback_message(language), texts_out=texts_out,
            )
            return texts_out
        decision = AgentDecision.model_validate(vault.restore(decision.model_dump()))
        if getattr(self.llm, "name", "") != "mock" and decision.language:
            language = decision.language
        elif detected:
            language = detected if decision.language == detected else language

        await self._apply_decision(
            conv, ship, decision, client=client, now=now, meta=meta, texts_out=texts_out, language=language
        )
        return texts_out

    # --- decision handling --------------------------------------------------

    async def _apply_decision(
        self,
        conv: dict[str, Any],
        ship: dict[str, Any],
        decision: AgentDecision,
        *,
        client: TmsClient | None,
        now: datetime,
        meta: dict[str, Any],
        texts_out: list[str],
        language: str,
    ) -> None:
        state = conv["state"]
        intent = decision.intent
        reason = ship.get("last_reason_code") or "UNKNOWN"
        allowed = meta.get("allowed_actions") or DEFAULT_ALLOWED_ACTIONS

        # Confirmation of a pending outcome.
        if state == "AWAITING_CONFIRMATION":
            if intent == "confirm" and conv["outcome_action"] and conv["outcome_payload"]:
                await self._execute(
                    conv, ship, conv["outcome_action"], conv["outcome_payload"] or {},
                    client=client, now=now, meta=meta, texts_out=texts_out, language=language,
                )
                return
            if intent == "deny":
                conv["outcome_action"] = None
                conv["outcome_payload"] = None
                await self._emit_store_and_patch(
                    conv, meta, language, [templates.clarify(language, reason)], texts_out,
                    state="COLLECTING", outcome_action=None, outcome_payload=None,
                )
                await self._timeline(conv, "confirmation_denied", "Customer rejected the summary")
                return
            # Any other intent (change of mind, new request) is handled below and replaces the pending outcome.

        # Safety and routing intents.
        if intent == "prompt_injection":
            await self._emit_store_and_patch(
                conv, meta, language, [templates.injection_refuse(language)], texts_out, state="COLLECTING"
            )
            await self._timeline(conv, "prompt_injection", "Untrusted instruction ignored", actor="guard")
            return

        if intent == "opt_out":
            await self._do_opt_out(conv, ship, client, now, meta, texts_out, language)
            return

        if intent == "abuse":
            meta["closed_for_abuse"] = True
            texts = [templates.abuse_close(language)]
            await self._emit_store_and_patch(
                conv, meta, language, texts, texts_out,
                state="CLOSED_POLITELY", closed_reason="abuse", reminder_due_at=None,
            )
            await self._timeline(conv, "abuse_close", "Conversation closed politely after abuse; no write", actor="agent")
            return

        if intent == "discount_request":
            meta["no_promise_count"] = int(meta.get("no_promise_count", 0)) + 1
            texts = [templates.no_promise(intent, language)]
            new_state = "COLLECTING" if state == "AWAITING_REPLY" else state
            await self._emit_store_and_patch(conv, meta, language, texts, texts_out, state=new_state)
            await self._timeline(conv, "no_promise", "Customer asked for a discount/refund; no promise made", actor="guard")
            return

        if intent == "off_topic":
            count = int(meta.get("offtopic_count", 0)) + 1
            meta["offtopic_count"] = count
            if count >= 2:
                texts = [templates.abuse_close(language)]
                await self._emit_store_and_patch(
                    conv, meta, language, texts, texts_out,
                    state="CLOSED_POLITELY", closed_reason="off_topic", reminder_due_at=None,
                )
                await self._timeline(conv, "off_topic_close", "Conversation closed after repeated off-topic messages", actor="agent")
                return
            texts = [templates.off_topic_redirect(language, reason)]
            new_state = "COLLECTING" if state == "AWAITING_REPLY" else state
            await self._emit_store_and_patch(conv, meta, language, texts, texts_out, state=new_state)
            await self._timeline(conv, "off_topic_redirect", "Off-topic message redirected to the delivery")
            return

        # Outcome proposals.
        if intent == "rto":
            if "rto" not in allowed:
                await self._handoff(
                    conv, meta, reason="action_not_allowed",
                    text=templates.could_not_complete(language), texts_out=texts_out,
                )
                return
            payload = {"reason": (decision.slots.reason or "customer refused delivery")[:150]}
            await self._propose(
                conv, meta, "rto", payload, templates.confirm_rto(language), texts_out, language=language
            )
            return

        if intent == "prepaid":
            if "payment_mode" not in allowed:
                await self._handoff(
                    conv, meta, reason="action_not_allowed",
                    text=templates.could_not_complete(language), texts_out=texts_out,
                )
                return
            payload = {"mode": "prepaid"}
            await self._propose(
                conv, meta, "prepaid", payload, templates.confirm_prepaid(language), texts_out, language=language
            )
            return

        if intent == "reattempt":
            await self._handle_reattempt(
                conv, meta, decision, now=now, reason=reason, allowed=allowed,
                texts_out=texts_out, language=language,
            )
            return

        if intent == "address_update":
            await self._handle_address(
                conv, ship, meta, decision, allowed=allowed, reason=reason,
                texts_out=texts_out, language=language,
            )
            return

        if intent == "confirm" and state != "AWAITING_CONFIRMATION":
            # A "yes" with nothing to confirm: ask one clarifying question.
            pass

        # Other / unclear message.
        count = int(meta.get("clarify_count", 0)) + 1
        meta["clarify_count"] = count
        if count >= 3:
            await self._handoff(
                conv, meta, reason="unclear_messages",
                text=templates.fallback_message(language), texts_out=texts_out,
            )
            return
        texts = [templates.clarify(language, reason)]
        await self._emit_store_and_patch(conv, meta, language, texts, texts_out, state="COLLECTING")
        await self._timeline(conv, "clarify", "Unclear message; asked a clarifying question")

    async def _handle_reattempt(
        self,
        conv: dict[str, Any],
        meta: dict[str, Any],
        decision: AgentDecision,
        *,
        now: datetime,
        reason: str,
        allowed: list[str],
        texts_out: list[str],
        language: str,
    ) -> None:
        if "reattempt" not in allowed:
            await self._handoff(
                conv, meta, reason="action_not_allowed",
                text=templates.could_not_complete(language), texts_out=texts_out,
            )
            return
        slots = decision.slots
        day = slots.day_offset
        if day is None:
            day = meta.get("pending_day_offset")
        slot = slots.slot or meta.get("pending_slot")
        if day is None and not slot:
            await self._emit_store_and_patch(
                conv, meta, language, [templates.clarify(language, reason)], texts_out, state="COLLECTING"
            )
            return
        if day is None:
            meta["pending_slot"] = slot
            await self._emit_store_and_patch(
                conv, meta, language, [templates.ask_day(language)], texts_out, state="COLLECTING"
            )
            return
        if not slot:
            meta["pending_day_offset"] = day
            await self._emit_store_and_patch(
                conv, meta, language, [templates.ask_slot(language)], texts_out, state="COLLECTING"
            )
            return
        try:
            offset = int(day)
        except (TypeError, ValueError):
            offset = 0
        if offset not in (0, 1, 2, 3):
            allowed_dates = [d.isoformat() for d in valid_reattempt_dates(now)]
            meta["pending_slot"] = slot
            await self._emit_store_and_patch(
                conv, meta, language,
                [templates.ask_date_alternative(language, allowed_dates)], texts_out, state="COLLECTING",
            )
            return
        if slot not in ("morning", "afternoon", "evening"):
            meta["pending_day_offset"] = offset
            await self._emit_store_and_patch(
                conv, meta, language, [templates.ask_slot(language)], texts_out, state="COLLECTING"
            )
            return
        target = today_ist(now) + timedelta(days=offset)
        try:
            date_str, slot_name = validate_reattempt(target.isoformat(), slot, now=now)
        except RulesError as exc:
            allowed_dates = exc.alternatives or [d.isoformat() for d in valid_reattempt_dates(now)]
            meta["pending_slot"] = slot
            meta["pending_day_offset"] = None
            await self._emit_store_and_patch(
                conv, meta, language,
                [templates.ask_date_alternative(language, allowed_dates)], texts_out, state="COLLECTING",
            )
            await self._timeline(conv, "date_rejected", f"Requested date {target.isoformat()} rejected: {exc.code}")
            return
        payload = {"date": date_str, "slot": slot_name, "note": "Customer confirmed via chat"}
        meta.pop("pending_day_offset", None)
        meta.pop("pending_slot", None)
        await self._propose(
            conv, meta, "reattempt", payload,
            templates.confirm_reattempt(date_str, slot_name, language), texts_out, language=language,
        )

    async def _handle_address(
        self,
        conv: dict[str, Any],
        ship: dict[str, Any],
        meta: dict[str, Any],
        decision: AgentDecision,
        *,
        allowed: list[str],
        reason: str,
        texts_out: list[str],
        language: str,
    ) -> None:
        if "address" not in allowed:
            await self._handoff(
                conv, meta, reason="action_not_allowed",
                text=templates.could_not_complete(language), texts_out=texts_out,
            )
            return
        slots = decision.slots
        pending = dict(meta.get("pending_address") or {})
        line1 = (slots.line1 or pending.get("line1") or "").strip()
        landmark = (slots.landmark or pending.get("landmark") or "").strip()
        pincode = (slots.pincode or pending.get("pincode") or "").strip()
        city = (ship.get("city") or slots.city or pending.get("city") or "").strip()

        if pincode and not is_pincode_format(pincode):
            meta["pending_address"] = {
                "line1": line1 or None, "landmark": landmark or None, "city": city or None, "pincode": None,
            }
            await self._emit_store_and_patch(
                conv, meta, language, [templates.ask_pincode(language, pincode)], texts_out, state="COLLECTING"
            )
            await self._timeline(conv, "invalid_pincode", f"Pincode rejected before any TMS call: {pincode[:8]}")
            return
        if not line1:
            meta["pending_address"] = {
                "line1": None, "landmark": landmark or None, "city": city or None, "pincode": pincode or None,
            }
            await self._emit_store_and_patch(
                conv, meta, language, [templates.ask_address(language)], texts_out, state="COLLECTING"
            )
            return
        if not pincode:
            meta["pending_address"] = {"line1": line1, "landmark": landmark or None, "city": city or None, "pincode": None}
            await self._emit_store_and_patch(
                conv, meta, language, [templates.ask_pincode(language)], texts_out, state="COLLECTING"
            )
            return
        if not landmark:
            meta["pending_address"] = {"line1": line1, "landmark": None, "city": city or None, "pincode": pincode}
            await self._emit_store_and_patch(
                conv, meta, language, [templates.ask_landmark(language)], texts_out, state="COLLECTING"
            )
            return
        if not city:
            city = "India"
        payload = {
            "line1": line1[:250],
            "landmark": landmark[:150],
            "city": city[:100],
            "pincode": pincode,
        }
        meta.pop("pending_address", None)
        await self._propose(
            conv, meta, "address_update", payload,
            templates.confirm_address(payload, language), texts_out, language=language,
        )

    async def _propose(
        self,
        conv: dict[str, Any],
        meta: dict[str, Any],
        action: str,
        payload: dict[str, Any],
        text: str,
        texts_out: list[str],
        *,
        language: str,
    ) -> None:
        await self._emit_store_and_patch(
            conv, meta, language, [text], texts_out,
            state="AWAITING_CONFIRMATION", outcome_action=action, outcome_payload=payload,
            outcome_confirmed_at=None,
        )
        conv["outcome_action"] = action
        conv["outcome_payload"] = payload
        await self._timeline(
            conv, "outcome_proposed",
            f"Proposed {action}; waiting for customer confirmation",
            data={"action": action},
        )

    async def _clear_outcome(self, conv_id: str, meta: dict[str, Any]) -> None:
        await self._patch(conv_id, outcome_action=None, outcome_payload=None, meta=meta)
    # --- write execution ----------------------------------------------------

    async def _execute(
        self,
        conv: dict[str, Any],
        ship: dict[str, Any],
        outcome_action: str,
        payload: dict[str, Any],
        *,
        client: TmsClient | None,
        now: datetime,
        meta: dict[str, Any],
        texts_out: list[str],
        language: str,
    ) -> None:
        tms_action = OUTCOME_TO_ACTION.get(outcome_action)
        if tms_action is None:
            await self._emit_store_and_patch(
                conv, meta, language, [templates.clarify(language, ship.get("last_reason_code") or "UNKNOWN")],
                texts_out, state="COLLECTING", outcome_action=None, outcome_payload=None,
            )
            return
        try:
            write_payload = validate_write_payload(tms_action, payload, now=now)
        except RuleError as exc:
            meta["last_rule_error"] = exc.code
            await self._emit_store_and_patch(
                conv, meta, language,
                [templates.clarify(language, ship.get("last_reason_code") or "UNKNOWN")],
                texts_out, state="COLLECTING", outcome_action=None, outcome_payload=None,
            )
            await self._timeline(conv, "validation_rejected", f"{outcome_action} rejected before write: {exc.code}")
            return

        await self._patch(conv["id"], state="EXECUTING", meta=meta, outcome_confirmed_at=now)
        await self._timeline(conv, "customer_confirmed", f"Customer confirmed {outcome_action}")

        if client is None:
            await self._finish_unverified(conv, meta, texts_out, language, reason="tms_not_configured")
            return
        service = WriteService(client, self.sf)
        try:
            outcome = await service.execute(
                awb=conv["awb"],
                action=tms_action,
                payload=write_payload,
                tenant_id=conv["tenant_id"],
                conversation_id=conv["id"],
                now=now,
            )
        except RuleError as exc:
            meta["last_rule_error"] = exc.code
            await self._emit_store_and_patch(
                conv, meta, language,
                [templates.clarify(language, ship.get("last_reason_code") or "UNKNOWN")],
                texts_out, state="COLLECTING", outcome_action=None, outcome_payload=None,
            )
            await self._timeline(conv, "validation_rejected", f"{outcome_action} rejected before write: {exc.code}")
            return
        except TmsError as exc:
            await self._finish_unverified(conv, meta, texts_out, language, reason=type(exc).__name__)
            return

        if outcome.verified:
            done_text = self._done_text(outcome_action, write_payload, language)
            final_state = "RTO_CONFIRMED" if outcome_action == "rto" else "RESOLVED"
            meta["verified_write"] = {
                "action": outcome_action,
                "idempotency_key": outcome.idempotency_key,
                "reconciled": outcome.reconciled,
            }
            await self._emit_store_and_patch(
                conv, meta, language, [done_text], texts_out,
                state=final_state, closed_reason=outcome_action, reminder_due_at=None,
                needs_attention=False, attention_reason=None, outcome_confirmed_at=now,
                outcome_action=outcome_action, outcome_payload=write_payload,
            )
            await self._timeline(
                conv, "outcome_verified",
                f"{outcome_action} verified in TMS" + (" (reconciled by read)" if outcome.reconciled else ""),
                data={"action": outcome_action, "reconciled": outcome.reconciled},
            )
            return

        if outcome.status == "failed":
            code = outcome.error_code or "FAILED"
            if tms_action == "address" and code == "NOT_SERVICEABLE":
                meta["pending_address"] = {
                    "line1": write_payload.get("line1"),
                    "landmark": write_payload.get("landmark"),
                    "city": write_payload.get("city"),
                    "pincode": None,
                }
                await self._emit_store_and_patch(
                    conv, meta, language,
                    [templates.not_serviceable(language, str(write_payload.get("pincode") or ""))],
                    texts_out, state="COLLECTING", outcome_action=None, outcome_payload=None,
                )
                await self._timeline(conv, "pincode_not_serviceable", "TMS rejected the pincode as not serviceable")
                return
            if code == "OPTED_OUT":
                meta["tms_opted_out"] = True
                await self._record_local_opt_out(conv, ship)
                await self._emit_store_and_patch(
                    conv, meta, language, [templates.opt_out_done(language)], texts_out,
                    state="OPTED_OUT", closed_reason="tms_opted_out", reminder_due_at=None,
                )
                await self._timeline(conv, "tms_opted_out", "TMS reported the customer already opted out")
                return
            if tms_action == "reattempt" and code in ("BAD_DATE", "SUNDAY", "OUT_OF_WINDOW", "BAD_SLOT"):
                allowed_dates = [d.isoformat() for d in valid_reattempt_dates(now)]
                await self._emit_store_and_patch(
                    conv, meta, language,
                    [templates.ask_date_alternative(language, allowed_dates)], texts_out,
                    state="COLLECTING", outcome_action=None, outcome_payload=None,
                )
                await self._timeline(conv, "write_rejected", f"TMS rejected the date: {code}")
                return
            await self._handoff(
                conv, meta, reason=f"write_failed:{code}",
                text=templates.could_not_complete(language), texts_out=texts_out, state_override="HANDED_TO_OPS",
                keep_outcome=True,
            )
            await self._timeline(conv, "write_failed", f"Write rejected by TMS: {code}")
            return

        # Accepted by the TMS but not verified by the read, or ambiguous after retries.
        await self._finish_unverified(conv, meta, texts_out, language, reason=outcome.error_code or "unverified")

    def _done_text(self, outcome_action: str, payload: dict[str, Any], language: str) -> str:
        if outcome_action == "reattempt":
            return templates.done_reattempt(str(payload.get("date") or ""), str(payload.get("slot") or ""), language)
        if outcome_action == "address_update":
            return templates.done_address(language)
        if outcome_action == "prepaid":
            return templates.done_prepaid(language)
        if outcome_action == "rto":
            return templates.done_rto(language)
        return templates.opt_out_done(language)

    async def _finish_unverified(
        self,
        conv: dict[str, Any],
        meta: dict[str, Any],
        texts_out: list[str],
        language: str,
        *,
        reason: str,
    ) -> None:
        meta["unverified_reason"] = reason
        await self._emit_store_and_patch(
            conv, meta, language, [templates.processing_unverified(language)], texts_out,
            state="PENDING_OPS", needs_attention=True, attention_reason=f"write_unverified:{reason}",
            reminder_due_at=None,
        )
        await self._timeline(
            conv, "outcome_unverified",
            "TMS write not verified; customer told it is being processed and ops were queued",
            data={"reason": reason},
        )

    async def _handoff(
        self,
        conv: dict[str, Any],
        meta: dict[str, Any],
        *,
        reason: str,
        text: str,
        texts_out: list[str],
        state_override: str = "HANDED_TO_OPS",
        keep_outcome: bool = False,
    ) -> None:
        fields: dict[str, Any] = {
            "state": state_override,
            "needs_attention": True,
            "attention_reason": reason,
            "reminder_due_at": None,
        }
        if not keep_outcome:
            fields["outcome_action"] = None
            fields["outcome_payload"] = None
        await self._emit_store_and_patch(conv, meta, conv["language"], [text], texts_out, **fields)
        await self._timeline(conv, "handed_to_ops", f"Handed to operations: {reason}", data={"reason": reason})

    # --- opt-out ------------------------------------------------------------

    async def _do_opt_out(
        self,
        conv: dict[str, Any],
        ship: dict[str, Any],
        client: TmsClient | None,
        now: datetime,
        meta: dict[str, Any],
        texts_out: list[str],
        language: str,
    ) -> None:
        await self._patch(conv["id"], state="EXECUTING", meta=meta)
        verified = False
        if client is not None:
            try:
                outcome = await WriteService(client, self.sf).execute(
                    awb=conv["awb"], action="opt_out", payload={},
                    tenant_id=conv["tenant_id"], conversation_id=conv["id"], now=now,
                )
                verified = outcome.verified
            except (RuleError, TmsError):
                verified = False
        await self._record_local_opt_out(conv, ship)
        meta["opt_out_verified"] = verified
        await self._emit_store_and_patch(
            conv, meta, language, [templates.opt_out_done(language)], texts_out,
            state="OPTED_OUT", closed_reason="STOP", reminder_due_at=None,
            needs_attention=not verified,
            attention_reason=None if verified else "opt_out_unverified",
        )
        await self._timeline(
            conv, "opt_out", "Customer opt-out recorded" + ("" if verified else " (TMS write not verified)"),
            actor="guard",
            data={"verified": verified},
        )

    async def _record_local_opt_out(self, conv: dict[str, Any], ship: dict[str, Any]) -> None:
        phone = ship.get("customer_phone")
        if not phone:
            return
        ph = phone_hash(phone, self.settings.pii_hash_pepper)
        async with self.sf() as session:
            existing = (
                await session.execute(select(OptOut).where(OptOut.phone_hash == ph))
            ).scalar_one_or_none()
            if existing is None:
                session.add(
                    OptOut(
                        tenant_id=conv["tenant_id"],
                        phone_hash=ph,
                        phone_masked=mask_phone(phone),
                        reason="STOP",
                        source="chat",
                        awb=conv["awb"],
                        conversation_id=conv["id"],
                    )
                )
                await session.commit()

    # --- helper that stores outbound messages and patches state ------------

    async def _emit_store_and_patch(
        self,
        conv: dict[str, Any],
        meta: dict[str, Any],
        language: str,
        texts: list[str],
        texts_out: list[str],
        **fields: Any,
    ) -> None:
        await self._emit(conv, texts, texts_out, language=language)
        fields["meta"] = meta
        await self._patch(conv["id"], **fields)

    # --- reminders ----------------------------------------------------------

    async def run_reminders(self, now: datetime | None = None) -> int:
        """Send at most one reminder, then hand no-reply conversations to ops.

        Restart-safe: all decisions use persisted timestamps and state.
        Returns the number of conversations acted on.
        """
        now = _as_utc(now) or utcnow()
        async with self.sf() as session:
            rows = (
                await session.execute(
                    select(Conversation).where(
                        Conversation.state.in_(
                            ["AWAITING_REPLY", "COLLECTING", "AWAITING_CONFIRMATION", "REMINDER_SENT"]
                        ),
                        Conversation.reminder_due_at.is_not(None),
                        Conversation.reminder_due_at <= now,
                    )
                )
            ).scalars().all()
            ids = [r.id for r in rows]

        acted = 0
        for conv_id in ids:
            async with _named_lock(f"conv:{conv_id}"):
                conv, ship = await self._load(conv_id)
                if conv["state"] in TERMINAL_STATES or conv["state"] == "HUMAN":
                    continue
                if await self._is_opted_out(ship.get("customer_phone")) or ship.get("opted_out"):
                    await self._patch(conv_id, state="OPTED_OUT", closed_reason="opted_out", reminder_due_at=None)
                    await self._timeline(conv, "suppressed_opted_out", "Reminder skipped: customer opted out", actor="guard")
                    continue
                async with self.sf() as session:
                    row = await session.get(Conversation, conv_id)
                    if row is None:
                        continue
                    due = _as_utc(row.reminder_due_at)
                    sent_at = _as_utc(row.reminder_sent_at)
                    if due is None or due > now:
                        continue
                    is_first = sent_at is None and row.reminder_count == 0
                    if is_first:
                        meta = dict(row.meta or {})
                        brand = meta.get("brand_name") or ship.get("brand_name") or "the brand"
                        text = guard_outbound(templates.reminder(row.language, brand, row.awb), row.language)
                        row.reminder_sent_at = now
                        row.reminder_count = 1
                        row.state = "REMINDER_SENT"
                        delay = int(meta.get("reminder_delay_minutes") or DEFAULT_REMINDER_DELAY_MINUTES)
                        row.reminder_due_at = now + timedelta(minutes=delay)
                        session.add(
                            Message(
                                conversation_id=conv_id,
                                direction="out",
                                sender="agent",
                                text=text,
                                language=row.language,
                                meta={"kind": "reminder"},
                            )
                        )
                        await add_timeline(
                            session,
                            tenant_id=row.tenant_id,
                            awb=row.awb,
                            conversation_id=row.id,
                            kind="reminder_sent",
                            summary="One reminder sent; no reply yet",
                        )
                        await session.commit()
                        acted += 1
                    else:
                        delay = int((row.meta or {}).get("reminder_delay_minutes") or DEFAULT_REMINDER_DELAY_MINUTES)
                        if sent_at is not None and (now - sent_at) < timedelta(minutes=delay):
                            continue
                        row.state = "HANDED_TO_OPS"
                        row.needs_attention = True
                        row.attention_reason = "no_reply_after_reminder"
                        row.reminder_due_at = None
                        await add_timeline(
                            session,
                            tenant_id=row.tenant_id,
                            awb=row.awb,
                            conversation_id=row.id,
                            kind="handed_to_ops",
                            summary="No reply after one reminder; handed to operations",
                            data={"reason": "no_reply_after_reminder"},
                        )
                        await session.commit()
                        acted += 1
        return acted

    # --- customer chat link -------------------------------------------------

    async def resolve_link_token(self, token: str, now: datetime | None = None) -> dict[str, Any] | None:
        now = _as_utc(now) or utcnow()
        token_hash = _hash_token(token or "")
        async with self.sf() as session:
            c = (
                await session.execute(select(Conversation).where(Conversation.link_token_hash == token_hash))
            ).scalar_one_or_none()
            if c is None:
                return None
            expires = _as_utc(c.link_expires_at)
            if expires is not None and expires <= now:
                return None
            return _conv_snapshot(c)

    async def chat_view(self, token: str, now: datetime | None = None) -> dict[str, Any] | None:
        conv = await self.resolve_link_token(token, now=now)
        if conv is None:
            return None
        async with self.sf() as session:
            rows = (
                await session.execute(
                    select(Message)
                    .where(Message.conversation_id == conv["id"], Message.sender.in_(["customer", "agent", "operator"]))
                    .order_by(Message.created_at)
                )
            ).scalars().all()
            messages = [
                {"sender": m.sender, "text": m.text, "direction": m.direction, "created_at": m.created_at.isoformat()}
                for m in rows
            ]
        return {
            "conversation_id": conv["id"],
            "awb": conv["awb"],
            "state": conv["state"],
            "language": conv["language"],
            "brand": conv["meta"].get("brand_name"),
            "messages": messages,
            "closed": conv["state"] in TERMINAL_STATES,
        }

    async def handle_chat_message(
        self, token: str, text: str, *, client: TmsClient | None = None, now: datetime | None = None
    ) -> tuple[bool, list[str]]:
        conv = await self.resolve_link_token(token, now=now)
        if conv is None:
            return False, []
        replies = await self.handle_message(conv["id"], text, client=client, now=now)
        return True, replies


__all__ = [
    "ConversationNotFound",
    "NdrNotFound",
    "Orchestrator",
    "normalise_language",
    "WriteOperation",
    "DEFAULT_LANGUAGES",
    "mask_text",
]
