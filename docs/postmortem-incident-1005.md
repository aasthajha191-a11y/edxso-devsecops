# Blameless Postmortem — Incident #1005 (Friday Credit Double-Billing & Queue Stall)

| Field | Value |
| :--- | :--- |
| **Incident ID** | `INC-1005` *(fictional tabletop exercise aligned with Assignment 1 brief)* |
| **Severity** | `SEV-1` (Billing integrity + core AI video generation outage) |
| **Date / Window** | **Friday, 10:05 IST – 14:10 IST** (`04:35 UTC – 08:40 UTC`, duration: **4h 05m**) |
| **Impact** | **312 failed video ad generations** during campaign surge; client retries without idempotency keys caused duplicate upfront credit debits; failed/timed-out renders were left debited without automatic refund. |
| **Status** | Remediated in architecture (atomic completion-only billing + idempotency keys + `reconcile_credits.py` + Prometheus alerting) |
| **Authors** | DevSecOps & Platform Reliability Engineering *(assign named engineers in your org before final sign-off)* |

---

## 1. Executive Summary
On Friday between **10:05 IST and 14:10 IST**, a promotional campaign drove concurrent studio usage up to ~50 active users submitting 30–90 second AI video ad jobs. Under load, the legacy generation pipeline saturated its worker pool and began returning reverse-proxy HTTP `504` timeouts, resulting in **312 failed generations**.

Two compounding design flaws turned a capacity outage into a **billing integrity incident**:
1. The frontend/API accepted retries of `POST /api/generate` with **no idempotency key**, creating duplicate jobs on every retry.
2. Credits were deducted **upfront at job submission** rather than atomically inside the worker transition to `COMPLETED`.

As a result, affected accounts saw duplicate debits and charges for failed renders. No customer credentials or cross-tenant media assets were exposed during the incident. Follow-up security review also eliminated adjacent risks (missing PostgreSQL RLS enforcement, unbounded pagination, and internal `/metrics` exposure).

---

## 2. Detailed Incident Timeline (IST — Friday, `10:05–14:10 IST`)

| Time (IST) | UTC Equiv. | Event |
| :--- | :--- | :--- |
| `09:58` | `04:28` | Scheduled marketing campaign announcement goes live; concurrent `POST /api/generate` requests begin climbing. |
| `10:05` | `04:35` | **Incident start:** Worker pool saturates on 30–90s video renders; queue backlog grows rapidly and edge proxy begins returning HTTP `504 Gateway Timeout`. |
| `10:14` | `04:44` | Browser clients automatically retry timed-out `POST /api/generate` requests without an `Idempotency-Key`, spawning duplicate queued jobs and triggering duplicate upfront credit deductions. |
| `10:28` | `04:58` | Customer support escalates multiple tickets reporting missing credits with no delivered video output. |
| `10:42` | `05:12` | On-call SRE notices rising failure count and stalled Redis/worker backlog. *(Detection gap: no automated Prometheus alert for 5xx spike, worker failure rate, or ledger drift.)* |
| `11:00` | `05:30` | **`INC-1005` declared `SEV-1`.** Incident Commander assigns comms, triage, and billing-audit owners. |
| `11:18` | `05:48` | Edge mitigation applied: `POST /api/generate` gated with temporary HTTP `503` + `Retry-After` to stop retry storms from compounding the backlog. |
| `11:55` | `06:25` | Workers drained and restarted. Orphaned `PROCESSING` jobs remain stuck in the database with no automated reconciliation utility. |
| `12:30` | `07:00` | Engineering executes manual SQL audit across `jobs` and billing records; confirms **312 failed generations** across the incident window plus duplicate retry debits awaiting refund. |
| `13:20` | `07:50` | Preliminary refund plan drafted and dry-run verified against read replica (zero balance corruption confirmed on unaffected accounts). |
| `13:45` | `08:15` | Edge rate limiting enabled (`limit_req` on `/api/generate` and `/api/auth/login`); submissions gradually reopened in canary stages. |
| `14:10` | `08:40` | **Incident resolved:** Queue depth returns to baseline, error rate stabilizes `< 0.5%`, and monitoring handoff completes. Post-incident refund batch & permanent engineering actions queued. |

---

## 3. Root Causes & Contributing Factors

### Primary Root Causes
1. **Non-Idempotent Job Creation:** `POST /api/generate` created a new `jobs` row on every retry without a `UNIQUE (user_id, idempotency_key)` constraint.
2. **Premature Upfront Credit Deduction:** Credits were subtracted before rendering completed, leaving all **312 failed generations** charged unless manually refunded.
3. **Missing Row-Level Locking on Balance Checks:** Concurrent requests read stale `credit_balance` values without `SELECT ... FOR UPDATE`, permitting race-condition double spends.

### Contributing Factors
4. **No Edge/API Rate Limiting or Backpressure:** Retry storms amplified incoming traffic during degradation and pinned worker slots longer.
5. **Missing End-to-End Traceability:** Absence of propagated `X-Request-ID` and `job_id` across Nginx, FastAPI, Redis/Celery, and Worker logs slowed root-cause correlation.
6. **Observability Blind Spots:** No Prometheus alerts existed for API 5xx rate, p95 latency, worker failure spikes, or credit-ledger drift.
7. **No Automated Reconciliation Script:** Auditing stuck jobs and issuing idempotent refunds had to be improvised under `SEV-1` pressure.

---

## 4. What Went Well / Where We Got Lucky

**What Went Well**
- Edge `503` gating quickly stopped retry amplification once `INC-1005` was declared.
- Core user account data and previously completed videos remained intact with zero data loss.
- Incident communication remained blameless and transitioned promptly into concrete structural fixes.

**Where We Got Lucky**
- Traffic stayed near ~50 concurrent users rather than turning into a viral or adversarial wallet-drain attack.
- No attacker exploited the missing rate limits or UUID/RLS gaps during the degraded window.

---

## 5. Practical Refund & Reconciliation Plan (For the 312 Failed Generations)

This plan ensures **every affected customer is made whole exactly once** with full auditability:

1. **Freeze & Dry-Run Audit:** Run `python scripts/reconcile_credits.py` (default read-only `--dry-run`) to enumerate:
   - Stuck `QUEUED`/`PROCESSING` jobs older than `JOB_STUCK_TIMEOUT_MINUTES` (`15m`).
   - Any `FAILED`/`CANCELLED` jobs (including the **312 failed generations**) with a `DEBIT` ledger entry lacking a matching `REFUND`.
   - Any job with `> 1` `DEBIT` entry (duplicate charge).
   - Any user whose `credit_balance != SUM(credits_ledger.delta)`.
2. **Idempotent Batch Remediation:** Re-run with `--apply` inside a single PostgreSQL transaction per batch:
   - Locks each `users` row (`SELECT ... FOR UPDATE`).
   - Restores `credit_balance` and inserts an append-only `REFUND` ledger entry keyed by `idempotency_key = 'refund:<job_id>'` (enforced by partial unique index `uq_ledger_single_refund_per_job`, making double-refunds mathematically impossible).
   - Sets `jobs.billed = FALSE` and logs the action in `audit_logs` with `request_id = 'reconcile-script'`.
3. **Verification Gate:** Re-run `scripts/reconcile_credits.py` (dry-run) and confirm exit code `0`, **0** unrefunded failed jobs, **0** duplicate debits, and **0** drifted users.
4. **Customer Reconciliation Notice:** Send concise notification listing the count of refunded jobs, total credits restored, updated balance, and apology for the Friday `10:05–14:10 IST` disruption. No manual ticket required for affected users.
5. **Optional Goodwill Policy:** Product/Finance may grant a one-time promo `GRANT` ledger entry (`idempotency_key = 'inc1005-goodwill:<user_id>'`) for impacted paying accounts if approved.

---

## 6. Corrective Actions (Owners, Priorities & Prevention Controls)

| ID | Priority | Corrective Action | Owner Role | Target Window | Prevention / Verification Status |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `AI-01` | **P0** | Enforce `UNIQUE (user_id, idempotency_key)` on `jobs`; replay returns HTTP `200` with original `job_id` | Backend Lead | Complete | **Implemented** (`db/init.sql`, `api/app/main.py`) |
| `AI-02` | **P0** | Move credit deduction **exclusively** into worker transaction on `COMPLETED` using `SELECT ... FOR UPDATE` + `uq_ledger_single_debit_per_job` | Backend Lead | Complete | **Implemented** (`worker/worker/tasks.py`, `db/init.sql`) |
| `AI-03` | **P0** | Reserve in-flight credits atomically at `POST /api/generate` (`balance - reserved >= cost`) to prevent over-subscription | Backend Lead | Complete | **Implemented** (`api/app/main.py`) |
| `AI-04` | **P0** | Build `--dry-run`/`--apply` reconciler for stuck jobs, duplicate debits, and idempotent refunds | SRE / Platform | Complete | **Implemented** (`scripts/reconcile_credits.py`) |
| `AI-05` | **P1** | Add two-layer rate limiting (Nginx `limit_req` + Redis sliding-window API limiter) and `Retry-After` guidance | Platform / Edge | Complete | **Implemented** (`infra/nginx/nginx.conf`, `api/app/security.py`) |
| `AI-06` | **P1** | Propagate sanitized `X-Request-ID` & `job_id` in structured JSON logs across Nginx, API, and Celery worker | Platform / SRE | Complete | **Implemented** (`logging_utils.py`, `nginx.conf`) |
| `AI-07` | **P1** | Add Prometheus operational (4) & security (3) alert rules + provisioned Grafana dashboard | SRE / SecOps | Complete | **Implemented** (`infra/prometheus/`, `infra/grafana/`) |
| `AI-08` | **P1** | Enforce PostgreSQL `FORCE ROW LEVEL SECURITY` with non-superuser roles (`edxso_app`, `edxso_worker`) | Security Eng | Complete | **Implemented** (`db/init.sql`, `api/app/db.py`) |
| `AI-09` | **P2** | Execute 50-VU `k6` load test (before → tune → after) and document bottleneck remediation | Performance / SRE | This session | See [load-test-report.md](load-test-report.md) |
| `AI-10` | **P2** | Wire Alertmanager paging (Slack/PagerDuty) + autoscale Celery workers on queue depth in production | Platform Lead | +30 days | Prod Roadmap |

---

## 7. Prevention Control Summary (Defense Against Recurrence)
1. **Billing invariant at DB level:** `CHECK (credit_balance >= 0)`, append-only ledger triggers, and partial unique indexes guarantee **at most 1 `DEBIT` and 1 `REFUND` per job**.
2. **Submission vs. completion separation:** Failed, cancelled, or abandoned jobs **cannot** deduct credits under normal or retry paths.
3. **CI/CD regression gates:** `pytest` unit suite, Ruff lint, Gitleaks, `pip-audit`, and Trivy scans block insecure deploys before merge.
4. **Continuous observability:** `ApiHighErrorRate`, `ApiHighLatencyP95`, `WorkerJobFailureSpike`, `ApiDown`, and `ApiRateLimitAbuse` alert operators before customers open support tickets.
5. **Scheduled reconciliation:** Run `scripts/reconcile_credits.py` (dry-run) hourly via cron/job scheduler to catch stuck tasks or drift immediately.
