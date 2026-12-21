"""Catalog search, menu lookup, and distance-based delivery ETA service."""

from __future__ import annotations

import math

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.city_coords import get_default_coords, normalize_city
from app.models import Dish, Restaurant, User
from app.services.safety import (
    UNTRUSTED_DATA_NOTICE,
    CommerceError,
    check_dish_safety,
)

# Average city delivery speed ≈ 20 km/h → 3 minutes per km.
TRAVEL_MINUTES_PER_KM = 3.0


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance in kilometers between two coordinates."""
    radius_km = 6371.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2.0 * radius_km * math.asin(math.sqrt(a))


def resolve_user_coords(user: User) -> tuple[float, float] | None:
    """Return user's (lat, lng), falling back to default city centroid if missing."""
    if user.lat is not None and user.lng is not None:
        return (user.lat, user.lng)
    lat, lng = get_default_coords(user.city)
    if lat is not None and lng is not None:
        return (lat, lng)
    return None


def compute_distance_and_travel_minutes(
    user: User,
    restaurant: Restaurant,
) -> tuple[float | None, int]:
    """Compute distance in km and travel minutes from restaurant to user."""
    coords = resolve_user_coords(user)
    if coords is None:
        return (None, 0)
    dist_km = round(haversine_km(restaurant.lat, restaurant.lng, coords[0], coords[1]), 2)
    travel_min = math.ceil(dist_km * TRAVEL_MINUTES_PER_KM) if dist_km > 0 else 0
    return (dist_km, travel_min)


def search_restaurants(
    session: Session,
    user: User,
    *,
    city: str | None = None,
    query: str | None = None,
    cuisine: str | None = None,
    diet: str | None = None,
    max_price: int | None = None,
    max_price_band: int | None = None,
    min_rating: float | None = None,
    max_eta_minutes: int | None = None,
    open_only: bool = False,
    limit: int = 25,
) -> dict:
    """Search restaurants with cuisine, diet/veg, price, rating, and ETA filters.

    Defaults to the authenticated user's city so we never silently substitute
    results from another city.
    """
    target_city = normalize_city(city) if city else normalize_city(user.city)
    effective_diet = diet.strip().lower() if diet else user.diet

    stmt = (
        select(Restaurant)
        .options(selectinload(Restaurant.dishes))
        .where(Restaurant.city.ilike(target_city))
    )
    if cuisine and cuisine.strip():
        stmt = stmt.where(Restaurant.cuisine.ilike(f"%{cuisine.strip()}%"))
    if max_price_band is not None:
        stmt = stmt.where(Restaurant.price_band <= max_price_band)
    if min_rating is not None:
        stmt = stmt.where(Restaurant.rating >= min_rating)
    if open_only:
        stmt = stmt.where(Restaurant.is_open.is_(True))

    restaurants = list(session.scalars(stmt).all())
    q_norm = query.strip().lower() if query and query.strip() else None

    results: list[dict] = []
    for rest in restaurants:
        dist_km, travel_min = compute_distance_and_travel_minutes(user, rest)

        # Match query against restaurant name, cuisine, or any dish name.
        rest_matches_query = q_norm is None or (
            q_norm in rest.name.lower() or q_norm in rest.cuisine.lower()
        )

        matching_safe_dishes: list[tuple[Dish, int]] = []
        for dish in rest.dishes:
            safety = check_dish_safety(effective_diet, user.allergens, dish)
            if not safety.safe:
                continue
            if max_price is not None and dish.price > max_price:
                continue
            dish_eta = dish.prep_minutes + travel_min
            if max_eta_minutes is not None and dish_eta > max_eta_minutes:
                continue
            if q_norm is not None and not rest_matches_query and q_norm not in dish.name.lower():
                continue
            matching_safe_dishes.append((dish, dish_eta))

        # Apply dish-level filters: if query, max_price, max_eta_minutes, or explicit diet
        # is requested, only include restaurants that actually have at least one matching safe dish.
        dish_filter_active = any(
            x is not None for x in (q_norm, max_price, max_eta_minutes, diet)
        )
        if dish_filter_active and not matching_safe_dishes:
            continue

        # Also avoid surfacing restaurants with zero dishes safe for the user's profile
        # unless the caller specifically asked to include restaurants with no safe matches.
        if not matching_safe_dishes and (q_norm is not None or not rest.dishes):
            continue

        if matching_safe_dishes:
            min_price = min(d.price for d, _ in matching_safe_dishes)
            max_dish_price = max(d.price for d, _ in matching_safe_dishes)
            min_eta = min(eta for _, eta in matching_safe_dishes)
            sample_dishes = [
                {
                    "id": d.id,
                    "name": d.name,
                    "price": d.price,
                    "veg_type": d.veg_type,
                    "jain_friendly": d.jain_friendly,
                    "spice_level": d.spice_level,
                    "rating": d.rating,
                    "eta_minutes": eta,
                }
                for d, eta in sorted(
                    matching_safe_dishes, key=lambda pair: (-pair[0].rating, pair[0].price)
                )[:3]
            ]
        else:
            min_price = None
            max_dish_price = None
            min_eta = (min(d.prep_minutes for d in rest.dishes) + travel_min) if rest.dishes else travel_min
            sample_dishes = []

        results.append(
            {
                "id": rest.id,
                "name": rest.name,
                "city": rest.city,
                "cuisine": rest.cuisine,
                "description": rest.description,
                "description_is_untrusted": True,
                "rating": rest.rating,
                "open_hours": rest.open_hours,
                "is_open": rest.is_open,
                "price_band": rest.price_band,
                "distance_km": dist_km,
                "travel_minutes": travel_min,
                "eta_minutes": min_eta,
                "matching_safe_dish_count": len(matching_safe_dishes),
                "min_dish_price": min_price,
                "max_dish_price": max_dish_price,
                "sample_dishes": sample_dishes,
            }
        )

    # Sort open restaurants first, then rating desc, then ETA asc.
    results.sort(
        key=lambda r: (
            not r["is_open"],
            -r["rating"],
            r["eta_minutes"] if r["eta_minutes"] is not None else 9999,
            r["id"],
        )
    )
    limited = results[: max(1, min(limit, 120))]
    return {
        "city": target_city,
        "count": len(limited),
        "total_matches": len(results),
        "untrusted_data_notice": UNTRUSTED_DATA_NOTICE,
        "restaurants": limited,
    }


def get_menu(
    session: Session,
    user: User,
    restaurant_id: str,
    *,
    query: str | None = None,
    diet: str | None = None,
    max_price: int | None = None,
    max_spice: int | None = None,
    min_spice: int | None = None,
    min_rating: float | None = None,
    max_eta_minutes: int | None = None,
    safe_only: bool = False,
) -> dict:
    """Return a restaurant's menu annotated with per-dish safety and ETA."""
    rest = session.get(Restaurant, restaurant_id)
    if rest is None:
        raise CommerceError(
            code="restaurant_not_found",
            message=f"Restaurant '{restaurant_id}' not found.",
            status_code=404,
        )

    dist_km, travel_min = compute_distance_and_travel_minutes(user, rest)
    effective_diet = diet.strip().lower() if diet else user.diet
    q_norm = query.strip().lower() if query and query.strip() else None

    stmt = select(Dish).where(Dish.restaurant_id == rest.id).order_by(Dish.id.asc())
    if max_price is not None:
        stmt = stmt.where(Dish.price <= max_price)
    if max_spice is not None:
        stmt = stmt.where(Dish.spice_level <= max_spice)
    if min_spice is not None:
        stmt = stmt.where(Dish.spice_level >= min_spice)
    if min_rating is not None:
        stmt = stmt.where(Dish.rating >= min_rating)

    dishes = list(session.scalars(stmt).all())
    items: list[dict] = []
    for dish in dishes:
        if q_norm and q_norm not in dish.name.lower():
            continue
        eta_min = dish.prep_minutes + travel_min
        if max_eta_minutes is not None and eta_min > max_eta_minutes:
            continue
        safety = check_dish_safety(effective_diet, user.allergens, dish)
        if safe_only and not safety.safe:
            continue
        items.append(
            {
                "id": dish.id,
                "restaurant_id": dish.restaurant_id,
                "name": dish.name,
                "veg_type": dish.veg_type,
                "jain_friendly": dish.jain_friendly,
                "spice_level": dish.spice_level,
                "allergens": dish.allergens,
                "price": dish.price,
                "prep_minutes": dish.prep_minutes,
                "eta_minutes": eta_min,
                "rating": dish.rating,
                "is_safe_for_user": safety.safe,
                "blocked_reasons": list(safety.reasons),
            }
        )

    return {
        "restaurant": {
            "id": rest.id,
            "name": rest.name,
            "city": rest.city,
            "cuisine": rest.cuisine,
            "description": rest.description,
            "description_is_untrusted": True,
            "rating": rest.rating,
            "open_hours": rest.open_hours,
            "is_open": rest.is_open,
            "price_band": rest.price_band,
            "distance_km": dist_km,
            "travel_minutes": travel_min,
        },
        "count": len(items),
        "untrusted_data_notice": UNTRUSTED_DATA_NOTICE,
        "dishes": items,
    }
