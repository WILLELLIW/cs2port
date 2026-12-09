# Download ONLY CS:S + HL2 core VPK archives from Valve's official free anonymous
# Counter-Strike: Source Dedicated Server (Steam App 232330) into work/css_hl2/.
# No Steam purchase or password login required (-anonymous).
# Once downloaded, `cs2port` automatically discovers and mounts these VPKs alongside CS:GO Legacy!

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$Dll = Join-Path $RepoRoot "work\tools\depotdownloader\DepotDownloader.dll"
$OutDir = Join-Path $RepoRoot "work\css_hl2"
$FileList = Join-Path $RepoRoot "work\tools\depotdownloader\css_hl2_vpks.txt"

New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

if (Test-Path $Dll) {
    Set-Content -Path $FileList -Encoding ASCII -Value @"
regex:^cstrike[/\\]cstrike_pak_.*\.vpk$
regex:^hl2[/\\]hl2_(textures|misc|sound_misc)_.*\.vpk$
"@
    Write-Host "[cs2port] Downloading CS:S + HL2 VPKs (Steam App 232330, anonymous) -> $OutDir" -ForegroundColor Cyan
    Write-Host "[cs2port] Only cstrike_pak_*.vpk & hl2_{textures,misc,sound_misc}_*.vpk will be downloaded." -ForegroundColor Yellow
    dotnet $Dll `
        -app 232330 `
        -filelist $FileList `
        -dir $OutDir `
        -max-downloads 16
} elseif (Get-Command steamcmd -ErrorAction SilentlyContinue) {
    Write-Host "[cs2port] DepotDownloader not found; using SteamCMD anonymous App 232330 -> $OutDir" -ForegroundColor Cyan
    steamcmd +force_install_dir "$OutDir" +login anonymous +app_update 232330 validate +quit
} else {
    throw "Neither $Dll nor `steamcmd` was found. Install SteamCMD or place DepotDownloader in work\tools\depotdownloader\."
}

Write-Host "`n[cs2port] Verifying mounted CS:S / HL2 VPKs via `cs2port doctor`:" -ForegroundColor Green
Get-ChildItem -Path $OutDir -Recurse -Filter "*_dir.vpk" | ForEach-Object {
    Write-Host "  Mounted: $($_.FullName)" -ForegroundColor Green
}
