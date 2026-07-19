$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $projectRoot
New-Item -ItemType Directory -Force -Path "backups" | Out-Null
$timestamp = Get-Date -Format "yyyyMMdd-HHmmss"
$destination = "backups\web-radio-$timestamp.dump"
docker compose exec -T db pg_dump -U web_radio -d web_radio -Fc > $destination
Write-Host "PostgreSQL backup created at $destination"
