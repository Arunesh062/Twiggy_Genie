"""Commerce REST API routes — thin wrappers over the shared service layer."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.db import get_db
from app.models import User
from app.schemas import (
    AddToCartRequest,
    CartResponse,
    Diet,
    MenuResponse,
    OrderPreviewResponse,
    OrderResponse,
    PlaceOrderRequest,
    SearchRestaurantsResponse,
)
from app.services import cart_service, catalog_service, order_service
from app.services.safety import CommerceError

router = APIRouter(prefix="/api", tags=["commerce"])


def _to_http_error(exc: CommerceError) -> HTTPException:
    return HTTPException(
        status_code=exc.status_code,
        detail={"code": exc.code, "message": exc.message},
    )


@router.get("/restaurants", response_model=SearchRestaurantsResponse)
def list_restaurants(
    city: str | None = Query(default=None),
    query: str | None = Query(default=None),
    cuisine: str | None = Query(default=None),
    diet: Diet | None = Query(default=None),
    max_price: int | None = Query(default=None, gt=0),
    max_price_band: int | None = Query(default=None, ge=1, le=4),
    min_rating: float | None = Query(default=None, ge=0, le=5),
    max_eta_minutes: int | None = Query(default=None, gt=0),
    open_only: bool = Query(default=False),
    limit: int = Query(default=25, ge=1, le=120),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> SearchRestaurantsResponse:
    result = catalog_service.search_restaurants(
        db,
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
    return SearchRestaurantsResponse.model_validate(result)


@router.get("/restaurants/{restaurant_id}/menu", response_model=MenuResponse)
def read_menu(
    restaurant_id: str,
    query: str | None = Query(default=None),
    diet: Diet | None = Query(default=None),
    max_price: int | None = Query(default=None, gt=0),
    max_spice: int | None = Query(default=None, ge=0, le=5),
    min_spice: int | None = Query(default=None, ge=0, le=5),
    min_rating: float | None = Query(default=None, ge=0, le=5),
    max_eta_minutes: int | None = Query(default=None, gt=0),
    safe_only: bool = Query(default=False),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MenuResponse:
    try:
        result = catalog_service.get_menu(
            db,
            user,
            restaurant_id,
            query=query,
            diet=diet,
            max_price=max_price,
            max_spice=max_spice,
            min_spice=min_spice,
            min_rating=min_rating,
            max_eta_minutes=max_eta_minutes,
            safe_only=safe_only,
        )
    except CommerceError as exc:
        raise _to_http_error(exc) from exc
    return MenuResponse.model_validate(result)


@router.get("/cart", response_model=CartResponse)
def get_cart(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CartResponse:
    return CartResponse.model_validate(cart_service.build_cart_response(db, user))


@router.post("/cart/items", response_model=CartResponse)
def set_cart_item(
    payload: AddToCartRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CartResponse:
    try:
        result = cart_service.add_to_cart(db, user, payload.dish_id, payload.quantity)
    except CommerceError as exc:
        raise _to_http_error(exc) from exc
    return CartResponse.model_validate(result)


@router.delete("/cart/items/{dish_id}", response_model=CartResponse)
def remove_cart_item(
    dish_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CartResponse:
    try:
        result = cart_service.add_to_cart(db, user, dish_id, 0)
    except CommerceError as exc:
        raise _to_http_error(exc) from exc
    return CartResponse.model_validate(result)


@router.delete("/cart", response_model=CartResponse)
def empty_cart(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CartResponse:
    return CartResponse.model_validate(cart_service.clear_cart(db, user))


@router.post("/orders/preview", response_model=OrderPreviewResponse)
def preview_user_order(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrderPreviewResponse:
    try:
        result = order_service.preview_order(db, user)
    except CommerceError as exc:
        raise _to_http_error(exc) from exc
    return OrderPreviewResponse.model_validate(result)


@router.post("/orders", response_model=OrderResponse, status_code=201)
def create_order(
    payload: PlaceOrderRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrderResponse:
    try:
        result = order_service.place_order(
            db,
            user,
            payload.confirmation_id,
            confirm_high_value=payload.confirm_high_value,
        )
    except CommerceError as exc:
        raise _to_http_error(exc) from exc
    return OrderResponse.model_validate(result)


@router.get("/orders", response_model=list[OrderResponse])
def get_orders(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[OrderResponse]:
    return [OrderResponse.model_validate(o) for o in order_service.list_orders(db, user)]


@router.get("/orders/{order_id}", response_model=OrderResponse)
def get_order(
    order_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrderResponse:
    try:
        result = order_service.track_order(db, user, order_id)
    except CommerceError as exc:
        raise _to_http_error(exc) from exc
    return OrderResponse.model_validate(result)


@router.post("/orders/{order_id}/cancel", response_model=OrderResponse)
def cancel_user_order(
    order_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrderResponse:
    try:
        result = order_service.cancel_order(db, user, order_id)
    except CommerceError as exc:
        raise _to_http_error(exc) from exc
    return OrderResponse.model_validate(result)
