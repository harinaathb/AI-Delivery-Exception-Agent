"""Application context shared by routes: settings, DB, LLM, TMS clients."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.orchestrator import Orchestrator
from app.config import Settings
from app.crypto import decrypt_secret
from app.llm.base import LlmProvider
from app.tms.client import TmsClient


def encryption_secret(settings: Settings) -> str:
    return settings.encryption_key or settings.session_secret or settings.pii_hash_pepper


def build_tms_client(settings: Settings, api_key: str) -> TmsClient:
    return TmsClient(
        base_url=settings.tms_base_url,
        api_key=api_key,
        timeout=settings.tms_timeout_seconds,
        max_attempts=settings.tms_max_attempts,
        backoff_base=settings.tms_backoff_base_seconds,
        backoff_cap=settings.tms_backoff_cap_seconds,
        rate_limit_per_minute=settings.tms_rate_limit_per_minute,
    )


@dataclass
class AppContext:
    settings: Settings
    session_factory: async_sessionmaker[AsyncSession]
    llm: LlmProvider
    orchestrator: Orchestrator
    default_tms_client: TmsClient | None = None
    client_factory: Callable[[str], TmsClient] | None = None

    def make_tms_client(self, api_key: str) -> TmsClient:
        if self.client_factory is not None:
            return self.client_factory(api_key)
        return build_tms_client(self.settings, api_key)

    async def client_for(self, conv: dict[str, Any] | None = None) -> tuple[TmsClient | None, bool]:
        """Return (client, owned). An owned client must be closed by the caller.

        Eval-hook conversations carry their own encrypted TMS key. Everything else
        uses the configured default client (if any).
        """
        if conv and conv.get("tms_key_encrypted"):
            api_key = decrypt_secret(encryption_secret(self.settings), conv["tms_key_encrypted"])
            return self.make_tms_client(api_key), True
        if self.default_tms_client is not None:
            return self.default_tms_client, False
        return None, False
