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


# --- Commerce schemas (shared between REST routes and Phase 3 MCP tools) ---

OrderStatus = Literal[
    "PLACED",
    "ACCEPTED",
    "PREPARING",
    "OUT_FOR_DELIVERY",
    "DELIVERED",
    "CANCELLED",
]


class SampleDishSummary(BaseModel):
    id: str
    name: str
    price: int
    veg_type: str | None
    jain_friendly: bool | None
    spice_level: int
    rating: float
    eta_minutes: int


class RestaurantSearchItem(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    description: str
    description_is_untrusted: bool = True
    rating: float
    open_hours: str
    is_open: bool
    price_band: int
    distance_km: float | None
    travel_minutes: int
    eta_minutes: int
    matching_safe_dish_count: int
    min_dish_price: int | None
    max_dish_price: int | None
    sample_dishes: list[SampleDishSummary]


class SearchRestaurantsResponse(BaseModel):
    city: str
    count: int
    total_matches: int
    untrusted_data_notice: str
    restaurants: list[RestaurantSearchItem]


class RestaurantInfo(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    description: str
    description_is_untrusted: bool = True
    rating: float
    open_hours: str
    is_open: bool
    price_band: int
    distance_km: float | None
    travel_minutes: int


class MenuDishItem(BaseModel):
    id: str
    restaurant_id: str
    name: str
    veg_type: str | None
    jain_friendly: bool | None
    spice_level: int
    allergens: list[str] | None
    price: int
    prep_minutes: int
    eta_minutes: int
    rating: float
    is_safe_for_user: bool
    blocked_reasons: list[str]


class MenuResponse(BaseModel):
    restaurant: RestaurantInfo
    count: int
    untrusted_data_notice: str
    dishes: list[MenuDishItem]


class AddToCartRequest(BaseModel):
    dish_id: str = Field(min_length=1, max_length=16)
    quantity: int = Field(ge=0, le=50)


class CartItemSummary(BaseModel):
    dish_id: str
    name: str
    quantity: int
    unit_price: int
    line_total: int
    veg_type: str | None
    jain_friendly: bool | None
    allergens: list[str] | None
    prep_minutes: int
    is_safe_for_user: bool
    blocked_reasons: list[str]


class CartResponse(BaseModel):
    restaurant_id: str | None
    restaurant_name: str | None
    restaurant_is_open: bool | None
    items: list[CartItemSummary]
    item_count: int
    subtotal: int
    delivery_fee: int
    tax: int
    total_amount: int
    prep_minutes: int | None
    travel_minutes: int | None
    eta_minutes: int | None
    budget: int | None
    exceeds_budget: bool
    requires_high_value_confirm: bool
    is_orderable: bool
    warnings: list[str]


class OrderItemSnapshot(BaseModel):
    dish_id: str
    name: str
    quantity: int
    unit_price: int
    line_total: int
    veg_type: str | None
    jain_friendly: bool | None
    allergens: list[str] | None
    prep_minutes: int


class OrderPreviewResponse(BaseModel):
    confirmation_id: str
    expires_at: datetime
    restaurant_id: str
    restaurant_name: str
    items: list[OrderItemSnapshot]
    subtotal: int
    delivery_fee: int
    tax: int
    total_amount: int
    delivery_address: str | None
    prep_minutes: int
    travel_minutes: int
    eta_minutes: int
    budget: int | None
    exceeds_budget: bool
    requires_high_value_confirm: bool
    warnings: list[str]


class PlaceOrderRequest(BaseModel):
    confirmation_id: str = Field(min_length=1, max_length=64)
    confirm_high_value: bool = False


class OrderResponse(BaseModel):
    order_id: str
    confirmation_id: str
    restaurant_id: str
    restaurant_name: str
    status: OrderStatus
    lifecycle_stages: list[str]
    items: list[OrderItemSnapshot]
    subtotal: int
    delivery_fee: int
    tax: int
    total_amount: int
    delivery_address: str | None
    prep_minutes: int
    eta_minutes: int
    placed_at: datetime
    cancelled_at: datetime | None
    can_cancel: bool
