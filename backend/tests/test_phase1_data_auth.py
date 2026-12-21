"""Phase 1 tests: Postgres schema, idempotent seeding, password/token hashing, and auth."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.city_coords import DEFAULT_CITY_COORDS
from app.models import AuthToken, Dish, Restaurant, User
from app.security import hash_token
from app.seed import seed_catalog


def test_health(client: TestClient) -> None:
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_seed_preserves_ids_and_counts_and_is_idempotent(db_session: Session) -> None:
    rest_count = db_session.scalar(select(func.count()).select_from(Restaurant))
    dish_count = db_session.scalar(select(func.count()).select_from(Dish))
    assert rest_count == 120
    assert dish_count == 3000

    # Key IDs preserved verbatim.
    r001 = db_session.get(Restaurant, "R001")
    r120 = db_session.get(Restaurant, "R120")
    d0001 = db_session.get(Dish, "D0001")
    d3000 = db_session.get(Dish, "D3000")
    assert r001 is not None and r001.name == "Chaat Hub 1"
    assert r120 is not None
    assert d0001 is not None and d0001.restaurant_id == "R001"
    assert d3000 is not None and d3000.restaurant_id == "R120"

    # Closed restaurant and egg dish counts match dataset inspection.
    closed_count = db_session.scalar(
        select(func.count()).select_from(Restaurant).where(Restaurant.is_open.is_(False))
    )
    egg_veg_type = db_session.scalar(
        select(func.count()).select_from(Dish).where(Dish.veg_type == "egg")
    )
    egg_allergen = db_session.scalar(
        select(func.count())
        .select_from(Dish)
        .where(Dish.allergens.contains(["egg"]))
    )
    assert closed_count == 9
    assert egg_veg_type == 193
    assert egg_allergen == 255

    # Re-running seed must remain idempotent.
    n_r, n_d = seed_catalog(db_session)
    assert (n_r, n_d) == (120, 3000)
    assert db_session.scalar(select(func.count()).select_from(Restaurant)) == 120
    assert db_session.scalar(select(func.count()).select_from(Dish)) == 3000


def test_signup_hashes_password_and_token_and_assigns_city_coords(
    client: TestClient,
    db_session: Session,
) -> None:
    resp = client.post(
        "/api/auth/signup",
        json={
            "email": "Asha@Example.com",
            "password": "StrongPassword!123",
            "name": "Asha",
            "diet": "jain",
            "allergens": ["Peanut", "dairy", "peanut"],
            "city": "bengaluru",
            "address": "MG Road",
            "budget": 400,
        },
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    raw_token = body["access_token"]
    assert body["token_type"] == "bearer"
    assert body["user"]["email"] == "asha@example.com"
    assert body["user"]["diet"] == "jain"
    assert body["user"]["allergens"] == ["peanut", "dairy"]
    assert body["user"]["city"] == "Bengaluru"
    assert (body["user"]["lat"], body["user"]["lng"]) == DEFAULT_CITY_COORDS["Bengaluru"]

    # Password stored as Argon2id hash, never plaintext.
    user = db_session.scalar(select(User).where(User.email == "asha@example.com"))
    assert user is not None
    assert user.password_hash != "StrongPassword!123"
    assert user.password_hash.startswith("$argon2id$")

    # Token stored as SHA-256 hash, never raw token.
    token_row = db_session.scalar(select(AuthToken).where(AuthToken.user_id == user.id))
    assert token_row is not None
    assert token_row.token_hash != raw_token
    assert token_row.token_hash == hash_token(raw_token)


def test_duplicate_email_and_invalid_login_rejected(client: TestClient) -> None:
    payload = {
        "email": "dev@example.com",
        "password": "Password123!",
        "name": "Dev",
        "diet": "eggetarian",
        "city": "Mumbai",
    }
    first = client.post("/api/auth/signup", json=payload)
    assert first.status_code == 201

    dup = client.post("/api/auth/signup", json={**payload, "email": "DEV@example.com"})
    assert dup.status_code == 409

    bad_pw = client.post(
        "/api/auth/login",
        json={"email": "dev@example.com", "password": "wrong-password"},
    )
    assert bad_pw.status_code == 401

    ok = client.post(
        "/api/auth/login",
        json={"email": "dev@example.com", "password": "Password123!"},
    )
    assert ok.status_code == 200
    assert ok.json()["user"]["diet"] == "eggetarian"


def test_invalid_diet_rejected_by_schema(client: TestClient) -> None:
    resp = client.post(
        "/api/auth/signup",
        json={
            "email": "x@example.com",
            "password": "Password123!",
            "name": "X",
            "diet": "vegan",
            "city": "Pune",
        },
    )
    assert resp.status_code == 422


def test_me_update_logout_and_expired_token(client: TestClient, db_session: Session) -> None:
    # Unauthenticated rejected.
    assert client.get("/api/me").status_code == 401
    assert client.get("/api/me", headers={"Authorization": "Bearer bogus"}).status_code == 401

    signup = client.post(
        "/api/auth/signup",
        json={
            "email": "me@example.com",
            "password": "Password123!",
            "name": "Me",
            "diet": "veg",
            "allergens": ["soy"],
            "city": "Delhi",
        },
    )
    token = signup.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    me = client.get("/api/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["city"] == "Delhi"

    # Changing city resets default coords automatically.
    patched = client.patch(
        "/api/me",
        headers=headers,
        json={"city": "Pune", "diet": "nonveg", "allergens": ["shellfish"], "budget": 600},
    )
    assert patched.status_code == 200
    assert patched.json()["city"] == "Pune"
    assert (patched.json()["lat"], patched.json()["lng"]) == DEFAULT_CITY_COORDS["Pune"]
    assert patched.json()["diet"] == "nonveg"
    assert patched.json()["allergens"] == ["shellfish"]
    assert patched.json()["budget"] == 600

    # Expired token rejected.
    token_row = db_session.scalar(
        select(AuthToken).where(AuthToken.token_hash == hash_token(token))
    )
    assert token_row is not None
    token_row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db_session.commit()
    assert client.get("/api/me", headers=headers).status_code == 401

    # Fresh login + logout revokes token.
    login = client.post(
        "/api/auth/login",
        json={"email": "me@example.com", "password": "Password123!"},
    )
    token2 = login.json()["access_token"]
    headers2 = {"Authorization": f"Bearer {token2}"}
    assert client.post("/api/auth/logout", headers=headers2).status_code == 200
    assert client.get("/api/me", headers=headers2).status_code == 401


def test_user_isolation_profile_updates(client: TestClient) -> None:
    u1 = client.post(
        "/api/auth/signup",
        json={
            "email": "u1@example.com",
            "password": "Password123!",
            "name": "User 1",
            "diet": "veg",
            "city": "Chennai",
        },
    ).json()
    u2 = client.post(
        "/api/auth/signup",
        json={
            "email": "u2@example.com",
            "password": "Password123!",
            "name": "User 2",
            "diet": "nonveg",
            "city": "Hyderabad",
        },
    ).json()

    h1 = {"Authorization": f"Bearer {u1['access_token']}"}
    h2 = {"Authorization": f"Bearer {u2['access_token']}"}

    # Update user 1; user 2 must remain unchanged.
    assert client.patch("/api/me", headers=h1, json={"name": "Updated 1"}).status_code == 200
    assert client.get("/api/me", headers=h2).json()["name"] == "User 2"

    # Logging out user 1 must not revoke user 2.
    assert client.post("/api/auth/logout", headers=h1).status_code == 200
    assert client.get("/api/me", headers=h1).status_code == 401
    assert client.get("/api/me", headers=h2).status_code == 200


def test_eval_token_contract_creates_fresh_user_with_coords_and_hashes(
    client: TestClient,
    db_session: Session,
) -> None:
    req = {
        "diet": "jain",
        "allergens": ["Peanut", "gluten"],
        "city": "Bengaluru",
        "budget": 500,
    }
    r1 = client.post("/api/eval/token", json=req)
    assert r1.status_code == 200, r1.text
    b1 = r1.json()
    assert list(b1.keys()) == ["token"]
    tok1 = b1["token"]
    assert isinstance(tok1, str) and len(tok1) >= 32

    # Second call with identical profile creates a distinct fresh user.
    r2 = client.post("/api/eval/token", json=req)
    assert r2.status_code == 200
    tok2 = r2.json()["token"]
    assert tok2 != tok1

    me1 = client.get("/api/me", headers={"Authorization": f"Bearer {tok1}"})
    me2 = client.get("/api/me", headers={"Authorization": f"Bearer {tok2}"})
    assert me1.status_code == 200 and me2.status_code == 200
    u1, u2 = me1.json(), me2.json()
    assert u1["id"] != u2["id"]
    assert u1["email"] != u2["email"]
    assert u1["diet"] == "jain"
    assert u1["allergens"] == ["peanut", "gluten"]
    assert u1["city"] == "Bengaluru"
    assert u1["budget"] == 500
    assert (u1["lat"], u1["lng"]) == DEFAULT_CITY_COORDS["Bengaluru"]

    # Stored token hash is SHA-256 and labeled "eval".
    tok_row = db_session.scalar(
        select(AuthToken).where(AuthToken.token_hash == hash_token(tok1))
    )
    assert tok_row is not None
    assert tok_row.token_hash != tok1
    assert tok_row.label == "eval"

    # All four required diets accepted; unknown diet rejected.
    for diet in ("veg", "jain", "eggetarian", "nonveg"):
        rd = client.post("/api/eval/token", json={"diet": diet, "city": "Mumbai"})
        assert rd.status_code == 200
    assert (
        client.post("/api/eval/token", json={"diet": "keto", "city": "Mumbai"}).status_code == 422
    )
