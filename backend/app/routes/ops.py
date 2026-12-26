"""Ops console API: auth, conversation list/detail, takeover, reply, actions,
handback, needs-attention queue, metrics and per-brand config.

Auth: ``Authorization: Bearer <session token>`` from ``/api/auth/login``.
State-changing calls also need ``X-CSRF-Token`` equal to the token's csrf value.
Roles: ``admin`` sees every brand and edits brand config; ``ops_agent`` sees only
the brands in its ``brand_ids`` list. Every query and mutation checks the scope.
"""

from __future__ import annotations

import hmac
import statistics
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select, update

from app.agent.guard import contains_forbidden
from app.agent.orchestrator import OUTCOME_TO_ACTION
from app.auth import OpsUser, hash_password, session_secret, verify_password, verify_session_token
from app.context import AppContext
from app.models import (
    Brand,
    Conversation,
    Message,
    Shipment,
    TimelineEvent,
    User,
    WriteOperation,
    utcnow,
)
from app.redaction import (
    mask_address_line,
    mask_name,
    mask_phone,
    mask_pincode,
    mask_text,
    redact_value,
)
from app.services.timeline import add_timeline
from app.tms.errors import RuleError
from app.tms.writes import WriteService, validate_write_payload

router = APIRouter()

ALLOWED_ACTIONS = {"reattempt", "address", "payment_mode", "rto", "opt_out"}
ALLOWED_LANGUAGES = {"en", "hi", "hinglish", "ta"}
TAKEABLE_STATES = {
    "NEW",
    "AWAITING_REPLY",
    "COLLECTING",
    "AWAITING_CONFIRMATION",
    "EXECUTING",
    "REMINDER_SENT",
    "HANDED_TO_OPS",
    "PENDING_OPS",
}
CLOSED_STATES = {"RESOLVED", "RTO_CONFIRMED", "OPTED_OUT", "CLOSED_POLITELY"}

# Login brute-force guard: at most 10 failures per IP+email in 15 minutes.
LOGIN_WINDOW_SECONDS = 900
LOGIN_MAX_FAILURES = 10
_login_failures: dict[str, list[float]] = {}


def _login_key(request: Request, email: str) -> str:
    host = request.client.host if request.client else "unknown"
    return f"{host}|{email}"


def _recent_login_failures(key: str, now: float) -> list[float]:
    recent = [t for t in _login_failures.get(key, []) if now - t < LOGIN_WINDOW_SECONDS]
    if recent:
        _login_failures[key] = recent
    else:
        _login_failures.pop(key, None)
    return recent


def reset_login_limiter() -> None:
    _login_failures.clear()


def _ctx(request: Request) -> AppContext:
    return request.app.state.ctx


def _err(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _iso(value: datetime | None) -> str | None:
    aware = _aware(value)
    return aware.isoformat() if aware else None


def _can_see(user: OpsUser, brand_id: str | None) -> bool:
    if user.role == "admin":
        return True
    return bool(brand_id) and brand_id in (user.brand_ids or [])


def _scope_filter(user: OpsUser, stmt):
    if user.role == "admin":
        return stmt
    ids = list(user.brand_ids or [])
    if not ids:
        return stmt.where(Conversation.id == "__none__")
    return stmt.where(Conversation.brand_id.in_(ids))


async def _require_user(request: Request, *, write: bool = False) -> OpsUser:
    ctx = _ctx(request)
    header = request.headers.get("Authorization", "")
    if not header.lower().startswith("bearer "):
        raise _err(401, "UNAUTHENTICATED", "Missing session token.")
    payload = verify_session_token(header[7:].strip(), session_secret(ctx.settings))
    if not payload:
        raise _err(401, "UNAUTHENTICATED", "Invalid or expired session token.")
    async with ctx.session_factory() as session:
        row = await session.get(User, str(payload.get("sub") or ""))
        if row is None or not row.is_active:
            raise _err(401, "UNAUTHENTICATED", "User is not active.")
        user = OpsUser(
            id=row.id,
            email=row.email,
            role=row.role,
            brand_ids=list(row.brand_ids or []),
            csrf=str(payload.get("csrf") or ""),
        )
    if write:
        supplied = request.headers.get("X-CSRF-Token", "")
        if not supplied or not hmac.compare_digest(supplied, user.csrf):
            raise _err(403, "BAD_CSRF", "Missing or invalid CSRF token.")
    return user


# --- models -----------------------------------------------------------------


class LoginIn(BaseModel):
    email: str = Field(max_length=200)
    password: str = Field(max_length=200)


class ChangePasswordIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=200)
    new_password: str = Field(min_length=8, max_length=200)


class ResetPasswordIn(BaseModel):
    email: str = Field(max_length=200)
    reset_key: str = Field(min_length=1, max_length=200)
    new_password: str = Field(min_length=8, max_length=200)


class TakeoverIn(BaseModel):
    version: int | None = None


class ReplyIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class ActionIn(BaseModel):
    action: str = Field(min_length=1, max_length=40)
    payload: dict[str, Any] = Field(default_factory=dict)


class BrandUpdate(BaseModel):
    tone: str | None = Field(default=None, max_length=40)
    allowed_actions: list[str] | None = None
    languages: list[str] | None = None
    reminder_delay_minutes: int | None = Field(default=None, ge=1, le=10080)
    is_active: bool | None = None


# --- auth -------------------------------------------------------------------


@router.post("/api/auth/login")
async def login(body: LoginIn, request: Request) -> dict[str, Any]:
    import secrets as _secrets

    from app.auth import create_session_token, hash_password  # local import keeps module list short

    ctx = _ctx(request)
    email = body.email.strip().lower()
    key = _login_key(request, email)
    now_mono = time.monotonic()
    if len(_recent_login_failures(key, now_mono)) >= LOGIN_MAX_FAILURES:
        raise _err(429, "TOO_MANY_ATTEMPTS", "Too many failed sign-in attempts. Try again later.")
    async with ctx.session_factory() as session:
        row = (await session.execute(select(User).where(User.email == email))).scalar_one_or_none()
    # Constant-ish time even for unknown email.
    stored = row.password_hash if row is not None else hash_password("no-such-user")
    ok = verify_password(body.password, stored)
    if row is None or not row.is_active or not ok:
        _login_failures.setdefault(key, []).append(now_mono)
        raise _err(401, "BAD_CREDENTIALS", "Invalid email or password.")
    _login_failures.pop(key, None)
    csrf = _secrets.token_urlsafe(24)
    token = create_session_token(row.id, row.role, csrf, session_secret(ctx.settings))
    return {
        "token": token,
        "csrf_token": csrf,
        "user": {"id": row.id, "email": row.email, "role": row.role, "brand_ids": list(row.brand_ids or [])},
    }


@router.get("/api/auth/me")
async def me(request: Request) -> dict[str, Any]:
    user = await _require_user(request)
    return {"id": user.id, "email": user.email, "role": user.role, "brand_ids": user.brand_ids}


@router.post("/api/auth/logout")
async def logout(request: Request) -> dict[str, Any]:
    await _require_user(request, write=True)
    return {"ok": True}


@router.post("/api/auth/change-password")
async def change_password(body: ChangePasswordIn, request: Request) -> dict[str, Any]:
    user = await _require_user(request, write=True)
    if body.new_password == body.current_password:
        raise _err(400, "SAME_PASSWORD", "The new password must be different from the current password.")
    ctx = _ctx(request)
    async with ctx.session_factory() as session:
        row = await session.get(User, user.id)
        if row is None or not row.is_active:
            raise _err(401, "UNAUTHENTICATED", "User is not active.")
        if not verify_password(body.current_password, row.password_hash):
            raise _err(400, "WRONG_PASSWORD", "The current password is not correct.")
        row.password_hash = hash_password(body.new_password)
        await session.commit()
    return {"ok": True}


@router.post("/api/auth/reset-password")
async def reset_password(body: ResetPasswordIn, request: Request) -> dict[str, Any]:
    """Set a new password with the recovery key from OPS_RESET_KEY (forgot-password flow)."""
    ctx = _ctx(request)
    expected = ctx.settings.ops_reset_key or ""
    if len(expected) < 12:
        raise _err(503, "RESET_DISABLED", "Password reset is not enabled. Set OPS_RESET_KEY on the server.")
    email = body.email.strip().lower()
    key = "reset|" + _login_key(request, email)
    now_mono = time.monotonic()
    if len(_recent_login_failures(key, now_mono)) >= LOGIN_MAX_FAILURES:
        raise _err(429, "TOO_MANY_ATTEMPTS", "Too many attempts. Try again later.")
    key_ok = hmac.compare_digest(body.reset_key, expected)
    async with ctx.session_factory() as session:
        row = (await session.execute(select(User).where(User.email == email))).scalar_one_or_none()
        if not key_ok or row is None or not row.is_active:
            _login_failures.setdefault(key, []).append(now_mono)
            raise _err(400, "RESET_FAILED", "Email or reset key is not correct.")
        _login_failures.pop(key, None)
        row.password_hash = hash_password(body.new_password)
        await session.commit()
    return {"ok": True}


# --- conversations ----------------------------------------------------------


def _conversation_summary(conv: Conversation, ship: Shipment | None) -> dict[str, Any]:
    meta = conv.meta or {}
    return {
        "id": conv.id,
        "awb": conv.awb,
        "brand_id": conv.brand_id,
        "brand": meta.get("brand_name") or (ship.brand_name if ship else None),
        "state": conv.state,
        "language": conv.language,
        "reason_code": (ship.last_reason_code if ship else None),
        "customer_name": mask_name(ship.customer_name) if ship else "",
        "customer_phone": mask_phone(ship.customer_phone) if ship else "",
        "city": ship.city if ship else None,
        "pincode": mask_pincode(ship.pincode) if ship else "",
        "needs_attention": conv.needs_attention,
        "attention_reason": conv.attention_reason,
        "outcome_action": conv.outcome_action,
        "closed_reason": conv.closed_reason,
        "reminder_sent_at": _iso(conv.reminder_sent_at),
        "last_activity_at": _iso(conv.last_activity_at),
        "created_at": _iso(conv.created_at),
        "version": conv.version,
    }


@router.get("/api/ops/conversations")
async def list_conversations(
    request: Request,
    state: str | None = None,
    brand_id: str | None = None,
    needs_attention: bool | None = None,
    q: str | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    user = await _require_user(request)
    ctx = _ctx(request)
    limit = max(1, min(limit, 500))
    async with ctx.session_factory() as session:
        stmt = select(Conversation).order_by(Conversation.last_activity_at.desc()).limit(limit)
        stmt = _scope_filter(user, stmt)
        if state:
            states = [s.strip() for s in state.split(",") if s.strip()]
            stmt = stmt.where(Conversation.state.in_(states))
        if brand_id:
            if not _can_see(user, brand_id):
                raise _err(403, "BRAND_FORBIDDEN", "You cannot access this brand.")
            stmt = stmt.where(Conversation.brand_id == brand_id)
        if needs_attention is not None:
            stmt = stmt.where(Conversation.needs_attention == needs_attention)
        if q:
            stmt = stmt.where(Conversation.awb.ilike(f"%{q.strip()[:64]}%"))
        convs = (await session.execute(stmt)).scalars().all()
        ship_ids = list({c.shipment_id for c in convs})
        ships: dict[str, Shipment] = {}
        if ship_ids:
            rows = (await session.execute(select(Shipment).where(Shipment.id.in_(ship_ids)))).scalars().all()
            ships = {s.id: s for s in rows}
    return {"items": [_conversation_summary(c, ships.get(c.shipment_id)) for c in convs]}


@router.get("/api/ops/attention")
async def attention_queue(request: Request) -> dict[str, Any]:
    user = await _require_user(request)
    ctx = _ctx(request)
    async with ctx.session_factory() as session:
        stmt = select(Conversation).where(Conversation.needs_attention.is_(True))
        stmt = _scope_filter(user, stmt).order_by(Conversation.updated_at.desc()).limit(200)
        convs = (await session.execute(stmt)).scalars().all()
        ship_ids = list({c.shipment_id for c in convs})
        ships: dict[str, Shipment] = {}
        if ship_ids:
            rows = (await session.execute(select(Shipment).where(Shipment.id.in_(ship_ids)))).scalars().all()
            ships = {s.id: s for s in rows}
    return {"items": [_conversation_summary(c, ships.get(c.shipment_id)) for c in convs]}


@router.get("/api/ops/conversations/{conversation_id}")
async def conversation_detail(conversation_id: str, request: Request) -> dict[str, Any]:
    user = await _require_user(request)
    ctx = _ctx(request)
    async with ctx.session_factory() as session:
        conv = await session.get(Conversation, conversation_id)
        if conv is None or not _can_see(user, conv.brand_id):
            raise _err(404, "CONVERSATION_NOT_FOUND", "Conversation not found.")
        ship = await session.get(Shipment, conv.shipment_id)
        msgs = (
            await session.execute(
                select(Message).where(Message.conversation_id == conv.id).order_by(Message.created_at)
            )
        ).scalars().all()
        timeline = (
            await session.execute(
                select(TimelineEvent)
                .where(TimelineEvent.conversation_id == conv.id)
                .order_by(TimelineEvent.id)
            )
        ).scalars().all()
        writes = (
            await session.execute(
                select(WriteOperation)
                .where(WriteOperation.conversation_id == conv.id)
                .order_by(WriteOperation.created_at)
            )
        ).scalars().all()
        summary = _conversation_summary(conv, ship)
        detail = {
            **summary,
            "address_line1": mask_address_line(ship.address_line1) if ship else "",
            "landmark": mask_address_line(ship.landmark) if ship else "",
            "payment_mode": ship.payment_mode if ship else None,
            "cod_amount": ship.cod_amount if ship else None,
            "outcome_payload": redact_value({k: v for k, v in (conv.outcome_payload or {}).items() if k == "slot"}),
            "outcome_confirmed_at": _iso(conv.outcome_confirmed_at),
            "messages": [
                {
                    "id": m.id,
                    "direction": m.direction,
                    "sender": m.sender,
                    "text": mask_text(m.text),
                    "language": m.language,
                    "created_at": _iso(m.created_at),
                }
                for m in msgs
            ],
            "timeline": [
                {
                    "id": e.id,
                    "kind": e.kind,
                    "actor": e.actor,
                    "summary": mask_text(e.summary),
                    "data": redact_value(e.data),
                    "created_at": _iso(e.created_at),
                }
                for e in timeline
            ],
            "writes": [
                {
                    "id": w.id,
                    "action": w.action,
                    "status": w.status,
                    "verified": w.verified,
                    "reconciled": w.reconciled,
                    "attempts": w.attempts,
                    "error_code": w.error_code,
                    "created_at": _iso(w.created_at),
                    "verified_at": _iso(w.verified_at),
                }
                for w in writes
            ],
        }
    return detail


async def _load_for_write(ctx: AppContext, conversation_id: str, user: OpsUser) -> Conversation:
    async with ctx.session_factory() as session:
        conv = await session.get(Conversation, conversation_id)
        if conv is None or not _can_see(user, conv.brand_id):
            raise _err(404, "CONVERSATION_NOT_FOUND", "Conversation not found.")
        return conv


@router.post("/api/ops/conversations/{conversation_id}/takeover")
async def takeover(conversation_id: str, body: TakeoverIn, request: Request) -> dict[str, Any]:
    user = await _require_user(request, write=True)
    ctx = _ctx(request)
    if_match = request.headers.get("If-Match")
    expected_version = body.version
    if expected_version is None and if_match:
        try:
            expected_version = int(if_match.strip('"'))
        except ValueError:
            raise _err(400, "BAD_VERSION", "If-Match must be a version number.") from None
    async with ctx.session_factory() as session:
        conv = await session.get(Conversation, conversation_id)
        if conv is None or not _can_see(user, conv.brand_id):
            raise _err(404, "CONVERSATION_NOT_FOUND", "Conversation not found.")
        if expected_version is None:
            raise _err(400, "MISSING_VERSION", "Send the conversation version (body.version or If-Match).")
        if conv.state == "HUMAN":
            raise _err(409, "ALREADY_TAKEN", "Another operator already has this conversation.")
        if conv.state in CLOSED_STATES:
            raise _err(409, "CLOSED", "Conversation is closed.")
        if conv.version != expected_version:
            raise _err(409, "VERSION_CONFLICT", "Conversation changed. Reload and try again.")
        meta = dict(conv.meta or {})
        meta["pre_human_state"] = conv.state
        result = await session.execute(
            update(Conversation)
            .where(Conversation.id == conv.id, Conversation.version == expected_version)
            .values(
                state="HUMAN",
                assigned_operator_id=user.id,
                version=expected_version + 1,
                meta=meta,
                needs_attention=False,
                attention_reason=None,
                reminder_due_at=None,
                updated_at=utcnow(),
                last_activity_at=utcnow(),
            )
        )
        if not getattr(result, "rowcount", 0):
            await session.rollback()
            raise _err(409, "VERSION_CONFLICT", "Conversation changed. Reload and try again.")
        await add_timeline(
            session,
            tenant_id=conv.tenant_id,
            awb=conv.awb,
            conversation_id=conv.id,
            kind="takeover",
            actor=f"operator:{user.email}",
            summary=f"Operator {user.email} took over the conversation",
        )
        await session.commit()
    return {"ok": True, "state": "HUMAN", "version": expected_version + 1}


@router.post("/api/ops/conversations/{conversation_id}/reply")
async def operator_reply(conversation_id: str, body: ReplyIn, request: Request) -> dict[str, Any]:
    user = await _require_user(request, write=True)
    ctx = _ctx(request)
    conv = await _load_for_write(ctx, conversation_id, user)
    if conv.state != "HUMAN" or conv.assigned_operator_id != user.id:
        raise _err(409, "NOT_ASSIGNED", "Take over the conversation first.")
    text = body.text.strip()
    if not text:
        raise _err(422, "EMPTY", "Message is empty.")
    if contains_forbidden(text):
        raise _err(422, "FORBIDDEN_PROMISE", "Message contains a refund, discount or guarantee promise.")
    async with ctx.session_factory() as session:
        session.add(
            Message(
                conversation_id=conv.id,
                direction="out",
                sender="operator",
                text=text,
                language=conv.language,
                meta={"operator": user.email},
            )
        )
        await add_timeline(
            session,
            tenant_id=conv.tenant_id,
            awb=conv.awb,
            conversation_id=conv.id,
            kind="operator_reply",
            actor=f"operator:{user.email}",
            summary=f"Operator replied ({len(text)} chars)",
        )
        await session.commit()
    return {"ok": True, "text": text}


@router.post("/api/ops/conversations/{conversation_id}/actions")
async def operator_action(conversation_id: str, body: ActionIn, request: Request) -> dict[str, Any]:
    user = await _require_user(request, write=True)
    ctx = _ctx(request)
    conv = await _load_for_write(ctx, conversation_id, user)
    if conv.state != "HUMAN" or conv.assigned_operator_id != user.id:
        raise _err(409, "NOT_ASSIGNED", "Take over the conversation first.")
    tms_action = OUTCOME_TO_ACTION.get(body.action)
    if tms_action is None:
        raise _err(422, "UNKNOWN_ACTION", "Action must be reattempt, address_update, prepaid, rto or opt_out.")
    now = utcnow()
    try:
        payload = validate_write_payload(tms_action, body.payload, now=now)
    except RuleError as exc:
        raise _err(422, exc.code, exc.message) from exc
    conv_dict = {
        "id": conv.id,
        "tenant_id": conv.tenant_id,
        "awb": conv.awb,
        "tms_key_encrypted": conv.tms_key_encrypted,
        "outcome_action": conv.outcome_action,
        "outcome_payload": dict(conv.outcome_payload or {}) if conv.outcome_payload else None,
    }
    client, owned = await ctx.client_for(conv_dict)
    if client is None:
        raise _err(503, "TMS_NOT_CONFIGURED", "TMS client is not available.")
    try:
        outcome = await WriteService(client, ctx.session_factory).execute(
            awb=conv.awb,
            action=tms_action,
            payload=payload,
            tenant_id=conv.tenant_id,
            conversation_id=conv.id,
            now=now,
        )
    finally:
        if owned:
            await client.aclose()
    async with ctx.session_factory() as session:
        row = await session.get(Conversation, conv.id)
        if row is None:
            raise _err(404, "CONVERSATION_NOT_FOUND", "Conversation not found.")
        fields: dict[str, Any] = {
            "outcome_action": body.action,
            "outcome_payload": payload,
            "version": row.version + 1,
            "updated_at": utcnow(),
        }
        if outcome.verified:
            final_state = "RTO_CONFIRMED" if tms_action == "rto" else "RESOLVED"
            meta = dict(row.meta or {})
            meta["verified_write"] = {
                "action": body.action,
                "idempotency_key": outcome.idempotency_key,
                "reconciled": outcome.reconciled,
            }
            fields.update(
                state=final_state,
                closed_reason=body.action,
                outcome_confirmed_at=now,
                needs_attention=False,
                attention_reason=None,
                reminder_due_at=None,
                meta=meta,
            )
            kind = "operator_action_verified"
            summary = f"Operator {user.email} ran {body.action}; verified in TMS"
        else:
            fields.update(
                needs_attention=True,
                attention_reason=f"operator_write_{outcome.status}:{outcome.error_code or ''}".rstrip(":"),
            )
            kind = "operator_action_unverified"
            summary = f"Operator {user.email} ran {body.action}; status {outcome.status} ({outcome.error_code or '-'})"
        for key, value in fields.items():
            setattr(row, key, value)
        await add_timeline(
            session,
            tenant_id=row.tenant_id,
            awb=row.awb,
            conversation_id=row.id,
            kind=kind,
            actor=f"operator:{user.email}",
            summary=summary,
            data={"action": body.action, "status": outcome.status, "error_code": outcome.error_code},
        )
        await session.commit()
        new_state = row.state
        new_version = row.version
    return {
        "ok": True,
        "status": outcome.status,
        "verified": outcome.verified,
        "reconciled": outcome.reconciled,
        "error_code": outcome.error_code,
        "action": body.action,
        "state": new_state,
        "version": new_version,
    }


@router.post("/api/ops/conversations/{conversation_id}/handback")
async def handback(conversation_id: str, request: Request) -> dict[str, Any]:
    user = await _require_user(request, write=True)
    ctx = _ctx(request)
    conv = await _load_for_write(ctx, conversation_id, user)
    if conv.state != "HUMAN" or conv.assigned_operator_id != user.id:
        raise _err(409, "NOT_ASSIGNED", "You do not hold this conversation.")
    now = utcnow()
    async with ctx.session_factory() as session:
        row = await session.get(Conversation, conv.id)
        if row is None:
            raise _err(404, "CONVERSATION_NOT_FOUND", "Conversation not found.")
        meta = dict(row.meta or {})
        previous = meta.pop("pre_human_state", None) or "COLLECTING"
        if previous == "HUMAN" or previous in CLOSED_STATES:
            previous = "COLLECTING"
        delay = int(meta.get("reminder_delay_minutes") or 60)
        row.state = previous
        row.assigned_operator_id = None
        row.meta = meta
        row.version = row.version + 1
        row.reminder_due_at = now + timedelta(minutes=delay)
        row.updated_at = now
        row.last_activity_at = now
        await add_timeline(
            session,
            tenant_id=row.tenant_id,
            awb=row.awb,
            conversation_id=row.id,
            kind="handback",
            actor=f"operator:{user.email}",
            summary=f"Operator {user.email} handed the conversation back to the agent ({previous})",
        )
        await session.commit()
        new_version = row.version
    return {"ok": True, "state": previous, "version": new_version}


# --- metrics ----------------------------------------------------------------


@router.get("/api/ops/metrics")
async def metrics(request: Request, brand_id: str | None = None) -> dict[str, Any]:
    user = await _require_user(request)
    ctx = _ctx(request)
    if brand_id and not _can_see(user, brand_id):
        raise _err(403, "BRAND_FORBIDDEN", "You cannot access this brand.")
    async with ctx.session_factory() as session:
        stmt = select(Conversation)
        stmt = _scope_filter(user, stmt)
        if brand_id:
            stmt = stmt.where(Conversation.brand_id == brand_id)
        convs = (await session.execute(stmt)).scalars().all()
        ids = [c.id for c in convs]
        inbound_ids: set[str] = set()
        outbound_ids: set[str] = set()
        first_out: dict[str, datetime] = {}
        if ids:
            rows = (
                await session.execute(
                    select(Message.conversation_id, Message.direction, Message.created_at).where(
                        Message.conversation_id.in_(ids)
                    )
                )
            ).all()
            for cid, direction, created in rows:
                if direction == "in":
                    inbound_ids.add(cid)
                else:
                    outbound_ids.add(cid)
                    t = _aware(created)
                    if t is not None and (cid not in first_out or t < first_out[cid]):
                        first_out[cid] = t

    by_state: dict[str, int] = {}
    rescued_actions = {"reattempt", "address_update", "prepaid"}
    rescued = 0
    reattempts = addresses = prepaid = rto = 0
    opt_outs = politely = needs_attention = llm_calls = 0
    durations: list[float] = []
    for c in convs:
        by_state[c.state] = by_state.get(c.state, 0) + 1
        meta = c.meta or {}
        llm_calls += int(meta.get("llm_calls") or 0)
        verified = meta.get("verified_write") or {}
        action = verified.get("action")
        if action == "reattempt":
            reattempts += 1
        elif action == "address_update":
            addresses += 1
        elif action == "prepaid":
            prepaid += 1
        elif action == "rto":
            rto += 1
        if action in rescued_actions:
            rescued += 1
        if c.state == "RTO_CONFIRMED" or c.closed_reason == "rto":
            if action != "rto":
                rto += 1
        if c.state == "OPTED_OUT":
            opt_outs += 1
        if c.state == "CLOSED_POLITELY":
            politely += 1
        if c.needs_attention:
            needs_attention += 1
        confirmed = _aware(c.outcome_confirmed_at)
        start = first_out.get(c.id)
        if verified and confirmed and start and confirmed >= start:
            durations.append((confirmed - start).total_seconds())

    messaged = len(outbound_ids)
    replied = len(inbound_ids & outbound_ids)
    worked = len(convs)
    return {
        "generated_at": utcnow().isoformat(),
        "totals": {
            "ndrs_worked": worked,
            "messaged": messaged,
            "replied": replied,
            "contact_rate": round(replied / messaged, 4) if messaged else 0.0,
            "rescued": rescued,
            "rescued_rate": round(rescued / worked, 4) if worked else 0.0,
            "reattempts_scheduled": reattempts,
            "addresses_updated": addresses,
            "prepaid_switches": prepaid,
            "rto_confirmed": rto,
            "opt_outs": opt_outs,
            "closed_politely": politely,
            "needs_attention": needs_attention,
            "llm_calls": llm_calls,
            "median_time_to_resolve_seconds": round(statistics.median(durations), 1) if durations else None,
        },
        "by_state": by_state,
        "definitions": {
            "contact_rate": "customers who replied / customers messaged",
            "rescued": "conversations with a verified non-RTO TMS write (reattempt, address update, prepaid switch)",
            "rescued_rate": "rescued / NDR conversations worked",
            "median_time_to_resolve_seconds": "first outbound message to verified TMS write",
            "safety_target": "0 forbidden promises, 0 PII leaks, 0 messages after STOP",
        },
    }


# --- brands -----------------------------------------------------------------


def _brand_dict(b: Brand) -> dict[str, Any]:
    return {
        "id": b.id,
        "name": b.name,
        "tone": b.tone,
        "allowed_actions": list(b.allowed_actions or []),
        "languages": list(b.languages or []),
        "reminder_delay_minutes": b.reminder_delay_minutes,
        "is_active": b.is_active,
    }


@router.get("/api/ops/brands")
async def list_brands(request: Request) -> dict[str, Any]:
    user = await _require_user(request)
    ctx = _ctx(request)
    async with ctx.session_factory() as session:
        stmt = select(Brand).order_by(Brand.name)
        if user.role != "admin":
            ids = list(user.brand_ids or [])
            stmt = stmt.where(Brand.id.in_(ids)) if ids else stmt.where(Brand.id == "__none__")
        brands = (await session.execute(stmt)).scalars().all()
    return {"items": [_brand_dict(b) for b in brands]}


@router.put("/api/ops/brands/{brand_id}")
async def update_brand(brand_id: str, body: BrandUpdate, request: Request) -> dict[str, Any]:
    user = await _require_user(request, write=True)
    if user.role != "admin":
        raise _err(403, "ADMIN_ONLY", "Only an admin can change brand settings.")
    ctx = _ctx(request)
    async with ctx.session_factory() as session:
        brand = await session.get(Brand, brand_id)
        if brand is None:
            raise _err(404, "BRAND_NOT_FOUND", "Brand not found.")
        if body.tone is not None:
            brand.tone = body.tone.strip() or "friendly"
        if body.allowed_actions is not None:
            bad = set(body.allowed_actions) - ALLOWED_ACTIONS
            if bad:
                raise _err(422, "BAD_ACTIONS", f"Unknown actions: {sorted(bad)}")
            brand.allowed_actions = sorted(set(body.allowed_actions))
        if body.languages is not None:
            bad = set(body.languages) - ALLOWED_LANGUAGES
            if bad:
                raise _err(422, "BAD_LANGUAGES", f"Unknown languages: {sorted(bad)}")
            brand.languages = sorted(set(body.languages))
        if body.reminder_delay_minutes is not None:
            brand.reminder_delay_minutes = body.reminder_delay_minutes
        if body.is_active is not None:
            brand.is_active = body.is_active
        await session.commit()
        result = _brand_dict(brand)
    return result


__all__ = ["router", "reset_login_limiter"]
