#!/usr/bin/env bash
# Start command for the Rewards Advisor image (ADR 0029): exec-form CMD, no host shell quoting.
set -euo pipefail
cd "$(dirname "$0")"
exec "${UV_PROJECT_ENVIRONMENT:-/app/.venv}/bin/uvicorn" --factory rewards_advisor.app:create_app \
    --host 0.0.0.0 --port "${PORT:-8082}" --log-level warning --no-access-log
