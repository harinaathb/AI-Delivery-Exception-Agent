"""Append-only timeline helper.

Only INSERT is exposed. There is no update or delete function for timeline rows.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import TimelineEvent


async def add_timeline(
    session: AsyncSession,
    *,
    tenant_id: str,
    awb: str,
    kind: str,
    summary: str,
    actor: str = "system",
    conversation_id: str | None = None,
    data: dict[str, Any] | None = None,
) -> TimelineEvent:
    event = TimelineEvent(
        tenant_id=tenant_id,
        awb=awb,
        conversation_id=conversation_id,
        kind=kind,
        actor=actor,
        summary=summary[:400],
        data=data,
    )
    session.add(event)
    return event
