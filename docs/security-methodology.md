# Security Methodology & Attack Surface Analysis

## 1. Scope & Safety Boundaries
- **In Scope:** Local Docker Compose deployment of `edxso-devsecops-assignment` (Nginx edge, static frontend, FastAPI API, Redis/Celery queue & worker, PostgreSQL 16 with RLS, Prometheus/Grafana configs).
- **Out of Scope / Prohibited:** Testing any external third-party website, production domain, or real paid AI API. All verification scripts enforce a strict `localhost` / `127.0.0.1` allowlist check.

---

## 2. Attack Surface Map

| Surface | Entrypoint / Component | Assets Exposed | Primary Threats | Controls Implemented |
| :--- | :--- | :--- | :--- | :--- |
| **Public Edge / Reverse Proxy** | `edge` (`:8080`, `infra/nginx/nginx.conf`) | API routing, static UI, headers | DoS, scraping, brute force, path traversal, `/metrics` recon | Rate limits (`60/12/10 r/m`), `limit_conn`, security headers, `1m` body cap, denies `/metrics`, `*.map`, dotfiles, UA filter (sim) |
| **Client-Side Frontend** | `web` (`:8081`, `web/public/*`) | UI code, runtime `config.js`, session JWT | Hardcoded secrets, XSS, token persistence theft, hardcoded `localhost` | Zero CDN scripts, zero inline JS, strict CSP (`script-src 'self'`), `sessionStorage` JWT, startup URL validator |
| **Authentication & Session** | `POST /api/auth/register`, `POST /api/auth/login` | Passwords, JWT signing key | Credential stuffing, `alg: none` forgery, privilege escalation on signup | `bcrypt` cost 12, rate-limited login per IP+email, pinned `HS256` with `iss`/`aud`/`exp`/`iat`, `register_user()` hardcodes `role='user'` |
| **Authorization & Multi-Tenancy** | `/api/jobs*`, `/api/credits/ledger`, `/api/admin/*` | Job prompts, rendered output URIs, billing ledger, audit logs | IDOR, broken function-level access control, bulk scraping | Explicit ownership checks, RBAC `require_admin`, `404` on foreign UUIDs, bounded `limit <= 50`, PostgreSQL `FORCE RLS` |
| **Billing & Async Queue** | `POST /api/generate`, Redis, Celery Worker | Paid credit balance, worker compute | Race-condition over-spend, retry double-billing, credit-exhaustion abuse | `SELECT ... FOR UPDATE`, reserved-credit check, completion-only atomic debit, partial unique debit/refund indexes, `requirepass` Redis |
| **Database Layer** | PostgreSQL 16 (`internal_net`) | All persistent data, immutable ledger & audit logs | SQL injection, superuser RLS bypass, log/ledger tampering | Parameterized SQLAlchemy queries, non-superuser `edxso_app`/`edxso_worker` (`NOBYPASSRLS`), append-only mutation-blocking triggers |
| **Observability Plane** | Prometheus (`:9090`), Grafana (`:3000`), `/metrics` | Service metrics, alert rules, JSON logs | Log injection, PII leakage in metrics, unauthenticated scraping | Regex-sanitized `X-Request-ID`, no PII labels in Prometheus, `127.0.0.1` port bind, Nginx blocks external `/metrics` |

---

## 3. Frontend & Bundle Audit Checklist
Because all client-side JavaScript is shipped directly to untrusted browsers, assume **anything in `web/` is public**:
- [x] **No secrets / API keys / admin tokens** in `web/public/app.js`, `index.html`, or `config.js`.
- [x] **No hardcoded `localhost` in production config:** `web/entrypoint.sh` fails container startup when `APP_ENV=production` and `PUBLIC_API_BASE_URL` uses `localhost`, `127.0.0.1`, or plaintext `http://`.
- [x] **Source maps blocked:** Nginx returns `404` for `*.map`.
- [x] **DOM XSS hygiene:** `app.js` uses `textContent` and `createElement` exclusively — zero `innerHTML` or `eval`.
- [x] **Strict CSP:** `default-src 'self'; script-src 'self'; base-uri 'none'; frame-ancestors 'none'`.
- [x] **Static bundle audit executed (`Select-String` on `web/public/*`):** Confirmed **0** occurrences of `localhost`, `127.0.0.1`, `8000`, `8080`, `secret`, `apikey`, `api_key`, or PEM key headers. Only `sessionStorage` JWT key name (`edxso_session_token`) and HTML password form inputs appear.
- [ ] **Live browser console CSP & header verification:** `[PENDING — RUN COMMAND TO POPULATE]` (capture `curl -sI http://localhost:8080` and browser DevTools Network/Console check once Docker Desktop Linux engine is running).

---

## 4. Database & Row-Level Security (RLS) Audit
PostgreSQL RLS is frequently misconfigured when apps connect as a superuser or leave connection-pooled session variables dirty. This repo verifies three critical safeguards:
1. **Non-superuser roles:** `edxso_app` and `edxso_worker` are created with `NOSUPERUSER NOBYPASSRLS`.
2. **FORCE RLS:** All four tables (`users`, `jobs`, `credits_ledger`, `audit_logs`) apply both `ENABLE ROW LEVEL SECURITY` and `FORCE ROW LEVEL SECURITY`.
3. **Transaction-local context (`is_local = true`):** `api/app/db.py` calls `set_config('app.current_user_id', :uid, true)` and `set_config('app.current_role', :role, true)` inside every `engine.begin()` block so pooled connections never leak identity across requests.
4. **Least-privilege column grants:** `edxso_app` has `SELECT`-only access on `users` and `credits_ledger` — it cannot directly alter `credit_balance` even if an API bug existed. Only `edxso_worker` can decrement `credit_balance` and insert `DEBIT` rows.
5. **Manual RLS verification command:**
   ```bash
   # Connect as edxso_app inside Postgres container and verify 0 rows visible without context
   docker compose -f infra/docker-compose.yml exec postgres \
     psql -U edxso_app -d edxso_studio -c "SELECT id, email FROM users;"
   # Expected: 0 rows
   ```
   Live result: `[PENDING — RUN COMMAND TO POPULATE]`

---

## 5. Honest Assessment: WAF & Bot-Blocking Limitations
The Nginx User-Agent map in `infra/nginx/nginx.conf` (`scrapy|sqlmap|nikto|...`) is an **illustrative edge filter**, NOT a standalone anti-bot defense. Known bypasses and limitations:
1. **Trivial UA Spoofing:** Any script or AI browser agent can send a standard Chrome/Firefox `User-Agent` string and bypass the regex immediately.
2. **Headless Browser Fidelity:** Real Chromium/Playwright-driven AI agents execute JavaScript, evaluate CSP-compliant bundles, carry valid cookies/JWTs, and produce human-like DOM events.
3. **Shared NAT / Residential Proxies:** Strict IP-based `limit_req` can either falsely throttle legitimate corporate/campus users behind NAT or be bypassed by attackers rotating residential proxy IPs.
4. **Production Recommendations:** Layer identity-bound quotas (per-user + per-org credit caps), cryptographic bot/challenge signals (managed WAF / Turnstile on high-cost flows only), TLS/JA3+JA4 fingerprinting, behavioral anomaly detection (prompt repetition, velocity bursts), signed expiring media URLs, and asset watermarking. See [ai-agent-exposure-answer.md](ai-agent-exposure-answer.md) for full analysis.
