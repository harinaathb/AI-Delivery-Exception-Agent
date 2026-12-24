"""Data retention: purge old chat messages after the retention window.

Only message rows are purged. Conversations, the write ledger and the timeline
stay, so the audit trail and idempotency keys remain intact. Run it as a
scheduled job, for example once a day. See docs/deployment.md.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import Message


async def purge_old_messages(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    days: int,
    now: datetime | None = None,
    apply: bool = False,
) -> dict[str, Any]:
    """Count (and with ``apply=True`` delete) messages older than ``days``.

    A dry run (``apply=False``) is the default so the caller can check first.
    """
    if days < 1:
        raise ValueError("days must be at least 1")
    current = now or datetime.now(UTC)
    cutoff = current - timedelta(days=days)
    async with session_factory() as session:
        candidates = int(
            (await session.execute(select(func.count()).select_from(Message).where(Message.created_at < cutoff))).scalar_one()
        )
        deleted = 0
        if apply and candidates:
            result = await session.execute(delete(Message).where(Message.created_at < cutoff))
            deleted = int(getattr(result, "rowcount", 0) or 0)
            await session.commit()
    return {"cutoff": cutoff.isoformat(), "days": days, "candidates": candidates, "deleted": deleted, "applied": apply}


__all__ = ["purge_old_messages"]
