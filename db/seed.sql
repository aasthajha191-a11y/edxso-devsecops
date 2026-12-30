-- Synthetic Seed Data for Local Dev / Testing ONLY
-- DO NOT run in production. Passwords are NOT stored in plaintext.
-- To set usable local dev passwords after container startup, run:
--   docker compose exec api python /app/scripts/seed_dev_users.py
-- (which reads SEED_USER_A_PASSWORD, SEED_USER_B_PASSWORD, SEED_ADMIN_PASSWORD from .env).
--
-- Fixed deterministic UUIDs make IDOR / RLS verification reproducible.

INSERT INTO users (id, email, username, password_hash, role, credit_balance, is_active)
VALUES
    (
        '11111111-1111-4111-8111-111111111111',
        'user_a@edxso.local',
        'user_a',
        '$2b$12$PLACEHOLDER_RUN_SEED_SCRIPT_TO_SET_PASSWORD_HASH_0001',
        'user',
        100,
        TRUE
    ),
    (
        '22222222-2222-4222-8222-222222222222',
        'user_b@edxso.local',
        'user_b',
        '$2b$12$PLACEHOLDER_RUN_SEED_SCRIPT_TO_SET_PASSWORD_HASH_0002',
        'user',
        100,
        TRUE
    ),
    (
        '99999999-9999-4999-8999-999999999999',
        'admin@edxso.local',
        'admin',
        '$2b$12$PLACEHOLDER_RUN_SEED_SCRIPT_TO_SET_PASSWORD_HASH_0003',
        'admin',
        1000,
        TRUE
    )
ON CONFLICT (id) DO NOTHING;

-- Initial immutable credit grants (matching starting credit_balance)
INSERT INTO credits_ledger (user_id, job_id, entry_type, delta, balance_after, idempotency_key, reason, request_id)
VALUES
    (
        '11111111-1111-4111-8111-111111111111',
        NULL,
        'GRANT',
        100,
        100,
        'seed-grant:11111111-1111-4111-8111-111111111111',
        'Synthetic initial credit grant for user_a',
        'seed-init'
    ),
    (
        '22222222-2222-4222-8222-222222222222',
        NULL,
        'GRANT',
        100,
        100,
        'seed-grant:22222222-2222-4222-8222-222222222222',
        'Synthetic initial credit grant for user_b',
        'seed-init'
    ),
    (
        '99999999-9999-4999-8999-999999999999',
        NULL,
        'GRANT',
        1000,
        1000,
        'seed-grant:99999999-9999-4999-8999-999999999999',
        'Synthetic initial credit grant for admin',
        'seed-init'
    )
ON CONFLICT (idempotency_key) DO NOTHING;

-- Starting credit grants above equal each user's credit_balance so the ledger
-- invariant SUM(delta) == credit_balance holds out of the box.
