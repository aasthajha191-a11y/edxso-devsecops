# Core Design Question: Protecting Against AI Browser Agents & Automated Extraction

> **Question:** *If a competitor or user points an autonomous AI browser agent (e.g., Playwright/Chromium + LLM) at our AI Video Ad Studio, what can it actually access or extract, why do simple anti-bot tricks fail, and how should we architect real defense-in-depth?*

---

## 1. Realistic Threat Model: What an AI Browser Agent Can Do
Unlike naive `curl`/`Scrapy` scripts, an AI browser agent runs a **real Chromium engine**, executes our JavaScript bundle cleanly, parses rendered DOM/ARIA trees, handles redirects, respects CSRF tokens, and mimics natural mouse/scroll timing.

If it connects to our studio, it can do **anything its identity is authorized to do**:
- **Unauthenticated agent:** View static frontend UI (`index.html`, `styles.css`, `app.js`, public `config.js`) and discover public API routes via network traffic. **It cannot read any user's jobs, ledger entries, or prompts** (protected by JWT + RLS).
- **Authenticated agent (using a real or trial account):** Submit `POST /api/generate` prompts in bulk, harvest every rendered video/script output it creates, systematically probe UI workflows or copywriting templates, attempt parameter tampering (`limit=5000`, foreign `job_id` UUIDs), or burn free trial credits across throwaway accounts.
- **What it must NEVER extract:** Other tenants' prompts/videos/credits, system prompts/proprietary orchestration weights/model API keys, source maps, internal `/metrics`, or admin endpoints.

---

## 2. Why Simple Edge Tricks Alone Fail
Many teams reach for a quick list of regex blocks and assume they are safe. In practice:
1. **User-Agent blacklists (`infra/nginx/nginx.conf`):** Trivial one-line bypass (`User-Agent: Mozilla/5.0 ...`). Useful only to catch careless scripts and generate baseline telemetry.
2. **Client-side JS obfuscation or "hidden" routes:** Every byte sent to the browser is readable by DevTools and LLMs. An LLM reads minified JS effortlessly — security must **never** depend on client-side secrecy.
3. **Hard IP rate limiting alone:** Fails against residential proxy pools and breaks legitimate users sharing corporate/university NAT IPs.
4. **Static CAPTCHAs only:** Multimodal LLM agents solve image/text challenges increasingly well, and aggressive CAPTCHAs hurt conversion for legitimate paying creators.

---

## 3. Defense-in-Depth Architecture (What Actually Works)

| Layer | Control | What It Protects Against | Status in This Repo |
| :--- | :--- | :--- | :--- |
| **1. Keep High-Value IP Server-Side** | Proprietary prompt templates, model routing, orchestration logic, and paid API keys stay **exclusively** in backend/worker microservices. Frontend receives only minimal display DTOs. | Prevents agents from extracting proprietary sauce or API keys by reading the JS bundle or DevTools network tab. | **Implemented** (zero secrets or prompt templates in `web/`) |
| **2. Strong Identity, RBAC & RLS** | Mandatory auth on all data endpoints, `404` on foreign UUIDs, strict RBAC, PostgreSQL `FORCE ROW LEVEL SECURITY`. | Stops cross-tenant extraction even if an agent fuzzes UUIDs or finds an app-layer query bug. | **Implemented** |
| **3. Economic & Quota Controls** | Credit-gated expensive actions, atomic reserved-credit accounting, strict per-user **and** per-org daily caps, tight free-tier limits, email/payment-risk friction on bulk trial signups. | Makes mass generation/scraping economically unprofitable even through a real headless browser. | **Partially Implemented** (atomic reservation + per-user rate limit; add verified-email / org quota in prod) |
| **4. API Anti-Extraction Hygiene** | Bounded pagination (`limit <= 50`), cursor pagination for huge datasets, no sequential integer IDs (UUIDv4 only), omit internal fields (`celery_task_id`, raw provider errors) from public DTOs. | Blocks one-shot bulk dumping (`?limit=100000`) and sequential ID enumeration. | **Implemented** |
| **5. Time-Limited Signed Outputs & Watermarking** | Serve rendered videos via short-lived pre-signed object-storage URLs (e.g., 5–15 min TTL) with tenant-bound invisible/visible watermarks on trial/free tiers. | Limits replay/sharing of scraped assets and creates attribution if outputs are leaked or redistributed. | Prod Roadmap |
| **6. Multi-Signal Behavioral Detection** | Correlate velocity, prompt entropy/repetition (template probing), session fingerprint, TLS/JA3+JA4 anomalies, and failed authz spikes (`edxso_authz_denied_total`) to trigger step-up verification (invisible Turnstile / MFA / manual review) **only** on suspicious sessions. | Catches stealthy Playwright/LLM agents without punishing honest human creators. | Telemetry foundation **Implemented** (Prometheus alerts + structured audit logs) |
| **7. Legal & Operational Guardrails** | Clear Terms of Service prohibiting unauthorized automated extraction, plus automated account suspension workflows backed by `audit_logs` evidence. | Provides enforceable commercial/legal remedy alongside technical friction. | Policy Roadmap |

---

## 4. Bottom Line
You **cannot** reliably stop an authenticated real browser from seeing what it is legitimately allowed to view — and chasing perfection with fragile JS/UA tricks wastes engineering effort while frustrating real customers. Instead:
1. **Minimize blast radius:** keep proprietary IP, keys, and system prompts strictly server-side; isolate every tenant with RLS.
2. **Bound extraction:** UUIDs, tight pagination caps, atomic billing, and short-lived signed URLs.
3. **Price the attack out of profit:** tie expensive GPU/AI actions to verified economic cost, behavioral anomaly scoring, and step-up friction rather than blanket blocks.
