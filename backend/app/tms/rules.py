"""Deterministic validation rules: re-attempt dates (IST) and pincodes."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
VALID_SLOTS = ("morning", "afternoon", "evening")
REATTEMPT_WINDOW_DAYS = 3


class RuleError(ValueError):
    def __init__(self, code: str, message: str, *, alternatives: list[str] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.alternatives = alternatives or []


def now_ist(now: datetime | None = None) -> datetime:
    base = now or datetime.now(UTC)
    if base.tzinfo is None:
        base = base.replace(tzinfo=UTC)
    return base.astimezone(IST)


def today_ist(now: datetime | None = None) -> date:
    return now_ist(now).date()


def valid_reattempt_dates(now: datetime | None = None) -> list[date]:
    """Today .. today+3 (IST), excluding Sundays."""
    start = today_ist(now)
    return [
        start + timedelta(days=offset)
        for offset in range(REATTEMPT_WINDOW_DAYS + 1)
        if (start + timedelta(days=offset)).weekday() != 6
    ]


def validate_reattempt(date_str: str, slot: str, now: datetime | None = None) -> tuple[str, str]:
    """Validate a re-attempt date/slot against the TMS rules. Returns normalised values."""
    if slot not in VALID_SLOTS:
        raise RuleError("BAD_SLOT", "Slot must be morning, afternoon or evening.")
    try:
        chosen = date.fromisoformat(date_str)
    except (TypeError, ValueError):
        raise RuleError("BAD_DATE", "Date must be YYYY-MM-DD.") from None
    allowed = valid_reattempt_dates(now)
    if chosen.weekday() == 6:
        raise RuleError(
            "SUNDAY",
            "We do not deliver on Sundays.",
            alternatives=[d.isoformat() for d in allowed],
        )
    if chosen not in allowed:
        raise RuleError(
            "OUT_OF_WINDOW",
            "Date must be between today and 3 days ahead (IST).",
            alternatives=[d.isoformat() for d in allowed],
        )
    return chosen.isoformat(), slot


_PINCODE_RE = re.compile(r"^[1-9][0-9]{5}$")


def is_pincode_format(pincode: str | None) -> bool:
    if not pincode:
        return False
    return bool(_PINCODE_RE.match(pincode.strip()))


def validate_pincode_format(pincode: str | None) -> str:
    if pincode is None:
        raise RuleError("BAD_PINCODE", "Pincode must be 6 digits and not start with 0.")
    if not is_pincode_format(pincode):
        raise RuleError("BAD_PINCODE", "Pincode must be 6 digits and not start with 0.")
    return pincode.strip()
