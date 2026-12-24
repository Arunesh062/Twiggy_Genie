"""Genie streaming chat, diagnostics, and conversation REST endpoints."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid
from collections.abc import AsyncIterator, Callable
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.agent.llm import LLMProvider
from app.agent.loop import run_agent_turn
from app.api.deps import get_current_user
from app.config import get_settings
from app.db import get_db, get_session_factory
from app.models import Conversation, ConversationMessage, User

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["chat"])
_bearer_scheme = HTTPBearer(auto_error=False)

HEARTBEAT_INTERVAL_SECONDS = 5.0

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


def _resolve_loopback_mcp_url(request: Request | None = None) -> str:
    if _mcp_url_override:
        return _mcp_url_override
    settings = get_settings()
    if settings.mcp_internal_url:
        return settings.mcp_internal_url

    # On Render/Railway, $PORT holds the real bound port (e.g. 10000), NOT 8000.
    env_port = os.environ.get("PORT", "").strip()
    if env_port.isdigit():
        return f"http://127.0.0.1:{int(env_port)}/mcp"

    if request is not None:
        server = request.scope.get("server")
        if isinstance(server, tuple) and len(server) == 2 and isinstance(server[1], int) and server[1] > 0:
            return f"http://127.0.0.1:{server[1]}/mcp"
        if request.url.port:
            return f"http://127.0.0.1:{request.url.port}/mcp"

    return f"http://127.0.0.1:{settings.port}/mcp"


def _format_exc_message(exc: BaseException) -> str:
    """Extract a readable root error message from Exception or ExceptionGroup."""
    if isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        return _format_exc_message(exc.exceptions[0])
    return f"{type(exc).__name__}: {exc}"


@router.get("/diagnostics")
def diagnostics(request: Request) -> dict[str, Any]:
    """Safe runtime diagnostics (NEVER exposes secrets, API keys, or DB URLs)."""
    settings = get_settings()
    db_ok = False
    try:
        factory = _session_factory_getter()
        with factory() as session:
            db_ok = session.execute(text("SELECT 1")).scalar() == 1
    except Exception as exc:
        logger.warning("Diagnostics DB check failed: %s", type(exc).__name__)

    return {
        "status": "ok" if db_ok else "degraded",
        "llm_provider": settings.llm_provider,
        "llm_model": settings.llm_model,
        "llm_api_key_configured": bool(settings.llm_api_key and settings.llm_api_key.strip()),
        "llm_base_url_configured": bool(settings.llm_base_url and settings.llm_base_url.strip()),
        "fallback_llm_configured": bool(
            settings.fallback_llm_api_key
            and settings.fallback_llm_api_key.strip()
            and settings.fallback_llm_model
            and settings.fallback_llm_model.strip()
        ),
        "fallback_llm_model": settings.fallback_llm_model or None,
        "daily_user_message_cap": settings.daily_user_message_cap,
        "database_connected": db_ok,
        "mcp_internal_url": _resolve_loopback_mcp_url(request),
        "cors_origins_count": len(settings.parsed_cors_allowed_origins),
        "mcp_dns_rebinding_protection": settings.mcp_enable_dns_rebinding_protection,
    }


def _check_daily_user_cap(factory: sessionmaker[Session], user_id: uuid.UUID) -> tuple[bool, int, int]:
    """Return (is_allowed, used_today, cap). Cap <= 0 disables enforcement."""
    cap = get_settings().daily_user_message_cap
    if cap <= 0:
        return True, 0, 0
    now_utc = datetime.now(timezone.utc)
    day_start = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)
    with factory() as session:
        used = int(
            session.scalar(
                select(func.count(ConversationMessage.id)).where(
                    ConversationMessage.user_id == user_id,
                    ConversationMessage.role == "user",
                    ConversationMessage.created_at >= day_start,
                )
            )
            or 0
        )
    return used < cap, used, cap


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

    allowed, used_today, cap = _check_daily_user_cap(factory, user.id)
    if not allowed:
        async def _cap_stream() -> AsyncIterator[str]:
            yield _encode_sse(
                "error",
                {
                    "code": "daily_limit_reached",
                    "message": (
                        f"You've reached today's friendly limit of {cap} Genie messages "
                        f"({used_today}/{cap} used). Your limit resets at midnight UTC — "
                        "please come back tomorrow!"
                    ),
                },
            )
            yield _encode_sse("done", {"conversation_id": payload.conversation_id})

        return StreamingResponse(
            _cap_stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache, no-transform",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    async def event_generator() -> AsyncIterator[str]:
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        terminal_seen = False

        async def _producer() -> None:
            try:
                async for evt in run_agent_turn(
                    session_factory=factory,
                    user_id=user.id,
                    bearer_token=bearer_token,
                    message=payload.message,
                    conversation_id=payload.conversation_id,
                    mcp_url=mcp_url,
                    llm_provider=llm_provider,
                ):
                    await queue.put(evt)
            except BaseException as exc:
                if isinstance(exc, asyncio.CancelledError):
                    raise
                root_msg = _format_exc_message(exc)
                logger.exception("Unhandled error in /api/chat/stream: %s", root_msg)
                await queue.put(
                    {
                        "event": "error",
                        "data": {
                            "code": "agent_internal_error",
                            "message": f"Genie hit an internal error: {root_msg}",
                        },
                    }
                )
            finally:
                await queue.put(None)

        task = asyncio.create_task(_producer())
        try:
            while True:
                if await request.is_disconnected():
                    task.cancel()
                    break
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=HEARTBEAT_INTERVAL_SECONDS)
                except asyncio.TimeoutError:
                    yield _encode_sse("ping", {"status": "working"})
                    continue

                if item is None:
                    break
                if item.get("event") in ("done", "error"):
                    terminal_seen = True
                yield _encode_sse(item["event"], item["data"])

            if not terminal_seen:
                yield _encode_sse("done", {"conversation_id": payload.conversation_id})
        finally:
            if not task.done():
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, BaseException):
                    pass

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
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
