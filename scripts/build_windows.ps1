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
    [switch]$Clean,
    [switch]$SkipSmokeTest
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Push-Location $RepoRoot

try {
    Write-Host "[1/4] Checking Python & PyInstaller..." -ForegroundColor Cyan
    $PyInfo = & $PythonExe -c "import sys, pathlib, PyInstaller, cs2port; print(pathlib.Path(sys.executable).resolve()); print('PyInstaller', PyInstaller.__version__, 'cs2port', cs2port.__version__)"
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller or cs2port is not installed in '$PythonExe'. Install with: pip install -e .[packaging]"
    }
    $ResolvedPyExe = ($PyInfo | Select-Object -First 1).Trim()
    $PyVersionLine = ($PyInfo | Select-Object -Skip 1 -First 1)
    Write-Host $PyVersionLine

    # Conda environments place ffi.dll / libcrypto / tcl86t / tk86t under <env>\Library\bin.
    # Prepend it to PATH so PyInstaller resolves and bundles all native runtime DLLs cleanly.
    $PyDir = Split-Path -Parent $ResolvedPyExe
    $CondaLibBin = Join-Path $PyDir "Library\bin"
    $OldPath = $env:PATH
    if (Test-Path $CondaLibBin) {
        Write-Host "[Env] Detected Conda Library\bin -> $CondaLibBin" -ForegroundColor DarkCyan
        $env:PATH = "$CondaLibBin;$PyDir;$env:PATH"
    }

    if ($Clean) {
        Write-Host "[Clean] Removing previous build/ and dist/ directories..." -ForegroundColor Yellow
        Remove-Item -Recurse -Force -ErrorAction SilentlyContinue build, dist
    }

    Write-Host "[2/4] Building dist/cs2port via packaging/cs2port.spec..." -ForegroundColor Cyan
    & $PythonExe -m PyInstaller --noconfirm packaging/cs2port.spec
    $env:PATH = $OldPath
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller build failed with exit code $LASTEXITCODE"
    }

    Write-Host "[3/4] Copying docs, license, and MIT/CC0 showcase sample..." -ForegroundColor Cyan
    $DistDir = Join-Path $RepoRoot "dist\cs2port"
    foreach ($doc in @("README.md", "README.zh-CN.md", "LICENSE", "CONTRIBUTING.md")) {
        $src = Join-Path $RepoRoot $doc
        if (Test-Path $src) {
            Copy-Item -Force $src $DistDir
        }
    }
    $ShowcaseSrc = Join-Path $RepoRoot "examples\ze_cs2port_showcase"
    if (Test-Path $ShowcaseSrc) {
        Copy-Item -Recurse -Force $ShowcaseSrc (Join-Path $DistDir "examples\ze_cs2port_showcase")
    }

    $ExePath = Join-Path $DistDir "cs2port.exe"
    if (-not $SkipSmokeTest) {
        Write-Host "[4/4] Running smoke tests against dist\cs2port\cs2port.exe..." -ForegroundColor Cyan
        $HelpOut = & $ExePath --help 2>&1
        if ($LASTEXITCODE -ne 0) {
            Write-Host ($HelpOut -join "`n") -ForegroundColor Red
            throw "Smoke test `--help` failed (exit=$LASTEXITCODE)."
        }

        $DocOut = & $ExePath doctor 2>&1
        if ($LASTEXITCODE -ne 0) {
            Write-Host ($DocOut -join "`n") -ForegroundColor Red
            throw "Smoke test `doctor` failed (exit=$LASTEXITCODE)."
        }
    } else {
        Write-Host "[4/4] Skipped smoke tests (-SkipSmokeTest)." -ForegroundColor Yellow
    }

    Write-Host "Build succeeded: $ExePath" -ForegroundColor Green
    Write-Host "  CLI usage: .\dist\cs2port\cs2port.exe --help"
    Write-Host "  GUI usage: .\dist\cs2port\cs2port.exe gui"
}
finally {
    Pop-Location
}
