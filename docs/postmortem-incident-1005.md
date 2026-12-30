# Blameless Postmortem — Incident #1005 (Friday Credit Double-Billing & Queue Stall)

| Field | Value |
| :--- | :--- |
| **Incident ID** | `INC-1005` *(fictional tabletop exercise aligned with Assignment 1 brief)* |
| **Severity** | `SEV-1` (Financial/billing integrity + core generation outage) |
| **Date / Window** | Friday, 16:42 UTC – 19:15 UTC (2h 33m duration) |
| **Impact** | Synthetic scenario: 100% of new video ad jobs stalled after worker pool exhaustion; client retries caused duplicate credit charges on affected accounts; ~4% of failed renders remained debited without refund. |
| **Status** | Mitigated via architecture redesign (atomic completion-only billing + idempotency keys + reconciliation runbook) |
| **Authors** | DevSecOps & Platform Reliability Engineering *(template — customize owner names prior to presentation)* |

---

## 1. Executive Summary
On Friday afternoon during a marketing campaign traffic spike (~50 concurrent studio users submitting 30–90 second AI video ad jobs), our synchronous/under-provisioned generation path backed up and started timing out at the reverse proxy (HTTP 504). Because the legacy frontend automatically retried timed-out `POST /api/generate` calls **without an idempotency key** and the backend deducted credits **at request acceptance rather than on job completion**, customers were billed multiple times for retries and charged for renders that never finished. Simultaneously, missing per-user rate limits and absent queue isolation allowed heavy retry storms to keep worker concurrency pinned, prolonging recovery.

No customer credentials or cross-tenant media assets were confirmed exposed during this incident. However, post-incident review also highlighted adjacent security gaps (lack of PostgreSQL RLS enforcement and unauthenticated internal metrics exposure risk) that have been remediated in this repository.

---

## 2. Timeline of Events (UTC — Fictional Scenario)

| Time | Event |
| :--- | :--- |
| `16:38` | Campaign announcement drives surge of concurrent studio users calling `POST /api/generate`. |
| `16:42` | Reverse proxy begins returning HTTP `504 Gateway Timeout` as requests pile up waiting on slow 30–90s generation tasks. |
| `16:44` | Browser clients and SDK callers automatically retry `POST /api/generate`. Without idempotency keys, each retry creates a **new** job and triggers another upfront credit deduction. |
| `16:47` | Support channel receives first tickets: *"My credit balance dropped by 30 credits after one click and no video appeared."* |
| `16:51` | On-call SRE notices CPU saturation and stalled Redis/worker backlog. *(Gap: no Prometheus alert existed for 5xx spike or duplicate ledger debits.)* |
| `17:04` | Engineering declares `INC-1005` (`SEV-1`) and temporarily pauses new job submissions via maintenance flag at the Nginx edge (`503` with `Retry-After`). |
| `17:20` | Worker pool restarted; orphaned `PROCESSING` jobs remain stuck in database with no automatic reconciler. |
| `17:45` | Engineering begins manual SQL audit comparing `users.credit_balance` against completed renders and discovers duplicate upfront debits and unrefunded failed jobs. |
| `18:30` | Manual refund batch executed for impacted synthetic accounts; balance invariants manually checked. |
| `19:00` | Edge rate limiting enabled (`12r/m` on `/api/generate`); job submissions gradually re-opened in canary mode. |
| `19:15` | Queue depth returns to baseline and error rate stabilizes below 0.5%. Incident downgraded to monitoring; follow-up engineering remediation assigned. |

---

## 3. Root Causes & Contributing Factors

### Primary Root Causes
1. **Non-Idempotent Job Creation:** `POST /api/generate` generated a new job row on every HTTP retry with no `UNIQUE (user_id, idempotency_key)` constraint.
2. **Premature Non-Atomic Credit Deduction:** Credits were deducted when a job was *submitted*, not atomically when it transitioned to `COMPLETED`. Failed, timed-out, or abandoned jobs required manual refunds.
3. **Missing Row-Level Locking on Credit Checks:** Concurrent requests read the same stale `credit_balance` simultaneously, allowing race conditions (both double-spends and negative balances).

### Contributing Factors
4. **Inadequate Async Decoupling & Backpressure:** No strict Nginx/API rate limits on expensive endpoints allowed retry storms to amplify load 3–5× during degradation.
5. **Lack of End-to-End Traceability:** Absence of propagated `request_id` and `job_id` across Nginx, FastAPI, Redis/Celery, and Worker logs slowed root-cause correlation by >30 minutes.
6. **Observability Blind Spots:** No Prometheus alerts for API 5xx rate, p95 latency, worker failure spikes, or ledger drift.
7. **No Automated Reconciliation Tool:** Detecting stuck `QUEUED`/`PROCESSING` jobs and issuing idempotent refunds relied on ad-hoc SQL queries during peak stress.

---

## 4. What Went Well
- On-call halted cascading retries quickly once `503` maintenance gating was placed at the edge layer.
- Zero database corruption or irreversible data loss occurred; job prompts and user accounts remained intact.
- Engineering preserved the timeline cleanly and switched immediately to a blameless remediation plan focused on systemic safeguards rather than individual fault.

## 5. Where We Got Lucky
- The campaign traffic surge was modest (~50 VUs) rather than a viral spike or deliberate scraping/wallet-draining attack.
- No attacker exploited the lack of rate limiting or `idempotency_key` gaps to deliberately flood paid downstream API quotas.

---

## 6. Action Items & Remediation Status

| ID | Action Item | Type | Target Component | Status in Repo |
| :--- | :--- | :--- | :--- | :--- |
| `AI-01` | Enforce `UNIQUE (user_id, idempotency_key)` on `jobs` and return HTTP `200` on replay | Prevent | `db/init.sql`, `api/app/main.py` | **Implemented** |
| `AI-02` | Deduct credits **solely** in worker transaction transitioning job to `COMPLETED`, using `SELECT ... FOR UPDATE` + partial unique index `uq_ledger_single_debit_per_job` | Prevent | `worker/worker/tasks.py`, `db/init.sql` | **Implemented** |
| `AI-03` | Track in-flight reserved credits atomically on `POST /api/generate` so users cannot over-subscribe balance | Prevent | `api/app/main.py` | **Implemented** |
| `AI-04` | Add two-layer rate limiting (Nginx edge zones + Redis sliding-window API limiter) | Mitigate | `infra/nginx/nginx.conf`, `api/app/security.py` | **Implemented** |
| `AI-05` | Propagate sanitized `X-Request-ID` & `job_id` in structured JSON logs across all tiers | Detect | `api/app/logging_utils.py`, `worker/worker/logging_utils.py`, `nginx.conf` | **Implemented** |
| `AI-06` | Add Prometheus metrics + 4 operational & 3 security alert rules + Grafana dashboard | Detect | `infra/prometheus/`, `infra/grafana/` | **Implemented** |
| `AI-07` | Build safe `--dry-run`/`--apply` reconciliation script for stuck jobs and ledger drift | Recover | `scripts/reconcile_credits.py` | **Implemented** |
| `AI-08` | Validate 50-VU load test & retry behavior on live Docker stack and record real metrics | Verify | `scripts/load_test.js`, `docs/load-test-report.md` | `[PENDING — RUN COMMAND TO POPULATE]` |
| `AI-09` | Configure PagerDuty/Slack Alertmanager routing for `ApiHighErrorRate` and `PotentialIdorOrAuthzProbing` | Detect | Alertmanager *(post-assignment prod roadmap)* | Backlog |

---

## 7. Verification Criteria to Close `INC-1005`
1. `pytest` unit suite passes (`api/tests/test_unit.py`).
2. `scripts/idor_test.py` confirms idempotency replay returns same `job_id` with zero duplicate jobs and zero ledger drift.
3. `scripts/load_test.js` completes 50-VU run with `< 2%` HTTP 5xx rate and verified `credits_ledger` invariant (`SUM(delta) == credit_balance` for every user).
4. `scripts/reconcile_credits.py` exits `0` with zero stuck jobs and zero drifted balances.
5. Runtime results pasted into [load-test-report.md](load-test-report.md) and [findings-register.md](findings-register.md).
