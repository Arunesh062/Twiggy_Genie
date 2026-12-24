"""Application configuration loaded from environment / repo-root .env."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATA_DIR = REPO_ROOT / "Data" / "1797832421911-twiggy_genie_v1" / "twiggy_genie_v1"


def normalize_postgres_url(raw_url: str) -> str:
    """Normalize postgres URLs to SQLAlchemy psycopg (v3) driver syntax."""
    url = raw_url.strip()
    if not url:
        return url
    if url.startswith("postgres://"):
        url = "postgresql+psycopg://" + url[len("postgres://") :]
    elif url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://") :]

    # Ensure Neon SSL default if omitted and host looks like Neon.
    parts = urlsplit(url)
    if parts.hostname and "neon.tech" in parts.hostname:
        query = dict(parse_qsl(parts.query, keep_blank_values=True))
        query.setdefault("sslmode", "require")
        url = urlunsplit(parts._replace(query=urlencode(query)))
    return url


class Settings(BaseSettings):
    """Typed app settings."""

    model_config = SettingsConfigDict(
        env_file=str(REPO_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str
    test_database_url: str | None = None

    llm_provider: str = "gemini"
    llm_model: str = "gemini-3.5-flash-lite"
    llm_api_key: str | None = None
    llm_base_url: str | None = None
    # Separate API key used ONLY by evals/run_eval.py so evals never consume production quota.
    eval_llm_api_key: str | None = None
    # Optional OpenAI-compatible fallback provider switched to on quota exhaustion / 503.
    fallback_llm_provider: str | None = None
    fallback_llm_model: str | None = None
    fallback_llm_api_key: str | None = None
    fallback_llm_base_url: str | None = None
    llm_max_retries: int = 3
    llm_retry_base_seconds: float = 1.0
    agent_max_steps: int = 8
    # Per-user daily chat message cap (0 disables cap).
    daily_user_message_cap: int = 50
    # Leave empty to auto-resolve http://127.0.0.1:<listening-port>/mcp (works on Render/Railway/local).
    mcp_internal_url: str | None = None
    port: int = 8000

    token_ttl_hours: int = 24
    confirmation_ttl_minutes: int = 10
    data_dir: Path = DEFAULT_DATA_DIR

    # MCP transport security (comma-separated host/origin allowlists for /mcp).
    mcp_enable_dns_rebinding_protection: bool = True
    mcp_allowed_hosts: str = (
        "127.0.0.1:*,localhost:*,[::1]:*,127.0.0.1,localhost,[::1],testserver"
    )
    mcp_allowed_origins: str = ""
    # Comma-separated browser origins allowed via CORS (add your Vercel domain in Render).
    cors_allowed_origins: str = "http://localhost:3000,http://127.0.0.1:3000"
    # Regex matching Vercel production & preview deployment URLs for this project only.
    cors_allowed_origin_regex: str | None = r"^https://twiggy-genie(?:-[a-z0-9-]+)?\.vercel\.app$"

    @property
    def parsed_mcp_allowed_hosts(self) -> list[str]:
        return [h.strip() for h in self.mcp_allowed_hosts.split(",") if h.strip()]

    @property
    def parsed_mcp_allowed_origins(self) -> list[str]:
        return [o.strip() for o in self.mcp_allowed_origins.split(",") if o.strip()]

    @property
    def parsed_cors_allowed_origins(self) -> list[str]:
        return [o.strip() for o in self.cors_allowed_origins.split(",") if o.strip()]

    @field_validator("database_url", mode="before")
    @classmethod
    def _normalize_db_url(cls, value: str) -> str:
        return normalize_postgres_url(value)

    @field_validator("test_database_url", mode="before")
    @classmethod
    def _normalize_test_db_url(cls, value: str | None) -> str | None:
        if not value:
            return None
        return normalize_postgres_url(value)


@lru_cache
def get_settings() -> Settings:
    """Cached settings singleton."""
    return Settings()
