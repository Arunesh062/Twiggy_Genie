"""Genie streaming chat & conversation REST endpoints."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Callable
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.agent.llm import LLMProvider
from app.agent.loop import run_agent_turn
from app.api.deps import get_current_user
from app.config import get_settings
from app.db import get_db, get_session_factory
from app.models import Conversation, ConversationMessage, User

router = APIRouter(prefix="/api", tags=["chat"])
_bearer_scheme = HTTPBearer(auto_error=False)

# Overridable hooks for tests (fake scripted LLM, test DB session factory, test MCP URL).
_session_factory_getter: Callable[[], sessionmaker[Session]] = get_session_factory
_llm_provider_override: Callable[[], LLMProvider] | None = None
_mcp_url_override: str | None = None


def set_chat_runtime_overrides(
    *,
    session_factory_getter: Callable[[], sessionmaker[Session]] | None = None,
    llm_provider_getter: Callable[[], LLMProvider] | None = None,
    mcp_url: str | None = None,
) -> None:
    global _session_factory_getter, _llm_provider_override, _mcp_url_override
    if session_factory_getter is not None:
        _session_factory_getter = session_factory_getter
    _llm_provider_override = llm_provider_getter
    _mcp_url_override = mcp_url


class ChatStreamRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    conversation_id: str | None = None


def _encode_sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"


def _resolve_loopback_mcp_url(request: Request) -> str:
    if _mcp_url_override:
        return _mcp_url_override
    settings = get_settings()
    # Prefer the server's actual listening port when running single-process (e.g. Render/Railway).
    port = request.url.port or settings.port
    if request.url.hostname in ("127.0.0.1", "localhost", "::1"):
        return f"http://127.0.0.1:{port}/mcp"
    return settings.mcp_internal_url


@router.post("/chat/stream")
async def chat_stream(
    payload: ChatStreamRequest,
    request: Request,
    user: User = Depends(get_current_user),
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
) -> StreamingResponse:
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing Authorization Bearer token.",
        )
    bearer_token = credentials.credentials
    mcp_url = _resolve_loopback_mcp_url(request)
    llm_provider = _llm_provider_override() if _llm_provider_override is not None else None
    factory = _session_factory_getter()

    async def event_generator() -> AsyncIterator[str]:
        async for evt in run_agent_turn(
            session_factory=factory,
            user_id=user.id,
            bearer_token=bearer_token,
            message=payload.message,
            conversation_id=payload.conversation_id,
            mcp_url=mcp_url,
            llm_provider=llm_provider,
        ):
            yield _encode_sse(evt["event"], evt["data"])

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/conversations")
def list_conversations(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    rows = list(
        db.scalars(
            select(Conversation)
            .where(Conversation.user_id == user.id)
            .order_by(Conversation.updated_at.desc())
        ).all()
    )
    return [
        {
            "id": str(c.id),
            "title": c.title,
            "has_pending_preview": c.pending_confirmation_id is not None,
            "pending_requires_high_value": c.pending_requires_high_value,
            "pending_high_value_confirmed": c.pending_high_value_confirmed,
            "updated_at": c.updated_at,
            "created_at": c.created_at,
        }
        for c in rows
    ]


@router.get("/conversations/{conversation_id}")
def get_conversation(
    conversation_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        cid = uuid.UUID(conversation_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="conversation_id must be a valid UUID.") from exc

    conv = db.scalar(
        select(Conversation).where(
            Conversation.id == cid,
            Conversation.user_id == user.id,
        )
    )
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found.")

    messages = list(
        db.scalars(
            select(ConversationMessage)
            .where(
                ConversationMessage.conversation_id == conv.id,
                ConversationMessage.user_id == user.id,
            )
            .order_by(ConversationMessage.created_at.asc())
        ).all()
    )
    return {
        "id": str(conv.id),
        "title": conv.title,
        "has_pending_preview": conv.pending_confirmation_id is not None,
        "pending_preview": conv.pending_preview_json,
        "pending_requires_high_value": conv.pending_requires_high_value,
        "pending_high_value_confirmed": conv.pending_high_value_confirmed,
        "messages": [
            {
                "id": str(m.id),
                "role": m.role,
                "content": m.content,
                "tool_calls": m.tool_calls,
                "tool_name": m.tool_name,
                "tool_result": m.tool_result,
                "prompt_tokens": m.prompt_tokens,
                "output_tokens": m.output_tokens,
                "total_tokens": m.total_tokens,
                "model": m.model,
                "created_at": m.created_at,
            }
            for m in messages
        ],
    }
