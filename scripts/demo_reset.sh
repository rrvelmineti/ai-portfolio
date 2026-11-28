#!/usr/bin/env bash
# Wipe the local demo (containers, database, stored files) and start it again with a fresh
# walkthrough story. Keeps your .env.
#
#   bash scripts/demo_reset.sh
set -euo pipefail
cd "$(dirname "$0")/.."
docker compose --profile demo down -v --remove-orphans
exec bash scripts/demo_up.sh
