"""Celery task implementing 30-90s simulated video generation with atomic credit billing.

Key invariants:
1. Credits are deducted ONLY inside the transaction transitioning a job to COMPLETED.
2. Both `jobs` and `users` rows are locked with SELECT ... FOR UPDATE.
3. Database unique index `uq_ledger_single_debit_per_job` + `billed` flag guarantee
   retries or redelivered Celery messages can NEVER double-charge a user.
4. `request_id` and `job_id` are bound to ContextVars for end-to-end JSON log tracing.
"""

import json
import random
import threading
import time
from typing import Any

from celery import Celery
from celery.signals import worker_process_init
from prometheus_client import Counter, Histogram, start_http_server
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from worker.config import get_worker_settings
from worker.logging_utils import JOB_ID_CTX, REQUEST_ID_CTX, USER_ID_CTX, configure_worker_logging

settings = get_worker_settings()
logger = configure_worker_logging(settings.log_level)

celery_app = Celery(
    "edxso_worker",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    task_reject_on_worker_lost=True,
    broker_connection_retry_on_startup=True,
    task_routes={"worker.tasks.generate_video_ad": {"queue": "video_generation"}},
)

# Prometheus metrics exported on internal port (default 9101)
WORKER_JOBS_TOTAL = Counter(
    "edxso_worker_jobs_total",
    "Total simulated video generation jobs processed by outcome",
    ["outcome"],
)
WORKER_JOB_DURATION_SECONDS = Histogram(
    "edxso_worker_job_duration_seconds",
    "Duration of simulated video ad generation tasks",
    buckets=(5, 15, 30, 45, 60, 75, 90, 120),
)
WORKER_CREDITS_DEBITED_TOTAL = Counter(
    "edxso_worker_credits_debited_total",
    "Total credits atomically debited on job COMPLETED transitions",
)

_engine: Engine | None = None
_metrics_started = False
_metrics_lock = threading.Lock()


def _get_engine() -> Engine:
    global _engine
    if _engine is None:
        _engine = create_engine(
            settings.worker_database_url,
            pool_size=10,
            max_overflow=10,
            pool_pre_ping=True,
            future=True,
        )
    return _engine


@worker_process_init.connect
def _init_worker_process(**_kwargs: Any) -> None:
    global _metrics_started
    with _metrics_lock:
        if not _metrics_started:
            try:
                start_http_server(settings.worker_metrics_port)
                _metrics_started = True
                logger.info(
                    "worker_metrics_server_started",
                    extra={"extra_fields": {"port": settings.worker_metrics_port}},
                )
            except OSError:
                # In prefork mode another child may already own the port
                logger.warning("worker_metrics_port_already_bound")


def _write_audit(
    conn: Any,
    *,
    actor_user_id: str,
    action: str,
    job_id: str,
    outcome: str,
    request_id: str,
    metadata: dict[str, Any] | None = None,
) -> None:
    conn.execute(
        text(
            """
            INSERT INTO audit_logs (
                actor_user_id, actor_role, action, resource_type, resource_id,
                outcome, request_id, job_id, metadata
            ) VALUES (
                :uid, 'worker', :action, 'job', :jid,
                :outcome, :req_id, :jid, CAST(:metadata AS jsonb)
            )
            """
        ),
        {
            "uid": actor_user_id,
            "action": action,
            "jid": job_id,
            "outcome": outcome,
            "req_id": request_id,
            "metadata": json.dumps(metadata or {}),
        },
    )


def _complete_and_debit_atomic(
    *, job_id: str, request_id: str, user_id: str, output_uri: str, sim_seconds: float
) -> str:
    """Atomically mark job COMPLETED, deduct credits, and insert immutable DEBIT ledger row."""
    with _get_engine().begin() as conn:
        job = (
            conn.execute(
                text("SELECT * FROM jobs WHERE id = :jid FOR UPDATE"),
                {"jid": job_id},
            )
            .mappings()
            .first()
        )
        if job is None:
            return "MISSING"
        if job["status"] == "COMPLETED" or job["billed"]:
            # Safe idempotent no-op for duplicate task deliveries
            return "ALREADY_COMPLETED"
        if job["status"] == "CANCELLED":
            return "CANCELLED"

        user = (
            conn.execute(
                text("SELECT id, credit_balance FROM users WHERE id = :uid FOR UPDATE"),
                {"uid": str(job["user_id"])},
            )
            .mappings()
            .first()
        )
        if user is None:
            conn.execute(
                text(
                    "UPDATE jobs SET status = 'FAILED', error_message = 'Owner account missing' WHERE id = :jid"
                ),
                {"jid": job_id},
            )
            return "USER_MISSING"

        cost = int(job["credit_cost"])
        balance = int(user["credit_balance"])
        if balance < cost:
            conn.execute(
                text(
                    """
                    UPDATE jobs
                    SET status = 'FAILED',
                        error_message = 'Insufficient credits at completion time; nothing charged'
                    WHERE id = :jid
                    """
                ),
                {"jid": job_id},
            )
            _write_audit(
                conn,
                actor_user_id=user_id,
                action="job.complete_denied_insufficient_credits",
                job_id=job_id,
                outcome="DENY",
                request_id=request_id,
                metadata={"balance": balance, "cost": cost},
            )
            return "INSUFFICIENT_CREDITS"

        new_balance = balance - cost
        conn.execute(
            text("UPDATE users SET credit_balance = :new_bal WHERE id = :uid"),
            {"new_bal": new_balance, "uid": str(job["user_id"])},
        )
        conn.execute(
            text(
                """
                UPDATE jobs
                SET status = 'COMPLETED',
                    billed = TRUE,
                    output_uri = :output_uri,
                    completed_at = now(),
                    error_message = NULL
                WHERE id = :jid
                """
            ),
            {"output_uri": output_uri, "jid": job_id},
        )
        conn.execute(
            text(
                """
                INSERT INTO credits_ledger (
                    user_id, job_id, entry_type, delta, balance_after,
                    idempotency_key, reason, request_id
                ) VALUES (
                    :uid, :jid, 'DEBIT', :delta, :balance_after,
                    :idem_key, :reason, :req_id
                )
                ON CONFLICT (idempotency_key) DO NOTHING
                """
            ),
            {
                "uid": str(job["user_id"]),
                "jid": job_id,
                "delta": -cost,
                "balance_after": new_balance,
                "idem_key": f"debit:{job_id}",
                "reason": "Video ad generation completed",
                "req_id": request_id,
            },
        )
        _write_audit(
            conn,
            actor_user_id=user_id,
            action="job.completed_and_billed",
            job_id=job_id,
            outcome="ALLOW",
            request_id=request_id,
            metadata={"cost": cost, "balance_after": new_balance, "sim_seconds": round(sim_seconds, 2)},
        )
        WORKER_CREDITS_DEBITED_TOTAL.inc(cost)
        return "COMPLETED"


@celery_app.task(
    name="worker.tasks.generate_video_ad",
    bind=True,
    max_retries=2,
    default_retry_delay=10,
)
def generate_video_ad(self, job_id: str, request_id: str, user_id: str) -> dict[str, Any]:
    req_tok = REQUEST_ID_CTX.set(request_id)
    job_tok = JOB_ID_CTX.set(job_id)
    user_tok = USER_ID_CTX.set(user_id)
    start = time.perf_counter()

    try:
        # 1. Atomically transition QUEUED -> PROCESSING (skip if cancelled/completed)
        with _get_engine().begin() as conn:
            job = (
                conn.execute(
                    text("SELECT status, billed FROM jobs WHERE id = :jid FOR UPDATE"),
                    {"jid": job_id},
                )
                .mappings()
                .first()
            )
            if job is None:
                logger.warning("worker_job_not_found")
                WORKER_JOBS_TOTAL.labels(outcome="missing").inc()
                return {"status": "MISSING", "job_id": job_id}
            if job["status"] == "COMPLETED" or job["billed"]:
                logger.info("worker_job_already_completed_noop")
                WORKER_JOBS_TOTAL.labels(outcome="duplicate_noop").inc()
                return {"status": "ALREADY_COMPLETED", "job_id": job_id}
            if job["status"] == "CANCELLED":
                logger.info("worker_job_cancelled_skip")
                WORKER_JOBS_TOTAL.labels(outcome="cancelled").inc()
                return {"status": "CANCELLED", "job_id": job_id}

            conn.execute(
                text(
                    """
                    UPDATE jobs
                    SET status = 'PROCESSING', started_at = COALESCE(started_at, now())
                    WHERE id = :jid
                    """
                ),
                {"jid": job_id},
            )

        # 2. Simulate 30-90 second AI video rendering pipeline (no paid API calls)
        low = min(settings.sim_min_seconds, settings.sim_max_seconds)
        high = max(settings.sim_min_seconds, settings.sim_max_seconds)
        sim_seconds = random.uniform(low, high)
        logger.info(
            "worker_job_started",
            extra={"extra_fields": {"simulated_seconds": round(sim_seconds, 2)}},
        )
        time.sleep(sim_seconds)

        # 3. Simulated transient failure check (never charges user credits)
        if random.random() < settings.sim_failure_rate:
            with _get_engine().begin() as conn:
                conn.execute(
                    text(
                        """
                        UPDATE jobs
                        SET status = 'FAILED',
                            error_message = 'Simulated render engine timeout; no credits charged'
                        WHERE id = :jid AND billed = FALSE
                        """
                    ),
                    {"jid": job_id},
                )
                _write_audit(
                    conn,
                    actor_user_id=user_id,
                    action="job.failed",
                    job_id=job_id,
                    outcome="ERROR",
                    request_id=request_id,
                    metadata={"reason": "simulated_transient_failure"},
                )
            WORKER_JOBS_TOTAL.labels(outcome="failed").inc()
            logger.warning("worker_job_simulated_failure")
            return {"status": "FAILED", "job_id": job_id}

        # 4. Atomic completion + credit debit
        output_uri = f"synthetic://edxso-renders/{user_id}/{job_id}/ad_master.mp4"
        outcome = _complete_and_debit_atomic(
            job_id=job_id,
            request_id=request_id,
            user_id=user_id,
            output_uri=output_uri,
            sim_seconds=sim_seconds,
        )
        elapsed = time.perf_counter() - start
        WORKER_JOB_DURATION_SECONDS.observe(elapsed)
        WORKER_JOBS_TOTAL.labels(outcome=outcome.lower()).inc()
        logger.info(
            "worker_job_finished",
            extra={"extra_fields": {"outcome": outcome, "elapsed_seconds": round(elapsed, 2)}},
        )
        return {"status": outcome, "job_id": job_id, "output_uri": output_uri}
    except Exception as exc:
        logger.exception("worker_job_exception")
        WORKER_JOBS_TOTAL.labels(outcome="error").inc()
        with _get_engine().begin() as conn:
            conn.execute(
                text(
                    """
                    UPDATE jobs
                    SET status = 'FAILED',
                        error_message = 'Unexpected worker error; no credits charged'
                    WHERE id = :jid AND billed = FALSE
                    """
                ),
                {"jid": job_id},
            )
        raise self.retry(exc=exc)
    finally:
        REQUEST_ID_CTX.reset(req_tok)
        JOB_ID_CTX.reset(job_tok)
        USER_ID_CTX.reset(user_tok)
