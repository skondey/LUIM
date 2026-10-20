<#
.SYNOPSIS
  One-command DDI-AI run: preflight, deps, migrations, fonts, tests, then make/resume a course.
.EXAMPLE
  .\scripts\run_all.ps1 -RunId 22f60d39-749f-4200-8f0a-b23196292da4
.EXAMPLE
  .\scripts\run_all.ps1 -Program "Beekeeping" -Lessons s01e01 -CostCap 2
.EXAMPLE
  .\scripts\run_all.ps1 -RunId 22f60d39-749f-4200-8f0a-b23196292da4 -VoiceProfile <profile-id>
  (re-narrates the run in that voice and re-renders the videos; "stock" = stock voice)
.EXAMPLE
  .\scripts\run_all.ps1 -RunId 22f60d39-749f-4200-8f0a-b23196292da4 -VoiceProfile "Authos Voice01"
  (a profile name works too: the CLI resolves it to the single active profile with that name)
#>
param(
    [string]$RunId,
    [string]$Program = "Docker",
    [string]$Lessons,
    [string]$VoiceProfile,   # voice profile id, name or "stock"; passed as --voice-profile to make/resume
    [double]$CostCap = 0,
    [switch]$SkipTests,
    [ValidateSet("auto", "review")][string]$Mode = "auto"
)

# Deliberately NOT setting $ErrorActionPreference = "Stop": in PowerShell 5.1 that turns
# any stderr output from native tools (docker, pip, pytest) into a terminating error.
# Native failures are caught via Check() / $LASTEXITCODE instead.

$repoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $repoRoot

$logDir = Join-Path $repoRoot "storage\logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$logFile = Join-Path $logDir ("run_all-{0}.log" -f (Get-Date -Format "yyyyMMdd-HHmmss"))
Start-Transcript -Path $logFile | Out-Null

function Step($n, $title) {
    Write-Host ""
    Write-Host "[$n/7] $title" -ForegroundColor Cyan
}

function Check($what) {
    if ($LASTEXITCODE -ne 0) {
        throw "$what failed (exit $LASTEXITCODE)"
    }
}

try {
    # Refresh PATH so tools installed since this shell opened are visible.
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" +
                [Environment]::GetEnvironmentVariable("Path", "User")
    $wingetFfmpeg = Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Links\ffmpeg.exe"
    if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue) -and (Test-Path $wingetFfmpeg)) {
        $env:Path = (Split-Path -Parent $wingetFfmpeg) + ";" + $env:Path
    }

    $py = ".\.venv\Scripts\python.exe"
    if (-not (Test-Path $py)) {
        throw "Python venv not found at $py (create it with: python -m venv .venv)"
    }

    # ------------------------------------------------------------------
    Step 1 "Preflight"
    docker info *> $null
    if ($LASTEXITCODE -ne 0) {
        throw "Docker is not reachable. Start Docker Desktop and wait until it says Running"
    }
    docker compose up -d
    Check "docker compose up"
    if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) {
        throw "ffmpeg not found on PATH (install with: winget install Gyan.FFmpeg)"
    }
    Write-Host "Docker and ffmpeg OK"

    # ------------------------------------------------------------------
    Step 2 "Dependencies"
    & $py -m pip install -q -r requirements.txt -r requirements-dev.txt
    Check "pip install"
    & $py -c "import piper" 2>$null
    if ($LASTEXITCODE -ne 0) {
        & $py -m pip install -q "piper-tts>=1.3,<2"
        if ($LASTEXITCODE -ne 0) {
            Write-Warning "Piper not installed; narration will be a test tone"
        }
    }
    & $py -m alembic upgrade head
    Check "alembic upgrade"

    # ------------------------------------------------------------------
    Step 3 "Fonts"
    if (-not (Get-ChildItem -Path "assets\fonts\Fraunces*.ttf" -ErrorAction SilentlyContinue)) {
        try {
            & .\scripts\fetch_fonts.ps1
        } catch {
            Write-Warning "Font fetch failed: $($_.Exception.Message)"
        }
    } else {
        Write-Host "Fonts present"
    }

    # ------------------------------------------------------------------
    Step 4 "Tests"
    if ($SkipTests) {
        Write-Host "Skipped (-SkipTests)"
    } else {
        & $py -m pytest tests/unit -q -x
        Check "unit tests"
        & $py -m pytest tests/integration -q
        if ($LASTEXITCODE -ne 0) {
            Write-Host "integration tests failed (often a network timeout); continuing because unit tests passed" -ForegroundColor Yellow
        }
    }

    # ------------------------------------------------------------------
    Step 5 "Environment"
    $env:DDI__SANDBOX__NETWORK_ENABLED = "true"
    $env:DDI__QA__AUTO_REVISE__MAX_ROUNDS = "2"
    Write-Host "DDI__SANDBOX__NETWORK_ENABLED=true, DDI__QA__AUTO_REVISE__MAX_ROUNDS=2"

    # ------------------------------------------------------------------
    Step 6 "Run"
    # Note: $args is automatic in PowerShell, so use a distinct name.
    $cliArgs = @()
    if ($RunId) {
        $cliArgs += @("resume", $RunId, "--from", "execute")
        if ($CostCap -gt 0) {
            $cliArgs += @("--cost-cap", $CostCap.ToString([Globalization.CultureInfo]::InvariantCulture))
        }
        if ($Lessons) { $cliArgs += @("--lessons", $Lessons) }
        if ($VoiceProfile) { $cliArgs += @("--voice-profile", $VoiceProfile) }
        if ($Mode -eq "auto") { $cliArgs += "--yes" }
    } else {
        $cliArgs += @("make", $Program, "--mode", $Mode)
        if ($CostCap -gt 0) {
            $cliArgs += @("--cost-cap", $CostCap.ToString([Globalization.CultureInfo]::InvariantCulture))
        }
        if ($Lessons) { $cliArgs += @("--lessons", $Lessons) }
        if ($VoiceProfile) { $cliArgs += @("--voice-profile", $VoiceProfile) }
        if ($Mode -eq "auto") { $cliArgs += "--yes" }
    }
    Write-Host ("python -m ddi_ai.cli.main " + ($cliArgs -join " "))
    & $py -m ddi_ai.cli.main @cliArgs
    Check "ddi_ai run"

    # ------------------------------------------------------------------
    Step 7 "Summary"
    $report = Get-ChildItem -Path "storage\courses" -Recurse -Filter "report.md" -ErrorAction SilentlyContinue |
        Where-Object { $_.Directory.Name -eq "qa" } |
        Sort-Object LastWriteTime -Descending |
        Select-Object -First 1
    if (-not $report) {
        Write-Warning "No storage\courses\*\qa\report.md found"
    } else {
        $courseDir = $report.Directory.Parent.FullName
        $videos = Join-Path $courseDir "videos"
        $mp4Count = @(Get-ChildItem -Path $videos -Recurse -Filter "*.mp4" -ErrorAction SilentlyContinue).Count
        Write-Host "Videos: $videos ($mp4Count mp4)"
        Write-Host "Report: $($report.FullName)"
        Write-Host ""

        $printing = $false
        $inBlocking = $false
        foreach ($line in Get-Content -Path $report.FullName -Encoding UTF8) {
            if (-not $printing -and $line -like "**Publish allowed*") { $printing = $true }
            if (-not $printing) { continue }
            if ($line -match "^## ") {
                if ($inBlocking) { break }
                if ($line -match "^## Blocking") { $inBlocking = $true }
            }
            Write-Host $line
        }
    }

    Write-Host ""
    Write-Host "Done." -ForegroundColor Green
}
catch {
    Write-Host "FAILED: $($_.Exception.Message)" -ForegroundColor Red
    exit 1   # finally still runs
}
finally {
    Stop-Transcript -ErrorAction SilentlyContinue | Out-Null
}
