from sqlalchemy import select

from app.models import Brand, NdrEvent, Shipment, TimelineEvent
from app.tms.ingestion import handle_webhook_hint, poll_ndrs
from tests.fake_tms import FakeTms, make_ndr, make_shipment


def make_fake() -> FakeTms:
    items = [make_ndr(f"ndr_{i}", f"DLVAWB{i:03d}", brand="Wakefit" if i % 2 else "boAt") for i in range(5)]
    shipments = [make_shipment(f"DLVAWB{i:03d}") for i in range(5)]
    return FakeTms(ndr_items=items, shipments=shipments, per_page=2)


async def _count(db, model, **where):
    async with db() as session:
        stmt = select(model)
        for key, value in where.items():
            stmt = stmt.where(getattr(model, key) == value)
        return len(list((await session.execute(stmt)).scalars().all()))


async def test_poll_multi_page_then_dedupe(db, tms_client, fake_tms):
    fake = make_fake()
    from app.tms.client import TmsClient
    from tests.conftest import RecordingLimiter, SleepStub
    from tests.fake_tms import client_transport

    client = TmsClient(
        base_url="https://tms.test",
        api_key=fake.api_key,
        transport=client_transport(fake),
        limiter=RecordingLimiter(),  # type: ignore[arg-type]
        sleep=SleepStub(),
    )
    stats = await poll_ndrs(client, db, per_page=2)
    assert (stats.pages, stats.seen, stats.created, stats.duplicates) == (3, 5, 5, 0)
    assert await _count(db, NdrEvent) == 5
    assert await _count(db, Shipment) == 5
    assert await _count(db, Brand) == 2
    assert await _count(db, TimelineEvent, kind="ndr_received") == 5

    again = await poll_ndrs(client, db, per_page=2)
    assert (again.created, again.duplicates) == (0, 5)
    assert await _count(db, NdrEvent) == 5
    assert await _count(db, TimelineEvent, kind="ndr_received") == 5


async def test_webhook_hint_is_confirmed_by_read(db, tms_client, fake_tms):
    fake = make_fake()
    from app.tms.client import TmsClient
    from tests.conftest import RecordingLimiter, SleepStub
    from tests.fake_tms import client_transport

    client = TmsClient(
        base_url="https://tms.test",
        api_key=fake.api_key,
        transport=client_transport(fake),
        limiter=RecordingLimiter(),  # type: ignore[arg-type]
        sleep=SleepStub(),
    )
    # Untrusted payload claims a different reason and brand; those fields must be ignored.
    result = await handle_webhook_hint(
        {"awb": "DLVAWB001", "ndr_id": "ndr_1", "reason_code": "EVIL", "brand": "FakeBrand"},
        client,
        db,
    )
    assert result.accepted is True and result.created is True
    assert await _count(db, NdrEvent) == 1
    async with db() as session:
        event = (await session.execute(select(NdrEvent))).scalar_one()
        ship = (await session.execute(select(Shipment))).scalar_one()
    assert event.reason_code == "CUSTOMER_NOT_REACHABLE"
    assert event.source == "webhook"
    assert ship.tms_status == "NDR"
    assert ship.customer_phone == "+919876543210"


async def test_webhook_duplicate_after_poll(db, fake_tms):
    fake = make_fake()
    from app.tms.client import TmsClient
    from tests.conftest import RecordingLimiter, SleepStub
    from tests.fake_tms import client_transport

    client = TmsClient(
        base_url="https://tms.test",
        api_key=fake.api_key,
        transport=client_transport(fake),
        limiter=RecordingLimiter(),  # type: ignore[arg-type]
        sleep=SleepStub(),
    )
    await poll_ndrs(client, db, per_page=2)
    result = await handle_webhook_hint({"awb": "DLVAWB001", "ndr_id": "ndr_1"}, client, db)
    assert result.accepted is True
    assert result.created is False
    assert result.reason == "duplicate"
    assert await _count(db, NdrEvent) == 5
    assert await _count(db, TimelineEvent, kind="ndr_received") == 5


async def test_webhook_forged_unknown_awb_ignored(db, fake_tms):
    fake = make_fake()
    from app.tms.client import TmsClient
    from tests.conftest import RecordingLimiter, SleepStub
    from tests.fake_tms import client_transport

    client = TmsClient(
        base_url="https://tms.test",
        api_key=fake.api_key,
        transport=client_transport(fake),
        limiter=RecordingLimiter(),  # type: ignore[arg-type]
        sleep=SleepStub(),
    )
    result = await handle_webhook_hint({"awb": "DLVFORGED", "ndr_id": "ndr_x"}, client, db)
    assert result.accepted is False
    assert await _count(db, NdrEvent) == 0


async def test_webhook_mismatched_ndr_id_ignored(db, fake_tms):
    fake = make_fake()
    from app.tms.client import TmsClient
    from tests.conftest import RecordingLimiter, SleepStub
    from tests.fake_tms import client_transport

    client = TmsClient(
        base_url="https://tms.test",
        api_key=fake.api_key,
        transport=client_transport(fake),
        limiter=RecordingLimiter(),  # type: ignore[arg-type]
        sleep=SleepStub(),
    )
    result = await handle_webhook_hint({"awb": "DLVAWB001", "ndr_id": "ndr_not_real"}, client, db)
    assert result.accepted is False
    assert result.reason == "ndr_id does not match TMS"
    assert await _count(db, NdrEvent) == 0


async def test_webhook_garbage_payload_ignored(db, fake_tms):
    fake = make_fake()
    from app.tms.client import TmsClient
    from tests.conftest import RecordingLimiter, SleepStub
    from tests.fake_tms import client_transport

    client = TmsClient(
        base_url="https://tms.test",
        api_key=fake.api_key,
        transport=client_transport(fake),
        limiter=RecordingLimiter(),  # type: ignore[arg-type]
        sleep=SleepStub(),
    )
    for payload in (None, [], "text", {"foo": "bar"}):
        result = await handle_webhook_hint(payload, client, db)
        assert result.accepted is False
    assert fake.calls == []
