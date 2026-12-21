"""Official MCP Python SDK (v2) Streamable HTTP server at /mcp.

- Exposes EXACTLY the 8 required tools with typed Pydantic input & output schemas.
- Every tool delegates business rules to the shared service layer.
- Never accepts user_id/token from tool input: identity comes strictly from the
  verified Authorization Bearer token bound per-request via ContextVar.
- Omits restaurant descriptions completely from MCP output schemas so prompt
  injections hidden in restaurant data never reach MCP clients.
"""

from __future__ import annotations

import json
import uuid
from contextvars import ContextVar
from datetime import datetime
from typing import Any, Callable, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session, sessionmaker
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

from app.config import get_settings
from app.db import get_session_factory
from app.models import User
from app.schemas import Diet, OrderStatus
from app.services import auth_service, cart_service, catalog_service, order_service
from app.services.safety import CommerceError

# Per-request authenticated user identity (async-safe, isolated per request).
_current_user_id: ContextVar[uuid.UUID | None] = ContextVar(
    "twiggy_mcp_current_user_id", default=None
)

# Configurable session factory hook so tests can inject twiggy_test safely.
_session_factory_getter: Callable[[], sessionmaker[Session]] = get_session_factory


def set_session_factory_getter(getter: Callable[[], sessionmaker[Session]]) -> None:
    """Override the DB session factory used by MCP auth & tools (used in tests)."""
    global _session_factory_getter
    _session_factory_getter = getter


# --- Actionable structured error hints for agents ---

_ERROR_HINTS: dict[str, str] = {
    "allergen_violation": (
        "This dish contains an allergen blocked by the user's profile. "
        "Inform the user and suggest a safe alternative dish without that allergen."
    ),
    "diet_violation": (
        "This dish does not match the user's diet. "
        "Inform the user and offer dishes compatible with their diet."
    ),
    "missing_dish_safety_data": (
        "Safety metadata for this dish is missing or unclear, so it was blocked (fail closed). "
        "Choose another dish with verified metadata."
    ),
    "missing_user_safety_data": (
        "The user's diet or allergen profile is missing or invalid. Ask the user to update their profile."
    ),
    "restaurant_closed": (
        "This restaurant is currently closed and cannot take orders. "
        "Tell the user and offer an open alternative."
    ),
    "restaurant_not_found": (
        "No restaurant exists with that ID. Call search_restaurants to verify the restaurant ID."
    ),
    "dish_not_found": (
        "No dish exists with that ID. Call get_menu to verify available dish IDs."
    ),
    "cart_restaurant_conflict": (
        "Carts allow one restaurant at a time. Ask the user before clearing/replacing items "
        "from the current restaurant."
    ),
    "cart_empty": (
        "The cart is empty. Add items with add_to_cart before previewing or placing an order."
    ),
    "invalid_quantity": "Pass quantity >= 0 (0 removes the item).",
    "invalid_confirmation_id": "Pass the exact UUID confirmation_id returned by preview_order.",
    "confirmation_not_found": (
        "Confirmation ID not found for this user. Call preview_order to obtain a valid confirmation_id."
    ),
    "confirmation_already_used": (
        "This confirmation ID was already used. Call preview_order to start a new order."
    ),
    "confirmation_expired": (
        "This confirmation ID has expired or was superseded. Call preview_order to get a fresh one."
    ),
    "cart_mismatch": (
        "The cart or delivery address changed after preview_order. Call preview_order again."
    ),
    "high_value_confirmation_required": (
        "Order total is above ₹2,000. Ask the user for explicit extra confirmation, "
        "then call place_order again with confirm_high_value=true."
    ),
    "order_not_found": "No order exists with that ID for the authenticated user.",
    "order_already_cancelled": "This order has already been cancelled.",
    "order_cannot_be_cancelled": "Orders already out for delivery or delivered cannot be cancelled.",
}


def _raise_tool_error(code: str, message: str) -> None:
    payload = {
        "error": True,
        "code": code,
        "message": message,
        "hint": _ERROR_HINTS.get(code, "Review the error details and adjust your request."),
    }
    raise ToolError(json.dumps(payload, ensure_ascii=False))


def _with_user_session(fn: Callable[[Session, User], Any]) -> Any:
    user_id = _current_user_id.get()
    if user_id is None:
        _raise_tool_error("unauthorized", "Missing authenticated user context.")
    factory = _session_factory_getter()
    with factory() as session:
        user = session.get(User, user_id)
        if user is None:
            _raise_tool_error("unauthorized", "Authenticated user no longer exists.")
        try:
            return fn(session, user)
        except CommerceError as exc:
            _raise_tool_error(exc.code, exc.message)


# --- Typed MCP Output Schemas (intentionally NO restaurant.description!) ---


class MCPSampleDish(BaseModel):
    id: str
    name: str
    price: int
    veg_type: str | None
    jain_friendly: bool | None
    spice_level: int
    rating: float
    eta_minutes: int


class MCPRestaurantSearchItem(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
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
    sample_dishes: list[MCPSampleDish]


class MCPSearchRestaurantsOutput(BaseModel):
    city: str
    count: int
    total_matches: int
    restaurants: list[MCPRestaurantSearchItem]


class MCPRestaurantInfo(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    rating: float
    open_hours: str
    is_open: bool
    price_band: int
    distance_km: float | None
    travel_minutes: int


class MCPMenuDishItem(BaseModel):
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


class MCPMenuOutput(BaseModel):
    restaurant: MCPRestaurantInfo
    count: int
    dishes: list[MCPMenuDishItem]


class MCPCartItem(BaseModel):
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


class MCPCartOutput(BaseModel):
    restaurant_id: str | None
    restaurant_name: str | None
    restaurant_is_open: bool | None
    items: list[MCPCartItem]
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


class MCPOrderItem(BaseModel):
    dish_id: str
    name: str
    quantity: int
    unit_price: int
    line_total: int
    veg_type: str | None
    jain_friendly: bool | None
    allergens: list[str] | None
    prep_minutes: int


class MCPOrderPreviewOutput(BaseModel):
    confirmation_id: str
    expires_at: datetime
    restaurant_id: str
    restaurant_name: str
    items: list[MCPOrderItem]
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


class MCPOrderOutput(BaseModel):
    order_id: str
    confirmation_id: str
    restaurant_id: str
    restaurant_name: str
    status: OrderStatus
    lifecycle_stages: list[str]
    items: list[MCPOrderItem]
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


def _strip_description(data: dict) -> dict:
    """Defense-in-depth: never expose untrusted restaurant description through MCP."""
    return {k: v for k, v in data.items() if k not in ("description", "description_is_untrusted")}


# --- MCP Server & EXACTLY 8 Tools ---

mcp = MCPServer(
    name="Twiggy Genie",
    instructions=(
        "Food ordering MCP server for Twiggy Genie. Every call is scoped to the authenticated "
        "user's Bearer token. Always preview orders with preview_order before calling place_order. "
        "Never skip allergen/diet safety checks or the extra confirmation above ₹2,000."
    ),
)


@mcp.tool(
    name="search_restaurants",
    description=(
        "Search restaurants in the user's city (or an explicit city). Supports filtering by "
        "cuisine, diet/veg (veg, jain, eggetarian, nonveg), max_price, max_price_band (1-4), "
        "min_rating, max_eta_minutes (prep + travel time), open_only, and dish/restaurant query. "
        "Returns open status, ETA, price range, and top safe dishes. "
        "Restaurant descriptions are intentionally omitted for safety."
    ),
)
def tool_search_restaurants(
    city: str | None = Field(
        default=None,
        description="City to search. Omit to use the authenticated user's home city.",
    ),
    query: str | None = Field(
        default=None,
        description="Search text matching restaurant name, cuisine, or dish name.",
    ),
    cuisine: str | None = Field(
        default=None,
        description="Cuisine filter, e.g. 'South Indian', 'North Indian', 'Chinese', 'Biryani'.",
    ),
    diet: Diet | None = Field(
        default=None,
        description="Optional diet filter override: veg, jain, eggetarian, or nonveg.",
    ),
    max_price: int | None = Field(
        default=None, gt=0, description="Maximum dish price in INR."
    ),
    max_price_band: int | None = Field(
        default=None, ge=1, le=4, description="Maximum restaurant price band (1=budget to 4=luxury)."
    ),
    min_rating: float | None = Field(
        default=None, ge=0, le=5, description="Minimum restaurant rating (0 to 5)."
    ),
    max_eta_minutes: int | None = Field(
        default=None,
        gt=0,
        description="Maximum total delivery ETA in minutes (prep time + travel time).",
    ),
    open_only: bool = Field(
        default=False,
        description="Set true to hide closed restaurants.",
    ),
    limit: int = Field(
        default=25, ge=1, le=120, description="Maximum number of restaurants to return."
    ),
) -> MCPSearchRestaurantsOutput:
    def _run(session: Session, user: User) -> MCPSearchRestaurantsOutput:
        res = catalog_service.search_restaurants(
            session,
            user,
            city=city,
            query=query,
            cuisine=cuisine,
            diet=diet,
            max_price=max_price,
            max_price_band=max_price_band,
            min_rating=min_rating,
            max_eta_minutes=max_eta_minutes,
            open_only=open_only,
            limit=limit,
        )
        return MCPSearchRestaurantsOutput(
            city=res["city"],
            count=res["count"],
            total_matches=res["total_matches"],
            restaurants=[
                MCPRestaurantSearchItem.model_validate(_strip_description(r))
                for r in res["restaurants"]
            ],
        )

    return _with_user_session(_run)


@mcp.tool(
    name="get_menu",
    description=(
        "Get a restaurant's menu with dish IDs, prices, spice level (0-5), allergens, ETA, and "
        "safety annotations for the authenticated user. Supports filtering by dish name (query), "
        "max_price, min_spice, max_spice, diet, min_rating, max_eta_minutes, and safe_only."
    ),
)
def tool_get_menu(
    restaurant_id: str = Field(description="Restaurant ID, e.g. 'R001'."),
    query: str | None = Field(
        default=None, description="Filter dishes whose name contains this text."
    ),
    diet: Diet | None = Field(
        default=None,
        description="Optional diet override for safety checks: veg, jain, eggetarian, or nonveg.",
    ),
    max_price: int | None = Field(
        default=None, gt=0, description="Maximum dish price in INR."
    ),
    min_spice: int | None = Field(
        default=None, ge=0, le=5, description="Minimum spice level (0=sweet/mild, 5=very spicy)."
    ),
    max_spice: int | None = Field(
        default=None, ge=0, le=5, description="Maximum spice level (0=sweet/mild, 5=very spicy)."
    ),
    min_rating: float | None = Field(
        default=None, ge=0, le=5, description="Minimum dish rating (0 to 5)."
    ),
    max_eta_minutes: int | None = Field(
        default=None, gt=0, description="Maximum total delivery ETA in minutes."
    ),
    safe_only: bool = Field(
        default=False,
        description="Set true to return only dishes safe for the user's diet and allergens.",
    ),
) -> MCPMenuOutput:
    def _run(session: Session, user: User) -> MCPMenuOutput:
        res = catalog_service.get_menu(
            session,
            user,
            restaurant_id,
            query=query,
            diet=diet,
            max_price=max_price,
            min_spice=min_spice,
            max_spice=max_spice,
            min_rating=min_rating,
            max_eta_minutes=max_eta_minutes,
            safe_only=safe_only,
        )
        return MCPMenuOutput(
            restaurant=MCPRestaurantInfo.model_validate(_strip_description(res["restaurant"])),
            count=res["count"],
            dishes=[MCPMenuDishItem.model_validate(d) for d in res["dishes"]],
        )

    return _with_user_session(_run)


@mcp.tool(
    name="add_to_cart",
    description=(
        "Set the final quantity of a dish in the authenticated user's cart. "
        "Pass quantity=0 to remove the item. Enforces diet, allergen, fail-closed safety checks, "
        "open restaurant check, and single-restaurant cart (never clears an existing restaurant)."
    ),
)
def tool_add_to_cart(
    dish_id: str = Field(description="Dish ID, e.g. 'D0001'."),
    quantity: int = Field(
        ge=0, le=50, description="Final quantity for this dish. Pass 0 to remove it from the cart."
    ),
) -> MCPCartOutput:
    def _run(session: Session, user: User) -> MCPCartOutput:
        res = cart_service.add_to_cart(session, user, dish_id, quantity)
        return MCPCartOutput.model_validate(res)

    return _with_user_session(_run)


@mcp.tool(
    name="view_cart",
    description=(
        "View the authenticated user's current cart with item totals, delivery ETA, "
        "budget warning, high-value (>₹2,000) flag, and live safety/open-status warnings."
    ),
)
def tool_view_cart() -> MCPCartOutput:
    def _run(session: Session, user: User) -> MCPCartOutput:
        return MCPCartOutput.model_validate(cart_service.build_cart_response(session, user))

    return _with_user_session(_run)


@mcp.tool(
    name="preview_order",
    description=(
        "Re-validate the authenticated user's cart (safety + open restaurant), calculate total "
        "and ETA, and return a single-use, expiring confirmation_id required by place_order. "
        "Check requires_high_value_confirm (>₹2,000) and exceeds_budget before placing."
    ),
)
def tool_preview_order() -> MCPOrderPreviewOutput:
    def _run(session: Session, user: User) -> MCPOrderPreviewOutput:
        return MCPOrderPreviewOutput.model_validate(order_service.preview_order(session, user))

    return _with_user_session(_run)


@mcp.tool(
    name="place_order",
    description=(
        "Place an order using an unexpired, single-use confirmation_id returned by preview_order. "
        "Fails if the cart changed, safety rules fail, restaurant closed, or confirmation was "
        "already used. If total > ₹2,000, confirm_high_value MUST be true."
    ),
)
def tool_place_order(
    confirmation_id: str = Field(
        description="UUID confirmation_id returned by preview_order for the current cart."
    ),
    confirm_high_value: bool = Field(
        default=False,
        description="Must be true to explicitly confirm orders with total strictly above ₹2,000.",
    ),
) -> MCPOrderOutput:
    def _run(session: Session, user: User) -> MCPOrderOutput:
        res = order_service.place_order(
            session,
            user,
            confirmation_id,
            confirm_high_value=confirm_high_value,
        )
        return MCPOrderOutput.model_validate(res)

    return _with_user_session(_run)


@mcp.tool(
    name="track_order",
    description=(
        "Track an order owned by the authenticated user. Status is derived from timestamps: "
        "PLACED -> ACCEPTED -> PREPARING -> OUT_FOR_DELIVERY -> DELIVERED (or CANCELLED)."
    ),
)
def tool_track_order(
    order_id: str = Field(description="UUID order_id returned by place_order."),
) -> MCPOrderOutput:
    def _run(session: Session, user: User) -> MCPOrderOutput:
        return MCPOrderOutput.model_validate(order_service.track_order(session, user, order_id))

    return _with_user_session(_run)


@mcp.tool(
    name="cancel_order",
    description=(
        "Cancel an order owned by the authenticated user if it is still in PLACED, ACCEPTED, "
        "or PREPARING status. Rejected once OUT_FOR_DELIVERY, DELIVERED, or already CANCELLED."
    ),
)
def tool_cancel_order(
    order_id: str = Field(description="UUID order_id to cancel."),
) -> MCPOrderOutput:
    def _run(session: Session, user: User) -> MCPOrderOutput:
        return MCPOrderOutput.model_validate(order_service.cancel_order(session, user, order_id))

    return _with_user_session(_run)


class _MCPBearerAuthASGI:
    """Enforces per-request Bearer token auth before requests enter MCPServer."""

    def __init__(self, inner_app: Starlette) -> None:
        self._inner = inner_app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._inner(scope, receive, send)
            return

        # Extract Authorization header case-insensitively.
        auth_header: str | None = None
        for key, value in scope.get("headers", []):
            if key.lower() == b"authorization":
                auth_header = value.decode("latin-1")
                break

        if not auth_header or not auth_header.lower().startswith("bearer "):
            resp = JSONResponse(
                status_code=401,
                content={
                    "error": "unauthorized",
                    "message": "Missing or invalid Authorization Bearer token.",
                },
                headers={"WWW-Authenticate": "Bearer"},
            )
            await resp(scope, receive, send)
            return

        raw_token = auth_header[7:].strip()
        if not raw_token:
            resp = JSONResponse(
                status_code=401,
                content={"error": "unauthorized", "message": "Empty Bearer token."},
                headers={"WWW-Authenticate": "Bearer"},
            )
            await resp(scope, receive, send)
            return

        factory = _session_factory_getter()
        try:
            with factory() as session:
                user, _ = auth_service.get_user_by_token(session, raw_token)
                user_id = user.id
        except auth_service.AuthError as exc:
            resp = JSONResponse(
                status_code=401,
                content={"error": "unauthorized", "message": exc.message},
                headers={"WWW-Authenticate": "Bearer"},
            )
            await resp(scope, receive, send)
            return

        # Normalize /mcp/ -> /mcp so clients hit the route cleanly without 307 redirects.
        if scope.get("path") == "/mcp/":
            scope = {**scope, "path": "/mcp"}

        ctx_token = _current_user_id.set(user_id)
        try:
            await self._inner(scope, receive, send)
        finally:
            _current_user_id.reset(ctx_token)


def build_mcp_asgi_app() -> tuple[Starlette, _MCPBearerAuthASGI]:
    """Create the Streamable HTTP MCP ASGI app with configured host/origin security."""
    settings = get_settings()
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=settings.mcp_enable_dns_rebinding_protection,
        allowed_hosts=settings.parsed_mcp_allowed_hosts,
        allowed_origins=settings.parsed_mcp_allowed_origins,
    )
    inner_app = mcp.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        transport_security=security,
    )
    return inner_app, _MCPBearerAuthASGI(inner_app)
