"""Unit tests that run without Docker/PostgreSQL/Redis (suitable for CI lint/test gate)."""

import os

import pytest
from pydantic import ValidationError

os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://edxso_app:test_only_value@localhost:5432/test")
os.environ.setdefault("JWT_SECRET_KEY", "test-only-secret-key-at-least-32-chars-long-0001")
os.environ.setdefault("APP_ENV", "test")

from app.config import Settings
from app.logging_utils import sanitize_correlation_id
from app.schemas import GenerateJobRequest, RegisterRequest
from app.security import (
    AuthenticatedUser,
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)


def test_production_rejects_weak_jwt_secret() -> None:
    with pytest.raises(ValidationError):
        Settings(
            app_env="production",
            database_url="postgresql+psycopg://app:real_secure_val@db:5432/studio",
            jwt_secret_key="CHANGE_ME_SHORT",
            cors_allowed_origins="https://studio.example.com",
        )


def test_production_rejects_wildcard_and_localhost_cors() -> None:
    with pytest.raises(ValidationError):
        Settings(
            app_env="production",
            database_url="postgresql+psycopg://app:real_secure_val@db:5432/studio",
            jwt_secret_key="a" * 48,
            cors_allowed_origins="*",
        )
    with pytest.raises(ValidationError):
        Settings(
            app_env="production",
            database_url="postgresql+psycopg://app:real_secure_val@db:5432/studio",
            jwt_secret_key="a" * 48,
            cors_allowed_origins="http://localhost:3000",
        )


def test_sanitize_correlation_id_blocks_log_injection() -> None:
    assert sanitize_correlation_id("req-123_abc:1") == "req-123_abc:1"
    assert sanitize_correlation_id("evil\n{\"level\":\"CRITICAL\"}", fallback="safe") == "safe"
    assert sanitize_correlation_id("x" * 200, fallback="safe") == "safe"


def test_password_hash_and_verify() -> None:
    pw = "SyntheticUnitTestPass!2026"
    hashed = hash_password(pw)
    assert hashed != pw
    assert verify_password(pw, hashed) is True
    assert verify_password("wrong-password", hashed) is False
    assert verify_password(pw, "$2b$12$PLACEHOLDER_HASH") is False


def test_jwt_roundtrip_and_tamper_rejection() -> None:
    user = AuthenticatedUser(
        id="11111111-1111-4111-8111-111111111111",
        email="user_a@edxso.local",
        username="user_a",
        role="user",
    )
    token, ttl = create_access_token(user)
    assert ttl > 0
    decoded = decode_access_token(token)
    assert decoded.id == user.id
    assert decoded.role == "user"

    # Tamper signature segment
    parts = token.split(".")
    parts[2] = parts[2][:-2] + ("AA" if not parts[2].endswith("AA") else "BB")
    tampered = ".".join(parts)
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc_info:
        decode_access_token(tampered)
    assert exc_info.value.status_code == 401


def test_schemas_forbid_extra_fields_and_validate_bounds() -> None:
    with pytest.raises(ValidationError):
        GenerateJobRequest(prompt="Valid prompt", role="admin")  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        GenerateJobRequest(prompt="   ")
    req = GenerateJobRequest(prompt="  Modern sneaker   launch ad  ")
    assert req.prompt == "Modern sneaker launch ad"

    with pytest.raises(ValidationError):
        RegisterRequest(email="bad@edxso.local", username="ab", password="short")
