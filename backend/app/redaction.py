"""PII masking and log redaction helpers.

Rules:
- Customer phone numbers, names, emails and street lines are masked before any LLM call.
- Every log record passes through ``redact_value`` so secrets and PII never reach log sinks.
- API keys and bearer tokens are always masked completely.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from typing import Any

# --- PII masks -------------------------------------------------------------

_PHONE_RE = re.compile(r"(?<!\d)(?:\+?91[\s-]?)?([6-9]\d{4}[\s-]?\d{5})(?!\d)")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_LONG_DIGITS_RE = re.compile(r"(?<!\d)(\d{6,})(?!\d)")
_BEARER_RE = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]+")
_KEY_RE = re.compile(r"\btms_[A-Za-z0-9]{8,}\b")


def mask_phone(phone: str | None) -> str:
    """Keep the last two digits only, e.g. ``+91 ******21``."""
    if not phone:
        return ""
    digits = re.sub(r"\D", "", phone)
    tail = digits[-2:] if len(digits) >= 2 else digits
    return f"{'*' * max(0, len(digits) - 2)}{tail}"


def mask_name(name: str | None) -> str:
    if not name:
        return ""
    parts = [p for p in name.strip().split() if p]
    if not parts:
        return ""
    return " ".join(p[0] + "***" for p in parts)


def mask_email(email: str | None) -> str:
    if not email or "@" not in email:
        return ""
    local, domain = email.split("@", 1)
    return f"{local[:1]}***@{domain}"


def mask_pincode(pincode: str | None) -> str:
    if not pincode:
        return ""
    digits = re.sub(r"\D", "", str(pincode))
    if len(digits) < 3:
        return "***"
    return digits[:3] + "*" * (len(digits) - 3)


def mask_address_line(line: str | None) -> str:
    """Hide house/flat numbers: keep the street words, drop the numeric part."""
    if not line:
        return ""
    text = re.sub(r"\b\d+[A-Za-z]?(?:[/-]\d+[A-Za-z]?)?\b", "#", line)
    text = re.sub(r"\b(flat|house|door|plot|no\.?)\s*#", r"\1 #", text, flags=re.I)
    return text.strip()


def mask_text(text: str) -> str:
    """Mask phone numbers, emails and long digit runs in free text."""
    if not text:
        return ""
    out = _BEARER_RE.sub(r"\1[REDACTED]", text)
    out = _KEY_RE.sub("[REDACTED_KEY]", out)
    out = _EMAIL_RE.sub(lambda m: mask_email(m.group(0)), out)
    out = _PHONE_RE.sub(lambda m: mask_phone(m.group(1)), out)
    out = _LONG_DIGITS_RE.sub(lambda m: mask_pincode(m.group(1)), out)
    return out


def phone_hash(phone: str | None, pepper: str) -> str:
    """Keyed hash used to recognise an opted-out customer across brands."""
    digits = re.sub(r"\D", "", phone or "")
    # Match the same number written as +91XXXXXXXXXX, 0XXXXXXXXXX or XXXXXXXXXX.
    if len(digits) > 10:
        digits = digits[-10:]
    return hmac.new(pepper.encode("utf-8"), digits.encode("utf-8"), hashlib.sha256).hexdigest()


# --- Log redaction ----------------------------------------------------------

_SECRET_KEY_PARTS = ("token", "secret", "password", "api_key", "apikey", "authorization", "encryption_key")
_PII_KEY_PARTS = ("phone", "address", "pincode", "email", "customer_name", "name", "line1", "landmark")
_SAFE_KEYS = {"brand", "city_name", "courier_name"}


def _should_mask(key: str) -> str | None:
    low = key.lower()
    if low in _SAFE_KEYS:
        return None
    if any(part in low for part in _SECRET_KEY_PARTS):
        return "secret"
    if any(part in low for part in _PII_KEY_PARTS):
        return "pii"
    return None


def redact_value(value: Any, key: str | None = None) -> Any:
    """Recursively redact a value for logging. Never raises."""
    kind = _should_mask(key) if key else None
    if kind == "secret":
        return "[REDACTED]"
    if isinstance(value, dict):
        return {k: redact_value(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_value(v) for v in value]
    if isinstance(value, str):
        text = mask_text(value)
        if kind == "pii" and key:
            low = key.lower()
            if "phone" in low:
                return mask_phone(value)
            if "email" in low:
                return mask_email(value)
            if "pincode" in low:
                return mask_pincode(value)
            if "name" in low:
                return mask_name(value)
            if "line1" in low or "address" in low:
                return mask_address_line(value)
        return text
    return value
