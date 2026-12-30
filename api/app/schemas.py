"""Strict Pydantic v2 request/response schemas (forbid unexpected extra fields)."""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RegisterRequest(StrictModel):
    email: EmailStr
    username: str = Field(..., min_length=3, max_length=32, pattern=r"^[a-zA-Z0-9_-]+$")
    password: str = Field(..., min_length=10, max_length=128)


class LoginRequest(StrictModel):
    email: EmailStr
    password: str = Field(..., min_length=1, max_length=128)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user: "UserProfile"


class UserProfile(BaseModel):
    id: UUID
    email: str
    username: str
    role: Literal["user", "admin"]
    credit_balance: int
    reserved_credits: int = 0
    available_credits: int = 0


class GenerateJobRequest(StrictModel):
    prompt: str = Field(..., min_length=5, max_length=1000)
    aspect_ratio: Literal["16:9", "9:16", "1:1"] = "16:9"
    duration_seconds: Literal[10, 15, 30] = 15
    idempotency_key: str | None = Field(
        default=None, min_length=8, max_length=64, pattern=r"^[A-Za-z0-9._:-]+$"
    )

    @field_validator("prompt")
    @classmethod
    def strip_and_check_prompt(cls, value: str) -> str:
        cleaned = " ".join(value.split())
        if len(cleaned) < 5:
            raise ValueError("Prompt must contain at least 5 non-whitespace characters.")
        return cleaned


class JobResponse(BaseModel):
    id: UUID
    user_id: UUID
    request_id: str
    idempotency_key: str
    prompt: str
    aspect_ratio: str
    duration_seconds: int
    status: Literal["QUEUED", "PROCESSING", "COMPLETED", "FAILED", "CANCELLED"]
    credit_cost: int
    billed: bool
    retry_count: int
    output_uri: str | None = None
    error_message: str | None = None
    created_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None
    deduplicated: bool = False


class LedgerEntryResponse(BaseModel):
    id: UUID
    job_id: UUID | None
    entry_type: Literal["GRANT", "DEBIT", "REFUND", "ADJUSTMENT"]
    delta: int
    balance_after: int
    reason: str
    request_id: str | None
    created_at: datetime


class AuditLogResponse(BaseModel):
    id: int
    actor_user_id: UUID | None
    actor_role: str
    action: str
    resource_type: str
    resource_id: str | None
    outcome: str
    request_id: str | None
    job_id: UUID | None
    ip_address: str | None
    metadata: dict[str, Any]
    created_at: datetime


class AdminOverviewResponse(BaseModel):
    users_total: int
    jobs_by_status: dict[str, int]
    total_credits_outstanding: int
    total_credits_debited: int
    ledger_drift_users: int
