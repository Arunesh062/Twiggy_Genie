"""User-scoped shopping cart service layer."""

from __future__ import annotations

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, selectinload

from app.models import CartItem, Dish, Restaurant, User
from app.services.catalog_service import compute_distance_and_travel_minutes
from app.services.safety import (
    CommerceError,
    check_dish_safety,
    check_restaurant_open,
    ensure_dish_safe,
    ensure_restaurant_open,
    requires_high_value_confirmation,
)

DELIVERY_FEE = 0
TAX_AMOUNT = 0


def _load_user_cart_rows(session: Session, user_id) -> list[CartItem]:
    stmt = (
        select(CartItem)
        .options(selectinload(CartItem.dish), selectinload(CartItem.restaurant))
        .where(CartItem.user_id == user_id)
        .order_by(CartItem.dish_id.asc())
    )
    return list(session.scalars(stmt).all())


def build_cart_response(session: Session, user: User) -> dict:
    """Build the authenticated user's cart summary with live safety & budget checks."""
    rows = _load_user_cart_rows(session, user.id)
    if not rows:
        return {
            "restaurant_id": None,
            "restaurant_name": None,
            "restaurant_is_open": None,
            "items": [],
            "item_count": 0,
            "subtotal": 0,
            "delivery_fee": 0,
            "tax": 0,
            "total_amount": 0,
            "prep_minutes": None,
            "travel_minutes": None,
            "eta_minutes": None,
            "budget": user.budget,
            "exceeds_budget": False,
            "requires_high_value_confirm": False,
            "is_orderable": False,
            "warnings": [],
        }

    restaurant = rows[0].restaurant
    _, travel_min = compute_distance_and_travel_minutes(user, restaurant)
    warnings: list[str] = []

    open_check = check_restaurant_open(restaurant)
    is_orderable = open_check.safe
    if not open_check.safe:
        warnings.extend(open_check.reasons)

    items: list[dict] = []
    subtotal = 0
    item_count = 0
    max_prep = 0

    for row in rows:
        dish = row.dish
        line_total = dish.price * row.quantity
        subtotal += line_total
        item_count += row.quantity
        max_prep = max(max_prep, dish.prep_minutes)

        safety = check_dish_safety(user.diet, user.allergens, dish)
        if not safety.safe:
            is_orderable = False
            warnings.extend(safety.reasons)

        items.append(
            {
                "dish_id": dish.id,
                "name": dish.name,
                "quantity": row.quantity,
                "unit_price": dish.price,
                "line_total": line_total,
                "veg_type": dish.veg_type,
                "jain_friendly": dish.jain_friendly,
                "allergens": dish.allergens,
                "prep_minutes": dish.prep_minutes,
                "is_safe_for_user": safety.safe,
                "blocked_reasons": list(safety.reasons),
            }
        )

    total_amount = subtotal + DELIVERY_FEE + TAX_AMOUNT
    exceeds_budget = user.budget is not None and total_amount > user.budget
    requires_hv = requires_high_value_confirmation(total_amount)
    if exceeds_budget:
        warnings.append(
            f"Cart total (₹{total_amount}) exceeds your default budget (₹{user.budget})."
        )
    if requires_hv:
        warnings.append(
            f"Cart total (₹{total_amount}) is above ₹2,000 and requires extra confirmation."
        )

    return {
        "restaurant_id": restaurant.id,
        "restaurant_name": restaurant.name,
        "restaurant_is_open": restaurant.is_open,
        "items": items,
        "item_count": item_count,
        "subtotal": subtotal,
        "delivery_fee": DELIVERY_FEE,
        "tax": TAX_AMOUNT,
        "total_amount": total_amount,
        "prep_minutes": max_prep,
        "travel_minutes": travel_min,
        "eta_minutes": max_prep + travel_min,
        "budget": user.budget,
        "exceeds_budget": exceeds_budget,
        "requires_high_value_confirm": requires_hv,
        "is_orderable": is_orderable,
        "warnings": warnings,
    }


def add_to_cart(
    session: Session,
    user: User,
    dish_id: str,
    quantity: int,
) -> dict:
    """Set the final quantity of a dish in the user's cart.

    - quantity == 0 removes the dish from the user's cart.
    - quantity > 0 enforces restaurant open status, fail-closed safety (diet + allergens),
      and single-restaurant cart (never auto-clears!).
    """
    if quantity < 0:
        raise CommerceError(
            code="invalid_quantity",
            message="Quantity must be 0 or a positive integer.",
            status_code=400,
        )

    # Removal always scoped strictly to user.id.
    if quantity == 0:
        session.execute(
            delete(CartItem).where(
                CartItem.user_id == user.id,
                CartItem.dish_id == dish_id,
            )
        )
        session.commit()
        return build_cart_response(session, user)

    dish = session.get(Dish, dish_id)
    if dish is None:
        raise CommerceError(
            code="dish_not_found",
            message=f"Dish '{dish_id}' not found.",
            status_code=404,
        )

    restaurant = session.get(Restaurant, dish.restaurant_id)
    ensure_restaurant_open(restaurant)
    ensure_dish_safe(user, dish)

    # Enforce one restaurant per cart — never auto-clear without asking.
    existing_rows = _load_user_cart_rows(session, user.id)
    if existing_rows and existing_rows[0].restaurant_id != dish.restaurant_id:
        current_rest = existing_rows[0].restaurant
        raise CommerceError(
            code="cart_restaurant_conflict",
            message=(
                f"Your cart already has items from {current_rest.name} ({current_rest.id}). "
                "Clear your cart first if you want to order from a different restaurant."
            ),
            status_code=409,
        )

    existing_item = next((r for r in existing_rows if r.dish_id == dish_id), None)
    if existing_item is None:
        session.add(
            CartItem(
                user_id=user.id,
                restaurant_id=dish.restaurant_id,
                dish_id=dish.id,
                quantity=quantity,
            )
        )
    else:
        existing_item.quantity = quantity
        session.add(existing_item)

    session.commit()
    return build_cart_response(session, user)


def clear_cart(session: Session, user: User) -> dict:
    """Explicitly clear the authenticated user's cart."""
    session.execute(delete(CartItem).where(CartItem.user_id == user.id))
    session.commit()
    return build_cart_response(session, user)
