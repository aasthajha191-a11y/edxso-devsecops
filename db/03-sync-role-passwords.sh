#!/bin/sh
set -eu

# Align role passwords with .env values at container initialization time.
# Uses psql variables (no secrets hardcoded in SQL files).
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  -v app_pw="${APP_DB_PASSWORD}" \
  -v worker_pw="${WORKER_DB_PASSWORD}" <<'EOSQL'
ALTER ROLE edxso_app WITH PASSWORD :'app_pw';
ALTER ROLE edxso_worker WITH PASSWORD :'worker_pw';
EOSQL
