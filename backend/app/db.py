"""SQLAlchemy 2.0 database engine and session management."""

from __future__ import annotations

from collections.abc import Generator

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings, normalize_postgres_url


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""


def make_engine(database_url: str) -> Engine:
    """Create a Postgres SQLAlchemy engine safe for Neon pooled connections."""
    normalized = normalize_postgres_url(database_url)
    # Disable psycopg3 automatic prepared statements so Neon PgBouncer
    # transaction pooling works reliably.
    return create_engine(
        normalized,
        pool_pre_ping=True,
        pool_recycle=180,
        connect_args={"prepare_threshold": None},
    )


_engine: Engine | None = None
_session_factory: sessionmaker[Session] | None = None


def get_engine() -> Engine:
    """Return the lazily initialized app engine."""
    global _engine
    if _engine is None:
        _engine = make_engine(get_settings().database_url)
    return _engine


def get_session_factory() -> sessionmaker[Session]:
    """Return the lazily initialized sessionmaker."""
    global _session_factory
    if _session_factory is None:
        _session_factory = sessionmaker(
            bind=get_engine(),
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
        )
    return _session_factory


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a scoped DB session."""
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()
