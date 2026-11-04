# Regenerate the hash-pinned requirements*.txt files from requirements*.in (pip-tools).
# scripts/check_pins.py requires the --hash= lines this produces.
#   powershell -ExecutionPolicy Bypass -File scripts\compile_requirements.ps1
# Needs pip-compile: pip install -r requirements-dev.txt (or pip install pip-tools).
# Base runs first: requirements-dev/-prod/-voice.in constrain against requirements.txt.
[CmdletBinding()]
param()
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

if (-not (Get-Command pip-compile -ErrorAction SilentlyContinue)) {
    throw "pip-compile not found; install pip-tools (requirements-dev.in) first"
}

foreach ($suffix in @("", "-dev", "-prod", "-voice")) {
    $in = "requirements$suffix.in"
    $out = "requirements$suffix.txt"
    $extra = @()
    # resemblyzer needs torch; take the CPU-only wheels (same index as CI).
    if ($suffix -eq "-voice") { $extra = @("--extra-index-url", "https://download.pytorch.org/whl/cpu") }
    Write-Host "Compiling $in -> $out"
    pip-compile --generate-hashes --allow-unsafe @extra "--output-file=$out" $in
    if ($LASTEXITCODE -ne 0) { throw "pip-compile failed for $in" }
}
Write-Host "Done. Run: python scripts/check_pins.py"
