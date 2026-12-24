"""Symmetric encryption for secrets stored at rest (per-conversation TMS keys)."""

from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken


class CryptoError(Exception):
    pass


def _fernet(secret: str) -> Fernet:
    """Accept a real Fernet key or derive one from any long secret string."""
    raw = secret.encode("utf-8")
    try:
        return Fernet(raw)
    except Exception:
        derived = base64.urlsafe_b64encode(hashlib.sha256(raw).digest())
        return Fernet(derived)


def encrypt_secret(secret: str, plaintext: str) -> str:
    if not secret:
        raise CryptoError("encryption key is not configured")
    return _fernet(secret).encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt_secret(secret: str, token: str) -> str:
    if not secret:
        raise CryptoError("encryption key is not configured")
    try:
        return _fernet(secret).decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError) as exc:
        raise CryptoError("could not decrypt stored secret") from exc
