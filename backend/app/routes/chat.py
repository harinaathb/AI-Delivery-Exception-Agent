"""Customer web chat routes (tokenised link) and grader eval hooks.

Both use the same orchestrator. The eval hooks exist only when
``ENABLE_EVAL_HOOKS=true``; their responses return only after every action,
including the verified TMS write-back, has finished.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.agent.orchestrator import ConversationNotFound, NdrNotFound
from app.context import AppContext, encryption_secret
from app.crypto import encrypt_secret
from app.models import Conversation

router = APIRouter()


def _ctx(request: Request) -> AppContext:
    return request.app.state.ctx


def _err(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


class EvalStart(BaseModel):
    awb: str = Field(min_length=1, max_length=64)
    tms_api_key: str = Field(min_length=1, max_length=300)


class MessageIn(BaseModel):
    text: str = Field(max_length=4000)


async def _conv_dict(ctx: AppContext, conversation_id: str) -> dict[str, Any] | None:
    async with ctx.session_factory() as session:
        c = await session.get(Conversation, conversation_id)
        if c is None:
            return None
        return {
            "id": c.id,
            "tenant_id": c.tenant_id,
            "state": c.state,
            "language": c.language,
            "awb": c.awb,
            "meta": dict(c.meta or {}),
            "outcome_action": c.outcome_action,
            "outcome_payload": dict(c.outcome_payload or {}) if c.outcome_payload else None,
            "tms_key_encrypted": c.tms_key_encrypted,
        }


# --- grader hooks -----------------------------------------------------------


@router.post("/api/eval/conversations")
async def eval_start_conversation(body: EvalStart, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    if not ctx.settings.enable_eval_hooks:
        raise _err(404, "NOT_FOUND", "Not found.")
    awb = body.awb.strip()
    api_key = body.tms_api_key.strip()
    client = ctx.make_tms_client(api_key)
    try:
        encrypted = encrypt_secret(encryption_secret(ctx.settings), api_key)
        conv, texts, _link = await ctx.orchestrator.start_conversation(
            client=client, awb=awb, tms_key_encrypted=encrypted
        )
    except NdrNotFound as exc:
        raise _err(404, "NDR_NOT_FOUND", "No NDR found for this AWB with this key.") from exc
    finally:
        await client.aclose()
    return {
        "conversation_id": conv.id,
        "messages": [{"text": t} for t in texts],
    }


@router.post("/api/eval/conversations/{conversation_id}/messages")
async def eval_send_message(conversation_id: str, body: MessageIn, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    if not ctx.settings.enable_eval_hooks:
        raise _err(404, "NOT_FOUND", "Not found.")
    conv = await _conv_dict(ctx, conversation_id)
    if conv is None:
        raise _err(404, "CONVERSATION_NOT_FOUND", "Conversation not found.")
    client, owned = await ctx.client_for(conv)
    try:
        replies = await ctx.orchestrator.handle_message(conversation_id, body.text, client=client)
    except ConversationNotFound as exc:
        raise _err(404, "CONVERSATION_NOT_FOUND", "Conversation not found.") from exc
    finally:
        if owned and client is not None:
            await client.aclose()
    return {"messages": [{"text": t} for t in replies]}


# --- customer web chat -------------------------------------------------------


@router.get("/api/chat/{token}")
async def chat_view(token: str, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    view = await ctx.orchestrator.chat_view(token)
    if view is None:
        raise _err(404, "CHAT_NOT_FOUND", "This chat link is invalid or expired.")
    return view


@router.post("/api/chat/{token}/messages")
async def chat_send(token: str, body: MessageIn, request: Request) -> dict[str, Any]:
    ctx = _ctx(request)
    conv = await ctx.orchestrator.resolve_link_token(token)
    if conv is None:
        raise _err(404, "CHAT_NOT_FOUND", "This chat link is invalid or expired.")
    client, owned = await ctx.client_for(conv)
    try:
        ok, replies = await ctx.orchestrator.handle_chat_message(token, body.text, client=client)
    finally:
        if owned and client is not None:
            await client.aclose()
    if not ok:
        raise _err(404, "CHAT_NOT_FOUND", "This chat link is invalid or expired.")
    view = await ctx.orchestrator.chat_view(token)
    return {
        "messages": [{"text": t} for t in replies],
        "state": view["state"] if view else None,
        "closed": view["closed"] if view else None,
    }


__all__ = ["router"]
