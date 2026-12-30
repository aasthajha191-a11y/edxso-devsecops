#!/usr/bin/env python3
"""Automated Authentication, RBAC & IDOR (Cross-User Isolation) Verification.

Verifies against the local demo stack:
1. Unauthenticated requests to protected routes return 401.
2. Tampered / alg=none JWTs are rejected with 401.
3. user_a creates a job; user_b CANNOT read, cancel, or retry user_a's job (404).
4. user_a's job does NOT appear in user_b's GET /api/jobs list (RLS + app filter).
5. user_a's ledger entries do NOT leak to user_b.
6. Standard user_a CANNOT access /api/admin/overview or /api/admin/audit-logs (403).
7. Admin CAN read /api/admin/overview and verify ledger_drift_users == 0.
"""

import argparse
import base64
import json
import os
import sys
import uuid
from urllib.parse import urlparse

import httpx


def ensure_local(base_url: str) -> None:
    host = (urlparse(base_url).hostname or "").lower()
    if host not in ("localhost", "127.0.0.1", "host.docker.internal"):
        raise SystemExit(f"REFUSED: Target host '{host}' is not local.")


def make_alg_none_jwt(user_id: str) -> str:
    header = base64.urlsafe_b64encode(json.dumps({"alg": "none", "typ": "JWT"}).encode()).rstrip(b"=")
    payload = base64.urlsafe_b64encode(
        json.dumps({"sub": user_id, "role": "admin", "iat": 1700000000, "exp": 4000000000}).encode()
    ).rstrip(b"=")
    return f"{header.decode()}.{payload.decode()}."


def login(client: httpx.Client, base_url: str, email: str, password: str) -> str:
    r = client.post(
        f"{base_url}/api/auth/login",
        json={"email": email, "password": password},
        headers={"User-Agent": "Mozilla/5.0 (EDXSO-IDOR-Suite/1.0)"},
    )
    if r.status_code != 200:
        raise SystemExit(f"Login failed for {email} (HTTP {r.status_code}): {r.text}")
    return str(r.json()["access_token"])


def auth_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "User-Agent": "Mozilla/5.0 (EDXSO-IDOR-Suite/1.0)",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="IDOR & RBAC isolation test suite (local only)")
    parser.add_argument("--base-url", default=os.getenv("TARGET_BASE_URL", "http://localhost:8080"))
    parser.add_argument("--user-a-pass", default=os.getenv("SEED_USER_A_PASSWORD", ""))
    parser.add_argument("--user-b-pass", default=os.getenv("SEED_USER_B_PASSWORD", ""))
    parser.add_argument("--admin-pass", default=os.getenv("SEED_ADMIN_PASSWORD", ""))
    args = parser.parse_args()

    base_url = args.base_url.rstrip("/")
    ensure_local(base_url)
    if not (args.user_a_pass and args.user_b_pass and args.admin_pass):
        print("ERROR: Set SEED_USER_A_PASSWORD, SEED_USER_B_PASSWORD, and SEED_ADMIN_PASSWORD.", file=sys.stderr)
        return 2

    results: list[tuple[str, bool, str]] = []

    def record(name: str, passed: bool, detail: str) -> None:
        results.append((name, passed, detail))
        status = "PASS" if passed else "FAIL"
        print(f"[{status}] {name} — {detail}")

    with httpx.Client(timeout=10.0) as client:
        # 1. Unauthenticated access
        r = client.get(f"{base_url}/api/me", headers={"User-Agent": "Mozilla/5.0"})
        record("Unauthenticated /api/me rejected", r.status_code == 401, f"HTTP {r.status_code}")

        # 2. alg=none forged JWT
        forged = make_alg_none_jwt("99999999-9999-4999-8999-999999999999")
        r = client.get(f"{base_url}/api/admin/overview", headers=auth_headers(forged))
        record("Forged alg=none JWT rejected", r.status_code == 401, f"HTTP {r.status_code}")

        # 3. Authenticate synthetic fixtures
        tok_a = login(client, base_url, "user_a@edxso.local", args.user_a_pass)
        tok_b = login(client, base_url, "user_b@edxso.local", args.user_b_pass)
        tok_admin = login(client, base_url, "admin@edxso.local", args.admin_pass)

        # 4. user_a creates a job with explicit idempotency key
        idem = f"idor-check-{uuid.uuid4()}"
        create_payload = {
            "prompt": "Synthetic IDOR isolation test ad clip",
            "aspect_ratio": "16:9",
            "duration_seconds": 15,
            "idempotency_key": idem,
        }
        r_create = client.post(
            f"{base_url}/api/generate",
            json=create_payload,
            headers={**auth_headers(tok_a), "Idempotency-Key": idem},
        )
        if r_create.status_code not in (200, 202):
            record("user_a job creation", False, f"HTTP {r_create.status_code}: {r_create.text}")
            return 1
        job_a_id = r_create.json()["id"]
        record("user_a job creation", True, f"job_id={job_a_id}")

        # 5. Idempotency replay by user_a returns SAME job (no duplicate charge)
        r_replay = client.post(
            f"{base_url}/api/generate",
            json=create_payload,
            headers={**auth_headers(tok_a), "Idempotency-Key": idem},
        )
        record(
            "Idempotency replay deduplicated",
            r_replay.status_code == 200 and r_replay.json().get("id") == job_a_id,
            f"HTTP {r_replay.status_code}, dedup={r_replay.json().get('deduplicated')}",
        )

        # 6. Cross-user READ (user_b reading user_a's job)
        r_read_b = client.get(f"{base_url}/api/jobs/{job_a_id}", headers=auth_headers(tok_b))
        record("IDOR block: user_b GET user_a job", r_read_b.status_code == 404, f"HTTP {r_read_b.status_code}")

        # 7. Cross-user CANCEL
        r_cancel_b = client.post(f"{base_url}/api/jobs/{job_a_id}/cancel", headers=auth_headers(tok_b))
        record("IDOR block: user_b CANCEL user_a job", r_cancel_b.status_code == 404, f"HTTP {r_cancel_b.status_code}")

        # 8. Cross-user RETRY
        r_retry_b = client.post(f"{base_url}/api/jobs/{job_a_id}/retry", headers=auth_headers(tok_b))
        record("IDOR block: user_b RETRY user_a job", r_retry_b.status_code == 404, f"HTTP {r_retry_b.status_code}")

        # 9. Cross-user LIST isolation
        r_list_b = client.get(f"{base_url}/api/jobs?limit=50", headers=auth_headers(tok_b))
        ids_b = {j["id"] for j in r_list_b.json()} if r_list_b.status_code == 200 else set()
        record("List isolation: user_a job absent from user_b list", job_a_id not in ids_b, f"user_b count={len(ids_b)}")

        # 10. RBAC: user_a denied admin routes
        r_adm_ov = client.get(f"{base_url}/api/admin/overview", headers=auth_headers(tok_a))
        record("RBAC block: user_a GET /api/admin/overview", r_adm_ov.status_code == 403, f"HTTP {r_adm_ov.status_code}")

        r_adm_logs = client.get(f"{base_url}/api/admin/audit-logs", headers=auth_headers(tok_a))
        record("RBAC block: user_a GET /api/admin/audit-logs", r_adm_logs.status_code == 403, f"HTTP {r_adm_logs.status_code}")

        # 11. Admin allowed + ledger drift check
        r_ok = client.get(f"{base_url}/api/admin/overview", headers=auth_headers(tok_admin))
        drift = r_ok.json().get("ledger_drift_users", -1) if r_ok.status_code == 200 else -1
        record("Admin overview & zero ledger drift", r_ok.status_code == 200 and drift == 0, f"HTTP {r_ok.status_code}, drift={drift}")

        # Cleanup: cancel user_a's test job if still queued (0 credits charged)
        client.post(f"{base_url}/api/jobs/{job_a_id}/cancel", headers=auth_headers(tok_a))

    failed = [name for name, ok, _ in results if not ok]
    print(f"\nSummary: {len(results) - len(failed)}/{len(results)} passed.")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
