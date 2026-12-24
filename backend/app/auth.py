"""Password hashing and signed session tokens for the ops console.

Passwords use PBKDF2-HMAC-SHA256 with a random salt. Session tokens are
HMAC-signed and carry a CSRF token; state-changing routes require the
``X-CSRF-Token`` header to match it.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.models import User

PBKDF2_ITERATIONS = 200_000
SESSION_TTL_SECONDS = 8 * 3600


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iters, salt, digest = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), int(iters))
        return hmac.compare_digest(dk.hex(), digest)
    except (ValueError, TypeError):
        return False


def _b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64d(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def create_session_token(user_id: str, role: str, csrf: str, secret: str, ttl: int = SESSION_TTL_SECONDS) -> str:
    payload = {"sub": user_id, "role": role, "csrf": csrf, "exp": int(time.time()) + ttl}
    body = _b64e(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = _b64e(hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest())
    return f"{body}.{sig}"


def verify_session_token(token: str, secret: str) -> dict[str, Any] | None:
    if not token or "." not in token:
        return None
    body, sig = token.split(".", 1)
    expected = _b64e(hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest())
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        payload = json.loads(_b64d(body))
    except (ValueError, TypeError):
        return None
    if not isinstance(payload, dict) or int(payload.get("exp", 0)) < int(time.time()):
        return None
    return payload


def session_secret(settings: Settings) -> str:
    return settings.session_secret or settings.encryption_key or settings.pii_hash_pepper


@dataclass
class OpsUser:
    id: str
    email: str
    role: str
    brand_ids: list[str]
    csrf: str = ""


async def ensure_admin(session_factory: async_sessionmaker[AsyncSession], settings: Settings) -> None:
    email = (settings.ops_admin_email or "").strip().lower()
    password = settings.ops_admin_password or ""
    if not email or not password:
        return
    async with session_factory() as session:
        existing = (await session.execute(select(User).where(User.email == email))).scalar_one_or_none()
        if existing is not None:
            return
        session.add(
            User(email=email, password_hash=hash_password(password), role="admin", brand_ids=[], is_active=True)
        )
        await session.commit()
