"""Structured JSON logging with request_id, job_id, and user_id propagation."""

import json
import logging
import re
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

REQUEST_ID_CTX: ContextVar[str] = ContextVar("request_id", default="-")
JOB_ID_CTX: ContextVar[str] = ContextVar("job_id", default="-")
USER_ID_CTX: ContextVar[str] = ContextVar("user_id", default="-")

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")


def sanitize_correlation_id(value: str | None, fallback: str = "-") -> str:
    """Reject control characters / log-injection attempts in caller-supplied IDs."""
    if not value:
        return fallback
    cleaned = value.strip()
    if _SAFE_ID_RE.match(cleaned):
        return cleaned
    return fallback


class JsonFormatter(logging.Formatter):
    """Formats every log line as a single-line JSON object for Loki/ELK ingestion."""

    def __init__(self, service: str = "api") -> None:
        super().__init__()
        self.service = service

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "service": self.service,
            "logger": record.name,
            "message": record.getMessage(),
            "request_id": getattr(record, "request_id", REQUEST_ID_CTX.get()),
            "job_id": getattr(record, "job_id", JOB_ID_CTX.get()),
            "user_id": getattr(record, "user_id", USER_ID_CTX.get()),
        }
        extra_fields = getattr(record, "extra_fields", None)
        if isinstance(extra_fields, dict):
            for k, v in extra_fields.items():
                if k not in payload:
                    payload[k] = v
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def configure_logging(level: str = "INFO", service: str = "api") -> logging.Logger:
    root = logging.getLogger()
    root.setLevel(level.upper())
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter(service=service))
    root.handlers = [handler]
    # Reduce noisy access logs duplicating our structured middleware log
    logging.getLogger("uvicorn.access").disabled = True
    return logging.getLogger(service)
