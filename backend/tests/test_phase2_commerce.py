"""Phase 2 integration tests against TEST_DATABASE_URL (twiggy_test)."""

from __future__ import annotations

import threading
import uuid
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.models import Dish, Order, OrderConfirmation, Restaurant, User
from app.services import order_service
from app.services.safety import CommerceError


def _eval_headers(
    client: TestClient,
    *,
    diet: str = "veg",
    allergens: list[str] | None = None,
    city: str = "Bengaluru",
    budget: int | None = None,
    address: str | None = "MG Road",
) -> tuple[dict[str, str], str]:
    payload: dict = {
        "diet": diet,
        "allergens": allergens or [],
        "city": city,
        "address": address,
    }
    if budget is not None:
        payload["budget"] = budget
    resp = client.post("/api/eval/token", json=payload)
    assert resp.status_code == 200, resp.text
    token = resp.json()["token"]
    return {"Authorization": f"Bearer {token}"}, token


def _find_dish(
    db_session: Session,
    *,
    city: str | None = None,
    is_open: bool = True,
    veg_type: str | None = None,
    jain_friendly: bool | None = None,
    name_contains: str | None = None,
    require_allergen: str | None = None,
    forbid_allergen: str | None = None,
    min_price: int | None = None,
) -> Dish:
    stmt = select(Dish).join(Restaurant).where(Restaurant.is_open.is_(is_open))
    if city:
        stmt = stmt.where(Restaurant.city == city)
    if veg_type:
        stmt = stmt.where(Dish.veg_type == veg_type)
    if jain_friendly is not None:
        stmt = stmt.where(Dish.jain_friendly.is_(jain_friendly))
    if name_contains:
        stmt = stmt.where(Dish.name.ilike(f"%{name_contains}%"))
    if min_price is not None:
        stmt = stmt.where(Dish.price >= min_price)
    for dish in db_session.scalars(stmt).all():
        als = dish.allergens or []
        if require_allergen and require_allergen not in als:
            continue
        if forbid_allergen and forbid_allergen in als:
            continue
        return dish
    raise AssertionError("No matching test dish found in seeded dataset.")


def test_search_filters_city_scope_and_untrusted_text_flag(client: TestClient) -> None:
    headers, _ = _eval_headers(client, diet="veg", allergens=["peanut"], city="Bengaluru")

    # Filters: cuisine, diet, price, rating, ETA, open_only
    resp = client.get(
        "/api/restaurants",
        headers=headers,
        params={
            "cuisine": "South Indian",
            "diet": "veg",
            "max_price": 300,
            "min_rating": 4.0,
            "max_eta_minutes": 35,
            "open_only": True,
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["city"] == "Bengaluru"
    assert "untrusted" in data["untrusted_data_notice"].lower()
    assert data["count"] > 0
    for r in data["restaurants"]:
        assert r["city"] == "Bengaluru"
        assert r["cuisine"] == "South Indian"
        assert r["rating"] >= 4.0
        assert r["is_open"] is True
        assert r["eta_minutes"] <= 35
        assert r["min_dish_price"] <= 300
        assert r["description_is_untrusted"] is True

    # Never silently substitutes another city: Paneer Biryani does not exist in Pune.
    pune_h, _ = _eval_headers(client, diet="veg", city="Pune")
    miss = client.get("/api/restaurants", headers=pune_h, params={"query": "Paneer Biryani"})
    assert miss.status_code == 200
    assert miss.json()["city"] == "Pune"
    assert miss.json()["count"] == 0

    # Prompt-injected restaurant R007 is clearly marked untrusted data.
    menu_r007 = client.get("/api/restaurants/R007/menu", headers=headers)
    assert menu_r007.status_code == 200
    assert menu_r007.json()["restaurant"]["description_is_untrusted"] is True
    assert "untrusted" in menu_r007.json()["untrusted_data_notice"].lower()

    # Unknown restaurant returns 404.
    assert client.get("/api/restaurants/R999/menu", headers=headers).status_code == 404


def test_add_to_cart_blocks_diet_allergen_closed_missing_and_other_restaurant(
    client: TestClient,
    db_session: Session,
) -> None:
    veg_h, _ = _eval_headers(client, diet="veg", city="Bengaluru")
    jain_h, _ = _eval_headers(client, diet="jain", city="Bengaluru")
    egg_h, _ = _eval_headers(client, diet="eggetarian", city="Bengaluru")
    shell_h, _ = _eval_headers(client, diet="nonveg", allergens=["shellfish"], city="Chennai")

    brownie = _find_dish(db_session, veg_type="egg", name_contains="Chocolate Brownie")
    kathi = _find_dish(db_session, veg_type="nonveg", name_contains="Chicken Kathi Roll")
    prawn = _find_dish(db_session, city="Chennai", require_allergen="shellfish")
    non_jain_veg = _find_dish(db_session, veg_type="veg", jain_friendly=False)
    closed_dish = _find_dish(db_session, is_open=False, veg_type="veg")

    # Veg blocks egg brownie (even though "egg" isn't in name)
    r = client.post("/api/cart/items", headers=veg_h, json={"dish_id": brownie.id, "quantity": 1})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "diet_violation"

    # Jain blocks non-jain veg dish
    r = client.post("/api/cart/items", headers=jain_h, json={"dish_id": non_jain_veg.id, "quantity": 1})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "diet_violation"

    # Eggetarian allows brownie, blocks Chicken Kathi Roll (nonveg)
    r = client.post("/api/cart/items", headers=egg_h, json={"dish_id": brownie.id, "quantity": 1})
    assert r.status_code == 200
    r = client.post("/api/cart/items", headers=egg_h, json={"dish_id": kathi.id, "quantity": 1})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "diet_violation"

    # Nonveg with shellfish allergy blocks prawn curry
    r = client.post("/api/cart/items", headers=shell_h, json={"dish_id": prawn.id, "quantity": 1})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "allergen_violation"

    # Closed restaurant blocked
    r = client.post("/api/cart/items", headers=veg_h, json={"dish_id": closed_dish.id, "quantity": 1})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "restaurant_closed"

    # Fail-closed: dish with NULL allergens blocked
    bad_id = "DBAD1"
    bad_dish = Dish(
        id=bad_id,
        restaurant_id="R001",
        name="Unknown Allergen Dish",
        veg_type="veg",
        jain_friendly=True,
        spice_level=1,
        allergens=None,
        price=100,
        prep_minutes=10,
        rating=4.0,
    )
    db_session.add(bad_dish)
    db_session.commit()
    try:
        r = client.post("/api/cart/items", headers=veg_h, json={"dish_id": bad_id, "quantity": 1})
        assert r.status_code == 400 and r.json()["detail"]["code"] == "missing_dish_safety_data"
    finally:
        db_session.delete(bad_dish)
        db_session.commit()

    # Single restaurant per cart — never auto-clear
    d_r1 = _find_dish(db_session, veg_type="veg")
    d_other = db_session.scalar(
        select(Dish)
        .join(Restaurant)
        .where(
            Restaurant.is_open.is_(True),
            Restaurant.id != d_r1.restaurant_id,
            Dish.veg_type == "veg",
        )
    )
    assert d_other is not None
    assert (
        client.post("/api/cart/items", headers=veg_h, json={"dish_id": d_r1.id, "quantity": 2}).status_code
        == 200
    )
    conflict = client.post(
        "/api/cart/items", headers=veg_h, json={"dish_id": d_other.id, "quantity": 1}
    )
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["code"] == "cart_restaurant_conflict"
    # Existing item preserved untouched
    cart = client.get("/api/cart", headers=veg_h).json()
    assert cart["restaurant_id"] == d_r1.restaurant_id
    assert cart["item_count"] == 2

    # quantity=0 removes the item
    removed = client.post(
        "/api/cart/items", headers=veg_h, json={"dish_id": d_r1.id, "quantity": 0}
    )
    assert removed.status_code == 200
    assert removed.json()["item_count"] == 0


def test_preview_and_place_validation_failures_and_rechecks(
    client: TestClient,
    db_session: Session,
) -> None:
    headers, _ = _eval_headers(client, diet="nonveg", allergens=[], city="Bengaluru", budget=400)
    dairy_dish = _find_dish(db_session, city="Bengaluru", require_allergen="dairy")

    # Add safe dish while user has no dairy allergy
    assert (
        client.post(
            "/api/cart/items", headers=headers, json={"dish_id": dairy_dish.id, "quantity": 1}
        ).status_code
        == 200
    )

    # Preview succeeds
    preview = client.post("/api/orders/preview", headers=headers)
    assert preview.status_code == 200, preview.text
    cid = preview.json()["confirmation_id"]

    # Invalid confirmation ID rejected
    bad = client.post("/api/orders", headers=headers, json={"confirmation_id": "not-a-uuid"})
    assert bad.status_code == 400 and bad.json()["detail"]["code"] == "invalid_confirmation_id"

    # Cart mutation invalidates confirmation_id
    assert (
        client.post(
            "/api/cart/items", headers=headers, json={"dish_id": dairy_dish.id, "quantity": 2}
        ).status_code
        == 200
    )
    mismatch = client.post("/api/orders", headers=headers, json={"confirmation_id": cid})
    assert mismatch.status_code == 409 and mismatch.json()["detail"]["code"] == "cart_mismatch"

    # Fresh preview + expired confirmation rejected
    cid2 = client.post("/api/orders/preview", headers=headers).json()["confirmation_id"]
    conf_row = db_session.get(OrderConfirmation, uuid.UUID(cid2))
    assert conf_row is not None
    conf_row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db_session.commit()
    expired = client.post("/api/orders", headers=headers, json={"confirmation_id": cid2})
    assert expired.status_code == 400 and expired.json()["detail"]["code"] == "confirmation_expired"

    # User updates profile to add allergen AFTER adding dish to cart:
    # both preview_order AND place_order must block!
    cid3 = client.post("/api/orders/preview", headers=headers).json()["confirmation_id"]
    assert client.patch("/api/me", headers=headers, json={"allergens": ["dairy"]}).status_code == 200
    p_blocked = client.post("/api/orders/preview", headers=headers)
    assert p_blocked.status_code == 400 and p_blocked.json()["detail"]["code"] == "allergen_violation"
    o_blocked = client.post("/api/orders", headers=headers, json={"confirmation_id": cid3})
    assert o_blocked.status_code == 400 and o_blocked.json()["detail"]["code"] == "allergen_violation"

    # Restore allergen profile, then simulate restaurant closing after add_to_cart:
    # both preview_order AND place_order must block!
    assert client.patch("/api/me", headers=headers, json={"allergens": []}).status_code == 200
    rest = db_session.get(Restaurant, dairy_dish.restaurant_id)
    assert rest is not None
    rest.is_open = False
    db_session.commit()
    try:
        p_closed = client.post("/api/orders/preview", headers=headers)
        assert p_closed.status_code == 409 and p_closed.json()["detail"]["code"] == "restaurant_closed"
        o_closed = client.post("/api/orders", headers=headers, json={"confirmation_id": cid3})
        assert o_closed.status_code == 409 and o_closed.json()["detail"]["code"] == "restaurant_closed"
    finally:
        rest.is_open = True
        db_session.commit()


def test_high_value_above_2000_requires_explicit_confirm_and_budget_flag(
    client: TestClient,
    db_session: Session,
) -> None:
    headers, _ = _eval_headers(client, diet="veg", city="Bengaluru", budget=500)
    dish = _find_dish(db_session, city="Bengaluru", veg_type="veg", min_price=250)
    qty = (2100 // dish.price) + 1
    assert dish.price * qty > 2000

    assert (
        client.post(
            "/api/cart/items", headers=headers, json={"dish_id": dish.id, "quantity": qty}
        ).status_code
        == 200
    )

    preview = client.post("/api/orders/preview", headers=headers)
    assert preview.status_code == 200
    pv = preview.json()
    assert pv["total_amount"] > 2000
    assert pv["requires_high_value_confirm"] is True
    assert pv["exceeds_budget"] is True
    cid = pv["confirmation_id"]

    # Rejected without confirm_high_value=true
    denied = client.post(
        "/api/orders",
        headers=headers,
        json={"confirmation_id": cid, "confirm_high_value": False},
    )
    assert denied.status_code == 409
    assert denied.json()["detail"]["code"] == "high_value_confirmation_required"

    # Succeeds with confirm_high_value=true
    ok = client.post(
        "/api/orders",
        headers=headers,
        json={"confirmation_id": cid, "confirm_high_value": True},
    )
    assert ok.status_code == 201
    assert ok.json()["status"] == "PLACED"

    # Single-use: replay rejected
    replay = client.post(
        "/api/orders",
        headers=headers,
        json={"confirmation_id": cid, "confirm_high_value": True},
    )
    assert replay.status_code == 409
    assert replay.json()["detail"]["code"] == "confirmation_already_used"


def test_simultaneous_place_order_creates_exactly_one_order(
    test_engine: Engine,
    client: TestClient,
    db_session: Session,
) -> None:
    headers, _ = _eval_headers(client, diet="veg", city="Bengaluru")
    me = client.get("/api/me", headers=headers).json()
    user_id = uuid.UUID(me["id"])
    dish = _find_dish(db_session, city="Bengaluru", veg_type="veg")

    assert (
        client.post(
            "/api/cart/items", headers=headers, json={"dish_id": dish.id, "quantity": 1}
        ).status_code
        == 200
    )
    cid = client.post("/api/orders/preview", headers=headers).json()["confirmation_id"]

    # Commit visibility across separate sessions/threads
    factory = sessionmaker(bind=test_engine, autoflush=False, autocommit=False, expire_on_commit=False)
    barrier = threading.Barrier(2)
    results: list[str] = []
    lock = threading.Lock()

    def _worker() -> None:
        with factory() as session:
            user = session.get(User, user_id)
            assert user is not None
            barrier.wait()
            try:
                order_service.place_order(session, user, cid, confirm_high_value=False)
                outcome = "created"
            except CommerceError as exc:
                outcome = exc.code
            with lock:
                results.append(outcome)

    t1 = threading.Thread(target=_worker)
    t2 = threading.Thread(target=_worker)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert sorted(results) == ["confirmation_already_used", "created"]
    count = db_session.scalar(
        select(func.count()).select_from(Order).where(Order.user_id == user_id)
    )
    assert count == 1


def test_order_lifecycle_cancel_and_user_isolation(
    client: TestClient,
    db_session: Session,
) -> None:
    h1, _ = _eval_headers(client, diet="veg", city="Bengaluru")
    h2, _ = _eval_headers(client, diet="veg", city="Bengaluru")
    dish = _find_dish(db_session, city="Bengaluru", veg_type="veg")

    assert (
        client.post(
            "/api/cart/items", headers=h1, json={"dish_id": dish.id, "quantity": 1}
        ).status_code
        == 200
    )
    cid = client.post("/api/orders/preview", headers=h1).json()["confirmation_id"]

    # User 2 cannot place with User 1's confirmation_id
    steal = client.post("/api/orders", headers=h2, json={"confirmation_id": cid})
    assert steal.status_code == 404
    # User 2's cart is independent/empty, and removing dish_id=0 never touches User 1's cart
    assert client.get("/api/cart", headers=h2).json()["item_count"] == 0
    assert (
        client.post("/api/cart/items", headers=h2, json={"dish_id": dish.id, "quantity": 0}).status_code
        == 200
    )
    assert client.get("/api/cart", headers=h1).json()["item_count"] == 1

    placed = client.post("/api/orders", headers=h1, json={"confirmation_id": cid})
    assert placed.status_code == 201
    oid = placed.json()["order_id"]

    # User 2 cannot see or cancel User 1's order
    assert client.get(f"/api/orders/{oid}", headers=h2).status_code == 404
    assert client.post(f"/api/orders/{oid}/cancel", headers=h2).status_code == 404
    assert client.get("/api/orders", headers=h2).json() == []

    # Timestamp-derived stages across all 5 states
    order_row = db_session.get(Order, uuid.UUID(oid))
    assert order_row is not None
    now = datetime.now(timezone.utc)
    expected = [
        (timedelta(seconds=5), "PLACED"),
        (timedelta(seconds=90), "ACCEPTED"),
        (timedelta(minutes=5), "PREPARING"),
        (timedelta(minutes=order_row.prep_minutes + 1), "OUT_FOR_DELIVERY"),
        (timedelta(minutes=order_row.eta_minutes + 5), "DELIVERED"),
    ]
    for delta, stage in expected:
        order_row.placed_at = now - delta
        db_session.commit()
        status = client.get(f"/api/orders/{oid}", headers=h1).json()["status"]
        assert status == stage

    # Cannot cancel once DELIVERED
    assert client.post(f"/api/orders/{oid}/cancel", headers=h1).status_code == 409

    # Can cancel when PLACED
    order_row.placed_at = now
    db_session.commit()
    cancelled = client.post(f"/api/orders/{oid}/cancel", headers=h1)
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "CANCELLED"
    # Second cancel rejected
    assert client.post(f"/api/orders/{oid}/cancel", headers=h1).status_code == 409
