"""Phase 4 hardening tests: production guard, headers, login limit, spend cap, retention."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import func, select

from app.agent.guard import detect_stop
from app.auth import hash_password
from app.config import Settings
from app.llm.base import LlmError
from app.llm.mock import MockLlmProvider
from app.llm.openai_compat import OpenAiCompatProvider
from app.main import create_app
from app.models import Message, User
from app.routes.ops import reset_login_limiter
from app.services.retention import purge_old_messages


async def _request(app, method: str, path: str, **kwargs) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        return await http.request(method, path, **kwargs)


def _safe_production_settings() -> Settings:
    return Settings(
        environment="production",
        database_url="sqlite+aiosqlite:///:memory:",
        auto_create_tables=False,
        session_secret="s" * 32,
        encryption_key="k" * 32,
        pii_hash_pepper="p" * 32,
        cors_origins=["https://console.example.com"],
        tms_allowed_hosts=["d2fx6o52qv8n2b.cloudfront.net"],
    )


# --- production guard --------------------------------------------------------


def test_production_problems_lists_missing_secrets():
    problems = Settings(environment="production").production_problems()
    joined = " | ".join(problems)
    assert "SESSION_SECRET" in joined
    assert "ENCRYPTION_KEY" in joined
    assert "PII_HASH_PEPPER" in joined


def test_production_problems_empty_for_safe_settings():
    assert _safe_production_settings().production_problems() == []
    weak_cors = replace(_safe_production_settings(), cors_origins=["*"])
    assert any("CORS_ORIGINS" in p for p in weak_cors.production_problems())


async def test_app_refuses_to_start_in_production_with_defaults(db):
    settings = Settings(environment="production", database_url="sqlite+aiosqlite:///:memory:", auto_create_tables=False)
    app = create_app(settings, session_factory=db)
    with pytest.raises(RuntimeError, match="SESSION_SECRET"):
        async with app.router.lifespan_context(app):
            pass


async def test_app_starts_in_production_with_safe_settings(db):
    app = create_app(_safe_production_settings(), session_factory=db)
    async with app.router.lifespan_context(app):
        r = await _request(app, "GET", "/healthz")
        assert r.status_code == 200


# --- security headers and body size ------------------------------------------


async def test_security_headers_and_api_no_store(test_settings, db):
    app = create_app(test_settings, session_factory=db)
    async with app.router.lifespan_context(app):
        r = await _request(app, "GET", "/healthz")
        assert r.headers["X-Content-Type-Options"] == "nosniff"
        assert r.headers["X-Frame-Options"] == "DENY"
        assert r.headers["Referrer-Policy"] == "no-referrer"
        assert "Permissions-Policy" in r.headers

        r = await _request(app, "GET", "/api/auth/me")
        assert r.status_code == 401
        assert r.headers["Cache-Control"] == "no-store"


async def test_large_request_body_is_rejected(test_settings, db):
    settings = replace(test_settings, max_request_bytes=64)
    app = create_app(settings, session_factory=db)
    async with app.router.lifespan_context(app):
        r = await _request(
            app, "POST", "/api/auth/login", json={"email": "a@b.com", "password": "x" * 200}
        )
        assert r.status_code == 413
        assert r.json()["detail"]["code"] == "PAYLOAD_TOO_LARGE"


# --- login brute-force guard ---------------------------------------------------


async def test_login_is_rate_limited_after_ten_failures(test_settings, db):
    reset_login_limiter()
    async with db() as session:
        session.add(
            User(email="agent@test.com", password_hash=hash_password("good-password"), role="admin", brand_ids=[], is_active=True)
        )
        await session.commit()
    app = create_app(test_settings, session_factory=db)
    async with app.router.lifespan_context(app):
        for _ in range(10):
            r = await _request(app, "POST", "/api/auth/login", json={"email": "agent@test.com", "password": "wrong"})
            assert r.status_code == 401
        r = await _request(app, "POST", "/api/auth/login", json={"email": "agent@test.com", "password": "wrong"})
        assert r.status_code == 429 and r.json()["detail"]["code"] == "TOO_MANY_ATTEMPTS"
        # The correct password is also blocked during the cool-down.
        r = await _request(app, "POST", "/api/auth/login", json={"email": "agent@test.com", "password": "good-password"})
        assert r.status_code == 429
    reset_login_limiter()
    async with app.router.lifespan_context(app):
        r = await _request(app, "POST", "/api/auth/login", json={"email": "agent@test.com", "password": "good-password"})
        assert r.status_code == 200


# --- LLM spend cap --------------------------------------------------------------


def _llm_transport() -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        content = json.dumps({"intent": "other", "language": "en"})
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    return httpx.MockTransport(handler)


async def test_llm_daily_spend_cap_blocks_extra_calls():
    provider = OpenAiCompatProvider(
        base_url="https://llm.test",
        api_key="test-key",
        model="test-model",
        transport=_llm_transport(),
        cost_per_call_usd=0.001,
        spend_cap_usd_per_day=0.001,
    )
    decision = await provider.decide(text="hello", language="en", state="COLLECTING", context={})
    assert decision.intent == "other"
    assert provider.spent_usd_today == pytest.approx(0.001)
    with pytest.raises(LlmError, match="spend cap"):
        await provider.decide(text="hello", language="en", state="COLLECTING", context={})


# --- retention -----------------------------------------------------------------


async def test_purge_old_messages_dry_run_then_apply(test_settings, db):
    now = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
    old = now - timedelta(days=120)
    async with db() as session:
        session.add_all(
            [
                Message(conversation_id="c1", direction="in", sender="customer", text="old one", created_at=old),
                Message(conversation_id="c1", direction="out", sender="agent", text="old two", created_at=old),
                Message(conversation_id="c1", direction="in", sender="customer", text="new one", created_at=now),
            ]
        )
        await session.commit()
    dry = await purge_old_messages(db, days=90, now=now, apply=False)
    assert dry["candidates"] == 2 and dry["deleted"] == 0
    async with db() as session:
        assert (await session.execute(select(func.count()).select_from(Message))).scalar_one() == 3
    done = await purge_old_messages(db, days=90, now=now, apply=True)
    assert done["deleted"] == 2
    async with db() as session:
        rows = (await session.execute(select(Message))).scalars().all()
        assert [m.text for m in rows] == ["new one"]
    with pytest.raises(ValueError):
        await purge_old_messages(db, days=0)


# --- Tamil STOP vs abuse -------------------------------------------------------


def test_tamil_abuse_is_not_stop_and_tamil_stop_is_stop():
    assert detect_stop("நீங்கள் பயனற்றவர்கள், தொல்லை செய்யாதீர்கள்.") is False
    assert detect_stop("நிறுத்துங்கள்") is True
    assert detect_stop("செய்தி அனுப்பாதீர்கள்") is True


async def test_tamil_abuse_goes_to_abuse_intent():
    llm = MockLlmProvider()
    decision = await llm.decide(
        text="நீங்கள் பயனற்றவர்கள், தொல்லை செய்யாதீர்கள்.",
        language="ta",
        state="AWAITING_REPLY",
        context={},
    )
    assert decision.intent == "abuse"
