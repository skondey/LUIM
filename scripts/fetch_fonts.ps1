# Download the brand fonts (Fraunces for headings, Inter for body text) into
# assets/fonts/, together with their SIL Open Font License texts.
#
# Usage (from the repo root):  .\scripts\fetch_fonts.ps1 [-Force]
#
# Note: the Google Fonts repo ships *variable* fonts, not static Regular/Bold
# files. They are saved under bracket-free local names (`<Family>-VariableFont.ttf`,
# `<Family>-Italic-VariableFont.ttf`), the names listed in assets/fonts/fonts.json.
# ddi_ai/video_pipeline/slides.py looks fonts up by glob (`Fraunces*.ttf`,
# `Inter*.ttf`, also `.otf`; non-italic files preferred), so these variable
# files are picked up as-is; Pillow renders their default instance.

[CmdletBinding()]
param([switch]$Force)

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
$fontsDir = Join-Path $repoRoot "assets\fonts"
New-Item -ItemType Directory -Force -Path $fontsDir | Out-Null

$base = "https://github.com/google/fonts/raw/main/ofl"
# remote path (URL-encoded) -> local file name
$files = [ordered]@{
    "fraunces/Fraunces%5BSOFT%2CWONK%2Copsz%2Cwght%5D.ttf"        = "Fraunces-VariableFont.ttf"
    "fraunces/Fraunces-Italic%5BSOFT%2CWONK%2Copsz%2Cwght%5D.ttf" = "Fraunces-Italic-VariableFont.ttf"
    "fraunces/OFL.txt"                                            = "Fraunces-OFL.txt"
    "inter/Inter%5Bopsz%2Cwght%5D.ttf"                            = "Inter-VariableFont.ttf"
    "inter/Inter-Italic%5Bopsz%2Cwght%5D.ttf"                     = "Inter-Italic-VariableFont.ttf"
    "inter/OFL.txt"                                               = "Inter-OFL.txt"
}

foreach ($remote in $files.Keys) {
    $target = Join-Path $fontsDir $files[$remote]
    if ((Test-Path -LiteralPath $target) -and -not $Force) {
        Write-Host "exists, skipping: $($files[$remote])"
        continue
    }
    $url = "$base/$remote"
    Write-Host "downloading $url"
    # -OutFile treats [ ] as wildcards on Windows PowerShell 5.1: download to a
    # plain temp name, then move with -LiteralPath.
    $tmp = Join-Path $fontsDir ("download-" + [guid]::NewGuid().ToString("N") + ".tmp")
    Invoke-WebRequest -Uri $url -OutFile $tmp -UseBasicParsing
    Move-Item -LiteralPath $tmp -Destination $target -Force
}

Write-Host "Fonts are in $fontsDir"
