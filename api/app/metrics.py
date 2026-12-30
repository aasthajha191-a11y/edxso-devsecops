"""Prometheus metrics definitions (operational + security)."""

from prometheus_client import Counter, Gauge, Histogram

HTTP_REQUESTS_TOTAL = Counter(
    "edxso_http_requests_total",
    "Total HTTP requests handled by the API",
    ["method", "route", "status_code"],
)

HTTP_REQUEST_DURATION_SECONDS = Histogram(
    "edxso_http_request_duration_seconds",
    "HTTP request latency in seconds",
    ["method", "route"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)

JOBS_CREATED_TOTAL = Counter(
    "edxso_jobs_created_total",
    "Total video generation jobs enqueued",
    ["status"],
)

JOBS_ACTIVE_GAUGE = Gauge(
    "edxso_jobs_active",
    "Number of jobs currently QUEUED or PROCESSING (refreshed on read/scrape)",
)

CREDITS_RESERVED_TOTAL = Counter(
    "edxso_credits_reserved_checks_total",
    "Outcome of credit sufficiency checks on job submission",
    ["outcome"],
)

# ── Security metrics ─────────────────────────────────────────────────────────
AUTH_LOGIN_ATTEMPTS_TOTAL = Counter(
    "edxso_auth_login_attempts_total",
    "Authentication attempts by outcome",
    ["outcome"],
)

AUTHZ_DENIED_TOTAL = Counter(
    "edxso_authz_denied_total",
    "Authorization denials including potential IDOR / RBAC violations",
    ["reason", "route"],
)

RATE_LIMIT_HITS_TOTAL = Counter(
    "edxso_rate_limit_hits_total",
    "Requests rejected by API-layer rate limiting",
    ["bucket"],
)

IDEMPOTENCY_REPLAYS_TOTAL = Counter(
    "edxso_idempotency_replays_total",
    "Duplicate POST /api/generate calls safely deduplicated via idempotency_key",
)

DB_ERRORS_TOTAL = Counter(
    "edxso_db_errors_total",
    "Database errors encountered by the API",
    ["operation"],
)
