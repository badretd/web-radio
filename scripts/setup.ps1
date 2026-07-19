$ErrorActionPreference = "Stop"

$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $projectRoot

if (-not (Test-Path ".env")) {
    Copy-Item ".env.example" ".env"
    throw "Created .env. Set POSTGRES_PASSWORD and WEB_RADIO_REFRESH_HASH_KEY, then run this script again."
}

docker compose up -d --build
docker compose ps
Write-Host "Web Radio is available at http://localhost/"
