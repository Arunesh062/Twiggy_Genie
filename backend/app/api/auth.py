"""Auth and user profile REST endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, get_auth_context, get_current_user
from app.db import get_db
from app.models import User
from app.schemas import (
    AuthResponse,
    EvalTokenRequest,
    EvalTokenResponse,
    MessageResponse,
    UserLoginRequest,
    UserProfileUpdate,
    UserResponse,
    UserSignupRequest,
)
from app.services.auth_service import (
    AuthError,
    create_eval_user_and_token,
    login_user,
    revoke_token,
    signup_user,
    update_user_profile,
)

router = APIRouter(prefix="/api", tags=["auth"])


@router.post("/auth/signup", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
def signup(payload: UserSignupRequest, db: Session = Depends(get_db)) -> AuthResponse:
    try:
        user, issued = signup_user(db, payload)
    except AuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    return AuthResponse(
        access_token=issued.raw_token,
        expires_at=issued.expires_at,
        user=UserResponse.model_validate(user),
    )


@router.post("/auth/login", response_model=AuthResponse)
def login(payload: UserLoginRequest, db: Session = Depends(get_db)) -> AuthResponse:
    try:
        user, issued = login_user(db, payload)
    except AuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    return AuthResponse(
        access_token=issued.raw_token,
        expires_at=issued.expires_at,
        user=UserResponse.model_validate(user),
    )


@router.post("/auth/logout", response_model=MessageResponse)
def logout(
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> MessageResponse:
    revoke_token(db, auth.user, auth.token)
    return MessageResponse(message="Logged out successfully.")


@router.get("/me", response_model=UserResponse)
def read_me(user: User = Depends(get_current_user)) -> UserResponse:
    return UserResponse.model_validate(user)


@router.patch("/me", response_model=UserResponse)
def patch_me(
    payload: UserProfileUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> UserResponse:
    try:
        updated = update_user_profile(db, user, payload)
    except AuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    return UserResponse.model_validate(updated)


@router.post("/eval/token", response_model=EvalTokenResponse)
def eval_token(payload: EvalTokenRequest, db: Session = Depends(get_db)) -> EvalTokenResponse:
    """Create a fresh user matching the profile and return {"token": "..."}."""
    _, issued = create_eval_user_and_token(db, payload)
    return EvalTokenResponse(token=issued.raw_token)
