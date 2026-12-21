"""Pure-Python unit tests for Phase 1 helpers (no database required)."""

from __future__ import annotations

import json
import pytest
from pydantic import ValidationError

from app.city_coords import DEFAULT_CITY_COORDS, get_default_coords, normalize_city
from app.config import DEFAULT_DATA_DIR, normalize_postgres_url
from app.schemas import UserSignupRequest
from app.security import (
    generate_token,
    hash_password,
    hash_token,
    verify_password,
    verify_token_hash,
)


def test_normalize_postgres_url() -> None:
    assert normalize_postgres_url("postgres://u:p@localhost/db") == (
        "postgresql+psycopg://u:p@localhost/db"
    )
    assert normalize_postgres_url("postgresql://u:p@localhost/db") == (
        "postgresql+psycopg://u:p@localhost/db"
    )
    neon = normalize_postgres_url("postgresql://u:p@ep-abc.us-east-2.aws.neon.tech/neondb")
    assert neon.startswith("postgresql+psycopg://")
    assert "sslmode=require" in neon


def test_city_coords_defaults() -> None:
    assert len(DEFAULT_CITY_COORDS) == 6
    assert normalize_city("  bengaluru ") == "Bengaluru"
    assert get_default_coords("pune") == DEFAULT_CITY_COORDS["Pune"]
    assert get_default_coords("UnknownCity") == (None, None)


def test_password_and_token_hashing() -> None:
    hashed = hash_password("StrongPassword!123")
    assert hashed.startswith("$argon2id$")
    assert verify_password("StrongPassword!123", hashed) is True
    assert verify_password("WrongPassword!123", hashed) is False

    t1 = generate_token()
    t2 = generate_token()
    assert t1 != t2
    digest = hash_token(t1)
    assert len(digest) == 64
    assert digest != t1
    assert verify_token_hash(t1, digest) is True
    assert verify_token_hash(t2, digest) is False


def test_signup_schema_validation_and_normalization() -> None:
    valid = UserSignupRequest(
        email="Asha@Example.com",
        password="StrongPassword!123",
        name="Asha",
        diet="eggetarian",
        allergens=["Peanut", "  egg ", "peanut"],
        city="Mumbai",
    )
    assert valid.allergens == ["peanut", "egg"]

    with pytest.raises(ValidationError):
        UserSignupRequest(
            email="bad@example.com",
            password="StrongPassword!123",
            name="Bad",
            diet="vegan",  # type: ignore[arg-type]
            city="Mumbai",
        )

    with pytest.raises(ValidationError):
        UserSignupRequest(
            email="short@example.com",
            password="123",
            name="Short",
            diet="veg",
            city="Delhi",
        )


def test_dataset_files_present_and_complete() -> None:
    rests = json.loads((DEFAULT_DATA_DIR / "restaurants.json").read_text(encoding="utf-8"))
    dishes = json.loads((DEFAULT_DATA_DIR / "dishes.json").read_text(encoding="utf-8"))
    assert len(rests) == 120
    assert len(dishes) == 3000
    assert rests[0]["id"] == "R001"
    assert rests[-1]["id"] == "R120"
    assert dishes[0]["id"] == "D0001"
    assert dishes[-1]["id"] == "D3000"
