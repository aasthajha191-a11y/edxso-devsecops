# Frontend Studio (`web/`)

Minimal static AI Video Ad Generation Studio UI built with **zero third-party runtime CDN dependencies** and **zero inline scripts** so strict CSP (`script-src 'self'`) is enforced.

## API URL Validation (No Hardcoded `localhost` in Production)
`entrypoint.sh` reads `PUBLIC_API_BASE_URL` at container start and writes `/usr/share/nginx/html/config.js`:
- When `APP_ENV=production`, startup **fails immediately** if `PUBLIC_API_BASE_URL` is missing, uses plaintext `http://`, or points to `localhost` / `127.0.0.1`.
- Local Docker Compose sets `PUBLIC_API_BASE_URL=/api`, routing cleanly through the Nginx edge reverse proxy.
