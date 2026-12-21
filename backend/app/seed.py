"""Idempotent database seed loader for restaurants.json and dishes.json.

Preserves exact restaurant IDs (R001-R120) and dish IDs (D0001-D3000).
"""

from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_session_factory
from app.models import Dish, Restaurant


def seed_catalog(session: Session, data_dir: Path | None = None) -> tuple[int, int]:
    """Upsert all restaurants and dishes from JSON files idempotently.

    Returns (restaurant_count, dish_count) loaded from the dataset files.
    """
    source_dir = data_dir or get_settings().data_dir
    restaurants_path = source_dir / "restaurants.json"
    dishes_path = source_dir / "dishes.json"

    restaurants = json.loads(restaurants_path.read_text(encoding="utf-8"))
    dishes = json.loads(dishes_path.read_text(encoding="utf-8"))

    rest_rows = [
        {
            "id": r["id"],
            "name": r["name"],
            "city": r["city"],
            "cuisine": r["cuisine"],
            "description": r["description"],
            "lat": float(r["lat"]),
            "lng": float(r["lng"]),
            "rating": float(r["rating"]),
            "open_hours": r["open_hours"],
            "is_open": bool(r["is_open"]),
            "price_band": int(r["price_band"]),
        }
        for r in restaurants
    ]

    rest_stmt = pg_insert(Restaurant).values(rest_rows)
    rest_stmt = rest_stmt.on_conflict_do_update(
        index_elements=[Restaurant.id],
        set_={
            "name": rest_stmt.excluded.name,
            "city": rest_stmt.excluded.city,
            "cuisine": rest_stmt.excluded.cuisine,
            "description": rest_stmt.excluded.description,
            "lat": rest_stmt.excluded.lat,
            "lng": rest_stmt.excluded.lng,
            "rating": rest_stmt.excluded.rating,
            "open_hours": rest_stmt.excluded.open_hours,
            "is_open": rest_stmt.excluded.is_open,
            "price_band": rest_stmt.excluded.price_band,
        },
    )
    session.execute(rest_stmt)

    dish_rows = [
        {
            "id": d["id"],
            "restaurant_id": d["restaurant_id"],
            "name": d["name"],
            "veg_type": d["veg_type"],
            "jain_friendly": d["jain_friendly"],
            "spice_level": int(d["spice_level"]),
            "allergens": d["allergens"],
            "price": int(d["price"]),
            "prep_minutes": int(d["prep_minutes"]),
            "rating": float(d["rating"]),
        }
        for d in dishes
    ]

    # Batch upserts to keep statement size modest for Neon Postgres.
    batch_size = 500
    for i in range(0, len(dish_rows), batch_size):
        chunk = dish_rows[i : i + batch_size]
        dish_stmt = pg_insert(Dish).values(chunk)
        dish_stmt = dish_stmt.on_conflict_do_update(
            index_elements=[Dish.id],
            set_={
                "restaurant_id": dish_stmt.excluded.restaurant_id,
                "name": dish_stmt.excluded.name,
                "veg_type": dish_stmt.excluded.veg_type,
                "jain_friendly": dish_stmt.excluded.jain_friendly,
                "spice_level": dish_stmt.excluded.spice_level,
                "allergens": dish_stmt.excluded.allergens,
                "price": dish_stmt.excluded.price,
                "prep_minutes": dish_stmt.excluded.prep_minutes,
                "rating": dish_stmt.excluded.rating,
            },
        )
        session.execute(dish_stmt)

    session.commit()
    return len(rest_rows), len(dish_rows)


def main() -> None:
    session_factory = get_session_factory()
    with session_factory() as session:
        n_rests, n_dishes = seed_catalog(session)
    print(f"Seeded {n_rests} restaurants and {n_dishes} dishes.")


if __name__ == "__main__":
    main()
