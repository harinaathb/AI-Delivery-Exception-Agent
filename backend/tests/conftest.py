from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
import pytest_asyncio

from app.config import Settings
from app.db import create_engine_and_session
from app.models import Base
from app.tms.client import TmsClient
from app.tms.ratelimit import reset_limiters
from tests.fake_tms import FakeTms, client_transport

# Tuesday 22 Dec 2026, 11:30 IST. Used for deterministic re-attempt date tests.
FIXED_NOW = datetime(2026, 12, 22, 6, 0, tzinfo=UTC)


class RecordingLimiter:
    """Limiter stub: records calls, never waits."""

    def __init__(self) -> None:
        self.acquired: list[str] = []
        self.cooldowns: list[float] = []

    async def acquire(self, priority: str = "high") -> None:
        self.acquired.append(priority)

    async def set_cooldown(self, seconds: float) -> None:
        self.cooldowns.append(seconds)


class SleepStub:
    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)


@pytest.fixture(autouse=True)
def _reset_limiters():
    reset_limiters()
    yield
    reset_limiters()


@pytest.fixture
def test_settings() -> Settings:
    return Settings(
        environment="test",
        database_url="sqlite+aiosqlite:///:memory:",
        auto_create_tables=False,
        tms_webhook_token="webhook-secret",
        admin_token="admin-secret",
    )


@pytest_asyncio.fixture
async def db(test_settings):
    engine, factory = create_engine_and_session(test_settings)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield factory
    await engine.dispose()


@pytest.fixture
def fake_tms() -> FakeTms:
    return FakeTms()


@pytest.fixture
def sleeps() -> SleepStub:
    return SleepStub()


@pytest.fixture
def limiter() -> RecordingLimiter:
    return RecordingLimiter()


@pytest.fixture
def tms_client(fake_tms: FakeTms, sleeps: SleepStub, limiter: RecordingLimiter) -> TmsClient:
    return TmsClient(
        base_url="https://tms.test",
        api_key=fake_tms.api_key,
        transport=client_transport(fake_tms),
        limiter=limiter,  # type: ignore[arg-type]
        sleep=sleeps,
        backoff_base=0.01,
        backoff_cap=0.05,
        max_attempts=3,
    )


async def fetch_all(session_factory, model, **where: Any):
    from sqlalchemy import select

    async with session_factory() as session:
        stmt = select(model)
        for key, value in where.items():
            stmt = stmt.where(getattr(model, key) == value)
        return list((await session.execute(stmt)).scalars().all())
