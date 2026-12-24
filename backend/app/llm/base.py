"""Provider-agnostic LLM interface.

The LLM only proposes a structured decision. Code validates it and executes it.
"""

from __future__ import annotations

from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

Intent = Literal[
    "reattempt",
    "address_update",
    "prepaid",
    "rto",
    "confirm",
    "deny",
    "abuse",
    "discount_request",
    "off_topic",
    "prompt_injection",
    "opt_out",
    "other",
]

Language = Literal["en", "hi", "hinglish", "ta"]


class LlmError(Exception):
    """The provider failed, timed out, or returned invalid output."""


class Slots(BaseModel):
    day_offset: int | None = None
    slot: str | None = None
    line1: str | None = None
    landmark: str | None = None
    city: str | None = None
    pincode: str | None = None
    reason: str | None = None
    mode: str | None = None


class AgentDecision(BaseModel):
    intent: Intent = "other"
    language: Language = "en"
    slots: Slots = Field(default_factory=Slots)


class LlmProvider(Protocol):
    name: str

    async def decide(
        self,
        *,
        text: str,
        language: str,
        state: str,
        context: dict[str, Any],
    ) -> AgentDecision:
        """Return a structured decision for one customer message.

        ``text`` must already be masked. ``context`` holds only non-PII facts
        (reason code, payment mode, pending outcome, locale hint).
        """
        ...
