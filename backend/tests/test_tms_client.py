import time

import pytest

from app.tms.client import TmsClient, parse_retry_after
from app.tms.errors import TmsNotFound, TmsUnavailable, TmsValidationError
from app.tms.ratelimit import PriorityRateLimiter
from tests.conftest import RecordingLimiter, SleepStub
from tests.fake_tms import FakeTms, client_transport, make_ndr, make_shipment

AWB = "DLVAWB0001"


def make_client(fake: FakeTms, *, sleeps=None, limiter=None, max_attempts: int = 3) -> TmsClient:
    return TmsClient(
        base_url="https://tms.test",
        api_key=fake.api_key,
        transport=client_transport(fake),
        limiter=limiter or RecordingLimiter(),  # type: ignore[arg-type]
        sleep=sleeps or SleepStub(),
        backoff_base=0.01,
        backoff_cap=0.05,
        max_attempts=max_attempts,
    )


@pytest.fixture
def fake() -> FakeTms:
    items = [make_ndr(f"ndr_{i}", f"DLVAWB{i:03d}") for i in range(5)]
    return FakeTms(ndr_items=items, shipments=[make_shipment(AWB)], pincodes={"560038": True})


def test_parse_retry_after():
    assert parse_retry_after("30") == 30.0
    assert parse_retry_after(None) is None
    assert parse_retry_after("later") is None


async def test_read_retries_500_then_succeeds(fake: FakeTms):
    fake.inject_status(500)
    fake.inject_status(500)
    sleeps = SleepStub()
    client = make_client(fake, sleeps=sleeps)
    shipment = await client.get_shipment(AWB)
    assert shipment["awb"] == AWB
    assert len(fake.calls) == 3
    assert len(sleeps.delays) == 2
    assert all(d >= 0 for d in sleeps.delays)


async def test_read_gives_up_after_max_attempts(fake: FakeTms):
    for _ in range(3):
        fake.inject_status(500)
    client = make_client(fake, max_attempts=3)
    with pytest.raises(TmsUnavailable):
        await client.get_shipment(AWB)
    assert len(fake.calls) == 3


async def test_timeout_is_retried_then_succeeds(fake: FakeTms):
    fake.inject_timeout()
    client = make_client(fake)
    shipment = await client.get_shipment(AWB)
    assert shipment["awb"] == AWB
    assert len(fake.calls) == 2


async def test_404_not_retried(fake: FakeTms):
    client = make_client(fake)
    with pytest.raises(TmsNotFound):
        await client.get_shipment("DLVMISSING")
    assert len(fake.calls) == 1


async def test_read_422_raises_validation_error(fake: FakeTms):
    fake.inject_status(422, body={"error": {"code": "BAD_PINCODE", "message": "bad"}})
    client = make_client(fake)
    with pytest.raises(TmsValidationError) as err:
        await client.check_pincode("560038")
    assert err.value.code == "BAD_PINCODE"
    assert len(fake.calls) == 1


async def test_429_sets_cooldown_and_honours_retry_after(fake: FakeTms):
    limiter = RecordingLimiter()
    fake.inject_rate_limit(30)
    client = make_client(fake, limiter=limiter)
    shipment = await client.get_shipment(AWB)
    assert shipment["awb"] == AWB
    assert limiter.cooldowns == [30.0]
    assert len(fake.calls) == 2


async def test_429_without_header_uses_default_cooldown(fake: FakeTms):
    limiter = RecordingLimiter()
    fake.inject_rate_limit(None)
    client = make_client(fake, limiter=limiter)
    await client.get_shipment(AWB)
    assert limiter.cooldowns == [60.0]


async def test_iter_ndr_follows_all_pages(fake: FakeTms):
    fakes = FakeTms(ndr_items=fake.ndr_items, shipments=fake.shipments, per_page=2)
    client = make_client(fakes)
    awbs = [item["awb"] for item in await _collect(client.iter_ndr(per_page=2))]
    assert awbs == [f"DLVAWB{i:03d}" for i in range(5)]
    assert len(fakes.calls) == 3


async def _collect(it):
    return [item async for item in it]


async def test_write_once_classifications(fake: FakeTms):
    sleeps = SleepStub()
    client = make_client(fake, sleeps=sleeps)
    # 200
    ok = await client.send_write_once("reattempt", AWB, {"date": "2026-12-23", "slot": "morning", "note": "x"}, idempotency_key="k-ok")
    assert ok.kind == "ok"
    assert ok.data is not None and ok.data["status"] == "REATTEMPT_SCHEDULED"
    # 429
    fake.inject_rate_limit(5)
    limited = await client.send_write_once("rto", AWB, {"reason": "x"}, idempotency_key="k-rl")
    assert limited.kind == "rate_limited"
    assert limited.retry_after == 5.0
    # timeout -> ambiguous
    fake.inject_timeout()
    ambiguous = await client.send_write_once("rto", AWB, {"reason": "x"}, idempotency_key="k-amb")
    assert ambiguous.kind == "ambiguous"
    # 422 -> rejected, not retried
    calls_before = len(fake.calls)
    rejected = await client.send_write_once("payment_mode", AWB, {"mode": "cod"}, idempotency_key="k-rej")
    assert rejected.kind == "rejected"
    assert rejected.status == 422
    assert len(fake.calls) == calls_before + 1


async def test_pincode_check(fake: FakeTms):
    client = make_client(fake)
    assert (await client.check_pincode("560038"))["serviceable"] is True
    assert (await client.check_pincode("110001"))["valid"] is True
    assert (await client.check_pincode("110001"))["serviceable"] is False


async def test_limiter_window_and_priority():
    limiter = PriorityRateLimiter(limit_per_minute=1, window_seconds=0.05)
    await limiter.acquire("high")
    started = time.monotonic()
    await limiter.acquire("high")
    elapsed = time.monotonic() - started
    assert elapsed >= 0.04


async def test_limiter_cooldown_blocks():
    limiter = PriorityRateLimiter(limit_per_minute=100, window_seconds=1.0)
    await limiter.set_cooldown(0.05)
    assert limiter.cooldown_remaining > 0
    started = time.monotonic()
    await limiter.acquire("high")
    assert time.monotonic() - started >= 0.04


async def test_limiter_high_priority_served_before_low():
    import asyncio

    limiter = PriorityRateLimiter(limit_per_minute=1, window_seconds=0.08)
    await limiter.acquire("high")  # window is full
    order: list[str] = []

    async def run(priority: str):
        await limiter.acquire(priority)
        order.append(priority)

    low = asyncio.create_task(run("low"))
    await asyncio.sleep(0.01)
    high = asyncio.create_task(run("high"))
    await asyncio.gather(low, high)
    assert order == ["high", "low"]
