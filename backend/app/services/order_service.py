"""Order preview, atomic placement, timestamp-derived tracking, and cancellation."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.config import get_settings
from app.models import CartItem, Order, OrderConfirmation, Restaurant, User
from app.services.cart_service import DELIVERY_FEE, TAX_AMOUNT
from app.services.catalog_service import compute_distance_and_travel_minutes
from app.services.safety import (
    CommerceError,
    compute_cart_hash,
    ensure_dish_safe,
    ensure_restaurant_open,
    requires_high_value_confirmation,
)

ORDER_STAGES = ("PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED")
CANCELLABLE_STAGES = frozenset({"PLACED", "ACCEPTED", "PREPARING"})


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def derive_order_status(order: Order, now: datetime | None = None) -> str:
    """Derive current order lifecycle status from persisted timestamps.

    Survives restarts without background workers or in-memory state.
    Lifecycle: PLACED -> ACCEPTED -> PREPARING -> OUT_FOR_DELIVERY -> DELIVERED
    (or CANCELLED when cancelled_at is set).
    """
    if order.cancelled_at is not None:
        return "CANCELLED"

    ref_now = now or _utcnow()
    elapsed_s = max(0.0, (ref_now - order.placed_at).total_seconds())
    prep_s = max(order.prep_minutes * 60, 240)
    eta_s = max(order.eta_minutes * 60, prep_s + 60)

    if elapsed_s < 60:
        return "PLACED"
    if elapsed_s < 180:
        return "ACCEPTED"
    if elapsed_s < prep_s:
        return "PREPARING"
    if elapsed_s < eta_s:
        return "OUT_FOR_DELIVERY"
    return "DELIVERED"


def _load_validated_cart(
    session: Session,
    user: User,
) -> tuple[Restaurant, list[CartItem], list[dict], int, int, int, int, int, str]:
    """Load the user's cart and re-run restaurant-open + fail-closed dish safety checks."""
    rows = list(
        session.scalars(
            select(CartItem)
            .options(selectinload(CartItem.dish), selectinload(CartItem.restaurant))
            .where(CartItem.user_id == user.id)
            .order_by(CartItem.dish_id.asc())
        ).all()
    )
    if not rows:
        raise CommerceError(
            code="cart_empty",
            message="Your cart is empty.",
            status_code=400,
        )

    restaurant = rows[0].restaurant
    ensure_restaurant_open(restaurant)

    if any(r.restaurant_id != restaurant.id for r in rows):
        raise CommerceError(
            code="cart_restaurant_conflict",
            message="Cart must contain items from only one restaurant.",
            status_code=409,
        )

    items_snapshot: list[dict] = []
    hash_items: list[tuple[str, int, int]] = []
    subtotal = 0
    max_prep = 0

    for row in rows:
        dish = row.dish
        ensure_dish_safe(user, dish)
        line_total = dish.price * row.quantity
        subtotal += line_total
        max_prep = max(max_prep, dish.prep_minutes)
        hash_items.append((dish.id, row.quantity, dish.price))
        items_snapshot.append(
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
            }
        )

    _, travel_min = compute_distance_and_travel_minutes(user, restaurant)
    eta_minutes = max_prep + travel_min
    total_amount = subtotal + DELIVERY_FEE + TAX_AMOUNT
    cart_hash = compute_cart_hash(
        user_id=str(user.id),
        restaurant_id=restaurant.id,
        delivery_address=user.address,
        items=hash_items,
    )
    return (
        restaurant,
        rows,
        items_snapshot,
        subtotal,
        total_amount,
        max_prep,
        travel_min,
        eta_minutes,
        cart_hash,
    )


def _serialize_order(session: Session, order: Order, now: datetime | None = None) -> dict:
    rest = session.get(Restaurant, order.restaurant_id)
    status = derive_order_status(order, now=now)
    return {
        "order_id": str(order.id),
        "confirmation_id": str(order.confirmation_id),
        "restaurant_id": order.restaurant_id,
        "restaurant_name": rest.name if rest else order.restaurant_id,
        "status": status,
        "lifecycle_stages": list(ORDER_STAGES),
        "items": order.items_snapshot,
        "subtotal": order.subtotal,
        "delivery_fee": order.delivery_fee,
        "tax": order.tax,
        "total_amount": order.total_amount,
        "delivery_address": order.delivery_address,
        "prep_minutes": order.prep_minutes,
        "eta_minutes": order.eta_minutes,
        "placed_at": order.placed_at,
        "cancelled_at": order.cancelled_at,
        "can_cancel": status in CANCELLABLE_STAGES,
    }


def preview_order(session: Session, user: User) -> dict:
    """Validate cart safety & restaurant status, then issue a single-use confirmation_id."""
    (
        restaurant,
        _rows,
        items_snapshot,
        subtotal,
        total_amount,
        max_prep,
        travel_min,
        eta_minutes,
        cart_hash,
    ) = _load_validated_cart(session, user)

    ttl_min = get_settings().confirmation_ttl_minutes
    expires_at = _utcnow() + timedelta(minutes=ttl_min)
    requires_hv = requires_high_value_confirmation(total_amount)
    exceeds_budget = user.budget is not None and total_amount > user.budget

    warnings: list[str] = []
    if exceeds_budget:
        warnings.append(
            f"Order total (₹{total_amount}) exceeds your default budget (₹{user.budget})."
        )
    if requires_hv:
        warnings.append(
            f"Order total (₹{total_amount}) is above ₹2,000. "
            "Set confirm_high_value=true to explicitly confirm placement."
        )

    confirmation = OrderConfirmation(
        user_id=user.id,
        restaurant_id=restaurant.id,
        cart_hash=cart_hash,
        total_amount=total_amount,
        requires_high_value_confirm=requires_hv,
        expires_at=expires_at,
    )
    session.add(confirmation)
    session.commit()
    session.refresh(confirmation)

    return {
        "confirmation_id": str(confirmation.id),
        "expires_at": confirmation.expires_at,
        "restaurant_id": restaurant.id,
        "restaurant_name": restaurant.name,
        "items": items_snapshot,
        "subtotal": subtotal,
        "delivery_fee": DELIVERY_FEE,
        "tax": TAX_AMOUNT,
        "total_amount": total_amount,
        "delivery_address": user.address,
        "prep_minutes": max_prep,
        "travel_minutes": travel_min,
        "eta_minutes": eta_minutes,
        "budget": user.budget,
        "exceeds_budget": exceeds_budget,
        "requires_high_value_confirm": requires_hv,
        "warnings": warnings,
    }


def place_order(
    session: Session,
    user: User,
    confirmation_id: str,
    *,
    confirm_high_value: bool = False,
) -> dict:
    """Atomically place an order using an unexpired, single-use, user-owned confirmation_id.

    Uses SELECT ... FOR UPDATE on the confirmation row so two concurrent place_order
    calls with the same confirmation_id can create at most one order.
    """
    try:
        conf_uuid = uuid.UUID(str(confirmation_id))
    except ValueError as exc:
        raise CommerceError(
            code="invalid_confirmation_id",
            message="confirmation_id must be a valid UUID.",
            status_code=400,
        ) from exc

    now = _utcnow()

    # Serialize ALL place_order calls for the same user by locking the User row first.
    # This prevents a race when a user previews the same cart twice and fires both
    # confirmation_ids simultaneously (locking only confirmation rows would let both pass).
    locked_user = session.scalar(
        select(User).where(User.id == user.id).with_for_update()
    )
    if locked_user is None:
        session.rollback()
        raise CommerceError(
            code="user_not_found",
            message="Authenticated user no longer exists.",
            status_code=401,
        )

    # Lock confirmation row scoped to the authenticated user (always after User lock).
    confirmation = session.scalar(
        select(OrderConfirmation)
        .where(
            OrderConfirmation.id == conf_uuid,
            OrderConfirmation.user_id == locked_user.id,
        )
        .with_for_update()
    )
    if confirmation is None:
        session.rollback()
        raise CommerceError(
            code="confirmation_not_found",
            message="Confirmation ID not found for this user.",
            status_code=404,
        )
    if confirmation.used_at is not None:
        session.rollback()
        raise CommerceError(
            code="confirmation_already_used",
            message="This confirmation ID has already been used.",
            status_code=409,
        )
    if confirmation.expires_at <= now:
        session.rollback()
        raise CommerceError(
            code="confirmation_expired",
            message="This confirmation ID has expired. Please call preview_order again.",
            status_code=400,
        )

    try:
        (
            restaurant,
            _rows,
            items_snapshot,
            subtotal,
            total_amount,
            max_prep,
            _travel_min,
            eta_minutes,
            cart_hash,
        ) = _load_validated_cart(session, user)
    except CommerceError:
        session.rollback()
        raise

    if restaurant.id != confirmation.restaurant_id or cart_hash != confirmation.cart_hash:
        session.rollback()
        raise CommerceError(
            code="cart_mismatch",
            message="Your cart has changed since preview_order. Please preview again.",
            status_code=409,
        )

    requires_hv = confirmation.requires_high_value_confirm or requires_high_value_confirmation(
        total_amount
    )
    if requires_hv and not confirm_high_value:
        session.rollback()
        raise CommerceError(
            code="high_value_confirmation_required",
            message=(
                f"Order total (₹{total_amount}) is above ₹2,000. "
                "Explicit confirmation (confirm_high_value=true) is required."
            ),
            status_code=409,
        )

    # Atomically consume confirmation, void any other pending confirmations for this user
    # (so double-previews can never be replayed), create order, and clear user's cart.
    confirmation.used_at = now
    order = Order(
        user_id=locked_user.id,
        restaurant_id=restaurant.id,
        confirmation_id=confirmation.id,
        items_snapshot=items_snapshot,
        subtotal=subtotal,
        delivery_fee=DELIVERY_FEE,
        tax=TAX_AMOUNT,
        total_amount=total_amount,
        delivery_address=locked_user.address,
        prep_minutes=max_prep,
        eta_minutes=eta_minutes,
        placed_at=now,
    )
    session.add(confirmation)
    session.add(order)
    session.execute(
        update(OrderConfirmation)
        .where(
            OrderConfirmation.user_id == locked_user.id,
            OrderConfirmation.id != confirmation.id,
            OrderConfirmation.used_at.is_(None),
            OrderConfirmation.expires_at > now,
        )
        .values(expires_at=now)
    )
    session.execute(delete(CartItem).where(CartItem.user_id == locked_user.id))

    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise CommerceError(
            code="confirmation_already_used",
            message="This confirmation ID has already been used.",
            status_code=409,
        ) from exc

    session.refresh(order)
    return _serialize_order(session, order, now=now)


def _get_user_order(session: Session, user: User, order_id: str) -> Order:
    try:
        oid = uuid.UUID(str(order_id))
    except ValueError as exc:
        raise CommerceError(
            code="invalid_order_id",
            message="order_id must be a valid UUID.",
            status_code=400,
        ) from exc

    order = session.scalar(
        select(Order).where(Order.id == oid, Order.user_id == user.id)
    )
    if order is None:
        raise CommerceError(
            code="order_not_found",
            message="Order not found for this user.",
            status_code=404,
        )
    return order


def list_orders(session: Session, user: User) -> list[dict]:
    """List all orders belonging to the authenticated user, newest first."""
    orders = list(
        session.scalars(
            select(Order)
            .where(Order.user_id == user.id)
            .order_by(Order.placed_at.desc())
        ).all()
    )
    now = _utcnow()
    return [_serialize_order(session, o, now=now) for o in orders]


def track_order(session: Session, user: User, order_id: str) -> dict:
    """Return current timestamp-derived status and details for the user's order."""
    order = _get_user_order(session, user, order_id)
    return _serialize_order(session, order)


def cancel_order(session: Session, user: User, order_id: str) -> dict:
    """Cancel the authenticated user's order if it has not left the kitchen."""
    order = _get_user_order(session, user, order_id)
    now = _utcnow()
    status = derive_order_status(order, now=now)
    if status == "CANCELLED":
        raise CommerceError(
            code="order_already_cancelled",
            message="This order is already cancelled.",
            status_code=409,
        )
    if status not in CANCELLABLE_STAGES:
        raise CommerceError(
            code="order_cannot_be_cancelled",
            message=f"Orders in status '{status}' cannot be cancelled.",
            status_code=409,
        )
    order.cancelled_at = now
    session.add(order)
    session.commit()
    session.refresh(order)
    return _serialize_order(session, order, now=now)
