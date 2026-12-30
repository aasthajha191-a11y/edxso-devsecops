#!/bin/sh
set -eu

# Validate PUBLIC_API_BASE_URL at container startup.
# Prevents accidental hardcoded localhost URLs from shipping in production builds.
APP_ENV="${APP_ENV:-development}"
API_URL="${PUBLIC_API_BASE_URL:-}"

if [ -z "$API_URL" ]; then
    echo "ERROR: PUBLIC_API_BASE_URL environment variable must be set." >&2
    exit 1
fi

if [ "$APP_ENV" = "production" ]; then
    case "$API_URL" in
        *localhost*|*127.0.0.1*|http://*)
            echo "ERROR: Refusing insecure or localhost PUBLIC_API_BASE_URL in production: $API_URL" >&2
            exit 1
            ;;
    esac
fi

# Accept either relative '/api' or valid http(s) origin
case "$API_URL" in
    /*|https://*|http://*)
        ;;
    *)
        echo "ERROR: PUBLIC_API_BASE_URL must start with '/', 'https://', or 'http://'. Got: $API_URL" >&2
        exit 1
        ;;
esac

# Strip trailing slash for consistent client path joining
API_URL=$(printf '%s' "$API_URL" | sed 's:/*$::')
[ -z "$API_URL" ] && API_URL="/api"

# Escape double quotes & backslashes safely before writing JS config
SAFE_URL=$(printf '%s' "$API_URL" | sed 's/\\/\\\\/g; s/"/\\"/g')
SAFE_ENV=$(printf '%s' "$APP_ENV" | sed 's/\\/\\\\/g; s/"/\\"/g')

cat > /usr/share/nginx/html/config.js <<EOF
window.__APP_CONFIG__ = Object.freeze({
  API_BASE_URL: "${SAFE_URL}",
  APP_ENV: "${SAFE_ENV}"
});
EOF

exec "$@"
