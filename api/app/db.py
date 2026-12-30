"""Database engine & transaction-scoped PostgreSQL RLS context helpers."""

from collections.abc import Generator
from contextlib import contextmanager
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine

from app.config import get_settings

_engine: Engine | None = None


def get_engine() -> Engine:
    global _engine
    if _engine is None:
        settings = get_settings()
        _engine = create_engine(
            settings.database_url,
            pool_size=15,
            max_overflow=15,
            pool_pre_ping=True,
            pool_recycle=1800,
            future=True,
        )
    return _engine


def set_rls_context(
    conn: Connection,
    *,
    user_id: str | None = None,
    role: str = "anonymous",
) -> None:
    """Bind caller identity inside the CURRENT transaction using set_config(is_local=true).

    This guarantees PostgreSQL RLS policies isolate tenant rows even if an application
    query accidentally omits a WHERE user_id = ... filter, and context resets on COMMIT/ROLLBACK
    so connection pooling never leaks identity across requests.
    """
    conn.execute(
        text("SELECT set_config('app.current_user_id', :uid, true)"),
        {"uid": str(user_id) if user_id else ""},
    )
    conn.execute(
        text("SELECT set_config('app.current_role', :role, true)"),
        {"role": role},
    )


@contextmanager
def db_transaction(
    *, user_id: str | None = None, role: str = "anonymous"
) -> Generator[Connection, Any, None]:
    """Yield a transactional SQLAlchemy connection with RLS context initialized."""
    engine = get_engine()
    with engine.begin() as conn:
        set_rls_context(conn, user_id=user_id, role=role)
        yield conn


def check_db_health() -> bool:
    try:
        with get_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False
