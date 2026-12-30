#!/usr/bin/env python3
"""Credit Reconciliation & Stuck-Job Audit Script.

Defaults to --dry-run (read-only audit). Pass --apply to atomically remediate.

Checks performed:
1. Stuck jobs: QUEUED/PROCESSING older than --stale-minutes -> mark FAILED (no charge).
2. Double-debit check: verify no job has more than 1 DEBIT entry in credits_ledger.
3. Invalid-debit check: any FAILED/CANCELLED job that was debited without a matching REFUND
   receives an idempotent REFUND entry and user balance restoration.
4. Ledger balance invariant: verify every user's credit_balance == SUM(credits_ledger.delta).
"""

import argparse
import os
import sys

from sqlalchemy import create_engine, text


def build_db_url() -> str:
    url = os.getenv("ADMIN_DATABASE_URL") or os.getenv("WORKER_DATABASE_URL")
    if url:
        return url
    host = os.getenv("POSTGRES_HOST", "localhost")
    port = os.getenv("POSTGRES_PORT", "5432")
    db = os.getenv("POSTGRES_DB", "edxso_studio")
    user = os.getenv("POSTGRES_USER", "edxso_admin")
    pw = os.getenv("POSTGRES_PASSWORD", "")
    if not pw:
        raise SystemExit("ERROR: Set ADMIN_DATABASE_URL, WORKER_DATABASE_URL, or POSTGRES_PASSWORD.")
    return f"postgresql+psycopg://{user}:{pw}@{host}:{port}/{db}"


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit and reconcile EDXSO credit ledger & stuck jobs")
    parser.add_argument("--stale-minutes", type=int, default=int(os.getenv("JOB_STUCK_TIMEOUT_MINUTES", "15")))
    parser.add_argument("--apply", action="store_true", help="Apply fixes atomically (default is read-only dry run)")
    args = parser.parse_args()

    engine = create_engine(build_db_url(), future=True)
    mode = "APPLY" if args.apply else "DRY-RUN"
    print(f"=== EDXSO Credit Reconciliation ({mode}, stale > {args.stale_minutes}m) ===")

    issues_found = 0
    with engine.begin() as conn:
        # 1. Detect stuck QUEUED / PROCESSING jobs
        stuck_jobs = (
            conn.execute(
                text(
                    """
                    SELECT id, user_id, status::text, billed, updated_at
                    FROM jobs
                    WHERE status IN ('QUEUED', 'PROCESSING')
                      AND updated_at < now() - make_interval(mins => :mins)
                    ORDER BY updated_at ASC
                    FOR UPDATE
                    """
                ),
                {"mins": args.stale_minutes},
            )
            .mappings()
            .all()
        )
        print(f"[1] Stuck jobs (> {args.stale_minutes}m): {len(stuck_jobs)}")
        issues_found += len(stuck_jobs)
        for job in stuck_jobs:
            print(f"    - job={job['id']} status={job['status']} billed={job['billed']} updated_at={job['updated_at']}")
            if args.apply:
                conn.execute(
                    text(
                        """
                        UPDATE jobs
                        SET status = 'FAILED',
                            error_message = 'Abandoned/stuck job marked FAILED by reconciler; no credits charged'
                        WHERE id = :jid AND status IN ('QUEUED', 'PROCESSING')
                        """
                    ),
                    {"jid": str(job["id"])},
                )

        # 2. Check for duplicate DEBITs on any job (DB unique index should guarantee 0)
        dupes = conn.execute(
            text(
                """
                SELECT job_id, COUNT(*) AS debit_count
                FROM credits_ledger
                WHERE entry_type = 'DEBIT' AND job_id IS NOT NULL
                GROUP BY job_id
                HAVING COUNT(*) > 1
                """
            )
        ).all()
        print(f"[2] Jobs with duplicate DEBIT entries: {len(dupes)}")
        issues_found += len(dupes)
        for d in dupes:
            print(f"    - ALERT job={d[0]} debit_count={d[1]} (manual investigation required)")

        # 3. Check for FAILED/CANCELLED jobs that have a DEBIT without a REFUND
        refundable = (
            conn.execute(
                text(
                    """
                    SELECT l.job_id, l.user_id, (-l.delta) AS amount
                    FROM credits_ledger l
                    JOIN jobs j ON j.id = l.job_id
                    WHERE l.entry_type = 'DEBIT'
                      AND j.status IN ('FAILED', 'CANCELLED')
                      AND NOT EXISTS (
                          SELECT 1 FROM credits_ledger r
                          WHERE r.job_id = l.job_id AND r.entry_type = 'REFUND'
                      )
                    """
                )
            )
            .mappings()
            .all()
        )
        print(f"[3] Non-completed jobs mistakenly debited (need REFUND): {len(refundable)}")
        issues_found += len(refundable)
        for item in refundable:
            print(f"    - job={item['job_id']} user={item['user_id']} refund={item['amount']}")
            if args.apply:
                u = (
                    conn.execute(
                        text("SELECT credit_balance FROM users WHERE id = :uid FOR UPDATE"),
                        {"uid": str(item["user_id"])},
                    )
                    .mappings()
                    .one()
                )
                new_bal = int(u["credit_balance"]) + int(item["amount"])
                conn.execute(
                    text("UPDATE users SET credit_balance = :bal WHERE id = :uid"),
                    {"bal": new_bal, "uid": str(item["user_id"])},
                )
                conn.execute(
                    text(
                        """
                        INSERT INTO credits_ledger (
                            user_id, job_id, entry_type, delta, balance_after,
                            idempotency_key, reason, request_id
                        ) VALUES (
                            :uid, :jid, 'REFUND', :delta, :bal,
                            :idem, 'Reconciler refund for non-completed job', 'reconcile-script'
                        )
                        ON CONFLICT (idempotency_key) DO NOTHING
                        """
                    ),
                    {
                        "uid": str(item["user_id"]),
                        "jid": str(item["job_id"]),
                        "delta": int(item["amount"]),
                        "bal": new_bal,
                        "idem": f"refund:{item['job_id']}",
                    },
                )
                conn.execute(
                    text("UPDATE jobs SET billed = FALSE WHERE id = :jid"),
                    {"jid": str(item["job_id"])},
                )

        # 4. Verify balance == SUM(credits_ledger.delta) invariant for every user
        drifted = (
            conn.execute(
                text(
                    """
                    SELECT u.id, u.username, u.credit_balance, COALESCE(SUM(l.delta), 0) AS ledger_sum
                    FROM users u
                    LEFT JOIN credits_ledger l ON l.user_id = u.id
                    GROUP BY u.id, u.username, u.credit_balance
                    HAVING u.credit_balance <> COALESCE(SUM(l.delta), 0)
                    """
                )
            )
            .mappings()
            .all()
        )
        print(f"[4] Users with ledger balance drift: {len(drifted)}")
        issues_found += len(drifted)
        for row in drifted:
            print(
                f"    - ALERT user={row['username']} ({row['id']}) "
                f"credit_balance={row['credit_balance']} ledger_sum={row['ledger_sum']}"
            )

    if not args.apply and issues_found > 0:
        print("\nRe-run with --apply to remediate stuck jobs and eligible refunds.")
        return 1
    print("\nReconciliation complete.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
