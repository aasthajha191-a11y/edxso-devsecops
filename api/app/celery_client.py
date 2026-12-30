"""Thin Celery producer dispatching video generation jobs with propagated trace IDs."""

from celery import Celery

from app.config import get_settings

_celery_app: Celery | None = None


def get_celery_app() -> Celery:
    global _celery_app
    if _celery_app is None:
        settings = get_settings()
        _celery_app = Celery(
            "edxso_api_producer",
            broker=settings.celery_broker_url,
            backend=settings.celery_result_backend,
        )
        _celery_app.conf.update(
            task_serializer="json",
            accept_content=["json"],
            result_serializer="json",
            timezone="UTC",
            enable_utc=True,
            task_track_started=True,
            broker_connection_retry_on_startup=True,
        )
    return _celery_app


def enqueue_video_job(*, job_id: str, request_id: str, user_id: str) -> str:
    """Dispatch simulated video generation task carrying request_id and job_id."""
    result = get_celery_app().send_task(
        "worker.tasks.generate_video_ad",
        kwargs={"job_id": job_id, "request_id": request_id, "user_id": user_id},
        headers={"request_id": request_id, "job_id": job_id},
        queue="video_generation",
    )
    return str(result.id)
