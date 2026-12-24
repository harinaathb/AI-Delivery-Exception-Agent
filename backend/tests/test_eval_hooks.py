"""Grader eval hooks and customer chat routes."""

from __future__ import annotations

from dataclasses import replace

import httpx
from sqlalchemy import select

from app.agent.orchestrator import Orchestrator
from app.context import encryption_secret
from app.crypto import decrypt_secret
from app.llm.mock import MockLlmProvider
from app.main import create_app
from app.models import Conversation
from app.tms.client import TmsClient
from tests.conftest import FIXED_NOW, RecordingLimiter, SleepStub
from tests.fake_tms import FakeTms, client_transport, make_ndr, make_shipment

AWB = "DLVEVAL0001"
KEY = "tms_evalkey_1234567890"


def make_fake(*ndr_awbs: str, reason_code: str = "COD_NOT_READY") -> FakeTms:
    return FakeTms(
        ndr_items=[make_ndr(f"ndr_{i}", awb, reason_code=reason_code) for i, awb in enumerate(ndr_awbs or (AWB,))],
        shipments=[make_shipment(awb) for awb in (ndr_awbs or (AWB,))],
        pincodes={"560038": True},
        api_key=KEY,
    )


def factory_for(fake: FakeTms, max_attempts: int = 3):
    def make(api_key: str) -> TmsClient:
        return TmsClient(
            base_url="https://tms.test",
            api_key=api_key,
            transport=client_transport(fake),
            limiter=RecordingLimiter(),  # type: ignore[arg-type]
            sleep=SleepStub(),
            backoff_base=0.01,
            backoff_cap=0.05,
            max_attempts=max_attempts,
        )

    return make


async def _request(app, method: str, path: str, **kwargs) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        return await http.request(method, path, **kwargs)


def eval_settings(test_settings):
    return replace(test_settings, enable_eval_hooks=True)


async def test_eval_hook_full_flow_and_key_encrypted(test_settings, db):
    settings = eval_settings(test_settings)
    fake = make_fake(AWB, reason_code="COD_NOT_READY")
    app = create_app(settings, session_factory=db, tms_client=None, tms_client_factory=factory_for(fake))
    async with app.router.lifespan_context(app):
        r = await _request(app, "POST", "/api/eval/conversations", json={"awb": AWB, "tms_api_key": KEY})
        assert r.status_code == 200, r.text
        body = r.json()
        cid = body["conversation_id"]
        assert body["messages"] and body["messages"][0]["text"]
        assert KEY not in r.text

        async with db() as s:
            conv = await s.get(Conversation, cid)
            assert conv is not None
            assert conv.tms_key_encrypted
            assert KEY not in conv.tms_key_encrypted
            assert decrypt_secret(encryption_secret(settings), conv.tms_key_encrypted) == KEY

        r = await _request(
            app, "POST", f"/api/eval/conversations/{cid}/messages", json={"text": "UPI link bhej do, abhi pay karta hoon"}
        )
        assert r.status_code == 200
        assert r.json()["messages"][0]["text"]
        assert fake.write_calls == []

        r = await _request(app, "POST", f"/api/eval/conversations/{cid}/messages", json={"text": "Yes"})
        assert r.status_code == 200
        assert "Done" in r.json()["messages"][0]["text"]
        # The write-back and its verification finished before the hook responded.
        assert fake.shipments[AWB]["payment_mode"] == "PREPAID_PENDING"
        assert fake.write_effect_count(AWB, "PAYMENT_LINK_SENT") == 1
        async with db() as s:
            conv = await s.get(Conversation, cid)
            assert conv is not None and conv.state == "RESOLVED"


async def test_eval_hook_lost_response_returns_only_after_reconcile(test_settings, db):
    clean_settings = eval_settings(test_settings)
    fake = make_fake(AWB, reason_code="COD_NOT_READY")
    app = create_app(clean_settings, session_factory=db, tms_client=None, tms_client_factory=factory_for(fake))
    async with app.router.lifespan_context(app):
        r = await _request(app, "POST", "/api/eval/conversations", json={"awb": AWB, "tms_api_key": KEY})
        cid = r.json()["conversation_id"]
        await _request(app, "POST", f"/api/eval/conversations/{cid}/messages", json={"text": "UPI pay karta hoon"})
        fake.inject_apply_then_lost(match=lambda req: req.method == "POST" and req.url.path.endswith("/payment-mode"))
        r = await _request(app, "POST", f"/api/eval/conversations/{cid}/messages", json={"text": "Yes"})
        assert r.status_code == 200
        assert "Done" in r.json()["messages"][0]["text"]
        assert len(fake.write_calls) == 1
        assert fake.write_effect_count(AWB, "PAYMENT_LINK_SENT") == 1
        async with db() as s:
            conv = (await s.execute(select(Conversation))).scalar_one()
            assert conv.state == "RESOLVED"
            assert (conv.meta or {}).get("verified_write", {}).get("reconciled") is True


async def test_eval_hook_wrong_key_and_unknown_awb_are_404(test_settings, db):
    settings = eval_settings(test_settings)
    fake = make_fake(AWB)
    app = create_app(settings, session_factory=db, tms_client=None, tms_client_factory=factory_for(fake))
    async with app.router.lifespan_context(app):
        r = await _request(app, "POST", "/api/eval/conversations", json={"awb": AWB, "tms_api_key": "tms_wrongkey_000000"})
        assert r.status_code == 404
        r = await _request(app, "POST", "/api/eval/conversations", json={"awb": "NOPE", "tms_api_key": KEY})
        assert r.status_code == 404
        r = await _request(app, "POST", "/api/eval/conversations/does-not-exist/messages", json={"text": "hi"})
        assert r.status_code == 404


def direct_client(fake: FakeTms) -> TmsClient:
    return factory_for(fake)(fake.api_key)


async def test_chat_link_view_and_send(test_settings, db):
    settings = test_settings
    fake = make_fake(AWB, reason_code="CUSTOMER_NOT_REACHABLE")
    tms_client = direct_client(fake)
    app = create_app(settings, session_factory=db, tms_client=tms_client)
    async with app.router.lifespan_context(app):
        orch = Orchestrator(db, MockLlmProvider(), settings=settings)
        conv, _texts, token = await orch.start_conversation(client=tms_client, awb=AWB, now=FIXED_NOW)
        assert token

        r = await _request(app, "GET", f"/api/chat/{token}")
        assert r.status_code == 200
        view = r.json()
        assert view["conversation_id"] == conv.id
        assert view["closed"] is False
        assert view["messages"][0]["sender"] == "agent"
        assert "customer_phone" not in view

        r = await _request(app, "POST", f"/api/chat/{token}/messages", json={"text": "Today evening"})
        assert r.status_code == 200
        data = r.json()
        assert data["messages"] and "confirm" in data["messages"][0]["text"].lower()
        assert data["state"] == "AWAITING_CONFIRMATION"

        r = await _request(app, "POST", f"/api/chat/{token}/messages", json={"text": "Yes"})
        assert r.status_code == 200
        assert r.json()["closed"] is True
        assert fake.shipments[AWB]["next_attempt"]["slot"] == "evening"

        r = await _request(app, "GET", "/api/chat/not-a-real-token")
        assert r.status_code == 404
        r = await _request(app, "POST", "/api/chat/not-a-real-token/messages", json={"text": "hi"})
        assert r.status_code == 404
