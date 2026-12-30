# Runbook: Setup, Deployment & Rollback

## 1. Prerequisites
- Docker Engine `>= 24` with Docker Compose v2 (`docker compose version`)
- `python >= 3.11` (for running local verification scripts or unit tests)
- `k6` (optional — for `scripts/load_test.js`)
- Local ports free on `127.0.0.1`: `8080` (Edge), `9090` (Prometheus), `3000` (Grafana)

---

## 2. Environment Configuration
1. Copy the template:
   ```bash
   cp .env.example .env
   ```
2. Replace **every** `CHANGE_ME_*` value with strong unique random secrets:
   ```bash
   python -c "import secrets; print(secrets.token_urlsafe(48))"
   ```
3. Ensure `DATABASE_URL` matches `APP_DB_PASSWORD`, `WORKER_DATABASE_URL` matches `WORKER_DB_PASSWORD`, and `REDIS_URL`/`CELERY_*` match `REDIS_PASSWORD`.
4. **Production guardrails:** When setting `APP_ENV=production`, both `api` and `web` will refuse to start if:
   - `JWT_SECRET_KEY` is shorter than 32 chars or starts with `CHANGE_ME`.
   - `DATABASE_URL` contains `CHANGE_ME`.
   - `CORS_ALLOWED_ORIGINS` contains `*` or `localhost` / `127.0.0.1`.
   - `PUBLIC_API_BASE_URL` uses `localhost`, `127.0.0.1`, or plaintext `http://`.

---

## 3. Initial Startup & Seed Verification
> Always pass `--env-file .env` when running from the repository root because `docker-compose.yml` lives under `infra/`.

```bash
# Validate Compose syntax & required variables
docker compose --env-file .env -f infra/docker-compose.yml config -q

# Build images and start all 8 services
docker compose --env-file .env -f infra/docker-compose.yml up -d --build

# Check health status
docker compose --env-file .env -f infra/docker-compose.yml ps
```

### Initialize Synthetic Dev User Passwords (Local Dev Only)
`db/seed.sql` intentionally stores placeholder hashes (no plaintext passwords committed). Set real local-dev hashes from `.env`:
```bash
docker compose --env-file .env -f infra/docker-compose.yml exec -T \
  -e ADMIN_DATABASE_URL="postgresql+psycopg://${POSTGRES_USER}:${POSTGRES_PASSWORD}@postgres:5432/${POSTGRES_DB}" \
  api python - < scripts/seed_dev_users.py
```

### Smoke Check
```bash
curl -sS http://localhost:8080/health/live
curl -sS http://localhost:8080/health/ready
curl -sS -o /dev/null -w "%{http_code}\n" http://localhost:8080/metrics   # Expected: 403
```

---

## 4. Deployment Procedure (Zero-Surprise Updates)
1. Confirm GitHub Actions CI passes all blocking gates (`lint-and-unit-tests`, `secret-scan-gitleaks`, `dependency-scan`, `container-build-and-scan`).
2. Tag the release commit or image SHA (avoid deploying mutable `:latest` tags in staging/prod).
3. Back up PostgreSQL before any schema migration:
   ```bash
   docker compose --env-file .env -f infra/docker-compose.yml exec -T postgres \
     pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB" > "backup-$(date +%Y%m%d-%H%M%S).sql"
   ```
4. Roll forward stateless services cleanly:
   ```bash
   docker compose --env-file .env -f infra/docker-compose.yml up -d --build api worker web edge
   ```
5. Run post-deploy checks:
   - `curl -sf http://localhost:8080/health/ready`
   - `python scripts/idor_test.py`
   - `python scripts/reconcile_credits.py` (confirm exit `0`, zero drift)
   - Watch Grafana `API Request Rate` and `API Latency p95` for 10 minutes.

---

## 5. Rollback Procedure
Use rollback immediately if `ApiHighErrorRate` fires, `health/ready` fails, or `reconcile_credits.py` detects ledger drift after deployment.

1. **Application Rollback (code/config regression):**
   ```bash
   git checkout <PREVIOUS_KNOWN_GOOD_TAG_OR_SHA>
   docker compose --env-file .env -f infra/docker-compose.yml up -d --build api worker web edge
   ```
2. **Pause New Expensive Jobs (if queue/billing incident is active):**
   Temporarily comment/return `503` on `location = /api/generate` in `infra/nginx/nginx.conf` and reload edge:
   ```bash
   docker compose --env-file .env -f infra/docker-compose.yml exec edge nginx -t && \
   docker compose --env-file .env -f infra/docker-compose.yml exec edge nginx -s reload
   ```
3. **Database Recovery (only if schema corruption occurred):**
   Stop `api` and `worker`, restore the verified pre-deploy `pg_dump` backup into a clean DB, re-run `reconcile_credits.py` (`--dry-run` first), then restart `api` and `worker`.
4. **Verify Recovery:** Confirm `/health/ready` is `200`, Prometheus targets are `UP`, and ledger drift count is `0`.

## 6. Clean Teardown (Local Dev)
```bash
# Stop containers (preserves volumes)
docker compose --env-file .env -f infra/docker-compose.yml down

# Full wipe including synthetic DB & metrics volumes (destructive!)
docker compose --env-file .env -f infra/docker-compose.yml down -v
```

## 7. Known Limitations (Local Compose Stack)
- **Single-node PostgreSQL & Redis:** No HA replication or automated offsite backup; suitable for local verification/demo only.
- **No TLS termination at local edge:** `edge` serves HTTP on `127.0.0.1:8080`; production must terminate TLS 1.2+ at a managed load balancer/CDN with HSTS.
- **Simulated rendering:** Celery worker sleeps `30–90s` instead of invoking a paid video-generation API.
- **Windows Docker Desktop caveat:** On machines without WSL2 enabled (or <4 GB VM RAM allocated), Docker Desktop's built-in Linux VM can stall when starting 8 containers simultaneously. Allocate `>= 4 GB` RAM (or install WSL2) before running load tests.
- **Host security scanners:** If Windows Application Control blocks local `trivy.exe`, run Trivy, Gitleaks, and k6 via their official Docker images (see commands in `README.md`).
