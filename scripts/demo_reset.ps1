# Wipe the local demo (containers, database, stored files) and start it again with a fresh
# walkthrough story. Keeps your .env.
#
#   powershell -ExecutionPolicy Bypass -File scripts\demo_reset.ps1
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
docker compose --profile demo down -v --remove-orphans
if ($LASTEXITCODE -ne 0) { throw "docker compose down failed" }
& (Join-Path $PSScriptRoot "demo_up.ps1")
