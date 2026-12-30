"""Validated environment configuration. Fails fast on insecure production defaults."""

from functools import lru_cache
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=False)

    app_env: Literal["development", "staging", "production", "test"] = "development"
    log_level: str = "INFO"

    database_url: str = Field(..., min_length=10)
    redis_url: str = Field(default="redis://redis:6379/0")
    celery_broker_url: str = Field(default="redis://redis:6379/0")
    celery_result_backend: str = Field(default="redis://redis:6379/1")

    jwt_secret_key: str = Field(..., min_length=16)
    jwt_algorithm: Literal["HS256", "HS384", "HS512"] = "HS256"
    jwt_access_token_expire_minutes: int = Field(default=30, ge=5, le=240)

    cors_allowed_origins: str = "http://localhost:8080"
    default_job_credit_cost: int = Field(default=10, ge=1, le=500)
    initial_signup_credits: int = Field(default=50, ge=0, le=500)

    api_rate_limit_generate_per_min: int = Field(default=10, ge=1, le=1000)
    api_rate_limit_default_per_min: int = Field(default=60, ge=1, le=5000)
    login_max_attempts_per_window: int = Field(default=5, ge=2, le=50)
    login_window_seconds: int = Field(default=300, ge=30, le=3600)

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.cors_allowed_origins.split(",") if o.strip()]

    @model_validator(mode="after")
    def validate_production_safety(self) -> "Settings":
        if self.app_env == "production":
            if self.jwt_secret_key.startswith("CHANGE_ME") or len(self.jwt_secret_key) < 32:
                raise ValueError(
                    "Production requires JWT_SECRET_KEY >= 32 chars and not a placeholder."
                )
            if "CHANGE_ME" in self.database_url:
                raise ValueError("Production DATABASE_URL contains a placeholder password.")
            if "*" in self.cors_origins_list:
                raise ValueError("Wildcard CORS origin '*' is forbidden in production.")
            if any("localhost" in o or "127.0.0.1" in o for o in self.cors_origins_list):
                raise ValueError("localhost CORS origins are forbidden in production.")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
