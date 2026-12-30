#!/usr/bin/env python3
"""Controlled scraping / bulk-extraction & bot-defense probe (local demo API ONLY).

Verifies:
1. Flagged scraper User-Agents (e.g., Scrapy/2.11) are blocked with HTTP 403 at Nginx edge.
2. Unauthenticated scraping of /api/jobs returns HTTP 401.
3. Pagination abuse (limit=5000) is rejected with HTTP 422 (bounded max=50).
4. Burst extraction requests trigger HTTP 429 rate limiting.
5. External /metrics exposure is blocked with HTTP 403.

Safety: Refuses to run against non-local hostnames.
"""

import argparse
import os
import sys
from collections import Counter
from urllib.parse import urlparse

import httpx


def ensure_local(base_url: str) -> None:
    host = (urlparse(base_url).hostname or "").lower()
    if host not in ("localhost", "127.0.0.1", "host.docker.internal"):
        raise SystemExit(f"REFUSED: Target host '{host}' is not local. Only localhost demo API is permitted.")


def login(client: httpx.Client, base_url: str, email: str, password: str) -> str:
    resp = client.post(
        f"{base_url}/api/auth/login",
        json={"email": email, "password": password},
        headers={"User-Agent": "Mozilla/5.0 (EDXSO-Security-Probe/1.0)"},
    )
    if resp.status_code != 200:
        raise SystemExit(f"Login failed ({resp.status_code}): {resp.text}")
    return str(resp.json()["access_token"])


def main() -> int:
    parser = argparse.ArgumentParser(description="Controlled scraping & edge defense test (local only)")
    parser.add_argument("--base-url", default=os.getenv("TARGET_BASE_URL", "http://localhost:8080"))
    parser.add_argument("--email", default="user_a@edxso.local")
    parser.add_argument("--password", default=os.getenv("SEED_USER_A_PASSWORD", ""))
    parser.add_argument("--burst-count", type=int, default=80, help="Number of rapid GET /api/jobs calls")
    args = parser.parse_args()

    base_url = args.base_url.rstrip("/")
    ensure_local(base_url)
    if not args.password:
        print("ERROR: Provide --password or set SEED_USER_A_PASSWORD.", file=sys.stderr)
        return 2

    failures: list[str] = []
    with httpx.Client(timeout=10.0) as client:
        # 1. Flagged bot UA probe
        r_bot = client.get(f"{base_url}/api/jobs", headers={"User-Agent": "Scrapy/2.11.0"})
        print(f"[CHECK 1] Scrapy UA -> HTTP {r_bot.status_code} (expected 403)")
        if r_bot.status_code != 403:
            failures.append(f"Bot UA was not blocked (got {r_bot.status_code})")

        # 2. Empty UA probe
        r_empty = client.get(f"{base_url}/api/jobs", headers={"User-Agent": ""})
        print(f"[CHECK 2] Empty UA -> HTTP {r_empty.status_code} (expected 403)")
        if r_empty.status_code != 403:
            failures.append(f"Empty UA was not blocked (got {r_empty.status_code})")

        # 3. External /metrics exposure probe
        r_metrics = client.get(f"{base_url}/metrics", headers={"User-Agent": "Mozilla/5.0"})
        print(f"[CHECK 3] External /metrics -> HTTP {r_metrics.status_code} (expected 403)")
        if r_metrics.status_code != 403:
            failures.append(f"/metrics exposed publicly (got {r_metrics.status_code})")

        # 4. Unauthenticated scraping probe
        r_unauth = client.get(f"{base_url}/api/jobs", headers={"User-Agent": "Mozilla/5.0"})
        print(f"[CHECK 4] Unauthenticated /api/jobs -> HTTP {r_unauth.status_code} (expected 401)")
        if r_unauth.status_code != 401:
            failures.append(f"Unauthenticated scrape returned {r_unauth.status_code}")

        # 5. Pagination bulk-extraction cap check (limit=5000 must fail validation)
        token = login(client, base_url, args.email, args.password)
        auth_headers = {
            "Authorization": f"Bearer {token}",
            "User-Agent": "Mozilla/5.0 (EDXSO-Security-Probe/1.0)",
        }
        r_bulk = client.get(f"{base_url}/api/jobs?limit=5000", headers=auth_headers)
        print(f"[CHECK 5] Bulk pagination limit=5000 -> HTTP {r_bulk.status_code} (expected 422)")
        if r_bulk.status_code != 422:
            failures.append(f"Pagination cap missing (got {r_bulk.status_code})")

        # 6. Burst extraction / rate limit check (with realistic browser UA to verify UA alone isn't relied upon)
        statuses: Counter[int] = Counter()
        for i in range(args.burst_count):
            r = client.get(
                f"{base_url}/api/jobs?limit=50&offset=0",
                headers={
                    "Authorization": f"Bearer {token}",
                    "User-Agent": f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) Probe/{i % 5}",
                },
            )
            statuses[r.status_code] += 1
        print(f"[CHECK 6] Burst ({args.burst_count} reqs) status breakdown: {dict(statuses)}")
        if statuses.get(429, 0) == 0:
            failures.append("Burst probe triggered zero HTTP 429 rate-limit responses")

    if failures:
        print("\nFAILED CHECKS:")
        for item in failures:
            print(f"  - {item}")
        return 1

    print("\nALL SCRAPING & EDGE DEFENSE CHECKS PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
