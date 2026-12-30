-- EDXSO AI Video Ad Generation Studio
-- PostgreSQL Schema with Row-Level Security (RLS) and atomic credit ledger invariants
-- Executed by the postgres superuser during container initialization.

CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- ── Roles (non-superuser so RLS is strictly enforced) ────────────────────────
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'edxso_app') THEN
        CREATE ROLE edxso_app WITH LOGIN NOBYPASSRLS NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD 'CHANGE_ME_STRONG_APP_DB_PASSWORD';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'edxso_worker') THEN
        CREATE ROLE edxso_worker WITH LOGIN NOBYPASSRLS NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD 'CHANGE_ME_STRONG_WORKER_DB_PASSWORD';
    END IF;
END $$;

-- ── Enums ────────────────────────────────────────────────────────────────────
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'user_role') THEN
        CREATE TYPE user_role AS ENUM ('user', 'admin');
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'job_status') THEN
        CREATE TYPE job_status AS ENUM ('QUEUED', 'PROCESSING', 'COMPLETED', 'FAILED', 'CANCELLED');
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'ledger_entry_type') THEN
        CREATE TYPE ledger_entry_type AS ENUM ('GRANT', 'DEBIT', 'REFUND', 'ADJUSTMENT');
    END IF;
END $$;

-- ── Tables ───────────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS users (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    email           TEXT NOT NULL UNIQUE,
    username        TEXT NOT NULL UNIQUE,
    password_hash   TEXT NOT NULL,
    role            user_role NOT NULL DEFAULT 'user',
    credit_balance  INTEGER NOT NULL DEFAULT 0 CHECK (credit_balance >= 0),
    is_active       BOOLEAN NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS jobs (
    id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id          UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    request_id       TEXT NOT NULL,
    idempotency_key  TEXT NOT NULL,
    prompt           TEXT NOT NULL CHECK (char_length(prompt) BETWEEN 5 AND 1000),
    aspect_ratio     TEXT NOT NULL DEFAULT '16:9' CHECK (aspect_ratio IN ('16:9', '9:16', '1:1')),
    duration_seconds INTEGER NOT NULL DEFAULT 15 CHECK (duration_seconds IN (10, 15, 30)),
    status           job_status NOT NULL DEFAULT 'QUEUED',
    credit_cost      INTEGER NOT NULL CHECK (credit_cost > 0),
    billed           BOOLEAN NOT NULL DEFAULT FALSE,
    retry_count      INTEGER NOT NULL DEFAULT 0 CHECK (retry_count >= 0),
    max_retries      INTEGER NOT NULL DEFAULT 3 CHECK (max_retries BETWEEN 0 AND 10),
    celery_task_id   TEXT,
    output_uri       TEXT,
    error_message    TEXT,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at       TIMESTAMPTZ,
    completed_at     TIMESTAMPTZ,
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- Prevent duplicate jobs on retries with the same client idempotency key per user
    CONSTRAINT uq_jobs_user_idempotency UNIQUE (user_id, idempotency_key)
);

CREATE INDEX IF NOT EXISTS idx_jobs_user_created ON jobs (user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_status_updated ON jobs (status, updated_at);
CREATE INDEX IF NOT EXISTS idx_jobs_request_id ON jobs (request_id);

-- Append-only immutable credit ledger
CREATE TABLE IF NOT EXISTS credits_ledger (
    id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id          UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    job_id           UUID REFERENCES jobs(id) ON DELETE RESTRICT,
    entry_type       ledger_entry_type NOT NULL,
    delta            INTEGER NOT NULL CHECK (delta <> 0),
    balance_after    INTEGER NOT NULL CHECK (balance_after >= 0),
    idempotency_key  TEXT NOT NULL UNIQUE,
    reason           TEXT NOT NULL,
    request_id       TEXT,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- Ensure sign matches entry type for accounting integrity
    CONSTRAINT chk_ledger_sign CHECK (
        (entry_type = 'DEBIT' AND delta < 0) OR
        (entry_type IN ('GRANT', 'REFUND') AND delta > 0) OR
        (entry_type = 'ADJUSTMENT')
    )
);

-- Enforce at most one DEBIT and one REFUND per job at the database level
CREATE UNIQUE INDEX IF NOT EXISTS uq_ledger_single_debit_per_job
    ON credits_ledger (job_id) WHERE entry_type = 'DEBIT' AND job_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_ledger_single_refund_per_job
    ON credits_ledger (job_id) WHERE entry_type = 'REFUND' AND job_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_ledger_user_created ON credits_ledger (user_id, created_at DESC);

CREATE TABLE IF NOT EXISTS audit_logs (
    id            BIGSERIAL PRIMARY KEY,
    actor_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    actor_role    TEXT NOT NULL DEFAULT 'anonymous',
    action        TEXT NOT NULL,
    resource_type TEXT NOT NULL,
    resource_id   TEXT,
    outcome       TEXT NOT NULL CHECK (outcome IN ('ALLOW', 'DENY', 'ERROR', 'INFO')),
    request_id    TEXT,
    job_id        UUID,
    ip_address    TEXT,
    user_agent    TEXT,
    metadata      JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_logs (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_actor ON audit_logs (actor_user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_request ON audit_logs (request_id);

-- ── Triggers: updated_at & append-only ledger/audit protection ───────────────
CREATE OR REPLACE FUNCTION set_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_users_updated_at ON users;
CREATE TRIGGER trg_users_updated_at
    BEFORE UPDATE ON users FOR EACH ROW EXECUTE FUNCTION set_updated_at();

DROP TRIGGER IF EXISTS trg_jobs_updated_at ON jobs;
CREATE TRIGGER trg_jobs_updated_at
    BEFORE UPDATE ON jobs FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE OR REPLACE FUNCTION forbid_mutation()
RETURNS TRIGGER AS $$
BEGIN
    RAISE EXCEPTION 'Table % is append-only; % is not permitted', TG_TABLE_NAME, TG_OP;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_credits_ledger_immutable ON credits_ledger;
CREATE TRIGGER trg_credits_ledger_immutable
    BEFORE UPDATE OR DELETE ON credits_ledger FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

DROP TRIGGER IF EXISTS trg_audit_logs_immutable ON audit_logs;
CREATE TRIGGER trg_audit_logs_immutable
    BEFORE UPDATE OR DELETE ON audit_logs FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

-- ── RLS Helper Functions ─────────────────────────────────────────────────────
-- Session context is populated per transaction by the API via set_config(..., true).
CREATE OR REPLACE FUNCTION app_current_user_id()
RETURNS UUID AS $$
    SELECT NULLIF(current_setting('app.current_user_id', true), '')::UUID;
$$ LANGUAGE sql STABLE;

CREATE OR REPLACE FUNCTION app_is_admin()
RETURNS BOOLEAN AS $$
    SELECT COALESCE(current_setting('app.current_role', true), '') = 'admin';
$$ LANGUAGE sql STABLE;

CREATE OR REPLACE FUNCTION app_is_worker()
RETURNS BOOLEAN AS $$
    SELECT current_user = 'edxso_worker' OR COALESCE(current_setting('app.is_worker', true), '') = 'true';
$$ LANGUAGE sql STABLE;

-- Narrow SECURITY DEFINER helper so login can look up a single account by email
-- without granting broad SELECT on the users table to anonymous requests.
CREATE OR REPLACE FUNCTION lookup_user_for_login(p_email TEXT)
RETURNS TABLE (
    id UUID,
    email TEXT,
    username TEXT,
    password_hash TEXT,
    role user_role,
    credit_balance INTEGER,
    is_active BOOLEAN
)
LANGUAGE sql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
    SELECT u.id, u.email, u.username, u.password_hash, u.role, u.credit_balance, u.is_active
    FROM public.users u
    WHERE lower(u.email) = lower(p_email)
    LIMIT 1;
$$;

REVOKE ALL ON FUNCTION lookup_user_for_login(TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lookup_user_for_login(TEXT) TO edxso_app;

-- Narrow SECURITY DEFINER helper for self-registration (always assigns role='user').
CREATE OR REPLACE FUNCTION register_user(
    p_email TEXT,
    p_username TEXT,
    p_password_hash TEXT,
    p_initial_credits INTEGER
)
RETURNS TABLE (id UUID, email TEXT, username TEXT, role user_role, credit_balance INTEGER)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_user_id UUID;
BEGIN
    IF p_initial_credits < 0 OR p_initial_credits > 500 THEN
        RAISE EXCEPTION 'Invalid initial credit grant: %', p_initial_credits;
    END IF;

    INSERT INTO public.users (email, username, password_hash, role, credit_balance)
    VALUES (lower(p_email), p_username, p_password_hash, 'user', p_initial_credits)
    RETURNING users.id INTO v_user_id;

    IF p_initial_credits > 0 THEN
        INSERT INTO public.credits_ledger (
            user_id, job_id, entry_type, delta, balance_after, idempotency_key, reason
        ) VALUES (
            v_user_id, NULL, 'GRANT', p_initial_credits, p_initial_credits,
            'signup-grant:' || v_user_id::TEXT, 'Initial synthetic signup credits'
        );
    END IF;

    RETURN QUERY
    SELECT u.id, u.email, u.username, u.role, u.credit_balance
    FROM public.users u
    WHERE u.id = v_user_id;
END;
$$;

REVOKE ALL ON FUNCTION register_user(TEXT, TEXT, TEXT, INTEGER) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION register_user(TEXT, TEXT, TEXT, INTEGER) TO edxso_app;

-- ── Enable & Force Row-Level Security ────────────────────────────────────────
ALTER TABLE users ENABLE ROW LEVEL SECURITY;
ALTER TABLE users FORCE ROW LEVEL SECURITY;

ALTER TABLE jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE jobs FORCE ROW LEVEL SECURITY;

ALTER TABLE credits_ledger ENABLE ROW LEVEL SECURITY;
ALTER TABLE credits_ledger FORCE ROW LEVEL SECURITY;

ALTER TABLE audit_logs ENABLE ROW LEVEL SECURITY;
ALTER TABLE audit_logs FORCE ROW LEVEL SECURITY;

-- USERS policies
DROP POLICY IF EXISTS users_select_self_or_admin ON users;
CREATE POLICY users_select_self_or_admin ON users
    FOR SELECT
    USING (id = app_current_user_id() OR app_is_admin() OR app_is_worker());

DROP POLICY IF EXISTS users_update_self_or_admin ON users;
CREATE POLICY users_update_self_or_admin ON users
    FOR UPDATE
    USING (id = app_current_user_id() OR app_is_admin() OR app_is_worker())
    WITH CHECK (id = app_current_user_id() OR app_is_admin() OR app_is_worker());

-- JOBS policies
DROP POLICY IF EXISTS jobs_select_own_or_admin ON jobs;
CREATE POLICY jobs_select_own_or_admin ON jobs
    FOR SELECT
    USING (user_id = app_current_user_id() OR app_is_admin() OR app_is_worker());

DROP POLICY IF EXISTS jobs_insert_own ON jobs;
CREATE POLICY jobs_insert_own ON jobs
    FOR INSERT
    WITH CHECK (user_id = app_current_user_id() OR app_is_admin());

DROP POLICY IF EXISTS jobs_update_own_or_admin ON jobs;
CREATE POLICY jobs_update_own_or_admin ON jobs
    FOR UPDATE
    USING (user_id = app_current_user_id() OR app_is_admin() OR app_is_worker())
    WITH CHECK (user_id = app_current_user_id() OR app_is_admin() OR app_is_worker());

-- CREDITS_LEDGER policies (append-only: no UPDATE/DELETE policies granted)
DROP POLICY IF EXISTS ledger_select_own_or_admin ON credits_ledger;
CREATE POLICY ledger_select_own_or_admin ON credits_ledger
    FOR SELECT
    USING (user_id = app_current_user_id() OR app_is_admin() OR app_is_worker());

DROP POLICY IF EXISTS ledger_insert_worker_or_admin ON credits_ledger;
CREATE POLICY ledger_insert_worker_or_admin ON credits_ledger
    FOR INSERT
    WITH CHECK (app_is_admin() OR app_is_worker());

-- AUDIT_LOGS policies (insert allowed for API/worker; read restricted to admins)
DROP POLICY IF EXISTS audit_insert_any_app ON audit_logs;
CREATE POLICY audit_insert_any_app ON audit_logs
    FOR INSERT
    WITH CHECK (TRUE);

DROP POLICY IF EXISTS audit_select_admin_only ON audit_logs;
CREATE POLICY audit_select_admin_only ON audit_logs
    FOR SELECT
    USING (app_is_admin());

-- ── Grants (least privilege) ─────────────────────────────────────────────────
GRANT USAGE ON SCHEMA public TO edxso_app, edxso_worker;

GRANT SELECT ON users TO edxso_app;
GRANT SELECT, UPDATE (credit_balance, updated_at) ON users TO edxso_worker;
GRANT SELECT, INSERT, UPDATE ON jobs TO edxso_app;
GRANT SELECT, UPDATE ON jobs TO edxso_worker;

GRANT SELECT ON credits_ledger TO edxso_app;
GRANT SELECT, INSERT ON credits_ledger TO edxso_worker;
GRANT SELECT, INSERT ON audit_logs TO edxso_app, edxso_worker;
GRANT USAGE, SELECT ON SEQUENCE audit_logs_id_seq TO edxso_app, edxso_worker;

-- Explicitly revoke destructive privileges
REVOKE DELETE, TRUNCATE ON users, jobs, credits_ledger, audit_logs FROM edxso_app, edxso_worker;
