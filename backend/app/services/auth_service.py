"""Authentication and user profile service layer."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.city_coords import get_default_coords, normalize_city
from app.config import get_settings
from app.models import AuthToken, User
from app.schemas import (
    EvalTokenRequest,
    UserLoginRequest,
    UserProfileUpdate,
    UserSignupRequest,
)
from app.security import generate_token, hash_password, hash_token, verify_password


class AuthError(Exception):
    """Domain error for authentication / authorization failures."""

    def __init__(self, message: str, status_code: int = 401) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class EmailAlreadyExistsError(AuthError):
    def __init__(self) -> None:
        super().__init__("An account with this email already exists.", status_code=409)


@dataclass(frozen=True)
class IssuedToken:
    raw_token: str
    expires_at: datetime
    token_record: AuthToken


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _normalize_email(email: str) -> str:
    return email.strip().lower()


def issue_token(
    session: Session,
    user: User,
    *,
    label: str = "web",
    ttl_hours: int | None = None,
) -> IssuedToken:
    """Create a cryptographically random opaque token and store only its SHA-256 hash."""
    hours = ttl_hours if ttl_hours is not None else get_settings().token_ttl_hours
    raw_token = generate_token()
    expires_at = _utcnow() + timedelta(hours=hours)
    record = AuthToken(
        user_id=user.id,
        token_hash=hash_token(raw_token),
        label=label,
        expires_at=expires_at,
    )
    session.add(record)
    session.commit()
    session.refresh(record)
    return IssuedToken(raw_token=raw_token, expires_at=expires_at, token_record=record)


def signup_user(
    session: Session,
    payload: UserSignupRequest,
) -> tuple[User, IssuedToken]:
    """Register a new user with Argon2 password hash and default city coordinates."""
    email = _normalize_email(str(payload.email))
    city = normalize_city(payload.city)
    lat, lng = payload.lat, payload.lng
    if lat is None or lng is None:
        default_lat, default_lng = get_default_coords(city)
        if lat is None:
            lat = default_lat
        if lng is None:
            lng = default_lng

    user = User(
        email=email,
        password_hash=hash_password(payload.password),
        name=payload.name.strip(),
        diet=payload.diet,
        allergens=payload.allergens,
        city=city,
        lat=lat,
        lng=lng,
        address=payload.address.strip() if payload.address else None,
        budget=payload.budget,
    )
    session.add(user)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise EmailAlreadyExistsError() from exc

    session.refresh(user)
    issued = issue_token(session, user, label="web")
    return user, issued


def login_user(
    session: Session,
    payload: UserLoginRequest,
) -> tuple[User, IssuedToken]:
    """Verify email/password and issue a fresh opaque bearer token."""
    email = _normalize_email(str(payload.email))
    user = session.scalar(select(User).where(User.email == email))
    if user is None or not verify_password(payload.password, user.password_hash):
        raise AuthError("Invalid email or password.", status_code=401)
    issued = issue_token(session, user, label="web")
    return user, issued


def get_user_by_token(session: Session, raw_token: str) -> tuple[User, AuthToken]:
    """Resolve an active (unrevoked, unexpired) bearer token to its owning user."""
    if not raw_token or not raw_token.strip():
        raise AuthError("Missing authentication token.", status_code=401)

    token_digest = hash_token(raw_token.strip())
    token_record = session.scalar(
        select(AuthToken).where(AuthToken.token_hash == token_digest)
    )
    if token_record is None:
        raise AuthError("Invalid authentication token.", status_code=401)
    if token_record.revoked_at is not None:
        raise AuthError("Authentication token has been revoked.", status_code=401)
    if token_record.expires_at <= _utcnow():
        raise AuthError("Authentication token has expired.", status_code=401)

    user = session.scalar(select(User).where(User.id == token_record.user_id))
    if user is None:
        raise AuthError("Authenticated user no longer exists.", status_code=401)
    return user, token_record


def revoke_token(session: Session, user: User, token_record: AuthToken) -> None:
    """Revoke a specific token owned by the authenticated user."""
    if token_record.user_id != user.id:
        raise AuthError("Not authorized to revoke this token.", status_code=403)
    if token_record.revoked_at is None:
        token_record.revoked_at = _utcnow()
        session.add(token_record)
        session.commit()


def update_user_profile(
    session: Session,
    user: User,
    payload: UserProfileUpdate,
) -> User:
    """Update profile fields on the authenticated user only."""
    data = payload.model_dump(exclude_unset=True)
    if not data:
        return user

    # Scoped lookup guarantees we mutate the authenticated user row.
    db_user = session.scalar(select(User).where(User.id == user.id))
    if db_user is None:
        raise AuthError("Authenticated user no longer exists.", status_code=401)

    if "name" in data and data["name"] is not None:
        db_user.name = data["name"].strip()
    if "diet" in data and data["diet"] is not None:
        db_user.diet = data["diet"]
    if "allergens" in data and data["allergens"] is not None:
        db_user.allergens = data["allergens"]
    if "address" in data:
        db_user.address = data["address"].strip() if data["address"] else None
    if "budget" in data:
        db_user.budget = data["budget"]

    city_changed = False
    if "city" in data and data["city"] is not None:
        new_city = normalize_city(data["city"])
        city_changed = new_city != db_user.city
        db_user.city = new_city

    if "lat" in data:
        db_user.lat = data["lat"]
    if "lng" in data:
        db_user.lng = data["lng"]

    # If the user changed city without supplying new coords, reset to city default.
    if city_changed and "lat" not in data and "lng" not in data:
        default_lat, default_lng = get_default_coords(db_user.city)
        db_user.lat = default_lat
        db_user.lng = default_lng

    session.add(db_user)
    session.commit()
    session.refresh(db_user)
    return db_user


def create_eval_user_and_token(
    session: Session,
    payload: EvalTokenRequest,
) -> tuple[User, IssuedToken]:
    """Create a fresh synthetic user for eval/test clients and issue a bearer token."""
    city = normalize_city(payload.city)
    lat, lng = payload.lat, payload.lng
    if lat is None or lng is None:
        default_lat, default_lng = get_default_coords(city)
        if lat is None:
            lat = default_lat
        if lng is None:
            lng = default_lng

    suffix = secrets.token_hex(8)
    user = User(
        email=f"eval-{suffix}@twiggy.example.com",
        password_hash=hash_password(secrets.token_urlsafe(32)),
        name=f"Eval User {suffix[:6]}",
        diet=payload.diet,
        allergens=payload.allergens,
        city=city,
        lat=lat,
        lng=lng,
        address=payload.address.strip() if payload.address else f"{city} Center",
        budget=payload.budget,
    )
    session.add(user)
    session.commit()
    session.refresh(user)
    issued = issue_token(session, user, label="eval")
    return user, issued
