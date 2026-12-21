"""Password hashing (Argon2 via pwdlib) and opaque token hashing (SHA-256)."""

from __future__ import annotations

import hashlib
import hmac
import secrets

from pwdlib import PasswordHash

_password_hash = PasswordHash.recommended()


def hash_password(password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    return _password_hash.hash(password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    """Verify a plaintext password against a stored Argon2id hash."""
    return _password_hash.verify(plain_password, password_hash)


def generate_token() -> str:
    """Generate a cryptographically secure URL-safe bearer token."""
    return secrets.token_urlsafe(32)


def hash_token(raw_token: str) -> str:
    """Compute SHA-256 hex digest of a raw bearer token for DB storage."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def verify_token_hash(raw_token: str, stored_hash: str) -> bool:
    """Constant-time verification of a raw token against its SHA-256 hash."""
    return hmac.compare_digest(hash_token(raw_token), stored_hash)
