"""Worker runtime configuration loaded strictly from environment variables."""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class WorkerSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=False)

    app_env: str = "development"
    log_level: str = "INFO"

    worker_database_url: str = Field(..., min_length=10)
    celery_broker_url: str = Field(..., min_length=10)
    celery_result_backend: str = Field(..., min_length=10)

    sim_min_seconds: int = Field(default=30, ge=1, le=180)
    sim_max_seconds: int = Field(default=90, ge=1, le=300)
    sim_failure_rate: float = Field(default=0.05, ge=0.0, le=1.0)
    worker_metrics_port: int = Field(default=9101, ge=1024, le=65535)


@lru_cache
def get_worker_settings() -> WorkerSettings:
    return WorkerSettings()
