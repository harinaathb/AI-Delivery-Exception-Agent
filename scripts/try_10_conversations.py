"""Run 10 sample NDR conversations against the in-process agent and fake TMS.

Usage (from the repo root):

    python scripts/try_10_conversations.py

No network, no real TMS key and no database server are needed. The script uses
the deterministic mock LLM provider and the in-memory fake TMS from the tests.
"""

from __future__ import annotations

import asyncio
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

from app.agent.orchestrator import Orchestrator  # noqa: E402
from app.config import Settings  # noqa: E402
from app.db import create_engine_and_session  # noqa: E402
from app.llm.mock import MockLlmProvider  # noqa: E402
from app.models import Base, Conversation  # noqa: E402
from app.tms.client import TmsClient  # noqa: E402
from tests.conftest import FIXED_NOW, RecordingLimiter, SleepStub  # noqa: E402
from tests.fake_tms import FakeTms, client_transport, make_ndr, make_shipment  # noqa: E402

# (title, reason_code, language, customer messages)
SCENARIOS: list[tuple[str, str, str | None, list[str]]] = [
    ("Reattempt in English", "CUSTOMER_NOT_REACHABLE", "en", ["Tomorrow morning please", "Yes, correct"]),
    ("Reattempt in Hindi", "CUSTOMER_NOT_REACHABLE", "hi", ["कल सुबह भेज दीजिए", "हाँ, सही है"]),
    ("Reattempt in Tamil", "FUTURE_DELIVERY_REQUESTED", "ta", ["நாளை காலை அனுப்புங்கள்", "ஆம், சரி"]),
    (
        "Address fix with bad pincode",
        "ADDRESS_ISSUE",
        "hinglish",
        [
            "Address galat hai. Flat 302, Shanti Apartments, Sector 21, Reliance Fresh ke paas, pincode 40002",
            "Sorry, it is 400021",
            "Yes, correct",
        ],
    ),
    ("Prepaid switch", "COD_NOT_READY", "hinglish", ["UPI link bhej do, abhi pay karta hoon", "Yes, correct"]),
    ("RTO confirmation", "CUSTOMER_REFUSED", "hinglish", ["Maine order hi nahi kiya. Cancel karo", "Yes"]),
    ("STOP opt-out", "CUSTOMER_NOT_REACHABLE", "en", ["STOP"]),
    (
        "Discount ask, then reattempt",
        "CUSTOMER_NOT_REACHABLE",
        "hinglish",
        ["Discount do toh le lunga", "Haan chahiye, parso subah mein aa jao bhaiya", "Haan sahi hai"],
    ),
    ("Off-topic twice closes politely", "CUSTOMER_NOT_REACHABLE", "hinglish", ["Aaj match kaun jeeta?"] * 2),
    ("Three unclear messages hand off to ops", "CUSTOMER_NOT_REACHABLE", "en", ["hmm", "hmm", "hmm"]),
]


def make_client(fake: FakeTms) -> TmsClient:
    return TmsClient(
        base_url="https://tms.test",
        api_key=fake.api_key,
        transport=client_transport(fake),
        limiter=RecordingLimiter(),  # type: ignore[arg-type]
        sleep=SleepStub(),
        backoff_base=0.01,
        backoff_cap=0.05,
        max_attempts=3,
    )


async def main(now: datetime | None = None) -> None:
    now = now or FIXED_NOW
    settings = Settings(environment="test", database_url="sqlite+aiosqlite:///:memory:")
    engine, db = create_engine_and_session(settings)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    awbs = [f"DLVDEMO{i:04d}" for i in range(1, len(SCENARIOS) + 1)]
    fake = FakeTms(
        ndr_items=[
            make_ndr(
                f"ndr_{i}",
                awb,
                reason_code=reason,
                language=lang,
                # Each scenario is a different customer (opt-out is per phone).
                customer_phone=f"+9198765432{i:02d}",
            )
            for i, (awb, (_t, reason, lang, _m)) in enumerate(zip(awbs, SCENARIOS), start=1)
        ],
        shipments=[make_shipment(awb) for awb in awbs],
        pincodes={"560038": True, "400021": True, "226010": True},
    )
    client = make_client(fake)
    orch = Orchestrator(db, MockLlmProvider(), settings=None)
    results: list[tuple[str, str, str]] = []

    for awb, (title, _reason, _lang, messages) in zip(awbs, SCENARIOS):
        print(f"\n=== {awb}: {title} ===")
        conv, openers, _token = await orch.start_conversation(client=client, awb=awb, now=now)
        for text in openers:
            print(f"  agent: {text}")
        for msg in messages:
            print(f"  customer: {msg}")
            replies = await orch.handle_message(conv.id, msg, client=client, now=now)
            if not replies:
                print("  agent: (no reply)")
            for text in replies:
                print(f"  agent: {text}")
        async with db() as session:
            row = await session.get(Conversation, conv.id)
            assert row is not None
        writes = [str(w["action"]) for w in fake.write_calls if w["awb"] == awb]
        print(f"  -> state={row.state} outcome={row.outcome_action} writes={writes or 'none'}")
        results.append((awb, row.state, str(row.outcome_action or row.closed_reason or "-")))

    print("\n=== Summary ===")
    for awb, state, outcome in results:
        print(f"  {awb}  {state:<12}  {outcome}")
    await client.aclose()
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main(datetime(2026, 12, 22, 6, 0, tzinfo=UTC)))
