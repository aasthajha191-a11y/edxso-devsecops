# Load Test Report — 50 Concurrent Users (`POST /api/generate`)

> **Truthfulness Policy:** Every live metric cell below is intentionally set to `[PENDING — RUN COMMAND TO POPULATE]`. Never fabricate latency, RPS, or error percentages. Run the commands in Section 3 and populate directly from `reports/k6-summary.json` and Prometheus.

---

## 1. Test Objective & Methodology
Validate that the EDXSO AI Video Ad Generation Studio architecture sustains **50 concurrent virtual users (VUs)** calling `POST /api/generate` (with 30–90s simulated async backend workers) without:
- Cascading HTTP `5xx` errors or reverse-proxy timeouts (`504`).
- Duplicate job creation on retried `Idempotency-Key` requests.
- Race-condition credit over-spending or double-billing.
- Database balance drift (`users.credit_balance != SUM(credits_ledger.delta)`).

### k6 Profile (`scripts/load_test.js`)
- **Ramp-up:** 5 → 25 VUs (15s) → 50 VUs sustained (45s) → 0 VUs ramp-down (15s).
- **Per-iteration actions:** `POST /api/generate` (with unique `Idempotency-Key` and `X-Request-ID`), replay verification on every 10th iteration, `GET /api/jobs?limit=10`, 1s think time.
- **Pass Thresholds:** `edxso_http_5xx_rate < 2%`, overall `p95 < 2000ms`, `POST /api/generate p95 < 1500ms`.

---

## 2. Test Environment Specifications
| Parameter | Value |
| :--- | :--- |
| Host OS / Architecture | `Microsoft Windows 11 Pro 10.0.26300 (64-bit)` *(measured)* |
| CPU Cores / RAM | `8` logical CPUs, `15.73 GB` host RAM *(measured)* |
| Docker Desktop / Engine Version | `Docker 29.10.2` (VM: `8 CPUs`, `~1.92 GB` / `2058280960 B` RAM), `Docker Compose v5.8.1` *(measured)* |
| Stack Commit SHA | `[PENDING — RUN COMMAND TO POPULATE]` |
| Worker Concurrency | `4` (Celery prefork default in `worker/Dockerfile`) |
| Simulated Video Render Time | `SIM_MIN_SECONDS=30`, `SIM_MAX_SECONDS=90` |
| API DB Pool Size | `pool_size=15, max_overflow=15` |
| Active Rate Limits (After Hardening) | Nginx `12r/m` (`burst=10`) on `/api/generate`; API `10r/m` per user |

---

## 3. Exact Commands to Execute
```bash
mkdir -p reports

# Run against local Docker Compose stack (ensure seed_dev_users.py ran first)
k6 run \
  -e BASE_URL=http://localhost:8080 \
  -e USER_EMAIL=user_a@edxso.local \
  -e USER_PASSWORD="$SEED_USER_A_PASSWORD" \
  -e EXPECT_RATE_LIMIT=true \
  --summary-export reports/k6-summary.json \
  scripts/load_test.js

# Verify zero billing/ledger drift after the test finishes
python scripts/reconcile_credits.py
```

---

## 4. Before vs. After Comparison Table

| Metric | Baseline (Unthrottled / Pre-Hardening Reference) | After Hardening (50 VUs, Rate Limits + Idempotency + Async Queue) | Target / SLA |
| :--- | :--- | :--- | :--- |
| Total Requests | `[PENDING — RUN COMMAND TO POPULATE]` | `[PENDING — RUN COMMAND TO POPULATE]` | N/A |
| Throughput (req/s) | `[PENDING — RUN COMMAND TO POPULATE]` | `[PENDING — RUN COMMAND TO POPULATE]` | Report observed |
| Latency `p50` (ms) | `[PENDING — RUN COMMAND TO POPULATE]` | `[PENDING — RUN COMMAND TO POPULATE]` | `< 250ms` |
| Latency `p95` (ms) | `[PENDING — RUN COMMAND TO POPULATE]` | `[PENDING — RUN COMMAND TO POPULATE]` | `< 1500ms` |
| Latency `p99` (ms) | `[PENDING — RUN COMMAND TO POPULATE]` | `[PENDING — RUN COMMAND TO POPULATE]` | `< 2500ms` |
| HTTP `202` Accepted Jobs | `[PENDING — RUN COMMAND TO POPULATE]` | `[PENDING — RUN COMMAND TO POPULATE]` | Report observed |
| HTTP `200` Idempotent Replays | `[PENDING — RUN COMMAND TO POPULATE]` | `[PENDING — RUN COMMAND TO POPULATE]` | 100% same `job_id` |
| HTTP `402` Insufficient Credits | `[PENDING — RUN COMMAND TO POPULATE]` | `[PENDING — RUN COMMAND TO POPULATE]` | Expected when reserved >= balance |
| HTTP `429` Rate Limited | `[PENDING — RUN COMMAND TO POPULATE]` | `[PENDING — RUN COMMAND TO POPULATE]` | Expected protection signal |
| HTTP `5xx` Error Rate (%) | `[PENDING — RUN COMMAND TO POPULATE]` | `[PENDING — RUN COMMAND TO POPULATE]` | `< 2%` |
| Duplicate Debits Detected | `[PENDING — RUN COMMAND TO POPULATE]` | `[PENDING — RUN COMMAND TO POPULATE]` | **0** |
| Ledger Drift Users (`reconcile_credits.py`) | `[PENDING — RUN COMMAND TO POPULATE]` | `[PENDING — RUN COMMAND TO POPULATE]` | **0** |

---

## 5. Expected Bottlenecks & Scaling Analysis
Even before running k6, architectural analysis identifies these real bottlenecks for 30–90s video workloads:
1. **Worker Concurrency Ceiling (`concurrency=4`):** With mean render time of `60s`, sustained throughput of 4 workers is ~`4 jobs/min` (`0.067 jobs/s`). API submission stays fast (`202 Accepted` in milliseconds) because Redis/Celery decouple HTTP from rendering, so **queue depth grows** linearly whenever arrival rate exceeds `4/min`. Mitigation: autoscale GPU/video worker replicas on Celery queue depth (KEDA/ECS target tracking) and enforce per-tier concurrency quotas.
2. **Per-User `SELECT ... FOR UPDATE` Contention:** When all 50 k6 VUs authenticate as a single user (`user_a`), PostgreSQL serializes `POST /api/generate` credit reservation checks on one `users` row. In real traffic distributed across 50 distinct accounts, lock contention is negligible; in single-account load tests, measure p95 DB wait time.
3. **Single-IP Rate Limit Bucket in Local Load Tests:** Running k6 from one host IP shares a single Nginx `limit_req_zone` key (`$binary_remote_addr`). Thus many requests return `429` quickly — proving edge protection works. To measure pure API/DB saturation, compare against a run with multiple source accounts/IPs or a staging unthrottled run.
4. **Redis Single-Node Memory / Eviction:** `--maxmemory-policy noeviction` guarantees Celery tasks are never silently dropped; if memory hits `256mb`, producers fail fast with `503` (zero charge) rather than losing paid jobs.

### Observed Bottlenecks From Live Run
- `[PENDING — RUN COMMAND TO POPULATE]` (record Prometheus CPU/mem peaks, queue depth, and slowest endpoint observed during execution).
