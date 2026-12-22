"""Pytest fixtures wired strictly to TEST_DATABASE_URL (never DATABASE_URL)."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings, normalize_postgres_url
from app.db import get_db, make_engine
from app.main import create_app
from app.models import Dish, Restaurant
from app.seed import seed_catalog

BACKEND_ROOT = Path(__file__).resolve().parents[1]


def _db_identity(url: str) -> tuple[str | None, int | None, str, str | None]:
    parts = urlsplit(normalize_postgres_url(url))
    return (parts.hostname, parts.port, parts.path.rstrip("/"), parts.username)


@pytest.fixture(scope="session")
def test_database_url() -> str:
    settings = get_settings()
    if not settings.test_database_url:
        raise RuntimeError(
            "TEST_DATABASE_URL is not configured. Refusing to run tests against DATABASE_URL."
        )
    main_url = normalize_postgres_url(settings.database_url)
    test_url = normalize_postgres_url(settings.test_database_url)
    if test_url == main_url or _db_identity(test_url) == _db_identity(main_url):
        raise RuntimeError(
            "TEST_DATABASE_URL must point to a different Postgres database than DATABASE_URL."
        )
    return test_url


@pytest.fixture(scope="session")
def test_engine(test_database_url: str) -> Engine:
    cfg = Config(str(BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", test_database_url)
    command.upgrade(cfg, "head")

    engine = make_engine(test_database_url)
    with sessionmaker(bind=engine)() as session:
        n_rest = session.scalar(select(func.count()).select_from(Restaurant))
        n_dish = session.scalar(select(func.count()).select_from(Dish))
        if n_rest != 120 or n_dish != 3000:
            seed_catalog(session)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture()
def db_session(test_engine: Engine) -> Session:
    factory = sessionmaker(
        bind=test_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )
    session = factory()
    try:
        yield session
    finally:
        try:
            session.rollback()
        except Exception:
            pass
        session.close()
        with test_engine.begin() as conn:
            conn.execute(
                text(
                    "TRUNCATE TABLE conversation_messages, conversations, orders, "
                    "order_confirmations, cart_items, auth_tokens, users "
                    "RESTART IDENTITY CASCADE"
                )
            )


@pytest.fixture()
def client(db_session: Session) -> TestClient:
    app = create_app()

    def _override_get_db():
        yield db_session

    app.dependency_overrides[get_db] = _override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
