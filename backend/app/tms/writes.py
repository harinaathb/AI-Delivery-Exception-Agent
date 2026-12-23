"""Write ledger service: idempotent, reconciling TMS write-backs.

Lifecycle of one logical write (``WriteOperation``):

    pending ──▶ in_flight ──▶ succeeded (verified=True)       terminal
                     │
                     ├──▶ failed        (4xx, no retry)      terminal
                     └──▶ unknown       (ambiguous) ──▶ reconcile by read
                                              ├─ applied     → succeeded, verified, reconciled
                                              ├─ not applied → retry with the SAME key
                                              └─ still unsure→ unknown (needs ops review)

The idempotency key is derived from (tenant, awb, action, payload hash) and stored
in the database BEFORE the first HTTP call. It is reused on every retry, including
after a process restart. A genuine change of mind has a different payload, so it
gets a different key and a separate timeline entry.
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import OptOut, Shipment, WriteOperation, utcnow
from app.redaction import mask_phone, phone_hash
from app.services.timeline import add_timeline
from app.tms.client import ACTIONS, TmsClient
from app.tms.errors import (
    RuleError,
    TmsNotFound,
    TmsUnavailable,
    canonical_json,
    idempotency_key_for,
    payload_hash,
)
from app.tms.ratelimit import HIGH
from app.tms.rules import validate_pincode_format, validate_reattempt

DEFAULT_NOTE = "Customer confirmed via chat"


@dataclass
class WriteOutcome:
    operation_id: str
    idempotency_key: str
    status: str  # verified | failed | unverified
    http_status: int | None = None
    response: dict[str, Any] | None = None
    error_code: str | None = None
    error_message: str | None = None
    reconciled: bool = False
    attempts: int = 0
    payload: dict[str, Any] | None = None

    @property
    def verified(self) -> bool:
        return self.status == "verified"

    def as_dict(self) -> dict[str, Any]:
        return {
            "operation_id": self.operation_id,
            "idempotency_key": self.idempotency_key,
            "status": self.status,
            "verified": self.verified,
            "reconciled": self.reconciled,
            "http_status": self.http_status,
            "error_code": self.error_code,
            "error_message": self.error_message,
            "attempts": self.attempts,
        }


def validate_write_payload(action: str, payload: dict[str, Any], now=None) -> dict[str, Any]:
    """Deterministic validation before anything touches the TMS. Returns a clean payload."""
    if action not in ACTIONS:
        raise RuleError("UNKNOWN_ACTION", f"Unknown action: {action}")
    spec = ACTIONS[action]
    clean: dict[str, Any] = {}
    for key, value in payload.items():
        if key not in spec.allowed:
            raise RuleError("UNKNOWN_FIELD", f"Field not allowed for {action}: {key}")
        if value is not None and not isinstance(value, str):
            raise RuleError("BAD_FIELD", f"Field {key} must be a string")
        if isinstance(value, str):
            value = " ".join(value.split())
        clean[key] = value
    for key in spec.required:
        if not clean.get(key):
            raise RuleError("MISSING_FIELD", f"Field {key} is required for {action}")

    if action == "reattempt":
        date_str, slot = validate_reattempt(clean["date"], clean["slot"], now=now)
        clean["date"] = date_str
        clean["slot"] = slot
        clean["note"] = (clean.get("note") or DEFAULT_NOTE)[:120]
    elif action == "address":
        clean["pincode"] = validate_pincode_format(clean["pincode"])
        if not clean.get("landmark"):
            raise RuleError("MISSING_FIELD", "Field landmark is required for address")
        clean["line1"] = clean["line1"][:250]
        clean["city"] = clean["city"][:100]
        clean["landmark"] = clean["landmark"][:150]
    elif action == "payment_mode":
        if clean["mode"] != "prepaid":
            raise RuleError("BAD_MODE", "Only prepaid is supported")
    elif action == "rto":
        clean["reason"] = clean["reason"][:150]
    return clean


def payload_matches(action: str, payload: dict[str, Any], shipment: dict[str, Any]) -> bool:
    """True when the TMS shipment snapshot shows the intended outcome is applied."""
    if not isinstance(shipment, dict):
        return False
    if action == "reattempt":
        na = shipment.get("next_attempt") or {}
        if na.get("date") == payload.get("date") and na.get("slot") == payload.get("slot"):
            return True
        prefix = f"{payload.get('date')} {payload.get('slot')}"
        for ev in shipment.get("timeline") or []:
            if ev.get("event") == "REATTEMPT_SCHEDULED" and str(ev.get("detail", "")).startswith(prefix):
                return True
        return False
    if action == "address":
        addr = shipment.get("address") or {}
        matches = (
            addr.get("line1") == payload.get("line1")
            and addr.get("city") == payload.get("city")
            and addr.get("pincode") == payload.get("pincode")
        )
        # The TMS snapshot may not echo the landmark. Compare it only when present.
        if matches and "landmark" in addr:
            matches = (addr.get("landmark") or None) == (payload.get("landmark") or None)
        return matches
    if action == "payment_mode":
        return shipment.get("payment_mode") == "PREPAID_PENDING"
    if action == "rto":
        return shipment.get("status") == "RTO_CONFIRMED"
    if action == "opt_out":
        return shipment.get("opted_out") is True
    return False


def apply_shipment_snapshot(shipment_row: Shipment, snapshot: dict[str, Any]) -> None:
    """Update the local shipment mirror from a TMS shipment snapshot."""
    if not isinstance(snapshot, dict):
        return
    if snapshot.get("status"):
        shipment_row.tms_status = str(snapshot["status"])
    if snapshot.get("payment_mode"):
        shipment_row.payment_mode = str(snapshot["payment_mode"])
    if snapshot.get("opted_out") is not None:
        shipment_row.opted_out = bool(snapshot["opted_out"])
    na = snapshot.get("next_attempt")
    if isinstance(na, dict):
        shipment_row.next_attempt_date = na.get("date")
        shipment_row.next_attempt_slot = na.get("slot")
    addr = snapshot.get("address")
    if isinstance(addr, dict) and addr.get("line1"):
        shipment_row.address_line1 = addr.get("line1")
        if "landmark" in addr:
            shipment_row.landmark = addr.get("landmark")
        shipment_row.city = addr.get("city")
        shipment_row.pincode = addr.get("pincode")


class WriteService:
    def __init__(
        self,
        client: TmsClient,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        sleep: Callable[[float], Any] = asyncio.sleep,
        rng: random.Random | None = None,
        max_attempts: int | None = None,
    ):
        self.client = client
        self.session_factory = session_factory
        self._sleep = sleep
        self._rng = rng or random.Random()
        self.max_attempts = max_attempts or client.max_attempts

    # --- public API ---------------------------------------------------------

    async def execute(
        self,
        *,
        awb: str,
        action: str,
        payload: dict[str, Any],
        tenant_id: str | None = None,
        conversation_id: str | None = None,
        priority: str = HIGH,
        now=None,
    ) -> WriteOutcome:
        clean = validate_write_payload(action, payload, now=now)
        tenant = tenant_id or self.client.tenant_id
        key = idempotency_key_for(tenant, awb, action, clean)
        lock = _key_lock(key)
        async with lock:
            return await self._execute_locked(
                tenant_id=tenant,
                awb=awb,
                action=action,
                payload=clean,
                key=key,
                conversation_id=conversation_id,
                priority=priority,
            )

    async def reconcile_pending(self, *, limit: int = 100) -> int:
        """Startup / periodic job: resolve ledger rows left pending, in_flight or unknown.

        Reuses the same key and the same row. Returns the number of rows resolved to verified.
        """
        resolved = 0
        async with self.session_factory() as session:
            rows = (
                await session.execute(
                    select(WriteOperation)
                    .where(WriteOperation.status.in_(["pending", "in_flight", "unknown"]))
                    .order_by(WriteOperation.created_at)
                    .limit(limit)
                )
            ).scalars().all()
            jobs = [(r.tenant_id, r.awb, r.action, dict(r.payload or {}), r.idempotency_key, r.conversation_id) for r in rows]
        for tenant_id, awb, action, payload, key, conv_id in jobs:
            lock = _key_lock(key)
            async with lock:
                outcome = await self._execute_locked(
                    tenant_id=tenant_id,
                    awb=awb,
                    action=action,
                    payload=payload,
                    key=key,
                    conversation_id=conv_id,
                    priority=HIGH,
                )
            if outcome.verified:
                resolved += 1
        return resolved

    # --- internals ----------------------------------------------------------

    async def _execute_locked(
        self,
        *,
        tenant_id: str,
        awb: str,
        action: str,
        payload: dict[str, Any],
        key: str,
        conversation_id: str | None,
        priority: str,
    ) -> WriteOutcome:
        phash = payload_hash(payload)
        async with self.session_factory() as session:
            row = (
                await session.execute(select(WriteOperation).where(WriteOperation.idempotency_key == key))
            ).scalar_one_or_none()

            if row is not None:
                if row.status == "succeeded" and row.verified:
                    return WriteOutcome(
                        operation_id=row.id,
                        idempotency_key=key,
                        status="verified",
                        http_status=row.http_status,
                        response=row.response,
                        reconciled=row.reconciled,
                        attempts=row.attempts,
                        payload=payload,
                    )
                if row.status == "failed":
                    return WriteOutcome(
                        operation_id=row.id,
                        idempotency_key=key,
                        status="failed",
                        http_status=row.http_status,
                        error_code=row.error_code,
                        error_message=row.last_error,
                        attempts=row.attempts,
                        payload=payload,
                    )
                resuming = True
                op = row
            else:
                op = WriteOperation(
                    tenant_id=tenant_id,
                    awb=awb,
                    conversation_id=conversation_id,
                    action=action,
                    idempotency_key=key,
                    payload_hash=phash,
                    payload=payload,
                    status="pending",
                    attempts=0,
                )
                session.add(op)
                await add_timeline(
                    session,
                    tenant_id=tenant_id,
                    awb=awb,
                    conversation_id=conversation_id,
                    kind="write_requested",
                    summary=f"{action} requested: {_describe(action, payload)}",
                    data={"action": action, "idempotency_key": key},
                )
                await session.commit()
                resuming = False

        attempts_done = op.attempts
        last_status: int | None = op.http_status
        last_error_code: str | None = op.error_code
        last_error: str | None = op.last_error
        final_reason: str | None = None

        while attempts_done < self.max_attempts:
            # A row resumed from a previous run (restart, earlier ambiguity, ops retry):
            # reconcile by reading before sending anything again.
            if resuming:
                reconciled = await self._try_reconcile(
                    op.id,
                    tenant_id=tenant_id,
                    awb=awb,
                    action=action,
                    payload=payload,
                    conversation_id=conversation_id,
                )
                if reconciled is not None:
                    return reconciled
                resuming = False

            attempts_done += 1
            await self._mark(tenant_id, awb, op.id, status="in_flight", attempts=attempts_done)
            result = await self.client.send_write_once(
                action, awb, payload, idempotency_key=key, priority=priority
            )

            if result.kind == "rejected":
                outcome = await self._finalise_failed(
                    op.id,
                    tenant_id=tenant_id,
                    awb=awb,
                    conversation_id=conversation_id,
                    action=action,
                    payload=payload,
                    key=key,
                    http_status=result.status,
                    error_code=result.error_code or "REJECTED",
                    error_message=result.error_message or "",
                    attempts=attempts_done,
                )
                return outcome

            if result.kind == "ok":
                return await self._verify_after_ok(
                    op.id,
                    tenant_id=tenant_id,
                    awb=awb,
                    action=action,
                    payload=payload,
                    key=key,
                    conversation_id=conversation_id,
                    http_status=result.status or 200,
                    response=result.data or {},
                    attempts=attempts_done,
                )

            if result.kind == "rate_limited":
                last_status, last_error_code, last_error = 429, "RATE_LIMITED", "TMS rate limit"
                await self._mark(
                    tenant_id, awb, op.id, status="pending", attempts=attempts_done,
                    http_status=429, error_code="RATE_LIMITED", last_error="TMS rate limit",
                )
                # The limiter now holds a cooldown; the next acquire waits it out.
                continue

            # ambiguous: timeout / transport error / 5xx. The write may have been applied.
            last_status = result.status
            last_error_code = result.error_code
            last_error = result.error_message
            await self._mark(
                tenant_id, awb, op.id, status="unknown", attempts=attempts_done,
                http_status=result.status, error_code=result.error_code, last_error=result.error_message,
            )
            await add_timeline_for_operation(
                self.session_factory,
                tenant_id=tenant_id,
                awb=awb,
                conversation_id=conversation_id,
                kind="write_attempt_failed",
                summary=f"{action} outcome unknown after attempt {attempts_done}: {result.error_code or result.status}",
                data={"action": action, "attempt": attempts_done, "http_status": result.status},
            )
            reconciled = await self._try_reconcile(
                op.id,
                tenant_id=tenant_id,
                awb=awb,
                action=action,
                payload=payload,
                conversation_id=conversation_id,
            )
            if reconciled is not None:
                return reconciled
            if attempts_done < self.max_attempts:
                await self._sleep(self.client.compute_backoff(attempts_done, result.retry_after))
            final_reason = result.error_code or f"HTTP_{result.status}"

        # Attempts exhausted without a verified outcome.
        return await self._finalise_unverified(
            op.id,
            tenant_id=tenant_id,
            awb=awb,
            action=action,
            payload=payload,
            key=key,
            conversation_id=conversation_id,
            http_status=last_status,
            error_code=final_reason or last_error_code or "UNVERIFIED",
            error_message=last_error or "",
            attempts=attempts_done,
        )

    async def _mark(self, tenant_id: str, awb: str, op_id: str, **fields: Any) -> None:
        async with self.session_factory() as session:
            row = await session.get(WriteOperation, op_id)
            if row is None:
                return
            for key, value in fields.items():
                setattr(row, key, value)
            await session.commit()

    async def _try_reconcile(
        self,
        op_id: str,
        *,
        tenant_id: str,
        awb: str,
        action: str,
        payload: dict[str, Any],
        conversation_id: str | None,
    ) -> WriteOutcome | None:
        """Read the shipment. Return a verified outcome if the intended write is applied."""
        try:
            snapshot = await self.client.get_shipment(awb, priority=HIGH)
        except (TmsUnavailable, TmsNotFound):
            return None
        if not payload_matches(action, payload, snapshot):
            return None
        async with self.session_factory() as session:
            row = await session.get(WriteOperation, op_id)
            if row is None:
                return None
            row.status = "succeeded"
            row.verified = True
            row.reconciled = True
            row.verified_at = utcnow()
            row.response = snapshot
            row.error_code = None
            row.last_error = None
            if row.http_status is None:
                row.http_status = 200
            await add_timeline(
                session,
                tenant_id=tenant_id,
                awb=awb,
                conversation_id=conversation_id,
                kind="write_reconciled",
                summary=f"{action} confirmed by reading the shipment after an unknown response",
                data={"action": action, "idempotency_key": row.idempotency_key},
            )
            ship = (
                await session.execute(
                    select(Shipment).where(Shipment.tenant_id == tenant_id, Shipment.awb == awb)
                )
            ).scalar_one_or_none()
            if ship is not None:
                apply_shipment_snapshot(ship, snapshot)
            await session.commit()
            return WriteOutcome(
                operation_id=row.id,
                idempotency_key=row.idempotency_key,
                status="verified",
                http_status=row.http_status,
                response=snapshot,
                reconciled=True,
                attempts=row.attempts,
                payload=payload,
            )

    async def _verify_after_ok(
        self,
        op_id: str,
        *,
        tenant_id: str,
        awb: str,
        action: str,
        payload: dict[str, Any],
        key: str,
        conversation_id: str | None,
        http_status: int,
        response: dict[str, Any],
        attempts: int,
    ) -> WriteOutcome:
        verified = False
        snapshot: dict[str, Any] | None = None
        try:
            snapshot = await self.client.get_shipment(awb, priority=HIGH)
            verified = payload_matches(action, payload, snapshot)
            if not verified:
                # One more read in case the TMS is briefly behind.
                await self._sleep(min(0.5, self.client.backoff_base))
                snapshot = await self.client.get_shipment(awb, priority=HIGH)
                verified = payload_matches(action, payload, snapshot)
        except (TmsUnavailable, TmsNotFound):
            verified = False

        async with self.session_factory() as session:
            row = await session.get(WriteOperation, op_id)
            if row is None:
                return WriteOutcome(operation_id=op_id, idempotency_key=key, status="unverified")
            row.http_status = http_status
            row.response = snapshot if verified and snapshot is not None else response
            row.attempts = max(row.attempts, attempts)
            if verified:
                row.status = "succeeded"
                row.verified = True
                row.verified_at = utcnow()
                row.error_code = None
                row.last_error = None
                await add_timeline(
                    session,
                    tenant_id=tenant_id,
                    awb=awb,
                    conversation_id=conversation_id,
                    kind="write_verified",
                    summary=f"{action} done and verified: {_describe(action, payload)}",
                    data={"action": action, "idempotency_key": key},
                )
                ship = (
                    await session.execute(
                        select(Shipment).where(Shipment.tenant_id == tenant_id, Shipment.awb == awb)
                    )
                ).scalar_one_or_none()
                if ship is not None and snapshot is not None:
                    apply_shipment_snapshot(ship, snapshot)
                await session.commit()
                return WriteOutcome(
                    operation_id=row.id,
                    idempotency_key=key,
                    status="verified",
                    http_status=http_status,
                    response=row.response,
                    attempts=row.attempts,
                    payload=payload,
                )

            # The TMS accepted the write but the read does not show it yet. Never claim success.
            row.status = "unknown"
            row.verified = False
            row.error_code = "VERIFY_MISMATCH"
            row.last_error = "TMS accepted the write but the shipment read does not show it"
            await add_timeline(
                session,
                tenant_id=tenant_id,
                awb=awb,
                conversation_id=conversation_id,
                kind="write_unverified",
                summary=f"{action} accepted by TMS but not yet verified by read",
                data={"action": action, "idempotency_key": key},
            )
            await session.commit()
            return WriteOutcome(
                operation_id=row.id,
                idempotency_key=key,
                status="unverified",
                http_status=http_status,
                response=response,
                error_code="VERIFY_MISMATCH",
                error_message=row.last_error,
                attempts=row.attempts,
                payload=payload,
            )

    async def _finalise_failed(
        self,
        op_id: str,
        *,
        tenant_id: str,
        awb: str,
        conversation_id: str | None,
        action: str,
        payload: dict[str, Any],
        key: str,
        http_status: int | None,
        error_code: str,
        error_message: str,
        attempts: int,
    ) -> WriteOutcome:
        async with self.session_factory() as session:
            row = await session.get(WriteOperation, op_id)
            if row is None:
                return WriteOutcome(
                    operation_id=op_id, idempotency_key=key, status="failed",
                    http_status=http_status, error_code=error_code, error_message=error_message,
                    attempts=attempts, payload=payload,
                )
            row.status = "failed"
            row.verified = False
            row.http_status = http_status
            row.error_code = error_code
            row.last_error = error_message[:300]
            row.attempts = max(row.attempts, attempts)
            await add_timeline(
                session,
                tenant_id=tenant_id,
                awb=awb,
                conversation_id=conversation_id,
                kind="write_failed",
                summary=f"{action} rejected by TMS: {error_code}",
                data={"action": action, "http_status": http_status, "error_code": error_code, "idempotency_key": key},
            )
            ship = (
                await session.execute(
                    select(Shipment).where(Shipment.tenant_id == tenant_id, Shipment.awb == awb)
                )
            ).scalar_one_or_none()
            if ship is not None and error_code == "OPTED_OUT":
                ship.opted_out = True
                await self._record_opt_out(session, tenant_id=tenant_id, ship=ship, conversation_id=conversation_id)
            await session.commit()
            return WriteOutcome(
                operation_id=row.id,
                idempotency_key=key,
                status="failed",
                http_status=http_status,
                error_code=error_code,
                error_message=error_message,
                attempts=row.attempts,
                payload=payload,
            )

    async def _finalise_unverified(
        self,
        op_id: str,
        *,
        tenant_id: str,
        awb: str,
        action: str,
        payload: dict[str, Any],
        key: str,
        conversation_id: str | None,
        http_status: int | None,
        error_code: str,
        error_message: str,
        attempts: int,
    ) -> WriteOutcome:
        async with self.session_factory() as session:
            row = await session.get(WriteOperation, op_id)
            if row is None:
                return WriteOutcome(
                    operation_id=op_id, idempotency_key=key, status="unverified",
                    http_status=http_status, error_code=error_code, error_message=error_message,
                    attempts=attempts, payload=payload,
                )
            row.status = "unknown"
            row.verified = False
            row.http_status = http_status
            row.error_code = error_code
            row.last_error = (error_message or error_code)[:300]
            row.attempts = max(row.attempts, attempts)
            await add_timeline(
                session,
                tenant_id=tenant_id,
                awb=awb,
                conversation_id=conversation_id,
                kind="write_unverified",
                summary=f"{action} left unverified after {row.attempts} attempts: {error_code}",
                data={"action": action, "http_status": http_status, "error_code": error_code, "idempotency_key": key},
            )
            await session.commit()
            return WriteOutcome(
                operation_id=row.id,
                idempotency_key=key,
                status="unverified",
                http_status=http_status,
                error_code=error_code,
                error_message=error_message or error_code,
                attempts=row.attempts,
                payload=payload,
            )

    async def _record_opt_out(
        self, session: AsyncSession, *, tenant_id: str, ship: Shipment, conversation_id: str | None
    ) -> None:
        if not ship.customer_phone:
            return
        from app.config import Settings

        pepper = Settings.from_env().pii_hash_pepper
        ph = phone_hash(ship.customer_phone, pepper)
        existing = (await session.execute(select(OptOut).where(OptOut.phone_hash == ph))).scalar_one_or_none()
        if existing is None:
            session.add(
                OptOut(
                    tenant_id=tenant_id,
                    phone_hash=ph,
                    phone_masked=mask_phone(ship.customer_phone),
                    reason="TMS already opted out",
                    source="tms_conflict",
                    awb=ship.awb,
                    conversation_id=conversation_id,
                )
            )


async def add_timeline_for_operation(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    tenant_id: str,
    awb: str,
    conversation_id: str | None,
    kind: str,
    summary: str,
    data: dict[str, Any] | None = None,
) -> None:
    async with session_factory() as session:
        await add_timeline(
            session,
            tenant_id=tenant_id,
            awb=awb,
            conversation_id=conversation_id,
            kind=kind,
            summary=summary,
            data=data,
        )
        await session.commit()


def _describe(action: str, payload: dict[str, Any]) -> str:
    if action == "reattempt":
        return f"{payload.get('date')} {payload.get('slot')}"
    if action == "address":
        return f"pincode {payload.get('pincode')}, landmark {payload.get('landmark') or '-'}"
    if action == "payment_mode":
        return f"mode {payload.get('mode')}"
    if action == "rto":
        return f"reason {payload.get('reason')}"
    if action == "opt_out":
        return "customer opt-out"
    return canonical_json(payload)[:100]


# --- per-key asyncio locks (one process) ------------------------------------

_locks: dict[str, asyncio.Lock] = {}
_locks_loop: asyncio.AbstractEventLoop | None = None


def _key_lock(key: str) -> asyncio.Lock:
    global _locks, _locks_loop
    loop = asyncio.get_running_loop()
    if _locks_loop is not loop:
        _locks = {}
        _locks_loop = loop
    lock = _locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _locks[key] = lock
    return lock
