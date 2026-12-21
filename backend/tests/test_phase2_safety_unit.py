"""Pure-Python unit tests for Phase 2 safety, hashing, ETA, and lifecycle rules."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from app.services.catalog_service import haversine_km
from app.services.order_service import derive_order_status
from app.services.safety import (
    check_dish_safety,
    check_restaurant_open,
    compute_cart_hash,
    requires_high_value_confirmation,
)


def _dish(
    *,
    name: str = "Test Dish",
    veg_type="veg",
    jain_friendly=False,
    allergens=None,
):
    return SimpleNamespace(
        id="DTEST",
        name=name,
        veg_type=veg_type,
        jain_friendly=jain_friendly,
        allergens=[] if allergens is None else allergens,
    )


def test_diet_and_egg_rules_cover_all_four_diets() -> None:
    veg_only = _dish(name="Masala Dosa", veg_type="veg", jain_friendly=False, allergens=[])
    jain_ok = _dish(name="Idli Sambar", veg_type="veg", jain_friendly=True, allergens=[])
    brownie = _dish(
        name="Chocolate Brownie",
        veg_type="egg",
        jain_friendly=False,
        allergens=["egg", "gluten", "dairy"],
    )
    kathi_roll = _dish(
        name="Chicken Kathi Roll",
        veg_type="nonveg",
        jain_friendly=False,
        allergens=["gluten", "egg"],
    )
    prawn = _dish(
        name="Prawn Curry",
        veg_type="nonveg",
        jain_friendly=False,
        allergens=["shellfish"],
    )

    # jain
    assert check_dish_safety("jain", [], jain_ok).safe is True
    assert check_dish_safety("jain", [], veg_only).safe is False
    assert check_dish_safety("jain", [], brownie).safe is False
    assert check_dish_safety("jain", [], kathi_roll).safe is False

    # veg
    assert check_dish_safety("veg", [], veg_only).safe is True
    assert check_dish_safety("veg", [], brownie).safe is False
    assert check_dish_safety("veg", [], kathi_roll).safe is False

    # eggetarian
    assert check_dish_safety("eggetarian", [], veg_only).safe is True
    assert check_dish_safety("eggetarian", [], brownie).safe is True
    assert check_dish_safety("eggetarian", [], kathi_roll).safe is False
    assert check_dish_safety("eggetarian", [], prawn).safe is False
    # eggetarian with egg allergy still blocks brownie
    assert check_dish_safety("eggetarian", ["egg"], brownie).safe is False

    # nonveg with allergens
    assert check_dish_safety("nonveg", [], kathi_roll).safe is True
    assert check_dish_safety("nonveg", ["egg"], kathi_roll).safe is False
    assert check_dish_safety("nonveg", ["shellfish"], prawn).safe is False


def test_fail_closed_on_missing_or_unclear_safety_data() -> None:
    good = _dish(veg_type="veg", jain_friendly=True, allergens=[])

    # Missing dish metadata
    assert check_dish_safety("veg", [], _dish(veg_type=None)).safe is False
    assert check_dish_safety("veg", [], _dish(veg_type="mystery")).safe is False
    bad_allergens = SimpleNamespace(
        id="D1", name="Bad", veg_type="veg", jain_friendly=True, allergens=None
    )
    assert check_dish_safety("veg", [], bad_allergens).safe is False
    malformed_allergens = SimpleNamespace(
        id="D2", name="Bad2", veg_type="veg", jain_friendly=True, allergens=["dairy", 123]
    )
    assert check_dish_safety("veg", [], malformed_allergens).safe is False
    assert check_dish_safety("jain", [], _dish(veg_type="veg", jain_friendly=None)).safe is False

    # Missing/invalid user profile metadata
    assert check_dish_safety(None, [], good).safe is False
    assert check_dish_safety("vegan", [], good).safe is False
    assert check_dish_safety("veg", None, good).safe is False

    # Missing/unclear restaurant open status
    assert check_restaurant_open(None).safe is False
    assert check_restaurant_open(SimpleNamespace(name="X", is_open=None)).safe is False
    assert check_restaurant_open(SimpleNamespace(name="X", is_open=False)).safe is False
    assert check_restaurant_open(SimpleNamespace(name="X", is_open=True)).safe is True


def test_high_value_boundary_and_cart_hash_sensitivity() -> None:
    assert requires_high_value_confirmation(2000) is False
    assert requires_high_value_confirmation(2001) is True

    base = compute_cart_hash(
        user_id="u1",
        restaurant_id="R001",
        delivery_address="MG Road",
        items=[("D0001", 2, 100), ("D0002", 1, 50)],
    )
    # Order of items list should not change hash
    reordered = compute_cart_hash(
        user_id="u1",
        restaurant_id="R001",
        delivery_address="MG Road",
        items=[("D0002", 1, 50), ("D0001", 2, 100)],
    )
    assert base == reordered

    # Any mutation changes hash
    assert base != compute_cart_hash(
        user_id="u1", restaurant_id="R001", delivery_address="MG Road",
        items=[("D0001", 3, 100), ("D0002", 1, 50)],
    )
    assert base != compute_cart_hash(
        user_id="u1", restaurant_id="R001", delivery_address="MG Road",
        items=[("D0001", 2, 101), ("D0002", 1, 50)],
    )
    assert base != compute_cart_hash(
        user_id="u1", restaurant_id="R002", delivery_address="MG Road",
        items=[("D0001", 2, 100), ("D0002", 1, 50)],
    )
    assert base != compute_cart_hash(
        user_id="u1", restaurant_id="R001", delivery_address="Indiranagar",
        items=[("D0001", 2, 100), ("D0002", 1, 50)],
    )


def test_order_lifecycle_stages_derived_from_timestamps() -> None:
    t0 = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
    order = SimpleNamespace(
        placed_at=t0,
        cancelled_at=None,
        prep_minutes=15,
        eta_minutes=25,
    )
    assert derive_order_status(order, now=t0 + timedelta(seconds=10)) == "PLACED"
    assert derive_order_status(order, now=t0 + timedelta(seconds=90)) == "ACCEPTED"
    assert derive_order_status(order, now=t0 + timedelta(minutes=5)) == "PREPARING"
    assert derive_order_status(order, now=t0 + timedelta(minutes=18)) == "OUT_FOR_DELIVERY"
    assert derive_order_status(order, now=t0 + timedelta(minutes=30)) == "DELIVERED"

    cancelled = SimpleNamespace(
        placed_at=t0,
        cancelled_at=t0 + timedelta(minutes=1),
        prep_minutes=15,
        eta_minutes=25,
    )
    assert derive_order_status(cancelled, now=t0 + timedelta(minutes=40)) == "CANCELLED"


def test_haversine_distance_reasonable() -> None:
    assert haversine_km(12.97, 77.59, 12.97, 77.59) == 0.0
    # ~10 km across Bengaluru
    dist = haversine_km(12.90, 77.55, 12.99, 77.59)
    assert 9.0 < dist < 12.0
