#!/usr/bin/env bash
# One command for the local claims walkthrough (docs/demo-walkthrough.md):
#
#   bash scripts/demo_up.sh
#
# 1. makes sure .env exists and holds every secret the demo needs: missing ones are
#    generated locally and appended (values are never printed). GEMINI_API_KEY and
#    GROQ_API_KEY are read from your .env; without them AI mapping falls back to the
#    non-AI signals.
# 2. builds the image and starts the demo profile: Postgres, the migrate job (migrations,
#    demo users, the walkthrough story) and the apps;
# 3. waits until the claims app answers, then opens http://127.0.0.1:8081/ui.
#
# Synthetic data only. scripts/demo_reset.sh wipes everything and starts again.
set -euo pipefail
cd "$(dirname "$0")/.."
URL="http://127.0.0.1:8081/ui"

command -v docker >/dev/null || { echo "error: Docker is not installed" >&2; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "error: needs Docker Compose v2 (docker compose)" >&2; exit 1; }

[ -f .env ] || { cp .env.example .env; echo "created .env from .env.example"; }

secret() { python3 -c 'import secrets; print(secrets.token_urlsafe(32))' 2>/dev/null \
  || openssl rand -base64 32 | tr -d '\n/+=' ; }
fernet() { python3 -c 'import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())' 2>/dev/null \
  || openssl rand -base64 32 | tr '+/' '-_'; }
# the value of KEY in .env (empty if missing or blank)
current() { grep -E "^$1=" .env | tail -n1 | cut -d= -f2- || true; }
ensure() {  # KEY VALUE: set KEY only if it's missing or blank
  if [ -z "$(current "$1")" ]; then
    if grep -qE "^$1=" .env; then
      tmp="$(mktemp)"; grep -vE "^$1=" .env > "$tmp"; cat "$tmp" > .env; rm -f "$tmp"
    fi
    printf '%s=%s\n' "$1" "$2" >> .env
    echo "generated $1"
  fi
}
for key in POSTGRES_PASSWORD APP_DB_PASSWORD JWT_SECRET DEMO_ADMIN_PASSWORD \
           DEMO_ANALYST_PASSWORD DEMO_VIEWER_PASSWORD DEMO_REVIEWER_PASSWORD CLAIMS_HASH_KEYS \
           CLAIMS_S3_SECRET_KEY DEMO_SFTP_PASSWORD; do
  ensure "$key" "$(secret)"
done
ensure CLAIMS_FILE_KEYS "$(fernet)"
[ -n "$(current GEMINI_API_KEY)" ] || [ -n "$(current GROQ_API_KEY)" ] \
  || echo "note: no GEMINI_API_KEY or GROQ_API_KEY in .env: AI suggestions will be unavailable"

echo "building and starting (the first build downloads models and takes a few minutes)..."
docker compose --profile demo up -d --build

printf 'waiting for the claims app'
for _ in $(seq 1 120); do
  if curl -fsS "http://127.0.0.1:8081/healthz" >/dev/null 2>&1; then echo " ready"; break; fi
  printf '.'; sleep 2
done
curl -fsS "http://127.0.0.1:8081/healthz" >/dev/null 2>&1 || {
  echo; echo "error: the claims app didn't start; see: docker compose --profile demo logs migrate claims" >&2; exit 1; }

echo "Open $URL"
echo "Logins: demo/demo-analyst, demo/demo-reviewer, demo/demo-admin, demo/demo-viewer"
echo "Passwords: the DEMO_*_PASSWORD values in your .env"
if [ -z "${DEMO_NO_BROWSER:-}" ]; then
  if command -v open >/dev/null; then open "$URL"
  elif command -v xdg-open >/dev/null; then xdg-open "$URL" >/dev/null 2>&1 || true
  elif command -v wslview >/dev/null; then wslview "$URL"
  fi
fi
