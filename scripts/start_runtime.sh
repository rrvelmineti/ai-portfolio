#!/usr/bin/env bash
# Shared start command (ADR 0008), run by the Dockerfile's exec-form CMD:
#   bash scripts/start_runtime.sh
# START_APP picks the app: "platform" (default, the auth/guardrails demo) or "claims"
# (the claims onboarding app, which Render hosts: render.yaml sets START_APP=claims).
# Choosing it here, not in a host start command, means no host ever parses shell quoting:
# Render passed a quoted `sh -c '...'` dockerCommand through with its quotes still on, and
# the container exited 127.
# The app does NOT run migrations at startup: CI runs them, with the owner role, before
# each deploy. Models load lazily on the first AI call, not here.
set -euo pipefail
cd "$(dirname "$0")/.."

export GUARD_MODEL_DIR="${GUARD_MODEL_DIR:-$PWD/.models}"
VENV="${UV_PROJECT_ENVIRONMENT:-$PWD/.venv}"

case "${START_APP:-platform}" in
    platform)
        exec "$VENV/bin/uvicorn" --factory demo_app:create_app --app-dir core/auth \
            --host 0.0.0.0 --port "${PORT:-8080}" --log-level warning --no-access-log ;;
    claims)
        exec "$VENV/bin/uvicorn" --factory claims_onboarding.app:create_app \
            --host 0.0.0.0 --port "${PORT:-8081}" --log-level warning --no-access-log ;;
    *)
        echo "start_runtime: START_APP must be 'platform' or 'claims'" >&2
        exit 2 ;;
esac
