#!/usr/bin/env python3
"""Set bcrypt password hashes for synthetic local dev users from environment variables.

Usage (reads SEED_*_PASSWORD from .env):
  ADMIN_DATABASE_URL="postgresql+psycopg://..." python scripts/seed_dev_users.py
"""

import os

import bcrypt
from sqlalchemy import create_engine, text

FIXTURES = [
    ("user_a@edxso.local", "SEED_USER_A_PASSWORD"),
    ("user_b@edxso.local", "SEED_USER_B_PASSWORD"),
    ("admin@edxso.local", "SEED_ADMIN_PASSWORD"),
]


def main() -> int:
    db_url = os.getenv("ADMIN_DATABASE_URL")
    if not db_url:
        host = os.getenv("POSTGRES_HOST", "localhost")
        port = os.getenv("POSTGRES_PORT", "5432")
        db = os.getenv("POSTGRES_DB", "edxso_studio")
        user = os.getenv("POSTGRES_USER", "edxso_admin")
        pw = os.getenv("POSTGRES_PASSWORD", "")
        if not pw:
            raise SystemExit("ERROR: Set ADMIN_DATABASE_URL or POSTGRES_PASSWORD.")
        db_url = f"postgresql+psycopg://{user}:{pw}@{host}:{port}/{db}"

    engine = create_engine(db_url, future=True)
    with engine.begin() as conn:
        for email, env_var in FIXTURES:
            plain = os.getenv(env_var, "")
            if not plain or plain.startswith("CHANGE_ME"):
                raise SystemExit(f"ERROR: Set a real local-dev value for {env_var} in .env.")
            pw_hash = bcrypt.hashpw(plain.encode("utf-8"), bcrypt.gensalt(rounds=12)).decode("utf-8")
            result = conn.execute(
                text("UPDATE users SET password_hash = :h WHERE email = :e"),
                {"h": pw_hash, "e": email},
            )
            print(f"Updated password hash for {email} (rows={result.rowcount})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
