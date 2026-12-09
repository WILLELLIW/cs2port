<#
.SYNOPSIS
    Build a standalone Windows distribution of cs2port (CLI + thin tkinter GUI) via PyInstaller.
.DESCRIPTION
    Creates dist/cs2port/cs2port.exe with bundled YAML mapping tables, Jinja2 report templates,
    and the MIT/CC0 showcase map example, then executes offline CLI smoke tests.
#>
[CmdletBinding()]
param(
    [string]$PythonExe = "python",
    [switch]$Clean
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Push-Location $RepoRoot

try {
    Write-Host "[1/4] Checking Python & PyInstaller..." -ForegroundColor Cyan
    & $PythonExe -c "import PyInstaller, cs2port; print('PyInstaller', PyInstaller.__version__, 'cs2port', cs2port.__version__)"
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller or cs2port is not installed in '$PythonExe'. Install with: pip install -e .[packaging]"
    }

    if ($Clean) {
        Write-Host "[Clean] Removing previous build/ and dist/ directories..." -ForegroundColor Yellow
        Remove-Item -Recurse -Force -ErrorAction SilentlyContinue build, dist
    }

    Write-Host "[2/4] Building dist/cs2port via packaging/cs2port.spec..." -ForegroundColor Cyan
    & $PythonExe -m PyInstaller --noconfirm packaging/cs2port.spec
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller build failed with exit code $LASTEXITCODE"
    }

    Write-Host "[3/4] Copying docs, license, and MIT/CC0 showcase sample..." -ForegroundColor Cyan
    $DistDir = Join-Path $RepoRoot "dist\cs2port"
    foreach ($doc in @("README.md", "LICENSE", "CONTRIBUTING.md")) {
        $src = Join-Path $RepoRoot $doc
        if (Test-Path $src) {
            Copy-Item -Force $src $DistDir
        }
    }
    $ShowcaseSrc = Join-Path $RepoRoot "examples\ze_cs2port_showcase"
    if (Test-Path $ShowcaseSrc) {
        Copy-Item -Recurse -Force $ShowcaseSrc (Join-Path $DistDir "examples\ze_cs2port_showcase")
    }

    Write-Host "[4/4] Running smoke tests against dist\cs2port\cs2port.exe..." -ForegroundColor Cyan
    $ExePath = Join-Path $DistDir "cs2port.exe"
    & $ExePath --help | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Smoke test `--help` failed." }

    & $ExePath doctor | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Smoke test `doctor` failed." }

    Write-Host "Build succeeded: $ExePath" -ForegroundColor Green
    Write-Host "  CLI usage: .\dist\cs2port\cs2port.exe --help"
    Write-Host "  GUI usage: .\dist\cs2port\cs2port.exe gui"
}
finally {
    Pop-Location
}
