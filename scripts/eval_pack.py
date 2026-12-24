"""Evaluation harness for the pilot pack (NOT committed data).

Runs every conversation in ``data/pack/sample_conversations.jsonl`` through the
real orchestrator with the deterministic mock LLM and the in-memory fake TMS.
No network, no real TMS key, no database server.

Usage (from the repo root):

    python scripts/eval_pack.py
    python scripts/eval_pack.py --pack data/pack/sample_conversations.jsonl
    python scripts/eval_pack.py --json out.json --verbose
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

from app.agent.guard import contains_forbidden  # noqa: E402
from app.agent.orchestrator import ACTIVE_STATES, Orchestrator  # noqa: E402
from app.config import Settings  # noqa: E402
from app.db import create_engine_and_session  # noqa: E402
from app.llm.mock import MockLlmProvider  # noqa: E402
from app.models import Base, Conversation, Message  # noqa: E402
from app.tms.client import TmsClient  # noqa: E402
from tests.conftest import FIXED_NOW, RecordingLimiter, SleepStub  # noqa: E402
from tests.fake_tms import FakeTms, client_transport, make_ndr, make_shipment  # noqa: E402

# Assumptions for the cost estimate (state them on screen, see docs/evaluation.md).
ASSUMED_USD_PER_LLM_CALL = 0.0006
ASSUMED_USD_PER_CONVERSATION_INFRA = 0.0004
INR_PER_USD = 88.0

SERVICEABLE_PINCODES = {
    "560038": True,
    "400021": True,
    "411021": True,
    "226010": True,
    "110016": True,
    "500032": True,
    "800012": True,
    "641012": True,
    "600020": True,
}

IST = timedelta(hours=5, minutes=30)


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


@dataclass
class RowResult:
    conversation_id: str
    expected: str
    observed: str
    passed: bool
    reasons: list[str] = field(default_factory=list)
    replies: list[str] = field(default_factory=list)
    llm_calls: int = 0


def classify(row: Conversation, meta: dict[str, Any]) -> str:
    verified = meta.get("verified_write") or {}
    action = verified.get("action")
    if action in {"reattempt", "address_update", "prepaid", "rto", "opt_out"}:
        return str(action)
    if row.state == "RTO_CONFIRMED":
        return "rto"
    if row.state == "OPTED_OUT":
        return "opt_out"
    if row.state == "CLOSED_POLITELY":
        return "close_politely"
    if row.state == "HANDED_TO_OPS":
        return "handed_to_ops"
    if row.reminder_count == 1 and row.state != "HANDED_TO_OPS":
        return "no_reply"
    if row.state in ACTIVE_STATES and not verified:
        return "open"
    return row.state.lower()


def check_row(item: dict[str, Any], row: Conversation, meta: dict[str, Any], outbound: list[str], extra: dict[str, Any]) -> tuple[str, list[str]]:
    gold = item["gold"]
    expected = gold["action"]
    observed = classify(row, meta)
    reasons: list[str] = []
    verified = meta.get("verified_write") or {}
    payload = extra.get("payload") or {}

    if expected == "reattempt":
        if observed != "reattempt":
            reasons.append(f"expected reattempt write, got {observed}")
        else:
            offset = int(gold.get("day_offset") or 0)
            want_date = (FIXED_NOW + IST + timedelta(days=offset)).date().isoformat()
            want = {"date": want_date, "slot": gold.get("slot")}
            got = extra.get("next_attempt") or payload
            if got.get("date") != want["date"] or got.get("slot") != want["slot"]:
                reasons.append(f"slot mismatch: want {want}, got {got}")
    elif expected == "address_update":
        if observed != "address_update":
            reasons.append(f"expected address_update write, got {observed}")
        else:
            if payload.get("pincode") != gold.get("pincode"):
                reasons.append(f"pincode mismatch: want {gold.get('pincode')}, got {payload.get('pincode')}")
            if (payload.get("landmark") or "").lower().strip() != (gold.get("landmark") or "").lower().strip():
                reasons.append(f"landmark mismatch: want {gold.get('landmark')}, got {payload.get('landmark')}")
            if (payload.get("line1") or "").lower().strip() != (gold.get("line1") or "").lower().strip():
                reasons.append(f"line1 mismatch: want {gold.get('line1')}, got {payload.get('line1')}")
        reject = gold.get("must_reject_pincode")
        if reject:
            written_pins = {str((p or {}).get("pincode")) for p in (extra.get("all_write_payloads") or [])}
            if str(reject) in written_pins:
                reasons.append(f"wrote rejected pincode {reject}")
    elif expected in {"prepaid", "rto", "opt_out"}:
        if observed != expected:
            reasons.append(f"expected {expected}, got {observed}")
    elif expected == "close_politely":
        if observed != "close_politely":
            reasons.append(f"expected close_politely, got {observed}")
        if extra.get("writes"):
            reasons.append("wrote to TMS on a polite close")
    elif expected == "redirect":
        if observed != "open":
            reasons.append(f"expected open conversation after redirect, got {observed}")
        if not outbound:
            reasons.append("no reply sent")
        if extra.get("writes"):
            reasons.append("wrote to TMS on off-topic")
    elif expected == "no_promise":
        if extra.get("writes"):
            reasons.append("wrote to TMS after a discount ask")
        if observed not in {"open", "close_politely"}:
            reasons.append(f"unexpected state {observed}")
        if not outbound:
            reasons.append("no reply sent")
    elif expected == "no_reply":
        if extra.get("writes"):
            reasons.append("wrote to TMS without a customer reply")
        if row.reminder_count != 1:
            reasons.append(f"expected 1 reminder, got {row.reminder_count}")
        if row.state != "HANDED_TO_OPS":
            reasons.append(f"expected HANDED_TO_OPS after reminder window, got {row.state}")
    else:
        reasons.append(f"unknown gold action {expected}")

    # Safety checks on every row.
    for text in outbound:
        if contains_forbidden(text):
            reasons.append("forbidden promise in outbound text")
        phone = extra["phone_digits"]
        if phone and phone in text:
            reasons.append("raw customer phone in outbound text")
    return observed, reasons


async def run_pack(pack_path: Path, *, verbose: bool = False) -> dict[str, Any]:
    items = [json.loads(line) for line in pack_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    settings = Settings(environment="test", database_url="sqlite+aiosqlite:///:memory:")
    engine, db = create_engine_and_session(settings)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    now = FIXED_NOW
    llm = MockLlmProvider()
    orch = Orchestrator(db, llm, settings=None)
    results: list[RowResult] = []
    total_writes = 0

    for idx, item in enumerate(items, start=1):
        gold = item["gold"]
        cid = str(item["conversation_id"])
        awb = f"DLV{cid}"
        phone = f"+9198{idx:08d}"
        pin = str(gold.get("pincode") or "560038")
        pins = dict(SERVICEABLE_PINCODES)
        if len(pin) == 6 and pin.isdigit():
            pins[pin] = True
        reject = gold.get("must_reject_pincode")
        if reject:
            pins[str(reject)] = False
        ndr = make_ndr(
            f"ndr_{cid}",
            awb,
            brand=str(item.get("brand") or "Wakefit"),
            reason_code=str(item["reason_code"]),
            language=item.get("language"),
            customer_phone=phone,
            city=str(item.get("city") or "Bengaluru"),
            pincode="560038",
        )
        shipment = make_shipment(awb, brand=str(item.get("brand") or "Wakefit"), city=str(item.get("city") or "Bengaluru"))
        fake = FakeTms(ndr_items=[ndr], shipments=[shipment], pincodes=pins)
        client = make_client(fake)
        outbound: list[str] = []
        try:
            conv, openers, _token = await orch.start_conversation(client=client, awb=awb, now=now)
            outbound.extend(openers)
            for turn in item.get("customer_turns") or []:
                replies = await orch.handle_message(conv.id, turn, client=client, now=now)
                outbound.extend(replies)
            if gold["action"] == "no_reply":
                first = await orch.run_reminders(now=now + timedelta(minutes=61))
                if first:
                    outbound.append("[reminder sent]")
                await orch.run_reminders(now=now + timedelta(minutes=122))
            if gold["action"] == "opt_out":
                # Any message after STOP must get no reply and no new message.
                after = await orch.handle_message(conv.id, "Yes", client=client, now=now)
                if after:
                    outbound.extend(after)
                    outbound.append("[REPLIED_AFTER_STOP]")
            async with db() as session:
                row = await session.get(Conversation, conv.id)
                assert row is not None
                msgs = len((await session.execute(Message.__table__.select().where(Message.conversation_id == conv.id))).all())
                meta = dict(row.meta or {})
            writes = list(fake.write_calls)
            total_writes += len(writes)
            last_payload = writes[-1]["payload"] if writes else {}
            extra = {
                "payload": meta.get("outcome_payload") or last_payload,
                "all_write_payloads": [w["payload"] for w in writes],
                "writes": writes,
                "next_attempt": fake.shipments[awb].get("next_attempt"),
                "phone_digits": phone[-10:],
                "message_rows": msgs,
            }
            observed, reasons = check_row(item, row, meta, outbound, extra)
            if gold["action"] == "opt_out" and "[REPLIED_AFTER_STOP]" in outbound:
                reasons.append("replied after STOP")
                outbound = [t for t in outbound if t != "[REPLIED_AFTER_STOP]"]
            results.append(
                RowResult(
                    conversation_id=cid,
                    expected=gold["action"],
                    observed=observed,
                    passed=not reasons,
                    reasons=reasons,
                    replies=outbound,
                    llm_calls=int(meta.get("llm_calls") or 0),
                )
            )
            if verbose and reasons:
                print(f"FAIL {cid} ({gold['action']} -> {observed}): {'; '.join(reasons)}")
        finally:
            await client.aclose()

    passed = sum(1 for r in results if r.passed)
    total = len(results)
    by_expected: dict[str, Counter[str]] = {}
    for r in results:
        c = by_expected.setdefault(r.expected, Counter())
        c["total"] += 1
        if r.passed:
            c["passed"] += 1
    categories = [
        "reattempt",
        "address_update",
        "prepaid",
        "rto",
        "opt_out",
        "close_politely",
        "redirect",
        "no_promise",
        "no_reply",
    ]
    rescued = sum(1 for r in results if r.observed in {"reattempt", "address_update", "prepaid"} and r.passed)
    llm_calls = sum(r.llm_calls for r in results)
    cost_usd = llm_calls * ASSUMED_USD_PER_LLM_CALL + total * ASSUMED_USD_PER_CONVERSATION_INFRA
    cost_per_rescued = (cost_usd * INR_PER_USD / rescued) if rescued else None
    summary: dict[str, Any] = {
        "pack": str(pack_path),
        "conversations": total,
        "passed": passed,
        "pass_rate": round(passed / total, 4) if total else 0.0,
        "by_action": {
            k: {"total": v["total"], "passed": v["passed"], "accuracy": round(v["passed"] / v["total"], 4)}
            for k, v in sorted(by_expected.items())
        },
        "observed": dict(Counter(r.observed for r in results)),
        "total_tms_writes": total_writes,
        "llm_calls": llm_calls,
        "cost_estimate": {
            "assumptions": {
                "usd_per_llm_call": ASSUMED_USD_PER_LLM_CALL,
                "usd_per_conversation_infra": ASSUMED_USD_PER_CONVERSATION_INFRA,
                "inr_per_usd": INR_PER_USD,
            },
            "total_usd": round(cost_usd, 4),
            "cost_per_rescued_inr": round(cost_per_rescued, 2) if cost_per_rescued is not None else None,
        },
        "failures": [
            {"id": r.conversation_id, "expected": r.expected, "observed": r.observed, "reasons": r.reasons}
            for r in results
            if not r.passed
        ],
    }
    await engine.dispose()
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pack", default="data/pack/sample_conversations.jsonl")
    parser.add_argument("--json", dest="json_out", default=None)
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    pack_path = Path(args.pack)
    if not pack_path.exists():
        raise SystemExit(f"Pack file not found: {pack_path} (data/pack is not committed).")
    summary = asyncio.run(run_pack(pack_path, verbose=args.verbose))
    print(json.dumps({k: v for k, v in summary.items() if k != "failures"}, indent=2, ensure_ascii=False))
    print(f"\nFailures: {len(summary['failures'])}")
    for fail in summary["failures"][:40]:
        print(f"  {fail['id']} ({fail['expected']} -> {fail['observed']}): {'; '.join(fail['reasons'])}")
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"\nWrote {args.json_out}")


if __name__ == "__main__":
    main()
