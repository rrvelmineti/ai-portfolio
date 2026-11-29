# One command for the local claims walkthrough on Windows (docs/demo-walkthrough.md):
#
#   powershell -ExecutionPolicy Bypass -File scripts\demo_up.ps1
#
# Same steps as scripts/demo_up.sh: fill in missing secrets in .env (generated locally,
# never printed), build and start the docker compose demo profile, wait for the claims app,
# then open http://127.0.0.1:8081/ui. Synthetic data only.
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
$Url = "http://127.0.0.1:8081/ui"

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { throw "Docker is not installed" }
docker compose version | Out-Null
if ($LASTEXITCODE -ne 0) { throw "needs Docker Compose v2 (docker compose)" }

if (-not (Test-Path .env)) { Copy-Item .env.example .env; Write-Host "created .env from .env.example" }

function New-Secret {
    $bytes = New-Object byte[] 32
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    return ([Convert]::ToBase64String($bytes)).TrimEnd("=").Replace("+", "-").Replace("/", "_")
}
function New-FernetKey {
    $bytes = New-Object byte[] 32
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    return ([Convert]::ToBase64String($bytes)).Replace("+", "-").Replace("/", "_")
}
function Get-EnvValue([string]$Key) {
    $line = Get-Content .env | Where-Object { $_ -match "^$Key=" } | Select-Object -Last 1
    if ($null -eq $line) { return "" }
    return $line.Substring($Key.Length + 1)
}
function Set-IfMissing([string]$Key, [string]$Value) {
    if ((Get-EnvValue $Key) -eq "") {
        $kept = Get-Content .env | Where-Object { $_ -notmatch "^$Key=" }
        $kept + "$Key=$Value" | Set-Content .env -Encoding ascii
        Write-Host "generated $Key"
    }
}
foreach ($key in "POSTGRES_PASSWORD", "APP_DB_PASSWORD", "JWT_SECRET", "DEMO_ADMIN_PASSWORD",
                 "DEMO_ANALYST_PASSWORD", "DEMO_VIEWER_PASSWORD", "DEMO_REVIEWER_PASSWORD",
                 "CLAIMS_HASH_KEYS", "CLAIMS_S3_SECRET_KEY", "DEMO_SFTP_PASSWORD") {
    Set-IfMissing $key (New-Secret)
}
Set-IfMissing "CLAIMS_FILE_KEYS" (New-FernetKey)
if ((Get-EnvValue "GEMINI_API_KEY") -eq "" -and (Get-EnvValue "GROQ_API_KEY") -eq "") {
    Write-Host "note: no GEMINI_API_KEY or GROQ_API_KEY in .env: AI suggestions will be unavailable"
}

Write-Host "building and starting (the first build downloads models and takes a few minutes)..."
docker compose --profile demo up -d --build
if ($LASTEXITCODE -ne 0) { throw "docker compose failed" }

Write-Host -NoNewline "waiting for the claims app"
$ready = $false
for ($i = 0; $i -lt 120; $i++) {
    try {
        Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 "http://127.0.0.1:8081/healthz" | Out-Null
        $ready = $true; break
    } catch { Write-Host -NoNewline "."; Start-Sleep -Seconds 2 }
}
Write-Host ""
if (-not $ready) { throw "the claims app didn't start; see: docker compose --profile demo logs migrate claims" }

Write-Host "Open $Url"
Write-Host "Logins: demo/demo-analyst, demo/demo-reviewer, demo/demo-admin, demo/demo-viewer"
Write-Host "Passwords: the DEMO_*_PASSWORD values in your .env"
if (-not $env:DEMO_NO_BROWSER) { Start-Process $Url }
