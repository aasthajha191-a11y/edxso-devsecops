"""Authentication, password hashing, JWT verification, RBAC, and Redis rate limiting."""

import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import bcrypt
import jwt
import redis
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import get_settings
from app.logging_utils import USER_ID_CTX
from app.metrics import AUTHZ_DENIED_TOTAL, RATE_LIMIT_HITS_TOTAL

bearer_scheme = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class AuthenticatedUser:
    id: str
    email: str
    username: str
    role: str


def hash_password(plain_password: str) -> str:
    salt = bcrypt.gensalt(rounds=12)
    return bcrypt.hashpw(plain_password.encode("utf-8"), salt).decode("utf-8")


def verify_password(plain_password: str, password_hash: str) -> bool:
    if not password_hash or password_hash.startswith("$2b$12$PLACEHOLDER"):
        return False
    try:
        return bcrypt.checkpw(plain_password.encode("utf-8"), password_hash.encode("utf-8"))
    except ValueError:
        return False


def create_access_token(user: AuthenticatedUser) -> tuple[str, int]:
    settings = get_settings()
    expires_delta = timedelta(minutes=settings.jwt_access_token_expire_minutes)
    now = datetime.now(UTC)
    payload: dict[str, Any] = {
        "sub": user.id,
        "email": user.email,
        "username": user.username,
        "role": user.role,
        "iat": int(now.timestamp()),
        "exp": int((now + expires_delta).timestamp()),
        "iss": "edxso-studio-api",
        "aud": "edxso-studio-web",
    }
    token = jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)
    return token, int(expires_delta.total_seconds())


def decode_access_token(token: str) -> AuthenticatedUser:
    settings = get_settings()
    try:
        # Pinned algorithm list prevents 'alg: none' and RS/HS confusion attacks
        payload = jwt.decode(
            token,
            settings.jwt_secret_key,
            algorithms=[settings.jwt_algorithm],
            issuer="edxso-studio-api",
            audience="edxso-studio-web",
            options={"require": ["sub", "role", "exp", "iat"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token has expired.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except jwt.InvalidTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication token.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    role = str(payload.get("role", ""))
    if role not in ("user", "admin"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid role claim in token.",
        )

    return AuthenticatedUser(
        id=str(payload["sub"]),
        email=str(payload.get("email", "")),
        username=str(payload.get("username", "")),
        role=role,
    )


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> AuthenticatedUser:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    user = decode_access_token(credentials.credentials)
    USER_ID_CTX.set(user.id)
    return user


def require_admin(
    request: Request,
    user: AuthenticatedUser = Depends(get_current_user),
) -> AuthenticatedUser:
    if user.role != "admin":
        AUTHZ_DENIED_TOTAL.labels(reason="admin_required", route=request.url.path).inc()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrator privileges required.",
        )
    return user


class SlidingWindowRateLimiter:
    """Redis-backed fixed-window counter with thread-safe in-memory fallback."""

    def __init__(self) -> None:
        self._redis_client: redis.Redis | None = None
        self._fallback_lock = threading.Lock()
        self._fallback_counts: dict[str, tuple[int, float]] = {}

    def _get_redis(self) -> redis.Redis | None:
        if self._redis_client is None:
            try:
                settings = get_settings()
                self._redis_client = redis.Redis.from_url(
                    settings.redis_url,
                    socket_connect_timeout=1.5,
                    socket_timeout=1.5,
                    decode_responses=True,
                )
            except Exception:
                return None
        return self._redis_client

    def allow(self, *, bucket: str, subject: str, limit: int, window_seconds: int) -> bool:
        key = f"rl:{bucket}:{subject}"
        client = self._get_redis()
        if client is not None:
            try:
                pipe = client.pipeline()
                pipe.incr(key)
                pipe.ttl(key)
                count, ttl = pipe.execute()
                if int(ttl) < 0:
                    client.expire(key, window_seconds)
                allowed = int(count) <= limit
                if not allowed:
                    RATE_LIMIT_HITS_TOTAL.labels(bucket=bucket).inc()
                return allowed
            except Exception:
                pass

        # Safe fallback if Redis is transiently unavailable
        now = time.monotonic()
        with self._fallback_lock:
            count, expires_at = self._fallback_counts.get(key, (0, now + window_seconds))
            if now >= expires_at:
                count, expires_at = 0, now + window_seconds
            count += 1
            self._fallback_counts[key] = (count, expires_at)
            allowed = count <= limit
            if not allowed:
                RATE_LIMIT_HITS_TOTAL.labels(bucket=bucket).inc()
            return allowed


rate_limiter = SlidingWindowRateLimiter()


def extract_client_ip(request: Request) -> str:
    """Use Nginx-forwarded X-Real-IP when present; otherwise fallback to socket peer."""
    real_ip = request.headers.get("X-Real-IP")
    if real_ip:
        return real_ip.strip()[:45]
    if request.client:
        return request.client.host
    return "unknown"
