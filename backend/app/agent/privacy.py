"""Reversible masking for external LLM calls.

Phone numbers and emails are replaced with placeholder tokens before the text
leaves the process, then restored in the structured slots the LLM returns.
Pincode and street text from the customer's own message stay visible because the
model must extract them; they are masked in every log line. Customer name and
phone are never included in the LLM context.
"""

from __future__ import annotations

import re
from typing import Any

_PHONE_RE = re.compile(r"(?<!\d)(?:\+?91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}(?!\d)")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_TOKEN_RE = re.compile(r"\[\[(?:PHONE|EMAIL)_\d+\]\]")


class PiiVault:
    def __init__(self) -> None:
        self._map: dict[str, str] = {}
        self._counts = {"PHONE": 0, "EMAIL": 0}

    def tokenize(self, text: str) -> str:
        def _phone(m: re.Match[str]) -> str:
            self._counts["PHONE"] += 1
            token = f"[[PHONE_{self._counts['PHONE']}]]"
            self._map[token] = m.group(0)
            return token

        def _email(m: re.Match[str]) -> str:
            self._counts["EMAIL"] += 1
            token = f"[[EMAIL_{self._counts['EMAIL']}]]"
            self._map[token] = m.group(0)
            return token

        out = _EMAIL_RE.sub(_email, text)
        out = _PHONE_RE.sub(_phone, out)
        return out

    def restore_str(self, value: str) -> str:
        if not value or "[[" not in value:
            return value
        for token, original in self._map.items():
            value = value.replace(token, original)
        return value

    def restore(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.restore_str(value)
        if isinstance(value, dict):
            return {k: self.restore(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.restore(v) for v in value]
        return value
