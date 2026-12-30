/**
 * EDXSO Assignment 1 — k6 Load Test (50 concurrent users calling POST /api/generate)
 *
 * Run locally ONLY against the synthetic Docker Compose demo stack:
 *   k6 run -e BASE_URL=http://localhost:8080 \
 *          -e USER_EMAIL=user_a@edxso.local \
 *          -e USER_PASSWORD="$SEED_USER_A_PASSWORD" \
 *          --summary-export reports/k6-summary.json \
 *          scripts/load_test.js
 *
 * NOTE: Rate limiting at Nginx (12r/m per IP) and API (10r/m per user) is INTENTIONALLY
 * active during the "AFTER hardening" test so you can measure both throughput AND 429
 * protection. Pass -e EXPECT_RATE_LIMIT=false only during baseline unthrottled runs.
 */

import http from "k6/http";
import { check, sleep } from "k6";
import { Counter, Rate, Trend } from "k6/metrics";

const BASE_URL = (__ENV.BASE_URL || "http://localhost:8080").replace(/\/+$/, "");
const USER_EMAIL = __ENV.USER_EMAIL || "user_a@edxso.local";
const USER_PASSWORD = __ENV.USER_PASSWORD || "";
const EXPECT_RATE_LIMIT = (__ENV.EXPECT_RATE_LIMIT || "true").toLowerCase() === "true";

// Custom telemetry
const acceptedJobs = new Counter("edxso_generate_202_accepted");
const idempotentReplays = new Counter("edxso_generate_200_dedup");
const rateLimited = new Counter("edxso_generate_429_limited");
const paymentRequired = new Counter("edxso_generate_402_insufficient");
const serverErrors = new Rate("edxso_http_5xx_rate");
const generateLatency = new Trend("edxso_generate_latency_ms", true);

export const options = {
  scenarios: {
    concurrent_studio_users: {
      executor: "ramping-vus",
      startVUs: 5,
      stages: [
        { duration: "15s", target: 25 },
        { duration: "45s", target: 50 }, // Target: 50 concurrent users
        { duration: "15s", target: 0 },
      ],
      gracefulRampDown: "10s",
    },
  },
  thresholds: {
    edxso_http_5xx_rate: ["rate<0.02"],          // < 2% server errors
    http_req_duration: ["p(95)<2000"],           // p95 under 2s
    edxso_generate_latency_ms: ["p(95)<1500"],   // POST /api/generate p95 < 1.5s
  },
};

function isLocalTarget(url) {
  return /^https?:\/\/(localhost|127\.0\.0\.1|host\.docker\.internal)(:\d+)?(\/|$)/i.test(url);
}

export function setup() {
  if (!isLocalTarget(BASE_URL)) {
    throw new Error(`Refusing to run load test against non-local target: ${BASE_URL}`);
  }
  if (!USER_PASSWORD) {
    throw new Error("USER_PASSWORD env var is required (set from SEED_USER_A_PASSWORD).");
  }

  const loginRes = http.post(
    `${BASE_URL}/api/auth/login`,
    JSON.stringify({ email: USER_EMAIL, password: USER_PASSWORD }),
    {
      headers: {
        "Content-Type": "application/json",
        "User-Agent": "EDXSO-k6-LoadTest/1.0",
      },
    }
  );
  const ok = check(loginRes, {
    "setup login succeeded (200)": (r) => r.status === 200,
    "setup login returned access_token": (r) => Boolean(r.json("access_token")),
  });
  if (!ok) {
    throw new Error(`Setup login failed: HTTP ${loginRes.status} ${loginRes.body}`);
  }
  return { token: loginRes.json("access_token") };
}

export default function (data) {
  const idemKey = `k6-vu${__VU}-iter${__ITER}-${Date.now()}`;
  const payload = JSON.stringify({
    prompt: `Synthetic load test video ad VU=${__VU} iter=${__ITER}`,
    aspect_ratio: "16:9",
    duration_seconds: 15,
    idempotency_key: idemKey,
  });

  const headers = {
    "Content-Type": "application/json",
    Authorization: `Bearer ${data.token}`,
    "Idempotency-Key": idemKey,
    "X-Request-ID": `k6-${__VU}-${__ITER}`,
    "User-Agent": "Mozilla/5.0 (EDXSO-LoadTest-Harness)",
  };

  const res = http.post(`${BASE_URL}/api/generate`, payload, { headers });
  generateLatency.add(res.timings.duration);
  serverErrors.add(res.status >= 500);

  if (res.status === 202) acceptedJobs.add(1);
  if (res.status === 200) idempotentReplays.add(1);
  if (res.status === 429) rateLimited.add(1);
  if (res.status === 402) paymentRequired.add(1);

  check(res, {
    "no 5xx error": (r) => r.status < 500,
    "expected status code": (r) =>
      EXPECT_RATE_LIMIT
        ? [200, 202, 402, 429].includes(r.status)
        : [200, 202, 402].includes(r.status),
    "request_id echoed": (r) => Boolean(r.headers["X-Request-Id"] || r.headers["X-Request-ID"]),
  });

  // Verify idempotency safety on every 10th iteration (replay MUST return 200, never duplicate)
  if (res.status === 202 && __ITER % 10 === 0) {
    const originalId = res.json("id");
    const replay = http.post(`${BASE_URL}/api/generate`, payload, { headers });
    check(replay, {
      "idempotency replay status 200 or 429": (r) => [200, 429].includes(r.status),
      "idempotency replay same job id": (r) =>
        r.status === 429 || r.json("id") === originalId,
    });
  }

  // Light polling of job list
  const listRes = http.get(`${BASE_URL}/api/jobs?limit=10`, { headers });
  serverErrors.add(listRes.status >= 500);
  check(listRes, {
    "list jobs ok or rate-limited": (r) => [200, 429].includes(r.status),
  });

  sleep(1);
}
