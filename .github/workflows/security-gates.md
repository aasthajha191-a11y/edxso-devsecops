# Release Security Gates

This document defines the enforceable merge and release policy implemented in [ci-cd.yml](./ci-cd.yml).

## Blocking vs. Warning Policy

| Check / Tool | Scope | Severity / Condition | Gate Action | Exception / Waiver Process |
| :--- | :--- | :--- | :--- | :--- |
| **Ruff Lint** (`ruff check`) | `api/`, `worker/`, `scripts/` | Any error (`E`, `F`, `I`, `B`, `S`, `UP`) | **BLOCK** | Inline `# noqa` with written justification in PR review |
| **JS Syntax Check** (`node --check`) | `web/public/app.js` | Any syntax error | **BLOCK** | None — must fix |
| **Unit Tests** (`pytest`) | `api/tests/` | Any failing test (auth, JWT tamper, prod config guard, schema bounds) | **BLOCK** | None — must fix |
| **Secret Scan** (`gitleaks`) | Full git history + PR diff | Any confirmed secret, API key, JWT secret, or DB/Redis URI password | **BLOCK** | Rotate secret immediately; allowlist only verified synthetic placeholders via `.gitleaks.toml` |
| **Dependency Audit** (`pip-audit`) | `api/requirements.txt`, `worker/requirements.txt` | Known vulnerable package version with fix | **BLOCK** | Time-bound waiver (max 14 days) signed by Security Lead if no upstream fix exists |
| **Trivy FS Scan** | Repository filesystem | `CRITICAL` or `HIGH` (fixable) | **BLOCK** | Document compensating control + expiration date |
| **Trivy FS Scan** | Repository filesystem | `MEDIUM` / `LOW` | **WARN** | Triaged into backlog (`docs/findings-register.md`) |
| **Trivy Container Image Scan** | Built `api`, `worker`, `web` images | `CRITICAL` or `HIGH` (fixable OS/runtime CVE) | **BLOCK** | Rebuild on patched base image or record signed waiver |
| **Docker Compose Validation** | `infra/docker-compose.yml` | Invalid schema or missing required env vars | **BLOCK** | None — must fix |
| **Unfixed CVEs** (`ignore-unfixed: true`) | FS & Images | No vendor patch available | **WARN** | Monitor upstream advisories; add runtime mitigation |
| **IDOR & RBAC Suite** (`scripts/idor_test.py`) | Local/staging live stack | Any cross-user read/cancel/retry or non-admin `/api/admin/*` success | **BLOCK (pre-release)** | None — severity Critical |
| **Scraping / Edge Probe** (`scripts/scraping_test.py`) | Local/staging live stack | Missing 403 bot UA block, missing pagination cap, or missing 429 burst limit | **WARN / BLOCK (prod)** | Document edge WAF compensating control |

## Waiver Requirements
No blocking gate may be bypassed silently. Any temporary waiver MUST include:
1. Finding ID in `docs/findings-register.md`.
2. Root cause and why remediation cannot ship immediately.
3. Active compensating control (e.g., Nginx deny rule, feature flag, network restriction).
4. Named owner and hard expiry date (maximum 14 calendar days for `HIGH`, 30 days for `MEDIUM`).
5. Approval from Engineering Manager + Security Owner.

## Latest CI Execution Evidence
- Status: `[PENDING — RUN COMMAND TO POPULATE]` (push to GitHub Actions to capture live run URL and scan output).
