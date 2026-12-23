import httpx
import pytest

from app.main import create_app
from tests.fake_tms import FakeTms, make_ndr, make_shipment


def build_app(settings, db, client):
    return create_app(settings, session_factory=db, tms_client=client)


@pytest.fixture
def tms_client(api_fake, sleeps, limiter):
    from app.tms.client import TmsClient
    from tests.fake_tms import client_transport

    return TmsClient(
        base_url="https://tms.test",
        api_key=api_fake.api_key,
        transport=client_transport(api_fake),
        limiter=limiter,
        sleep=sleeps,
        backoff_base=0.01,
        backoff_cap=0.05,
        max_attempts=3,
    )


async def _request(app, method: str, path: str, **kwargs) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        return await http.request(method, path, **kwargs)


@pytest.fixture
def api_fake() -> FakeTms:
    return FakeTms(
        ndr_items=[make_ndr("ndr_1", "DLVAWB001"), make_ndr("ndr_2", "DLVAWB002")],
        shipments=[make_shipment("DLVAWB001"), make_shipment("DLVAWB002")],
    )


async def test_healthz_and_readyz(test_settings, db, api_fake, tms_client):
    app = build_app(test_settings, db, tms_client)
    async with app.router.lifespan_context(app):
        r = await _request(app, "GET", "/healthz")
        assert r.status_code == 200
        assert r.json()["status"] == "ok"
        assert r.headers.get("X-Request-ID")
        r = await _request(app, "GET", "/readyz")
        assert r.status_code == 200
        assert r.json()["status"] == "ready"


async def test_webhook_token_checks(test_settings, db, tms_client, api_fake):
    app = build_app(test_settings, db, tms_client)
    async with app.router.lifespan_context(app):
        body = {"awb": "DLVAWB001", "ndr_id": "ndr_1"}
        r = await _request(app, "POST", "/api/webhooks/tms", json=body)
        assert r.status_code == 401
        r = await _request(app, "POST", "/api/webhooks/tms", json=body, headers={"X-Webhook-Token": "wrong"})
        assert r.status_code == 401
        r = await _request(
            app, "POST", "/api/webhooks/tms", json=body, headers={"X-Webhook-Token": "webhook-secret"}
        )
        assert r.status_code == 200
        assert r.json() == {"accepted": True, "created": True, "reason": "confirmed"}


async def test_webhook_disabled_without_token(db, api_fake, tms_client):
    from app.config import Settings

    settings = Settings(environment="test", tms_webhook_token="", admin_token="")
    app = build_app(settings, db, tms_client)
    async with app.router.lifespan_context(app):
        r = await _request(app, "POST", "/api/webhooks/tms", json={})
        assert r.status_code == 503
        r = await _request(app, "POST", "/api/admin/ingest/poll")
        assert r.status_code == 503


async def test_admin_poll(test_settings, db, tms_client, api_fake):
    app = build_app(test_settings, db, tms_client)
    async with app.router.lifespan_context(app):
        r = await _request(app, "POST", "/api/admin/ingest/poll", headers={"X-Admin-Token": "wrong"})
        assert r.status_code == 401
        r = await _request(app, "POST", "/api/admin/ingest/poll", headers={"X-Admin-Token": "admin-secret"})
        assert r.status_code == 200
        assert r.json() == {"pages": 1, "seen": 2, "created": 2, "duplicates": 0}
        r2 = await _request(app, "POST", "/api/admin/ingest/poll", headers={"X-Admin-Token": "admin-secret"})
        assert r2.json()["created"] == 0
        assert r2.json()["duplicates"] == 2


async def test_tms_not_configured_returns_503(test_settings, db):
    from app.config import Settings

    settings = Settings(environment="test", tms_webhook_token="webhook-secret", admin_token="admin-secret")
    app = create_app(settings, session_factory=db, tms_client=None)
    async with app.router.lifespan_context(app):
        r = await _request(app, "POST", "/api/admin/ingest/poll", headers={"X-Admin-Token": "admin-secret"})
        assert r.status_code == 503


async def test_eval_hooks_absent_in_phase_1(test_settings, db, tms_client):
    app = build_app(test_settings, db, tms_client)
    async with app.router.lifespan_context(app):
        r = await _request(app, "POST", "/api/eval/conversations", json={"awb": "x", "tms_api_key": "y"})
        assert r.status_code == 404
