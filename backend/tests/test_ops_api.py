"""Phase 3 ops console API: auth, brand scoping, takeover, actions, metrics, brands."""

from __future__ import annotations

import httpx
import pytest
from sqlalchemy import select, update

from app.agent.orchestrator import Orchestrator
from app.auth import hash_password
from app.llm.mock import MockLlmProvider
from app.main import create_app
from app.models import Brand, Conversation, Message, User
from app.tms.client import TmsClient
from tests.conftest import FIXED_NOW, RecordingLimiter, SleepStub
from tests.fake_tms import FakeTms, client_transport, make_ndr, make_shipment

AWA = "DLVOPS00001"  # Wakefit
AWB = "DLVOPS00002"  # Boat


async def _request(app, method: str, path: str, **kwargs) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        return await http.request(method, path, **kwargs)


@pytest.fixture
def ops_fake() -> FakeTms:
    return FakeTms(
        ndr_items=[
            make_ndr("ndr_a", AWA, brand="Wakefit", reason_code="CUSTOMER_NOT_REACHABLE"),
            make_ndr("ndr_b", AWB, brand="Boat", reason_code="CUSTOMER_NOT_REACHABLE"),
        ],
        shipments=[make_shipment(AWA, brand="Wakefit"), make_shipment(AWB, brand="Boat")],
        pincodes={"560038": True},
    )


def _client(fake: FakeTms) -> TmsClient:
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


async def _seed(app, db, fake: FakeTms, tms_client):
    """Create two conversations (two brands) and two ops users."""
    async with app.router.lifespan_context(app):
        orch = app.state.ctx.orchestrator
        conv_a, _, _ = await orch.start_conversation(client=tms_client, awb=AWA, now=FIXED_NOW)
        conv_b, _, _ = await orch.start_conversation(client=tms_client, awb=AWB, now=FIXED_NOW)
        async with db() as s:
            brand_wakefit = (await s.execute(select(Brand).where(Brand.name == "Wakefit"))).scalar_one()
            brand_boat = (await s.execute(select(Brand).where(Brand.name == "Boat"))).scalar_one()
            s.add(User(email="admin@test.com", password_hash=hash_password("pw-admin"), role="admin", brand_ids=[], is_active=True))
            s.add(
                User(
                    email="agent@test.com",
                    password_hash=hash_password("pw-agent"),
                    role="ops_agent",
                    brand_ids=[brand_wakefit.id],
                    is_active=True,
                )
            )
            await s.commit()
    return conv_a.id, conv_b.id, brand_wakefit.id, brand_boat.id


async def _login(app, email: str, password: str) -> dict:
    r = await _request(app, "POST", "/api/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return r.json()


def _auth(session: dict, write: bool = False) -> dict:
    headers = {"Authorization": f"Bearer {session['token']}"}
    if write:
        headers["X-CSRF-Token"] = session["csrf_token"]
    return headers


async def test_login_and_auth_errors(test_settings, db, ops_fake, tms_client):
    tms_client = _client(ops_fake)
    app = create_app(test_settings, session_factory=db, tms_client=tms_client)
    await _seed(app, db, ops_fake, tms_client)
    async with app.router.lifespan_context(app):
        r = await _request(app, "POST", "/api/auth/login", json={"email": "admin@test.com", "password": "nope"})
        assert r.status_code == 401
        r = await _request(app, "POST", "/api/auth/login", json={"email": "ghost@test.com", "password": "nope"})
        assert r.status_code == 401
        admin = await _login(app, "admin@test.com", "pw-admin")
        assert admin["user"]["role"] == "admin"
        r = await _request(app, "GET", "/api/auth/me", headers=_auth(admin))
        assert r.status_code == 200 and r.json()["email"] == "admin@test.com"
        r = await _request(app, "GET", "/api/ops/conversations")
        assert r.status_code == 401
        r = await _request(app, "GET", "/api/ops/conversations", headers={"Authorization": "Bearer bad.token"})
        assert r.status_code == 401
        r = await _request(app, "POST", "/api/auth/logout", headers=_auth(admin))
        assert r.status_code == 403  # missing CSRF


async def test_change_password(test_settings, db, ops_fake, tms_client):
    tms_client = _client(ops_fake)
    app = create_app(test_settings, session_factory=db, tms_client=tms_client)
    await _seed(app, db, ops_fake, tms_client)
    async with app.router.lifespan_context(app):
        admin = await _login(app, "admin@test.com", "pw-admin")
        body = {"current_password": "pw-admin", "new_password": "new-secret-123"}
        r = await _request(app, "POST", "/api/auth/change-password", json=body, headers=_auth(admin))
        assert r.status_code == 403  # missing CSRF
        r = await _request(
            app,
            "POST",
            "/api/auth/change-password",
            json={"current_password": "wrong-pw", "new_password": "new-secret-123"},
            headers=_auth(admin, write=True),
        )
        assert r.status_code == 400 and r.json()["detail"]["code"] == "WRONG_PASSWORD"
        r = await _request(
            app,
            "POST",
            "/api/auth/change-password",
            json={"current_password": "pw-admin", "new_password": "short"},
            headers=_auth(admin, write=True),
        )
        assert r.status_code == 422
        r = await _request(app, "POST", "/api/auth/change-password", json=body, headers=_auth(admin, write=True))
        assert r.status_code == 200 and r.json()["ok"] is True
        r = await _request(app, "POST", "/api/auth/login", json={"email": "admin@test.com", "password": "pw-admin"})
        assert r.status_code == 401
        new_admin = await _login(app, "admin@test.com", "new-secret-123")
        assert new_admin["user"]["role"] == "admin"


async def test_reset_password_with_recovery_key(test_settings, db, ops_fake, tms_client):
    tms_client = _client(ops_fake)
    # Without OPS_RESET_KEY the reset endpoint is disabled.
    app = create_app(test_settings, session_factory=db, tms_client=tms_client)
    await _seed(app, db, ops_fake, tms_client)
    body = {"email": "admin@test.com", "reset_key": "reset-key-123456", "new_password": "brand-new-pw-1"}
    async with app.router.lifespan_context(app):
        r = await _request(app, "POST", "/api/auth/reset-password", json=body)
        assert r.status_code == 503 and r.json()["detail"]["code"] == "RESET_DISABLED"
        # Turn the recovery key on for the running app.
        app.state.ctx.settings.ops_reset_key = "reset-key-123456"
        r = await _request(
            app, "POST", "/api/auth/reset-password", json={**body, "reset_key": "wrong-key-000000"}
        )
        assert r.status_code == 400 and r.json()["detail"]["code"] == "RESET_FAILED"
        r = await _request(app, "POST", "/api/auth/reset-password", json={**body, "new_password": "short"})
        assert r.status_code == 422
        r = await _request(app, "POST", "/api/auth/reset-password", json=body)
        assert r.status_code == 200 and r.json()["ok"] is True
        r = await _request(app, "POST", "/api/auth/login", json={"email": "admin@test.com", "password": "pw-admin"})
        assert r.status_code == 401
        new_admin = await _login(app, "admin@test.com", "brand-new-pw-1")
        assert new_admin["user"]["role"] == "admin"


async def test_brand_scoping_on_list_and_detail(test_settings, db, ops_fake, tms_client):
    tms_client = _client(ops_fake)
    app = create_app(test_settings, session_factory=db, tms_client=tms_client)
    conv_a, conv_b, brand_a, brand_b = await _seed(app, db, ops_fake, tms_client)
    async with app.router.lifespan_context(app):
        admin = await _login(app, "admin@test.com", "pw-admin")
        agent = await _login(app, "agent@test.com", "pw-agent")

        r = await _request(app, "GET", "/api/ops/conversations", headers=_auth(admin))
        assert {c["awb"] for c in r.json()["items"]} == {AWA, AWB}

        r = await _request(app, "GET", "/api/ops/conversations", headers=_auth(agent))
        items = r.json()["items"]
        assert [c["awb"] for c in items] == [AWA]
        # PII is masked in the list.
        assert items[0]["customer_name"] == "A*** R***"
        assert "98765" not in items[0]["customer_phone"]

        r = await _request(app, "GET", f"/api/ops/conversations/{conv_a}", headers=_auth(agent))
        assert r.status_code == 200
        r = await _request(app, "GET", f"/api/ops/conversations/{conv_b}", headers=_auth(agent))
        assert r.status_code == 404

        r = await _request(app, "GET", "/api/ops/brands", headers=_auth(agent))
        assert [b["id"] for b in r.json()["items"]] == [brand_a]
        r = await _request(app, "GET", "/api/ops/brands", headers=_auth(admin))
        assert {b["id"] for b in r.json()["items"]} == {brand_a, brand_b}

        r = await _request(app, "GET", "/api/ops/conversations?state=AWAITING_REPLY", headers=_auth(admin))
        assert len(r.json()["items"]) == 2
        r = await _request(app, "GET", f"/api/ops/conversations?q={AWA}", headers=_auth(agent))
        assert [c["awb"] for c in r.json()["items"]] == [AWA]
        r = await _request(app, "GET", f"/api/ops/metrics?brand_id={brand_b}", headers=_auth(agent))
        assert r.status_code == 403


async def test_takeover_reply_action_and_handback(test_settings, db, ops_fake, tms_client):
    tms_client = _client(ops_fake)
    app = create_app(test_settings, session_factory=db, tms_client=tms_client)
    conv_a, conv_b, _brand_a, _brand_b = await _seed(app, db, ops_fake, tms_client)
    async with app.router.lifespan_context(app):
        admin = await _login(app, "admin@test.com", "pw-admin")
        agent = await _login(app, "agent@test.com", "pw-agent")

        # CSRF required for writes.
        r = await _request(app, "POST", f"/api/ops/conversations/{conv_a}/takeover", json={"version": 1}, headers=_auth(agent))
        assert r.status_code == 403
        # Stale version is rejected.
        r = await _request(
            app, "POST", f"/api/ops/conversations/{conv_b}/takeover", json={"version": 99}, headers=_auth(admin, True)
        )
        assert r.status_code == 409 and r.json()["detail"]["code"] == "VERSION_CONFLICT"

        # Takeover succeeds once.
        r = await _request(
            app, "POST", f"/api/ops/conversations/{conv_a}/takeover", json={"version": 1}, headers=_auth(agent, True)
        )
        assert r.status_code == 200, r.text
        assert r.json()["state"] == "HUMAN" and r.json()["version"] == 2
        # Second operator cannot take it over.
        r = await _request(
            app, "POST", f"/api/ops/conversations/{conv_a}/takeover", json={"version": 2}, headers=_auth(admin, True)
        )
        assert r.status_code == 409 and r.json()["detail"]["code"] == "ALREADY_TAKEN"

        # While HUMAN, the agent does not reply and makes no LLM call.
        orch = Orchestrator(db, MockLlmProvider(), settings=test_settings)
        replies = await orch.handle_message(conv_a, "Today evening", client=tms_client, now=FIXED_NOW)
        assert replies == []
        async with db() as s:
            msgs = (
                await s.execute(select(Message).where(Message.conversation_id == conv_a).order_by(Message.created_at))
            ).scalars().all()
            last = msgs[-1]
            assert last.direction == "in" and last.sender == "customer"

        # Forbidden promise in operator reply is blocked.
        r = await _request(
            app,
            "POST",
            f"/api/ops/conversations/{conv_a}/reply",
            json={"text": "I will give you a refund"},
            headers=_auth(agent, True),
        )
        assert r.status_code == 422 and r.json()["detail"]["code"] == "FORBIDDEN_PROMISE"
        r = await _request(
            app,
            "POST",
            f"/api/ops/conversations/{conv_a}/reply",
            json={"text": "We are checking this. Call +919876543210 for updates."},
            headers=_auth(agent, True),
        )
        assert r.status_code == 200

        # Detail masks PII in messages.
        r = await _request(app, "GET", f"/api/ops/conversations/{conv_a}", headers=_auth(agent))
        detail = r.json()
        texts = " ".join(m["text"] for m in detail["messages"])
        assert "9876543210" not in texts
        assert "********10" in texts
        assert detail["customer_name"] == "A*** R***"
        assert "12," not in detail["address_line1"]
        assert any(e["kind"] == "takeover" for e in detail["timeline"])

        # Operator action goes through the same validation + ledger and is verified.
        r = await _request(
            app,
            "POST",
            f"/api/ops/conversations/{conv_a}/actions",
            json={"action": "reattempt", "payload": {"date": "2026-12-23", "slot": "night"}},
            headers=_auth(agent, True),
        )
        assert r.status_code == 422  # invalid slot rejected before any TMS call
        r = await _request(
            app,
            "POST",
            f"/api/ops/conversations/{conv_a}/actions",
            json={"action": "prepaid", "payload": {"mode": "prepaid"}},
            headers=_auth(agent, True),
        )
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["verified"] is True and data["state"] == "RESOLVED"
        assert ops_fake.shipments[AWA]["payment_mode"] == "PREPAID_PENDING"

        # Closed conversation cannot be taken over.
        r = await _request(
            app, "POST", f"/api/ops/conversations/{conv_a}/takeover", json={"version": 3}, headers=_auth(admin, True)
        )
        assert r.status_code == 409 and r.json()["detail"]["code"] == "CLOSED"

        # Takeover + handback restores the previous state and resets the reminder.
        r = await _request(
            app, "POST", f"/api/ops/conversations/{conv_b}/takeover", json={"version": 1}, headers=_auth(admin, True)
        )
        assert r.status_code == 200
        r = await _request(app, "POST", f"/api/ops/conversations/{conv_b}/handback", headers=_auth(admin, True))
        assert r.status_code == 200
        assert r.json()["state"] == "AWAITING_REPLY"
        async with db() as s:
            row = await s.get(Conversation, conv_b)
            assert row is not None and row.assigned_operator_id is None and row.reminder_due_at is not None


async def test_attention_queue_metrics_and_brand_config(test_settings, db, ops_fake, tms_client):
    tms_client = _client(ops_fake)
    app = create_app(test_settings, session_factory=db, tms_client=tms_client)
    conv_a, conv_b, brand_a, _brand_b = await _seed(app, db, ops_fake, tms_client)
    async with app.router.lifespan_context(app):
        admin = await _login(app, "admin@test.com", "pw-admin")
        agent = await _login(app, "agent@test.com", "pw-agent")

        # Resolve conv A via an operator action, so one rescue exists.
        await _request(app, "POST", f"/api/ops/conversations/{conv_a}/takeover", json={"version": 1}, headers=_auth(agent, True))
        r = await _request(
            app,
            "POST",
            f"/api/ops/conversations/{conv_a}/actions",
            json={"action": "prepaid", "payload": {"mode": "prepaid"}},
            headers=_auth(agent, True),
        )
        assert r.status_code == 200 and r.json()["verified"] is True

        # Mark conv B as needing attention directly (Boat brand).
        async with db() as s:
            await s.execute(
                update(Conversation).where(Conversation.id == conv_b).values(needs_attention=True, attention_reason="test")
            )
            await s.commit()

        r = await _request(app, "GET", "/api/ops/attention", headers=_auth(admin))
        assert [c["id"] for c in r.json()["items"]] == [conv_b]
        r = await _request(app, "GET", "/api/ops/attention", headers=_auth(agent))
        assert r.json()["items"] == []

        r = await _request(app, "GET", "/api/ops/metrics", headers=_auth(admin))
        assert r.status_code == 200
        metrics = r.json()
        totals = metrics["totals"]
        assert totals["ndrs_worked"] == 2
        assert totals["rescued"] == 1
        assert totals["rescued_rate"] == 0.5
        assert totals["prepaid_switches"] == 1
        assert totals["needs_attention"] == 1
        assert "contact_rate" in metrics["definitions"]
        assert "rescued" in metrics["definitions"]

        r = await _request(app, "GET", "/api/ops/metrics", headers=_auth(agent))
        totals = r.json()["totals"]
        assert totals["ndrs_worked"] == 1 and totals["rescued"] == 1 and totals["rescued_rate"] == 1.0

        # Brand config: admin only, validated values.
        r = await _request(
            app,
            "PUT",
            f"/api/ops/brands/{brand_a}",
            json={"reminder_delay_minutes": 45, "allowed_actions": ["reattempt", "rto"]},
            headers=_auth(agent, True),
        )
        assert r.status_code == 403
        r = await _request(
            app,
            "PUT",
            f"/api/ops/brands/{brand_a}",
            json={"reminder_delay_minutes": 45, "allowed_actions": ["reattempt", "rto"]},
            headers=_auth(admin, True),
        )
        assert r.status_code == 200
        assert r.json()["reminder_delay_minutes"] == 45
        assert r.json()["allowed_actions"] == ["reattempt", "rto"]
        r = await _request(
            app, "PUT", f"/api/ops/brands/{brand_a}", json={"allowed_actions": ["teleport"]}, headers=_auth(admin, True)
        )
        assert r.status_code == 422
