"""FastAPI application entrypoint for Twiggy Genie."""

from __future__ import annotations

from fastapi import FastAPI

from app.api.auth import router as auth_router
from app.api.commerce import router as commerce_router


def create_app() -> FastAPI:
    app = FastAPI(
        title="Twiggy Genie API",
        version="0.1.0",
    )

    @app.get("/health", tags=["health"])
    def health() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(auth_router)
    app.include_router(commerce_router)
    return app


app = create_app()
