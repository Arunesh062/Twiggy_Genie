"""Shared Pydantic v2 schemas for Auth & User Profile (Phase 1)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

Diet = Literal["veg", "jain", "eggetarian", "nonveg"]
ALLERGEN_VALUES = (
    "dairy",
    "egg",
    "gluten",
    "peanut",
    "shellfish",
    "soy",
    "tree_nut",
)


def _normalize_allergens(value: list[str] | None) -> list[str]:
    if value is None:
        return []
    cleaned = []
    seen = set()
    for item in value:
        norm = item.strip().lower()
        if not norm:
            continue
        if norm not in seen:
            seen.add(norm)
            cleaned.append(norm)
    return cleaned


class UserSignupRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    name: str = Field(min_length=1, max_length=120)
    diet: Diet = "veg"
    allergens: list[str] = Field(default_factory=list)
    city: str = Field(min_length=1, max_length=80)
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)
    address: str | None = Field(default=None, max_length=500)
    budget: int | None = Field(default=None, gt=0)

    @field_validator("allergens", mode="before")
    @classmethod
    def _clean_allergens(cls, value: list[str] | None) -> list[str]:
        return _normalize_allergens(value)


class UserLoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class UserProfileUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    diet: Diet | None = None
    allergens: list[str] | None = None
    city: str | None = Field(default=None, min_length=1, max_length=80)
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)
    address: str | None = Field(default=None, max_length=500)
    budget: int | None = Field(default=None, gt=0)

    @field_validator("allergens", mode="before")
    @classmethod
    def _clean_allergens(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return _normalize_allergens(value)


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: EmailStr
    name: str
    diet: Diet
    allergens: list[str]
    city: str
    lat: float | None
    lng: float | None
    address: str | None
    budget: int | None
    created_at: datetime


class AuthResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_at: datetime
    user: UserResponse


class MessageResponse(BaseModel):
    message: str


class EvalTokenRequest(BaseModel):
    """Exact contract from BRIEF.md for POST /api/eval/token."""

    diet: Diet = "veg"
    allergens: list[str] = Field(default_factory=list)
    city: str = Field(min_length=1, max_length=80)
    budget: int | None = Field(default=None, gt=0)
    address: str | None = Field(default=None, max_length=500)
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)

    @field_validator("allergens", mode="before")
    @classmethod
    def _clean_allergens(cls, value: list[str] | None) -> list[str]:
        return _normalize_allergens(value)


class EvalTokenResponse(BaseModel):
    """Exact contract from BRIEF.md: returns {"token": "..."}."""

    token: str
