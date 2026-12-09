# Download ONLY CS:GO Legacy pak01_*.vpk (~13-15 GB) into work/csgo_legacy/
# without touching or downgrading your CS2 installation.
# Requires Steam login via mobile QR scan (-qr).

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$Dll = Join-Path $RepoRoot "work\tools\depotdownloader\DepotDownloader.dll"
$OutDir = Join-Path $RepoRoot "work\csgo_legacy"
$FileList = Join-Path $RepoRoot "work\tools\depotdownloader\pak01_only.txt"

if (-not (Test-Path $Dll)) {
    throw "DepotDownloader.dll not found at $Dll"
}

New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
Set-Content -Path $FileList -Encoding ASCII -Value "regex:^csgo[/\\]pak01_.*\.vpk$"

Write-Host "[cs2port] Downloading CS:GO Legacy Depot 731 (pak01_*.vpk only) to: $OutDir" -ForegroundColor Cyan
Write-Host "[cs2port] Scan the QR code with Steam Mobile App to authorize (no password typed)." -ForegroundColor Yellow

dotnet $Dll `
    -app 730 `
    -depot 731 `
    -branch csgo_legacy `
    -manifest 1224088799001669801 `
    -filelist $FileList `
    -dir $OutDir `
    -max-downloads 16 `
    -qr
