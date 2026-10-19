# DDI-Ai backup for Windows / local Docker Desktop (task 33.3).
# Dumps the local docker-compose.yml Postgres (pg_dump -Fc) and zips ./storage.
#   powershell -ExecutionPolicy Bypass -File scripts\backup.ps1 [-BackupDir .\backups] [-RetentionDays 14]
[CmdletBinding()]
param(
    [string]$BackupDir = ".\backups",
    [int]$RetentionDays = 14,
    [string]$ComposeFile = "docker-compose.yml",
    [string]$StoragePath = ".\storage",
    [string]$RcloneRemote = $env:RCLONE_REMOTE
)
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

$stamp = (Get-Date).ToUniversalTime().ToString("yyyyMMddTHHmmssZ")
New-Item -ItemType Directory -Force -Path $BackupDir | Out-Null
$dbFile = Join-Path $BackupDir "ddi-ai-db-$stamp.dump"
$storageFile = Join-Path $BackupDir "ddi-ai-storage-$stamp.zip"

Write-Host "Dumping database -> $dbFile"
# Dump inside the container and copy out: PowerShell pipes would corrupt binary output.
docker compose -f $ComposeFile exec -T postgres pg_dump -U ddi_ai -d ddi_ai -Fc -f /tmp/ddi-ai.dump
if ($LASTEXITCODE -ne 0) { throw "pg_dump failed" }
$container = (docker compose -f $ComposeFile ps -q postgres).Trim()
docker cp "${container}:/tmp/ddi-ai.dump" $dbFile
if ($LASTEXITCODE -ne 0) { throw "docker cp failed" }
docker compose -f $ComposeFile exec -T postgres rm -f /tmp/ddi-ai.dump | Out-Null

if (Test-Path $StoragePath) {
    Write-Host "Archiving storage -> $storageFile"
    Compress-Archive -Path (Join-Path $StoragePath "*") -DestinationPath $storageFile -Force
}

Get-ChildItem $BackupDir -Filter "ddi-ai-*" |
    Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-$RetentionDays) } |
    Remove-Item -Verbose

if ($RcloneRemote) {
    if (Get-Command rclone -ErrorAction SilentlyContinue) {
        rclone copy $BackupDir $RcloneRemote --include "ddi-ai-*$stamp*"
    } else {
        Write-Warning "RCLONE_REMOTE set but rclone not found; off-site copy skipped"
    }
}
Write-Host "Backup complete: $stamp"
