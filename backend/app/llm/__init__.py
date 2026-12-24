"""LLM provider selection."""

from __future__ import annotations

from app.config import Settings
from app.llm.base import AgentDecision, Intent, Language, LlmError, LlmProvider, Slots
from app.llm.mock import MockLlmProvider, detect_language
from app.llm.openai_compat import OpenAiCompatProvider


def build_llm(settings: Settings) -> LlmProvider:
    provider = (settings.llm_provider or "mock").strip().lower()
    if provider == "mock" or not settings.llm_api_key:
        return MockLlmProvider()
    return OpenAiCompatProvider(
        base_url=settings.llm_base_url or "https://api.openai.com",
        api_key=settings.llm_api_key,
        model=settings.llm_model or "gpt-4o-mini",
        timeout=settings.llm_timeout_seconds,
        cost_per_call_usd=settings.llm_cost_per_call_usd,
        spend_cap_usd_per_day=settings.llm_spend_cap_usd_per_day,
    )


__all__ = [
    "AgentDecision",
    "Intent",
    "Language",
    "LlmError",
    "LlmProvider",
    "MockLlmProvider",
    "OpenAiCompatProvider",
    "Slots",
    "build_llm",
    "detect_language",
]
