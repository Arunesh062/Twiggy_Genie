"""FastAPI application entrypoint for Twiggy Genie."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session, sessionmaker
from starlette.routing import Route

from app.api.auth import router as auth_router
from app.api.chat import router as chat_router, set_chat_runtime_overrides
from app.api.commerce import router as commerce_router
from app.config import get_settings
from app.db import get_session_factory
from app.mcp_server import build_mcp_asgi_app, mcp, set_session_factory_getter


def create_app(
    *,
    session_factory_getter: Callable[[], sessionmaker[Session]] | None = None,
) -> FastAPI:
    if session_factory_getter is not None:
        set_session_factory_getter(session_factory_getter)
        set_chat_runtime_overrides(session_factory_getter=session_factory_getter)
    else:
        set_session_factory_getter(get_session_factory)
        set_chat_runtime_overrides(session_factory_getter=get_session_factory)

    _inner_mcp_app, authed_mcp_app = build_mcp_asgi_app()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        async with mcp.session_manager.run():
            yield

    app = FastAPI(
        title="Twiggy Genie API",
        version="0.1.0",
        lifespan=lifespan,
    )

    settings = get_settings()
    cors_origins = settings.parsed_cors_allowed_origins
    cors_origin_regex = (
        settings.cors_allowed_origin_regex.strip()
        if settings.cors_allowed_origin_regex and settings.cors_allowed_origin_regex.strip()
        else None
    )
    if cors_origins or cors_origin_regex:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins,
            allow_origin_regex=cors_origin_regex,
            allow_credentials=False,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    @app.get("/health", tags=["health"])
    def health() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(auth_router)
    app.include_router(commerce_router)
    app.include_router(chat_router)

    # Register both /mcp and /mcp/ directly (zero 307 trailing-slash redirects).
    app.router.routes.append(
        Route("/mcp", endpoint=authed_mcp_app, methods=["GET", "POST", "DELETE"])
    )
    app.router.routes.append(
        Route("/mcp/", endpoint=authed_mcp_app, methods=["GET", "POST", "DELETE"])
    )
    return app


app = create_app()
