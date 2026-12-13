#!/bin/sh
# Runtime console config: one image for every deployment (compose, Helm, ECS).
set -eu
CP_URL="${INTERLOCK_CP_URL:-http://localhost:8000}"
OIDC_AUTHORITY="${INTERLOCK_OIDC_AUTHORITY:-http://localhost:8081/realms/interlock}"
OIDC_CLIENT_ID="${INTERLOCK_OIDC_CLIENT_ID:-interlock-console}"
for v in "$CP_URL" "$OIDC_AUTHORITY" "$OIDC_CLIENT_ID"; do
  case "$v" in *[\"\'\ \;\\]*) echo "interlock: invalid character in console config: $v" >&2; exit 1;; esac
done
origin() { echo "$1" | sed -E 's#^(https?://[^/]+).*#\1#'; }
mkdir -p /tmp/interlock
printf '{"cpUrl":"%s","oidcAuthority":"%s","oidcClientId":"%s"}\n' \
  "$CP_URL" "$OIDC_AUTHORITY" "$OIDC_CLIENT_ID" > /tmp/interlock/config.json
printf "add_header Content-Security-Policy \"default-src 'self'; connect-src 'self' %s %s; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'\" always;\n" \
  "$(origin "$CP_URL")" "$(origin "$OIDC_AUTHORITY")" > /tmp/interlock/csp.conf
