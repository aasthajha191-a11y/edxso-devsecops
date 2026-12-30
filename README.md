# EDXSO DevSecOps & Product Security — Assignment 1

Production-readiness, security hardening, and IP protection reference implementation for a simulated **AI Video Ad Generation Studio** (30–90 second async jobs, credit-based billing, synthetic data only).

> **Evidence Integrity Notice:** No benchmark numbers, scan results, or screenshots are fabricated. Run the commands below against your local Docker stack to replace `[PENDING — RUN COMMAND TO POPULATE]` placeholders with verified outputs.

## Executive Summary
This repository demonstrates end-to-end DevSecOps engineering across eight layers:
1. **Database integrity & tenant isolation:** PostgreSQL 16 with `FORCE ROW LEVEL SECURITY`, least-privilege non-superuser roles (`edxso_app`, `edxso_worker`), append-only immutable `credits_ledger` & `audit_logs`, and unique single-debit/single-refund partial indexes.
2. **Atomic, idempotent billing:** Credits are **never** deducted on `POST /api/generate` or retries. Concurrent requests lock `users` via `SELECT ... FOR UPDATE` to validate available (balance minus in-flight reserved) credits; actual debit happens **solely** inside the worker transaction that transitions a job to `COMPLETED`.
3. **Edge & API defense-in-depth:** Nginx reverse proxy with rate-limiting zones, security headers, external `/metrics` blocking, and simulated bot UA filtering — paired with API-level Redis sliding-window rate limits, pinned `HS256` JWTs, `bcrypt` password hashing, RBAC, and bounded pagination.
4. **Traceability & observability:** Sanitized `X-Request-ID` and `job_id` propagated through Nginx → FastAPI → Redis/Celery → Worker → PostgreSQL `audit_logs` in structured JSON logs, plus Prometheus (`4` operational + `3` security alerts) and pre-provisioned Grafana dashboards.
5. **CI/CD security gates:** GitHub Actions pipeline running Ruff lint, JS syntax check, `pytest`, Gitleaks secret scanning, `pip-audit`, and Trivy filesystem + container image scans with documented BLOCK vs. WARN rules.

## Quickstart (Local Docker Compose)

```bash
# 1. Configure environment (replace all CHANGE_ME_* values with strong random values)
cp .env.example .env

# 2. Build and start the full stack (pass --env-file .env from repo root)
docker compose --env-file .env -f infra/docker-compose.yml up -d --build

# 3. Verify container health
docker compose --env-file .env -f infra/docker-compose.yml ps

# 4. Populate synthetic dev password hashes from .env (user_a, user_b, admin)
docker compose --env-file .env -f infra/docker-compose.yml exec -T \
  -e ADMIN_DATABASE_URL="postgresql+psycopg://${POSTGRES_USER}:${POSTGRES_PASSWORD}@postgres:5432/${POSTGRES_DB}" \
  api python - < scripts/seed_dev_users.py
```

### Local Access URLs (bound to `127.0.0.1` only)
- **Web Studio (via Nginx Edge):** `http://localhost:8080`
- **Prometheus:** `http://localhost:9090`
- **Grafana:** `http://localhost:3000` (credentials from `.env`)

### Verification Commands
```bash
# Unit tests (no Docker required)
cd api && pytest -v

# IDOR, RBAC & idempotency verification (local stack running)
python scripts/idor_test.py

# Controlled scraping / bot-defense / pagination cap probe (local stack running)
python scripts/scraping_test.py

# Credit ledger & stuck-job audit (read-only dry run)
python scripts/reconcile_credits.py

# k6 load test (50 concurrent users calling POST /api/generate)
k6 run -e BASE_URL=http://localhost:8080 \
       -e USER_EMAIL=user_a@edxso.local \
       -e USER_PASSWORD="$SEED_USER_A_PASSWORD" \
       --summary-export reports/k6-summary.json \
       scripts/load_test.js
```

## Deliverable Checklist

| Deliverable | Path | Status |
| :--- | :--- | :--- |
| CI/CD Pipeline (lint, test, Gitleaks, pip-audit, Trivy) | [.github/workflows/ci-cd.yml](.github/workflows/ci-cd.yml) | Built (live run `[PENDING]`) |
| Security Gates (BLOCK vs WARN) | [.github/workflows/security-gates.md](.github/workflows/security-gates.md) | Complete |
| FastAPI Backend (Auth/RBAC/Ledger/Metrics) | [api/](api/) | Complete |
| Celery Worker (30–90s Sim + Atomic Billing) | [worker/](worker/) | Complete |
| Minimal Frontend Studio (Env-Validated URL) | [web/](web/) | Complete |
| PostgreSQL Schema + FORCE RLS | [db/init.sql](db/init.sql) | Complete |
| Synthetic Seed Data (`user_a`, `user_b`, `admin`) | [db/seed.sql](db/seed.sql) | Complete |
| Docker Compose Full Stack | [infra/docker-compose.yml](infra/docker-compose.yml) | Complete |
| Nginx Edge Layer (Rate Limit, Headers, Bot UA) | [infra/nginx/nginx.conf](infra/nginx/nginx.conf) | Complete |
| Prometheus Config & Alert Rules (4 ops + 3 sec) | [infra/prometheus/](infra/prometheus/) | Complete |
| Grafana Provisioning & Dashboard JSON | [infra/grafana/provisioning/](infra/grafana/provisioning/) | Complete |
| k6 Load Test (50 VUs) | [scripts/load_test.js](scripts/load_test.js) | Complete (run `[PENDING]`) |
| Controlled Scraping Probe | [scripts/scraping_test.py](scripts/scraping_test.py) | Complete (run `[PENDING]`) |
| Automated IDOR / Authz Isolation Suite | [scripts/idor_test.py](scripts/idor_test.py) | Complete (run `[PENDING]`) |
| Credit Reconciliation Script | [scripts/reconcile_credits.py](scripts/reconcile_credits.py) | Complete |
| System Architecture Mermaid Diagram | [docs/architecture/system-architecture.mmd](docs/architecture/system-architecture.mmd) | Complete |
| Security Trust Boundary Mermaid Diagram | [docs/architecture/security-trust-boundary.mmd](docs/architecture/security-trust-boundary.mmd) | Complete |
| Blameless Postmortem (Incident 1005) | [docs/postmortem-incident-1005.md](docs/postmortem-incident-1005.md) | Complete |
| Findings Register | [docs/findings-register.md](docs/findings-register.md) | Complete |
| Load Test Report Template | [docs/load-test-report.md](docs/load-test-report.md) | Template ready (`[PENDING]` live metrics) |
| Security Methodology | [docs/security-methodology.md](docs/security-methodology.md) | Complete |
| Setup, Deploy & Rollback Runbook | [docs/runbooks/setup-deploy-rollback.md](docs/runbooks/setup-deploy-rollback.md) | Complete |
| Incident Response Runbook | [docs/runbooks/incident-response.md](docs/runbooks/incident-response.md) | Complete |
| AI Browser Agent Exposure Answer | [docs/ai-agent-exposure-answer.md](docs/ai-agent-exposure-answer.md) | Complete |
| Env Template & Gitleaks Config | [.env.example](.env.example), [.gitleaks.toml](.gitleaks.toml) | Complete |
| AI Tool Disclosure | [AI_DISCLOSURE.md](AI_DISCLOSURE.md) | Complete |
