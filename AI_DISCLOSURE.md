# AI Tool Disclosure (`AI_DISCLOSURE.md`)

In accordance with engineering transparency and assignment integrity rules, this file documents how AI coding assistance was used to build `edxso-devsecops-assignment` and which items **must be independently verified by a human engineer** before submission or any real deployment.

## Tools Used
- **Antigravity AI Assistant** (code generation, architecture scaffolding, documentation drafting, local static validation).

## Components Assisted
| Area | AI Assistance Provided | Human Verification Required |
| :--- | :--- | :--- |
| **Database Schema & RLS (`db/`)** | Drafted PostgreSQL 16 schema, `FORCE ROW LEVEL SECURITY` policies, `SECURITY DEFINER` auth helpers, append-only triggers, synthetic seed fixtures. | Run `docker compose up`, verify non-superuser role `edxso_app` cannot read another user's rows directly via `psql` without setting `app.current_user_id`. Confirm `edxso_worker` password sync script executes cleanly on fresh volume. |
| **FastAPI Backend (`api/`)** | Implemented JWT auth (HS256 pinned), bcrypt hashing, RBAC, `SELECT ... FOR UPDATE` credit reservation check, idempotent `POST /api/generate`, structured JSON logging, Prometheus `/metrics`, unit tests. | Execute `pytest`, test concurrent `POST /api/generate` race conditions against real PostgreSQL, confirm `402`/`200`/`202`/`429` behavior under load. |
| **Celery Worker (`worker/`)** | Implemented 30–90s simulated video render task, atomic completion + debit transaction, duplicate-delivery idempotency, worker Prometheus server. | Verify Celery prefork metrics port binding behavior in Docker, confirm `retry` and `reconcile_credits.py` recover killed workers cleanly. |
| **Frontend (`web/`)** | Static dark-mode studio UI (zero CDN, zero inline JS), strict CSP headers, startup `PUBLIC_API_BASE_URL` validation script (`entrypoint.sh`). | Verify UI in browser end-to-end against `http://localhost:8080`, confirm CSP reports zero console violations, confirm container exits non-zero when `APP_ENV=production` and `PUBLIC_API_BASE_URL=http://localhost:8080`. |
| **Infra & Observability (`infra/`)** | Docker Compose stack, Nginx rate-limit/header/UA filter config, Prometheus scrape & alert rules (4 ops + 3 security), Grafana provisioning & dashboard JSON. | Run `docker compose up -d --build`, check Prometheus `/targets` all UP, confirm Grafana dashboard panels render real series with no datasource UID errors. |
| **Security & Load Scripts (`scripts/`)** | Drafted `load_test.js` (k6), `scraping_test.py`, `idor_test.py`, `reconcile_credits.py`, `seed_dev_users.py`. | Execute all scripts against the live local Docker stack and replace `[PENDING — RUN COMMAND TO POPULATE]` placeholders with actual captured outputs. |
| **CI/CD & Docs (`.github/`, `docs/`)** | Drafted GitHub Actions workflow, security gate policy, Mermaid diagrams, postmortem, findings register template, load test report template, methodology, runbooks, AI-agent exposure answer. | Push to GitHub to run real Gitleaks, `pip-audit`, and Trivy scans. Review and customize fictional postmortem details/owners before presenting. |

## Strict Integrity Commitments
- **Zero fabricated metrics:** No load-test numbers, latency percentiles, vulnerability counts, scan logs, or screenshots were invented. Every runtime-dependent result is explicitly marked `[PENDING — RUN COMMAND TO POPULATE]`.
- **Zero hardcoded secrets:** Only `CHANGE_ME_*` placeholders exist in `.env.example` and `db/init.sql`.
- **Local-only synthetic data:** All test scripts enforce localhost target validation and refuse to target external hosts.
