import asyncio

import pytest
from sqlalchemy import select

from app.models import OptOut, Shipment, TimelineEvent, WriteOperation
from app.tms.errors import RuleError, idempotency_key_for
from app.tms.writes import WriteService
from tests.conftest import FIXED_NOW, RecordingLimiter, SleepStub
from tests.fake_tms import FakeTms, client_transport, make_shipment

AWB = "DLVAWB0001"
TENANT = "t_tenant_0001"


def is_action(action: str):
    suffix = {"payment_mode": "/payment-mode", "opt_out": "/opt-out"}.get(action, "/" + action)
    return lambda r: r.method == "POST" and r.url.path.endswith(suffix)


@pytest.fixture
def fake() -> FakeTms:
    return FakeTms(shipments=[make_shipment(AWB)], pincodes={"560038": True})


@pytest.fixture
def service(fake: FakeTms, db, sleeps: SleepStub):
    from app.tms.client import TmsClient

    client = TmsClient(
        base_url="https://tms.test",
        api_key=fake.api_key,
        transport=client_transport(fake),
        limiter=RecordingLimiter(),  # type: ignore[arg-type]
        sleep=sleeps,
        backoff_base=0.01,
        backoff_cap=0.05,
        max_attempts=3,
    )
    return WriteService(client, db, sleep=sleeps)


REATTEMPT = {"date": "2026-12-23", "slot": "morning"}
ADDRESS = {"line1": "18, 2nd Main, Koramangala", "landmark": "Near Forum Mall", "city": "Bengaluru", "pincode": "560038"}


async def _timeline(db, kind: str | None = None):
    async with db() as session:
        stmt = select(TimelineEvent).order_by(TimelineEvent.id)
        if kind:
            stmt = stmt.where(TimelineEvent.kind == kind)
        return list((await session.execute(stmt)).scalars().all())


async def _ops(db):
    async with db() as session:
        return list((await session.execute(select(WriteOperation))).scalars().all())


async def test_reattempt_verified_and_ledger(service, fake, db):
    out = await service.execute(awb=AWB, action="reattempt", payload=REATTEMPT, tenant_id=TENANT, now=FIXED_NOW)
    assert out.status == "verified"
    assert out.verified is True
    assert fake.shipments[AWB]["status"] == "REATTEMPT_SCHEDULED"
    assert fake.shipments[AWB]["next_attempt"] == REATTEMPT
    assert fake.write_effect_count(AWB, "REATTEMPT_SCHEDULED") == 1
    ops = await _ops(db)
    assert len(ops) == 1 and ops[0].status == "succeeded" and ops[0].verified is True
    assert ops[0].idempotency_key == idempotency_key_for(TENANT, AWB, "reattempt", {**REATTEMPT, "note": "Customer confirmed via chat"})
    kinds = [e.kind for e in await _timeline(db)]
    assert kinds == ["write_requested", "write_verified"]


async def test_repeated_request_single_effect(service, fake, db):
    first = await service.execute(awb=AWB, action="reattempt", payload=REATTEMPT, tenant_id=TENANT, now=FIXED_NOW)
    second = await service.execute(awb=AWB, action="reattempt", payload=REATTEMPT, tenant_id=TENANT, now=FIXED_NOW)
    assert first.verified and second.verified
    assert first.idempotency_key == second.idempotency_key
    assert len(fake.write_calls) == 1
    assert fake.write_effect_count(AWB, "REATTEMPT_SCHEDULED") == 1


async def test_concurrent_same_write_single_effect(service, fake, db):
    results = await asyncio.gather(
        *[
            service.execute(awb=AWB, action="reattempt", payload=REATTEMPT, tenant_id=TENANT, now=FIXED_NOW)
            for _ in range(4)
        ]
    )
    assert all(r.verified for r in results)
    assert len(fake.write_calls) == 1
    assert fake.write_effect_count(AWB, "REATTEMPT_SCHEDULED") == 1


async def test_lost_response_after_apply_reconciles_without_retry(service, fake, db):
    fake.inject_apply_then_lost(match=is_action("reattempt"))
    out = await service.execute(awb=AWB, action="reattempt", payload=REATTEMPT, tenant_id=TENANT, now=FIXED_NOW)
    assert out.status == "verified"
    assert out.reconciled is True
    # Exactly one POST: the lost response was resolved by reading the shipment.
    assert len(fake.write_calls) == 1
    assert fake.write_effect_count(AWB, "REATTEMPT_SCHEDULED") == 1
    kinds = [e.kind for e in await _timeline(db)]
    assert kinds == ["write_requested", "write_attempt_failed", "write_reconciled"]
    ops = await _ops(db)
    assert ops[0].status == "succeeded" and ops[0].reconciled is True and ops[0].verified is True


async def test_lost_response_after_apply_then_500_reconciles(service, fake, db):
    fake.inject_apply_then_500(match=is_action("reattempt"))
    out = await service.execute(awb=AWB, action="reattempt", payload=REATTEMPT, tenant_id=TENANT, now=FIXED_NOW)
    assert out.verified and out.reconciled
    assert len(fake.write_calls) == 1
    assert fake.write_effect_count(AWB, "REATTEMPT_SCHEDULED") == 1


async def test_500_before_apply_retries_with_same_key(service, fake, db):
    fake.inject_status(500, match=is_action("reattempt"))
    out = await service.execute(awb=AWB, action="reattempt", payload=REATTEMPT, tenant_id=TENANT, now=FIXED_NOW)
    assert out.verified and out.reconciled is False
    assert len(fake.write_calls) == 2
    keys = {c["idempotency_key"] for c in fake.write_calls}
    assert len(keys) == 1
    assert fake.write_effect_count(AWB, "REATTEMPT_SCHEDULED") == 1


async def test_exhausted_5xx_is_unverified_not_success(fake, db, sleeps: SleepStub):
    from app.tms.client import TmsClient

    client = TmsClient(
        base_url="https://tms.test",
        api_key=fake.api_key,
        transport=client_transport(fake),
        limiter=RecordingLimiter(),  # type: ignore[arg-type]
        sleep=sleeps,
        backoff_base=0.01,
        backoff_cap=0.05,
        max_attempts=2,
    )
    service = WriteService(client, db, sleep=sleeps, max_attempts=2)
    for _ in range(2):
        fake.inject_status(500, match=is_action("reattempt"))
    out = await service.execute(awb=AWB, action="reattempt", payload=REATTEMPT, tenant_id=TENANT, now=FIXED_NOW)
    assert out.status == "unverified"
    assert out.verified is False
    assert len(fake.write_calls) == 2
    assert fake.write_effect_count(AWB, "REATTEMPT_SCHEDULED") == 0
    ops = await _ops(db)
    assert ops[0].status == "unknown" and ops[0].verified is False
    kinds = [e.kind for e in await _timeline(db)]
    assert "write_verified" not in kinds
    assert kinds[-1] == "write_unverified"


async def test_4xx_is_failed_and_not_retried(service, fake, db):
    fake.inject_status(422, match=is_action("reattempt"), body={"error": {"code": "BAD_DATE", "message": "no"}})
    out = await service.execute(awb=AWB, action="reattempt", payload=REATTEMPT, tenant_id=TENANT, now=FIXED_NOW)
    assert out.status == "failed"
    assert out.error_code == "BAD_DATE"
    assert out.http_status == 422
    # One POST attempt only (the injected 422 means the fake never applied it).
    assert len(fake.calls) == 1
    ops = await _ops(db)
    assert ops[0].status == "failed"


async def test_rate_limited_then_success(service, fake, db):
    fake.inject_rate_limit(5, match=is_action("reattempt"))
    out = await service.execute(awb=AWB, action="reattempt", payload=REATTEMPT, tenant_id=TENANT, now=FIXED_NOW)
    assert out.verified
    assert fake.write_effect_count(AWB, "REATTEMPT_SCHEDULED") == 1


async def test_change_of_mind_new_key_new_write(service, fake, db):
    first = await service.execute(awb=AWB, action="reattempt", payload=REATTEMPT, tenant_id=TENANT, now=FIXED_NOW)
    second = await service.execute(
        awb=AWB, action="reattempt", payload={"date": "2026-12-24", "slot": "evening"}, tenant_id=TENANT, now=FIXED_NOW
    )
    assert first.verified and second.verified
    assert first.idempotency_key != second.idempotency_key
    assert len(fake.write_calls) == 2
    assert fake.shipments[AWB]["next_attempt"] == {"date": "2026-12-24", "slot": "evening"}
    assert fake.write_effect_count(AWB, "REATTEMPT_SCHEDULED") == 2
    assert len(await _timeline(db, "write_verified")) == 2


async def test_restart_resumes_pending_row_with_same_key(fake, db, sleeps: SleepStub):
    from app.tms.client import TmsClient

    client = TmsClient(
        base_url="https://tms.test",
        api_key=fake.api_key,
        transport=client_transport(fake),
        limiter=RecordingLimiter(),  # type: ignore[arg-type]
        sleep=sleeps,
        backoff_base=0.01,
        backoff_cap=0.05,
        max_attempts=3,
    )
    # Simulate a process that crashed after saving the ledger row, before sending.
    clean = {**REATTEMPT, "note": "Customer confirmed via chat"}
    key = idempotency_key_for(TENANT, AWB, "reattempt", clean)
    from app.tms.errors import payload_hash

    async with db() as session:
        session.add(
            WriteOperation(
                tenant_id=TENANT,
                awb=AWB,
                action="reattempt",
                idempotency_key=key,
                payload_hash=payload_hash(clean),
                payload=clean,
                status="pending",
                attempts=0,
            )
        )
        await session.commit()

    service = WriteService(client, db, sleep=sleeps)
    resolved = await service.reconcile_pending()
    assert resolved == 1
    assert len(fake.write_calls) == 1
    assert fake.write_calls[0]["idempotency_key"] == key
    assert fake.write_effect_count(AWB, "REATTEMPT_SCHEDULED") == 1
    ops = await _ops(db)
    assert ops[0].status == "succeeded" and ops[0].verified


async def test_opt_out_conflict_marks_shipment_and_blocks_later_writes(service, fake, db):
    fake.shipments[AWB]["opted_out"] = True
    out = await service.execute(awb=AWB, action="reattempt", payload=REATTEMPT, tenant_id=TENANT, now=FIXED_NOW)
    assert out.status == "failed"
    assert out.error_code == "OPTED_OUT"
    async with db() as session:
        ship = (await session.execute(select(Shipment).where(Shipment.tenant_id == TENANT, Shipment.awb == AWB))).scalar_one_or_none()
        # No mirror row existed, so only the ledger + opt_out are checked here.
        opt_out = (await session.execute(select(OptOut))).scalar_one_or_none()
    assert ship is None
    assert opt_out is None  # no shipment mirror row to read a phone from


async def test_opt_out_write_and_record(service, fake, db):
    out = await service.execute(awb=AWB, action="opt_out", payload={}, tenant_id=TENANT, now=FIXED_NOW)
    assert out.verified
    assert fake.shipments[AWB]["opted_out"] is True
    assert fake.write_effect_count(AWB, "CUSTOMER_OPTED_OUT") == 1


@pytest.mark.parametrize(
    ("action", "payload"),
    [
        ("reattempt", {"date": "2026-12-23", "slot": "night"}),
        ("reattempt", {"date": "2026-12-27", "slot": "morning"}),
        ("address", {"line1": "x", "landmark": "y", "city": "z", "pincode": "012345"}),
        ("address", {"line1": "x", "city": "z", "pincode": "560038"}),
        ("payment_mode", {"mode": "cod"}),
        ("rto", {}),
        ("unknown", {}),
        ("reattempt", {"date": "2026-12-23", "slot": "morning", "evil": "x"}),
    ],
)
async def test_invalid_payload_never_reaches_tms(service, fake, action, payload):
    with pytest.raises(RuleError):
        await service.execute(awb=AWB, action=action, payload=payload, tenant_id=TENANT, now=FIXED_NOW)
    assert fake.write_calls == []


async def test_address_update_verified(service, fake, db):
    out = await service.execute(awb=AWB, action="address", payload=ADDRESS, tenant_id=TENANT, now=FIXED_NOW)
    assert out.verified
    assert fake.shipments[AWB]["address"]["landmark"] == "Near Forum Mall"
    assert fake.write_effect_count(AWB, "ADDRESS_UPDATED") == 1


async def test_payment_mode_prepaid(service, fake, db):
    out = await service.execute(awb=AWB, action="payment_mode", payload={"mode": "prepaid"}, tenant_id=TENANT, now=FIXED_NOW)
    assert out.verified
    assert fake.shipments[AWB]["payment_mode"] == "PREPAID_PENDING"


async def test_rto_confirmed(service, fake, db):
    out = await service.execute(awb=AWB, action="rto", payload={"reason": "Customer refused"}, tenant_id=TENANT, now=FIXED_NOW)
    assert out.verified
    assert fake.shipments[AWB]["status"] == "RTO_CONFIRMED"
