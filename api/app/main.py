"""EDXSO AI Video Ad Generation Studio — FastAPI Backend.

Security & reliability highlights:
- Strict RBAC + transaction-scoped PostgreSQL RLS (set_config is_local=true).
- Atomic credit reservation check on submission via SELECT ... FOR UPDATE.
- Credits are NEVER deducted on POST /api/generate or retries; deduction occurs
  solely inside the worker transaction when a job transitions to COMPLETED.
- Propagated X-Request-ID and job_id in every structured JSON log line.
- Prometheus operational + security metrics exposed on /metrics (internal only).
"""

import json
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.celery_client import enqueue_video_job
from app.config import get_settings
from app.db import check_db_health, db_transaction
from app.logging_utils import (
    JOB_ID_CTX,
    REQUEST_ID_CTX,
    USER_ID_CTX,
    configure_logging,
    sanitize_correlation_id,
)
from app.metrics import (
    AUTH_LOGIN_ATTEMPTS_TOTAL,
    AUTHZ_DENIED_TOTAL,
    CREDITS_RESERVED_TOTAL,
    DB_ERRORS_TOTAL,
    HTTP_REQUEST_DURATION_SECONDS,
    HTTP_REQUESTS_TOTAL,
    IDEMPOTENCY_REPLAYS_TOTAL,
    JOBS_ACTIVE_GAUGE,
    JOBS_CREATED_TOTAL,
)
from app.schemas import (
    AdminOverviewResponse,
    AuditLogResponse,
    GenerateJobRequest,
    JobResponse,
    LedgerEntryResponse,
    LoginRequest,
    RegisterRequest,
    TokenResponse,
    UserProfile,
)
from app.security import (
    AuthenticatedUser,
    create_access_token,
    extract_client_ip,
    get_current_user,
    hash_password,
    rate_limiter,
    require_admin,
    verify_password,
)

settings = get_settings()
logger = configure_logging(level=settings.log_level, service="api")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    logger.info(
        "api_startup",
        extra={"extra_fields": {"env": settings.app_env, "default_cost": settings.default_job_credit_cost}},
    )
    yield
    logger.info("api_shutdown")


app = FastAPI(
    title="EDXSO AI Video Ad Generation Studio API",
    version="1.0.0",
    docs_url="/api/docs" if settings.app_env != "production" else None,
    redoc_url=None,
    openapi_url="/api/openapi.json" if settings.app_env != "production" else None,
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-Request-ID"],
    max_age=600,
)


def _route_label(request: Request) -> str:
    route = request.scope.get("route")
    if route is not None and hasattr(route, "path"):
        return str(route.path)
    return request.url.path


def _write_audit(
    conn: Any,
    *,
    actor_user_id: str | None,
    actor_role: str,
    action: str,
    resource_type: str,
    resource_id: str | None,
    outcome: str,
    request_id: str,
    job_id: str | None = None,
    ip_address: str | None = None,
    user_agent: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> None:
    conn.execute(
        text(
            """
            INSERT INTO audit_logs (
                actor_user_id, actor_role, action, resource_type, resource_id,
                outcome, request_id, job_id, ip_address, user_agent, metadata
            ) VALUES (
                :actor_user_id, :actor_role, :action, :resource_type, :resource_id,
                :outcome, :request_id, :job_id, :ip_address, :user_agent,
                CAST(:metadata AS jsonb)
            )
            """
        ),
        {
            "actor_user_id": actor_user_id,
            "actor_role": actor_role,
            "action": action,
            "resource_type": resource_type,
            "resource_id": resource_id,
            "outcome": outcome,
            "request_id": request_id,
            "job_id": job_id,
            "ip_address": ip_address,
            "user_agent": (user_agent or "")[:256],
            "metadata": json.dumps(metadata or {}),
        },
    )


def _row_to_job(row: Any, *, deduplicated: bool = False) -> JobResponse:
    return JobResponse(
        id=row["id"],
        user_id=row["user_id"],
        request_id=row["request_id"],
        idempotency_key=row["idempotency_key"],
        prompt=row["prompt"],
        aspect_ratio=row["aspect_ratio"],
        duration_seconds=row["duration_seconds"],
        status=row["status"],
        credit_cost=row["credit_cost"],
        billed=row["billed"],
        retry_count=row["retry_count"],
        output_uri=row["output_uri"],
        error_message=row["error_message"],
        created_at=row["created_at"],
        started_at=row["started_at"],
        completed_at=row["completed_at"],
        deduplicated=deduplicated,
    )


@app.middleware("http")
async def request_context_and_telemetry(request: Request, call_next):
    incoming_req_id = request.headers.get("X-Request-ID")
    request_id = sanitize_correlation_id(incoming_req_id, fallback=str(uuid.uuid4()))
    req_token = REQUEST_ID_CTX.set(request_id)
    job_token = JOB_ID_CTX.set("-")
    user_token = USER_ID_CTX.set("-")
    request.state.request_id = request_id

    start = time.perf_counter()
    status_code = 500
    try:
        response = await call_next(request)
        status_code = response.status_code
        response.headers["X-Request-ID"] = request_id
        # Defense-in-depth security headers (also enforced at Nginx edge)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Cache-Control", "no-store")
        return response
    except Exception:
        logger.exception("unhandled_request_error", extra={"extra_fields": {"path": request.url.path}})
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal server error.", "request_id": request_id},
            headers={"X-Request-ID": request_id},
        )
    finally:
        elapsed = time.perf_counter() - start
        route = _route_label(request)
        if route != "/metrics":
            HTTP_REQUESTS_TOTAL.labels(
                method=request.method, route=route, status_code=str(status_code)
            ).inc()
            HTTP_REQUEST_DURATION_SECONDS.labels(method=request.method, route=route).observe(elapsed)
            logger.info(
                "http_request",
                extra={
                    "extra_fields": {
                        "method": request.method,
                        "path": request.url.path,
                        "route": route,
                        "status_code": status_code,
                        "duration_ms": round(elapsed * 1000, 2),
                        "client_ip": extract_client_ip(request),
                    }
                },
            )
        REQUEST_ID_CTX.reset(req_token)
        JOB_ID_CTX.reset(job_token)
        USER_ID_CTX.reset(user_token)


# ── Health & Metrics ─────────────────────────────────────────────────────────

@app.get("/health/live", tags=["health"])
def health_live() -> dict[str, str]:
    return {"status": "ok", "service": "api"}


@app.get("/health/ready", tags=["health"])
def health_ready() -> Response:
    if check_db_health():
        return JSONResponse({"status": "ready", "database": "up"})
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"status": "not_ready", "database": "down"},
    )


@app.get("/metrics", include_in_schema=False)
def metrics() -> Response:
    # Refresh active job gauge best-effort using admin aggregate read? No, keep DB least-privilege:
    # Worker updates queue/job gauges; API exposes HTTP, auth, rate-limit, and submission counters.
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)


# ── Authentication ───────────────────────────────────────────────────────────

@app.post("/api/auth/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
def register(payload: RegisterRequest, request: Request) -> TokenResponse:
    client_ip = extract_client_ip(request)
    if not rate_limiter.allow(
        bucket="register",
        subject=client_ip,
        limit=10,
        window_seconds=settings.login_window_seconds,
    ):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many registration attempts. Please retry later.",
        )

    pw_hash = hash_password(payload.password)
    try:
        with db_transaction(user_id=None, role="anonymous") as conn:
            row = (
                conn.execute(
                    text(
                        "SELECT id, email, username, role, credit_balance "
                        "FROM register_user(:email, :username, :pw_hash, :credits)"
                    ),
                    {
                        "email": payload.email.lower(),
                        "username": payload.username,
                        "pw_hash": pw_hash,
                        "credits": settings.initial_signup_credits,
                    },
                )
                .mappings()
                .first()
            )
            if row is None:
                raise HTTPException(status_code=500, detail="Account creation failed.")
            _write_audit(
                conn,
                actor_user_id=str(row["id"]),
                actor_role=str(row["role"]),
                action="auth.register",
                resource_type="user",
                resource_id=str(row["id"]),
                outcome="ALLOW",
                request_id=request.state.request_id,
                ip_address=client_ip,
                user_agent=request.headers.get("User-Agent"),
            )
    except IntegrityError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with that email or username already exists.",
        ) from exc

    auth_user = AuthenticatedUser(
        id=str(row["id"]),
        email=row["email"],
        username=row["username"],
        role=str(row["role"]),
    )
    token, expires_in = create_access_token(auth_user)
    profile = UserProfile(
        id=row["id"],
        email=row["email"],
        username=row["username"],
        role=str(row["role"]),
        credit_balance=row["credit_balance"],
        reserved_credits=0,
        available_credits=row["credit_balance"],
    )
    return TokenResponse(access_token=token, expires_in=expires_in, user=profile)


@app.post("/api/auth/login", response_model=TokenResponse)
def login(payload: LoginRequest, request: Request) -> TokenResponse:
    client_ip = extract_client_ip(request)
    email_norm = payload.email.lower()
    if not rate_limiter.allow(
        bucket="login",
        subject=f"{client_ip}:{email_norm}",
        limit=settings.login_max_attempts_per_window,
        window_seconds=settings.login_window_seconds,
    ):
        AUTH_LOGIN_ATTEMPTS_TOTAL.labels(outcome="rate_limited").inc()
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many login attempts. Please wait before trying again.",
        )

    with db_transaction(user_id=None, role="anonymous") as conn:
        row = (
            conn.execute(
                text("SELECT * FROM lookup_user_for_login(:email)"),
                {"email": email_norm},
            )
            .mappings()
            .first()
        )
        valid = bool(row and row["is_active"] and verify_password(payload.password, row["password_hash"]))
        if not valid or row is None:
            AUTH_LOGIN_ATTEMPTS_TOTAL.labels(outcome="failure").inc()
            _write_audit(
                conn,
                actor_user_id=str(row["id"]) if row else None,
                actor_role="anonymous",
                action="auth.login",
                resource_type="user",
                resource_id=email_norm,
                outcome="DENY",
                request_id=request.state.request_id,
                ip_address=client_ip,
                user_agent=request.headers.get("User-Agent"),
                metadata={"reason": "invalid_credentials"},
            )
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid email or password.",
            )

        AUTH_LOGIN_ATTEMPTS_TOTAL.labels(outcome="success").inc()
        set_user_id = str(row["id"])
        conn.execute(
            text("SELECT set_config('app.current_user_id', :uid, true)"),
            {"uid": set_user_id},
        )
        conn.execute(
            text("SELECT set_config('app.current_role', :role, true)"),
            {"role": str(row["role"])},
        )
        reserved = int(
            conn.execute(
                text(
                    """
                    SELECT COALESCE(SUM(credit_cost), 0)
                    FROM jobs
                    WHERE user_id = :uid
                      AND status IN ('QUEUED', 'PROCESSING')
                      AND billed = FALSE
                    """
                ),
                {"uid": set_user_id},
            ).scalar_one()
        )
        _write_audit(
            conn,
            actor_user_id=set_user_id,
            actor_role=str(row["role"]),
            action="auth.login",
            resource_type="user",
            resource_id=set_user_id,
            outcome="ALLOW",
            request_id=request.state.request_id,
            ip_address=client_ip,
            user_agent=request.headers.get("User-Agent"),
        )

    auth_user = AuthenticatedUser(
        id=str(row["id"]),
        email=row["email"],
        username=row["username"],
        role=str(row["role"]),
    )
    token, expires_in = create_access_token(auth_user)
    balance = int(row["credit_balance"])
    return TokenResponse(
        access_token=token,
        expires_in=expires_in,
        user=UserProfile(
            id=row["id"],
            email=row["email"],
            username=row["username"],
            role=str(row["role"]),
            credit_balance=balance,
            reserved_credits=reserved,
            available_credits=max(0, balance - reserved),
        ),
    )


# ── User Profile & Credits ───────────────────────────────────────────────────

@app.get("/api/me", response_model=UserProfile)
def get_me(user: AuthenticatedUser = Depends(get_current_user)) -> UserProfile:
    with db_transaction(user_id=user.id, role=user.role) as conn:
        u_row = (
            conn.execute(
                text("SELECT id, email, username, role, credit_balance FROM users WHERE id = :uid"),
                {"uid": user.id},
            )
            .mappings()
            .first()
        )
        if u_row is None:
            raise HTTPException(status_code=404, detail="User not found.")
        reserved = int(
            conn.execute(
                text(
                    """
                    SELECT COALESCE(SUM(credit_cost), 0)
                    FROM jobs
                    WHERE user_id = :uid
                      AND status IN ('QUEUED', 'PROCESSING')
                      AND billed = FALSE
                    """
                ),
                {"uid": user.id},
            ).scalar_one()
        )
    balance = int(u_row["credit_balance"])
    return UserProfile(
        id=u_row["id"],
        email=u_row["email"],
        username=u_row["username"],
        role=str(u_row["role"]),
        credit_balance=balance,
        reserved_credits=reserved,
        available_credits=max(0, balance - reserved),
    )


@app.get("/api/credits")
def get_credits_summary(user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, int]:
    profile = get_me(user)
    return {
        "credit_balance": profile.credit_balance,
        "reserved_credits": profile.reserved_credits,
        "available_credits": profile.available_credits,
    }


@app.get("/api/credits/ledger", response_model=list[LedgerEntryResponse])
def get_credit_ledger(
    limit: int = Query(default=25, ge=1, le=50),
    offset: int = Query(default=0, ge=0, le=5000),
    user: AuthenticatedUser = Depends(get_current_user),
) -> list[LedgerEntryResponse]:
    with db_transaction(user_id=user.id, role=user.role) as conn:
        rows = (
            conn.execute(
                text(
                    """
                    SELECT id, job_id, entry_type, delta, balance_after, reason, request_id, created_at
                    FROM credits_ledger
                    WHERE user_id = :uid
                    ORDER BY created_at DESC
                    LIMIT :limit OFFSET :offset
                    """
                ),
                {"uid": user.id, "limit": limit, "offset": offset},
            )
            .mappings()
            .all()
        )
    return [LedgerEntryResponse(**dict(r)) for r in rows]


# ── Video Ad Generation Jobs ─────────────────────────────────────────────────

@app.post("/api/generate", response_model=JobResponse, status_code=status.HTTP_202_ACCEPTED)
def generate_video_ad(
    payload: GenerateJobRequest,
    request: Request,
    response: Response,
    idempotency_key_header: str | None = Header(default=None, alias="Idempotency-Key"),
    user: AuthenticatedUser = Depends(get_current_user),
) -> JobResponse:
    if not rate_limiter.allow(
        bucket="generate",
        subject=user.id,
        limit=settings.api_rate_limit_generate_per_min,
        window_seconds=60,
    ):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded for video generation. Please slow down.",
        )

    raw_idem_key = idempotency_key_header or payload.idempotency_key
    if raw_idem_key:
        idem_key = sanitize_correlation_id(raw_idem_key, fallback="")
        if not idem_key or len(idem_key) < 8:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid Idempotency-Key format (8-64 chars: [A-Za-z0-9._:-]).",
            )
    else:
        idem_key = f"auto-{uuid.uuid4()}"

    cost = settings.default_job_credit_cost
    request_id = request.state.request_id
    client_ip = extract_client_ip(request)

    deduplicated = False
    try:
        with db_transaction(user_id=user.id, role=user.role) as conn:
            # 1. Check idempotency key FIRST so retries always return the original job
            existing = (
                conn.execute(
                    text(
                        """
                        SELECT * FROM jobs
                        WHERE user_id = :uid AND idempotency_key = :idem
                        LIMIT 1
                        """
                    ),
                    {"uid": user.id, "idem": idem_key},
                )
                .mappings()
                .first()
            )
            if existing is not None:
                deduplicated = True
                IDEMPOTENCY_REPLAYS_TOTAL.inc()
                JOB_ID_CTX.set(str(existing["id"]))
                response.status_code = status.HTTP_200_OK
                logger.info("job_idempotent_replay", extra={"extra_fields": {"idempotency_key": idem_key}})
                return _row_to_job(existing, deduplicated=True)

            # 2. Acquire row lock on user to serialize concurrent credit reservation checks
            #    NOTE: credit_balance is NOT decremented here — only when worker hits COMPLETED.
            u_row = (
                conn.execute(
                    text("SELECT credit_balance FROM users WHERE id = :uid FOR UPDATE"),
                    {"uid": user.id},
                )
                .mappings()
                .first()
            )
            if u_row is None:
                raise HTTPException(status_code=404, detail="User account not found.")

            reserved = int(
                conn.execute(
                    text(
                        """
                        SELECT COALESCE(SUM(credit_cost), 0)
                        FROM jobs
                        WHERE user_id = :uid
                          AND status IN ('QUEUED', 'PROCESSING')
                          AND billed = FALSE
                        """
                    ),
                    {"uid": user.id},
                ).scalar_one()
            )
            available = int(u_row["credit_balance"]) - reserved
            if available < cost:
                CREDITS_RESERVED_TOTAL.labels(outcome="insufficient").inc()
                _write_audit(
                    conn,
                    actor_user_id=user.id,
                    actor_role=user.role,
                    action="job.create",
                    resource_type="job",
                    resource_id=None,
                    outcome="DENY",
                    request_id=request_id,
                    ip_address=client_ip,
                    user_agent=request.headers.get("User-Agent"),
                    metadata={"reason": "insufficient_credits", "available": available, "cost": cost},
                )
                raise HTTPException(
                    status_code=status.HTTP_402_PAYMENT_REQUIRED,
                    detail=f"Insufficient available credits ({available} available, {cost} required).",
                )

            CREDITS_RESERVED_TOTAL.labels(outcome="ok").inc()
            new_row = (
                conn.execute(
                    text(
                        """
                        INSERT INTO jobs (
                            user_id, request_id, idempotency_key, prompt,
                            aspect_ratio, duration_seconds, status, credit_cost, billed
                        ) VALUES (
                            :uid, :req_id, :idem, :prompt,
                            :aspect_ratio, :duration_seconds, 'QUEUED', :cost, FALSE
                        )
                        RETURNING *
                        """
                    ),
                    {
                        "uid": user.id,
                        "req_id": request_id,
                        "idem": idem_key,
                        "prompt": payload.prompt,
                        "aspect_ratio": payload.aspect_ratio,
                        "duration_seconds": payload.duration_seconds,
                        "cost": cost,
                    },
                )
                .mappings()
                .one()
            )
            job_id_str = str(new_row["id"])
            JOB_ID_CTX.set(job_id_str)
            _write_audit(
                conn,
                actor_user_id=user.id,
                actor_role=user.role,
                action="job.create",
                resource_type="job",
                resource_id=job_id_str,
                outcome="ALLOW",
                request_id=request_id,
                job_id=job_id_str,
                ip_address=client_ip,
                user_agent=request.headers.get("User-Agent"),
                metadata={"credit_cost": cost, "idempotency_key": idem_key},
            )
    except IntegrityError:
        # Concurrent duplicate request raced past step 1 and hit UNIQUE(user_id, idempotency_key)
        with db_transaction(user_id=user.id, role=user.role) as conn:
            existing = (
                conn.execute(
                    text("SELECT * FROM jobs WHERE user_id = :uid AND idempotency_key = :idem LIMIT 1"),
                    {"uid": user.id, "idem": idem_key},
                )
                .mappings()
                .first()
            )
        if existing is not None:
            IDEMPOTENCY_REPLAYS_TOTAL.inc()
            response.status_code = status.HTTP_200_OK
            return _row_to_job(existing, deduplicated=True)
        DB_ERRORS_TOTAL.labels(operation="job_create").inc()
        raise HTTPException(status_code=500, detail="Could not create job.")

    # 3. Enqueue async Celery job AFTER DB commit so worker always sees the committed row
    try:
        celery_task_id = enqueue_video_job(
            job_id=job_id_str, request_id=request_id, user_id=user.id
        )
        with db_transaction(user_id=user.id, role=user.role) as conn:
            conn.execute(
                text("UPDATE jobs SET celery_task_id = :tid WHERE id = :jid"),
                {"tid": celery_task_id, "jid": job_id_str},
            )
        JOBS_CREATED_TOTAL.labels(status="QUEUED").inc()
        logger.info(
            "job_enqueued",
            extra={"extra_fields": {"celery_task_id": celery_task_id, "credit_cost": cost}},
        )
    except Exception as exc:
        logger.exception("job_enqueue_failed")
        with db_transaction(user_id=user.id, role=user.role) as conn:
            conn.execute(
                text(
                    """
                    UPDATE jobs
                    SET status = 'FAILED', error_message = 'Queue broker unavailable'
                    WHERE id = :jid AND status = 'QUEUED'
                    """
                ),
                {"jid": job_id_str},
            )
        JOBS_CREATED_TOTAL.labels(status="ENQUEUE_FAILED").inc()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Job queue temporarily unavailable. No credits were charged.",
        ) from exc

    return _row_to_job(new_row, deduplicated=deduplicated)


@app.get("/api/jobs", response_model=list[JobResponse])
def list_jobs(
    limit: int = Query(default=20, ge=1, le=50),
    offset: int = Query(default=0, ge=0, le=2000),
    user: AuthenticatedUser = Depends(get_current_user),
) -> list[JobResponse]:
    if not rate_limiter.allow(
        bucket="list_jobs",
        subject=user.id,
        limit=settings.api_rate_limit_default_per_min,
        window_seconds=60,
    ):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many list requests. Please slow down.",
        )
    with db_transaction(user_id=user.id, role=user.role) as conn:
        # RLS automatically restricts standard users to their own jobs; admins see all.
        rows = (
            conn.execute(
                text(
                    """
                    SELECT * FROM jobs
                    ORDER BY created_at DESC
                    LIMIT :limit OFFSET :offset
                    """
                ),
                {"limit": limit, "offset": offset},
            )
            .mappings()
            .all()
        )
        active = sum(1 for r in rows if r["status"] in ("QUEUED", "PROCESSING"))
        JOBS_ACTIVE_GAUGE.set(active)
    return [_row_to_job(r) for r in rows]


@app.get("/api/jobs/{job_id}", response_model=JobResponse)
def get_job(
    job_id: uuid.UUID,
    request: Request,
    user: AuthenticatedUser = Depends(get_current_user),
) -> JobResponse:
    JOB_ID_CTX.set(str(job_id))
    with db_transaction(user_id=user.id, role=user.role) as conn:
        # Double defense: explicit ownership clause (for non-admin) + PostgreSQL RLS policy.
        if user.role == "admin":
            row = (
                conn.execute(text("SELECT * FROM jobs WHERE id = :jid"), {"jid": str(job_id)})
                .mappings()
                .first()
            )
        else:
            row = (
                conn.execute(
                    text("SELECT * FROM jobs WHERE id = :jid AND user_id = :uid"),
                    {"jid": str(job_id), "uid": user.id},
                )
                .mappings()
                .first()
            )
        if row is None:
            AUTHZ_DENIED_TOTAL.labels(reason="not_found_or_cross_user", route="/api/jobs/{job_id}").inc()
            _write_audit(
                conn,
                actor_user_id=user.id,
                actor_role=user.role,
                action="job.read",
                resource_type="job",
                resource_id=str(job_id),
                outcome="DENY",
                request_id=request.state.request_id,
                job_id=str(job_id),
                ip_address=extract_client_ip(request),
                user_agent=request.headers.get("User-Agent"),
            )
            # Return 404 (not 403) to avoid confirming existence of another tenant's job UUID.
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found.")
    return _row_to_job(row)


@app.post("/api/jobs/{job_id}/cancel", response_model=JobResponse)
def cancel_job(
    job_id: uuid.UUID,
    request: Request,
    user: AuthenticatedUser = Depends(get_current_user),
) -> JobResponse:
    JOB_ID_CTX.set(str(job_id))
    with db_transaction(user_id=user.id, role=user.role) as conn:
        row = (
            conn.execute(
                text("SELECT * FROM jobs WHERE id = :jid FOR UPDATE"),
                {"jid": str(job_id)},
            )
            .mappings()
            .first()
        )
        if row is None or (user.role != "admin" and str(row["user_id"]) != user.id):
            AUTHZ_DENIED_TOTAL.labels(
                reason="cancel_not_found_or_cross_user", route="/api/jobs/{job_id}/cancel"
            ).inc()
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found.")
        if row["status"] != "QUEUED":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Cannot cancel job in state '{row['status']}'.",
            )
        updated = (
            conn.execute(
                text(
                    """
                    UPDATE jobs
                    SET status = 'CANCELLED', error_message = 'Cancelled by user'
                    WHERE id = :jid
                    RETURNING *
                    """
                ),
                {"jid": str(job_id)},
            )
            .mappings()
            .one()
        )
        _write_audit(
            conn,
            actor_user_id=user.id,
            actor_role=user.role,
            action="job.cancel",
            resource_type="job",
            resource_id=str(job_id),
            outcome="ALLOW",
            request_id=request.state.request_id,
            job_id=str(job_id),
            ip_address=extract_client_ip(request),
            user_agent=request.headers.get("User-Agent"),
        )
    return _row_to_job(updated)


@app.post("/api/jobs/{job_id}/retry", response_model=JobResponse)
def retry_job(
    job_id: uuid.UUID,
    request: Request,
    user: AuthenticatedUser = Depends(get_current_user),
) -> JobResponse:
    JOB_ID_CTX.set(str(job_id))
    request_id = request.state.request_id
    with db_transaction(user_id=user.id, role=user.role) as conn:
        row = (
            conn.execute(
                text("SELECT * FROM jobs WHERE id = :jid FOR UPDATE"),
                {"jid": str(job_id)},
            )
            .mappings()
            .first()
        )
        if row is None or (user.role != "admin" and str(row["user_id"]) != user.id):
            AUTHZ_DENIED_TOTAL.labels(
                reason="retry_not_found_or_cross_user", route="/api/jobs/{job_id}/retry"
            ).inc()
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found.")
        if row["billed"]:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Job has already been billed/completed and cannot be retried.",
            )
        if row["status"] != "FAILED":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Only FAILED jobs can be retried (current status: {row['status']}).",
            )
        if int(row["retry_count"]) >= int(row["max_retries"]):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Maximum retry limit reached for this job.",
            )
        updated = (
            conn.execute(
                text(
                    """
                    UPDATE jobs
                    SET status = 'QUEUED',
                        retry_count = retry_count + 1,
                        error_message = NULL,
                        started_at = NULL
                    WHERE id = :jid
                    RETURNING *
                    """
                ),
                {"jid": str(job_id)},
            )
            .mappings()
            .one()
        )
        _write_audit(
            conn,
            actor_user_id=user.id,
            actor_role=user.role,
            action="job.retry",
            resource_type="job",
            resource_id=str(job_id),
            outcome="ALLOW",
            request_id=request_id,
            job_id=str(job_id),
            ip_address=extract_client_ip(request),
            user_agent=request.headers.get("User-Agent"),
            metadata={"retry_count": updated["retry_count"]},
        )

    enqueue_video_job(job_id=str(job_id), request_id=request_id, user_id=str(updated["user_id"]))
    return _row_to_job(updated)


# ── Admin Endpoints (RBAC + RLS admin context) ───────────────────────────────

@app.get("/api/admin/overview", response_model=AdminOverviewResponse)
def admin_overview(admin: AuthenticatedUser = Depends(require_admin)) -> AdminOverviewResponse:
    with db_transaction(user_id=admin.id, role="admin") as conn:
        users_total = int(conn.execute(text("SELECT COUNT(*) FROM users")).scalar_one())
        status_rows = conn.execute(
            text("SELECT status::text AS s, COUNT(*) AS c FROM jobs GROUP BY status")
        ).all()
        jobs_by_status = {str(r[0]): int(r[1]) for r in status_rows}
        total_outstanding = int(
            conn.execute(text("SELECT COALESCE(SUM(credit_balance), 0) FROM users")).scalar_one()
        )
        total_debited = int(
            conn.execute(
                text(
                    "SELECT COALESCE(-SUM(delta), 0) FROM credits_ledger WHERE entry_type = 'DEBIT'"
                )
            ).scalar_one()
        )
        drift = int(
            conn.execute(
                text(
                    """
                    SELECT COUNT(*) FROM (
                        SELECT u.id
                        FROM users u
                        LEFT JOIN credits_ledger l ON l.user_id = u.id
                        GROUP BY u.id, u.credit_balance
                        HAVING u.credit_balance <> COALESCE(SUM(l.delta), 0)
                    ) drifted
                    """
                )
            ).scalar_one()
        )
    return AdminOverviewResponse(
        users_total=users_total,
        jobs_by_status=jobs_by_status,
        total_credits_outstanding=total_outstanding,
        total_credits_debited=total_debited,
        ledger_drift_users=drift,
    )


@app.get("/api/admin/audit-logs", response_model=list[AuditLogResponse])
def admin_audit_logs(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=10000),
    admin: AuthenticatedUser = Depends(require_admin),
) -> list[AuditLogResponse]:
    with db_transaction(user_id=admin.id, role="admin") as conn:
        rows = (
            conn.execute(
                text(
                    """
                    SELECT id, actor_user_id, actor_role, action, resource_type, resource_id,
                           outcome, request_id, job_id, ip_address, metadata, created_at
                    FROM audit_logs
                    ORDER BY created_at DESC
                    LIMIT :limit OFFSET :offset
                    """
                ),
                {"limit": limit, "offset": offset},
            )
            .mappings()
            .all()
        )
    return [AuditLogResponse(**dict(r)) for r in rows]
