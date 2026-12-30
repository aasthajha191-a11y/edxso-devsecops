# Runbook: Security & Reliability Incident Response

Applies to: **API outage, runaway credit drain / double-billing, suspected IDOR / cross-tenant leak, brute-force / scraping spike, or leaked secret.**

---

## 1. Triage (First 5 Minutes)
- Assign roles: **Incident Commander (IC)**, **Technical Responder**, **Comms Lead**.
- Check severity:
  - `SEV-1`: Confirmed cross-tenant data exposure, leaked production secret, active billing corruption, or total outage of `/api/generate`.
  - `SEV-2`: Elevated 5xx (>5%), worker failure spike (>20%), or sustained scraping/rate-limit abuse degrading latency.
- Check live dashboards & alerts:
  - Grafana: `http://localhost:3000` (panel rows: API Status, Latency, Auth Failures, Authz Denials, Rate Limits).
  - Prometheus Alerts: `http://localhost:9090/alerts`.
  - Identify offending `request_id`, `job_id`, or `actor_user_id`:
    ```bash
    docker compose --env-file .env -f infra/docker-compose.yml logs --since 15m api worker | grep "<request_id_or_job_id>"
    ```

## 2. Contain (Stop the Bleeding)
Choose the minimal containment action matching the threat:
- **Runaway job cost / double-billing:** Gate `POST /api/generate` with HTTP `503` at Nginx edge and reload (`nginx -s reload`). Do NOT kill PostgreSQL.
- **Credential stuffing / compromised JWT signing key:** Rotate `JWT_SECRET_KEY` in `.env` and restart `api` — immediately invalidates **all** active JWTs globally.
- **Abusive IP / scraper / AI agent burst:** Lower `limit_req` rate or add temporary `deny <IP>;` rule in `infra/nginx/nginx.conf`, validate with `nginx -t`, and reload.
- **Worker crash loop / queue poison message:** Pause worker (`docker compose stop worker`), inspect Redis queue length, preserve task payload before clearing.
- **Suspected leaked secret in git:** **Assume compromised.** Rotate immediately (DB passwords, `REDIS_PASSWORD`, `JWT_SECRET_KEY`, Grafana password) before scrubbing git history.

## 3. Preserve Evidence (Before Mutating State!)
Never overwrite logs or run destructive DB deletes during triage:
```bash
mkdir -p reports/incident-$(date +%Y%m%d-%H%M)
OUT=reports/incident-$(date +%Y%m%d-%H%M)

# Export container logs (JSON with request_id / job_id)
docker compose --env-file .env -f infra/docker-compose.yml logs --no-color > "$OUT/compose-logs.txt"

# Capture read-only credit audit BEFORE running --apply
docker compose --env-file .env -f infra/docker-compose.yml exec -T \
  -e ADMIN_DATABASE_URL="postgresql+psycopg://${POSTGRES_USER}:${POSTGRES_PASSWORD}@postgres:5432/${POSTGRES_DB}" \
  api python - < scripts/reconcile_credits.py > "$OUT/reconcile-dryrun.txt"

# Snapshot recent audit_logs
docker compose --env-file .env -f infra/docker-compose.yml exec -T postgres \
  psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
  -c "\copy (SELECT * FROM audit_logs ORDER BY created_at DESC LIMIT 5000) TO STDOUT CSV HEADER" \
  > "$OUT/audit_logs_snapshot.csv"
```
Record UTC timestamps, hashes of exported evidence files (`sha256sum`), and affected `request_id`s.

## 4. Remediate & Recover
1. Apply targeted code/config fix (or roll back per [setup-deploy-rollback.md](setup-deploy-rollback.md)).
2. For stuck `QUEUED`/`PROCESSING` jobs or unrefunded non-completed jobs, run reconciliation:
   ```bash
   # Review dry-run output first!
   # Then apply idempotent healing:
   docker compose --env-file .env -f infra/docker-compose.yml exec -T \
     -e ADMIN_DATABASE_URL="postgresql+psycopg://${POSTGRES_USER}:${POSTGRES_PASSWORD}@postgres:5432/${POSTGRES_DB}" \
     api python - --apply < scripts/reconcile_credits.py
   ```
3. Run verification gates before reopening full traffic:
   - `python scripts/idor_test.py`
   - `python scripts/scraping_test.py`
   - `python scripts/reconcile_credits.py` (confirm exit `0`, zero drift)
4. Re-open edge traffic gradually and monitor Grafana for 30 minutes.

## 5. Communicate
- **Internal stakeholders (every 30 min during `SEV-1`):** State impact, what is known vs. unverified, active containment, and next update time. Never speculate on root cause prematurely.
- **Affected users (transparent, plain language):** Confirm whether credits were impacted, explain automatic refund/reconciliation status (zero charge for failed jobs), and disclose password/session rotation if auth was involved.
- **Regulatory / legal escalation:** If real customer PII/data exposure is ever confirmed outside this synthetic demo, escalate immediately to Security/Legal per breach notification timelines.

## 6. Post-Incident Review
Within 48 hours of resolving a `SEV-1` or `SEV-2`, publish a blameless postmortem following the structure of [postmortem-incident-1005.md](../postmortem-incident-1005.md) with dated action items, owners, and concrete verification checks.
