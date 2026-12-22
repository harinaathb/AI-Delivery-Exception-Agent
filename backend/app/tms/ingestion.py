"""NDR ingestion: polling (source of truth) and webhook hints (untrusted, confirmed by a read).

Deduplication is by (tenant_id, tms_ndr_id). Ingesting the same event twice from the
poller and the webhook is a no-op the second time.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import Brand, NdrEvent, Shipment, utcnow
from app.services.timeline import add_timeline
from app.tms.client import TmsClient
from app.tms.errors import TmsError, TmsNotFound
from app.tms.writes import apply_shipment_snapshot

DEFAULT_ALLOWED_ACTIONS = ["reattempt", "address", "payment_mode", "rto", "opt_out"]
DEFAULT_LANGUAGES = ["en", "hi", "hinglish", "ta"]


@dataclass
class IngestStats:
    seen: int = 0
    created: int = 0
    duplicates: int = 0
    pages: int = 0
    ignored: int = 0


def _parse_dt(value: Any) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    try:
        text = str(value).replace("Z", "+00:00")
        return datetime.fromisoformat(text)
    except ValueError:
        return None


async def get_or_create_brand(session: AsyncSession, name: str | None) -> Brand | None:
    if not name:
        return None
    brand = (await session.execute(select(Brand).where(Brand.name == name))).scalar_one_or_none()
    if brand is None:
        brand = Brand(
            name=name,
            tone="friendly",
            allowed_actions=list(DEFAULT_ALLOWED_ACTIONS),
            languages=list(DEFAULT_LANGUAGES),
        )
        session.add(brand)
        await session.flush()
    return brand


def _normalise_item(item: dict[str, Any]) -> dict[str, Any]:
    customer = item.get("customer") or {}
    address = item.get("address") or {}
    return {
        "tms_ndr_id": str(item.get("ndr_id") or ""),
        "awb": str(item.get("awb") or ""),
        "brand_name": item.get("brand"),
        "reason_code": item.get("reason_code") or "UNKNOWN",
        "courier_remark": item.get("courier_remark"),
        "attempt_no": item.get("attempt_no"),
        "attempted_at": _parse_dt(item.get("attempted_at")),
        "payment_mode": item.get("payment_mode"),
        "cod_amount": item.get("cod_amount"),
        "customer_name": customer.get("name"),
        "customer_phone": customer.get("phone"),
        "preferred_language": customer.get("preferred_language"),
        "address_line1": address.get("line1"),
        "city": address.get("city"),
        "pincode": address.get("pincode"),
        "items": item.get("items") or [],
        "tms_status": item.get("status"),
    }


async def ingest_ndr_item(
    session: AsyncSession,
    *,
    tenant_id: str,
    item: dict[str, Any],
    source: str = "poll",
) -> bool:
    """Insert one NDR event + update the shipment mirror. Returns True if it was new."""
    n = _normalise_item(item)
    if not n["awb"] or not n["tms_ndr_id"]:
        return False

    existing = (
        await session.execute(
            select(NdrEvent).where(
                NdrEvent.tenant_id == tenant_id, NdrEvent.tms_ndr_id == n["tms_ndr_id"]
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        return False

    brand = await get_or_create_brand(session, n["brand_name"])
    ship = (
        await session.execute(
            select(Shipment).where(Shipment.tenant_id == tenant_id, Shipment.awb == n["awb"])
        )
    ).scalar_one_or_none()
    if ship is None:
        ship = Shipment(
            tenant_id=tenant_id,
            awb=n["awb"],
            brand_id=brand.id if brand else None,
            brand_name=n["brand_name"],
        )
        session.add(ship)

    ship.brand_id = brand.id if brand else ship.brand_id
    ship.brand_name = n["brand_name"] or ship.brand_name
    ship.payment_mode = n["payment_mode"] or ship.payment_mode
    ship.cod_amount = n["cod_amount"] if n["cod_amount"] is not None else ship.cod_amount
    ship.customer_name = n["customer_name"] or ship.customer_name
    ship.customer_phone = n["customer_phone"] or ship.customer_phone
    ship.preferred_language = n["preferred_language"] or ship.preferred_language
    ship.address_line1 = n["address_line1"] or ship.address_line1
    ship.city = n["city"] or ship.city
    ship.pincode = n["pincode"] or ship.pincode
    ship.last_reason_code = n["reason_code"]
    ship.last_courier_remark = n["courier_remark"]
    ship.attempt_no = n["attempt_no"]
    ship.last_ndr_at = n["attempted_at"]
    ship.raw = item
    ship.synced_at = utcnow()
    if n["tms_status"]:
        ship.tms_status = n["tms_status"]

    session.add(
        NdrEvent(
            tenant_id=tenant_id,
            tms_ndr_id=n["tms_ndr_id"],
            awb=n["awb"],
            brand_name=n["brand_name"],
            reason_code=n["reason_code"],
            courier_remark=n["courier_remark"],
            attempt_no=n["attempt_no"],
            attempted_at=n["attempted_at"],
            payment_mode=n["payment_mode"],
            cod_amount=n["cod_amount"],
            customer_name=n["customer_name"],
            customer_phone=n["customer_phone"],
            preferred_language=n["preferred_language"],
            address_line1=n["address_line1"],
            city=n["city"],
            pincode=n["pincode"],
            items=n["items"],
            tms_status=n["tms_status"],
            source=source,
            raw=item,
        )
    )
    await add_timeline(
        session,
        tenant_id=tenant_id,
        awb=n["awb"],
        kind="ndr_received",
        summary=f"NDR received: {n['reason_code']} (attempt {n['attempt_no']}) via {source}",
        data={
            "ndr_id": n["tms_ndr_id"],
            "reason_code": n["reason_code"],
            "attempt_no": n["attempt_no"],
            "source": source,
        },
    )
    await session.flush()
    return True


async def poll_ndrs(
    client: TmsClient,
    session_factory: async_sessionmaker[AsyncSession],
    *,
    status: str = "open",
    per_page: int = 50,
    max_pages: int = 500,
) -> IngestStats:
    """Read every page of NDR events and ingest them, deduplicated."""
    stats = IngestStats()
    page: int | None = 1
    while page and stats.pages < max_pages:
        data = await client.get_ndr_page(status=status, page=page, per_page=per_page)
        items = data.get("data") or []
        if not items:
            break
        stats.pages += 1
        async with session_factory() as session:
            for item in items:
                stats.seen += 1
                created = await ingest_ndr_item(session, tenant_id=client.tenant_id, item=item, source="poll")
                if created:
                    stats.created += 1
                else:
                    stats.duplicates += 1
            await session.commit()
        next_page = data.get("next_page")
        page = int(next_page) if next_page else None
    return stats


@dataclass
class WebhookResult:
    accepted: bool
    created: bool = False
    reason: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


def _extract_awb(payload: Any) -> tuple[str | None, str | None]:
    """Tolerantly extract (awb, ndr_id) from an untrusted webhook payload."""
    if not isinstance(payload, dict):
        return None, None
    candidates = [payload]
    for key in ("data", "ndr", "event", "payload"):
        if isinstance(payload.get(key), dict):
            candidates.append(payload[key])
    awb = None
    ndr_id = None
    for c in candidates:
        awb = awb or c.get("awb") or c.get("shipment_id")
        ndr_id = ndr_id or c.get("ndr_id") or c.get("id")
    return (str(awb) if awb else None, str(ndr_id) if ndr_id else None)


async def handle_webhook_hint(
    payload: Any,
    client: TmsClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> WebhookResult:
    """Treat the webhook as a hint. Confirm with a TMS read before storing anything."""
    awb, ndr_id = _extract_awb(payload)
    if not awb:
        return WebhookResult(accepted=False, reason="no awb in payload")
    try:
        items = await client.get_ndr_for_awb(awb)
    except TmsNotFound:
        return WebhookResult(accepted=False, reason="awb not found in TMS")
    except TmsError:
        return WebhookResult(accepted=False, reason="could not confirm with TMS")
    if not items:
        return WebhookResult(accepted=False, reason="no NDR for awb in TMS")
    item = items[0]
    if ndr_id:
        match = next((i for i in items if str(i.get("ndr_id")) == ndr_id), None)
        if match is None:
            # The TMS does not know this ndr_id: do not trust the payload.
            return WebhookResult(accepted=False, reason="ndr_id does not match TMS")
        item = match

    async with session_factory() as session:
        created = await ingest_ndr_item(session, tenant_id=client.tenant_id, item=item, source="webhook")
        # Mirror the shipment snapshot too, so status changes show up promptly.
        try:
            snapshot = await client.get_shipment(awb)
        except TmsError:
            snapshot = None
        if snapshot:
            ship = (
                await session.execute(
                    select(Shipment).where(Shipment.tenant_id == client.tenant_id, Shipment.awb == awb)
                )
            ).scalar_one_or_none()
            if ship is not None:
                apply_shipment_snapshot(ship, snapshot)
        await session.commit()
    return WebhookResult(accepted=True, created=created, reason="confirmed" if created else "duplicate")
