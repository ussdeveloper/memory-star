# MemoryStar dist build - sync payload from repo + optional Setup EXE
param(
    [switch]$SkipExe,
    [switch]$SkipSync
)

$ErrorActionPreference = "Stop"
$DistRoot = $PSScriptRoot
$RepoRoot = Split-Path $DistRoot -Parent

Write-Host "MemoryStar dist build" -ForegroundColor Cyan
Write-Host "  Repo: $RepoRoot"
Write-Host "  Dist: $DistRoot"

if (-not $SkipSync) {
    $payload = Join-Path $DistRoot "memorystar"
    New-Item -ItemType Directory -Path $payload -Force | Out-Null
    $files = @("server.py", "database.py", "config.py", "quantum_storage.py", "ui.html", "requirements.txt")
    foreach ($f in $files) {
        $src = Join-Path $RepoRoot $f
        if (-not (Test-Path $src)) { throw "Missing source file: $src" }
        Copy-Item $src (Join-Path $payload $f) -Force
        Write-Host "  synced $f" -ForegroundColor Gray
    }
    Copy-Item (Join-Path $RepoRoot "AGENTS.md") (Join-Path $DistRoot "AGENTS.md") -Force
    Copy-Item (Join-Path $RepoRoot "LICENSE") (Join-Path $DistRoot "LICENSE") -Force
    Write-Host "[OK] Payload synced" -ForegroundColor Green

    $extBuild = Join-Path $RepoRoot "extension\build.ps1"
    if (Test-Path $extBuild) {
        & $extBuild
    } else {
        Write-Host "[WARN] extension/build.ps1 missing - skip VSIX" -ForegroundColor Yellow
    }
}

if ($SkipExe) {
    Write-Host "[SKIP] EXE build" -ForegroundColor Yellow
    exit 0
}

$setupPs1 = Join-Path $DistRoot "MemoryStar-Setup.ps1"
$setupExe = Join-Path $DistRoot "MemoryStar-Setup.exe"
if (-not (Test-Path $setupPs1)) { throw "Missing $setupPs1" }

# Fail fast if non-ASCII crept into the installer (breaks PowerShell on some Windows locales).
$setupRaw = Get-Content -Path $setupPs1 -Raw -Encoding UTF8
if ($setupRaw -match '[^\x00-\x7F]') {
    throw "MemoryStar-Setup.ps1 contains non-ASCII characters. Use ASCII only in installer strings."
}

# Fail fast on PowerShell syntax errors before we bother building the EXE.
$parseErrors = $null
[void][System.Management.Automation.Language.Parser]::ParseFile($setupPs1, [ref]$null, [ref]$parseErrors)
if ($parseErrors -and $parseErrors.Count -gt 0) {
    $parseErrors | ForEach-Object { Write-Host ("  parse error: " + $_.Message) -ForegroundColor Red }
    throw "MemoryStar-Setup.ps1 has PowerShell syntax errors (see above)."
}
Write-Host "[OK] Installer syntax validated" -ForegroundColor Green

# Pull the installer version from the script so artifact names stay in sync.
$script:Version = "0.0.0"
if ($setupRaw -match '\$script:InstallerVersion\s*=\s*"([^"]+)"') {
    $script:Version = $Matches[1]
    Write-Host "[OK] Installer version: v$script:Version" -ForegroundColor Green
} else {
    Write-Host "[WARN] Could not read InstallerVersion - using $script:Version" -ForegroundColor Yellow
}

# Build standalone EXE via PyInstaller (project venv) or ps2exe if available
$built = $false
$venvPy = Join-Path $RepoRoot ".venv\Scripts\python.exe"
if (Test-Path $venvPy) {
    Write-Host "[...] Building MemoryStar-Setup.exe (PyInstaller) ..." -ForegroundColor Yellow
    Push-Location $DistRoot
    try {
        & $venvPy -m PyInstaller --noconfirm --clean MemoryStar-Setup.spec
        $pyExe = Join-Path $DistRoot "dist\MemoryStar-Setup.exe"
        if (Test-Path $pyExe) {
            # Always produce the canonical versioned EXE; this never collides with
            # a running MemoryStar-Setup.exe and makes the version obvious.
            $script:VersionedExe = Join-Path $DistRoot ("MemoryStar-Setup-v{0}.exe" -f $script:Version)
            Copy-Item $pyExe $script:VersionedExe -Force
            Write-Host "[OK] $script:VersionedExe" -ForegroundColor Green

            # Best-effort refresh of the unversioned alias (may be locked if open).
            $copied = $false
            try {
                if (Test-Path $setupExe) {
                    Remove-Item $setupExe -Force -ErrorAction Stop
                }
                Copy-Item $pyExe $setupExe -Force
                $copied = $true
            } catch {
                Write-Host "[WARN] $setupExe is locked - use the versioned EXE above" -ForegroundColor Yellow
            }
            $built = (Test-Path $script:VersionedExe) -or $copied
        }
        Remove-Item (Join-Path $DistRoot "build") -Recurse -Force -ErrorAction SilentlyContinue
        Remove-Item (Join-Path $DistRoot "dist") -Recurse -Force -ErrorAction SilentlyContinue
    } finally {
        Pop-Location
    }
}

if (-not $built -and (Get-Module -ListAvailable -Name ps2exe)) {
    Import-Module ps2exe -ErrorAction Stop
    Write-Host "[...] Building MemoryStar-Setup.exe (ps2exe) ..." -ForegroundColor Yellow
    Invoke-ps2exe -inputFile $setupPs1 -outputFile $setupExe -title "MemoryStar Setup" -noConsole:$false -requireAdmin:$false
    $built = Test-Path $setupExe
}

if (-not $built) {
    throw "EXE build failed. Ensure .venv exists with PyInstaller: pip install pyinstaller"
}

# Prefer the versioned EXE for reporting/packaging; fall back to the alias.
$primaryExe = if ($script:VersionedExe -and (Test-Path $script:VersionedExe)) {
    $script:VersionedExe
} else {
    $setupExe
}
$sizeMb = [math]::Round((Get-Item $primaryExe).Length / 1MB, 2)
Write-Host "[OK] $primaryExe ($sizeMb MB)" -ForegroundColor Green

# Versioned zip so downloads are self-identifying; refresh the plain alias too.
$zipName = "MemoryStar-Windows-v{0}.zip" -f $script:Version
$zipPath = Join-Path $DistRoot $zipName
if (Test-Path $zipPath) { Remove-Item $zipPath -Force }

# Stage the versioned EXE under the canonical name the package expects, but only
# if the alias is writable; otherwise zip whichever EXE is available.
$exeForZip = if (Test-Path $setupExe) { "MemoryStar-Setup.exe" } else { Split-Path $primaryExe -Leaf }
$toZip = @(
    $exeForZip,
    "MemoryStar-Setup.bat",
    "MemoryStar-Setup.ps1",
    "LICENSE",
    "README.md",
    "AGENTS.md",
    "memorystar",
    "install",
    "examples"
)
Push-Location $DistRoot
try {
    Compress-Archive -Path $toZip -DestinationPath $zipPath -Force
    Write-Host "[OK] $zipPath" -ForegroundColor Green
    $aliasZip = Join-Path $DistRoot "MemoryStar-Windows.zip"
    try {
        Copy-Item $zipPath $aliasZip -Force -ErrorAction Stop
        Write-Host "[OK] $aliasZip" -ForegroundColor Green
    } catch {
        Write-Host "[WARN] $aliasZip is locked - use $zipName" -ForegroundColor Yellow
    }
} finally {
    Pop-Location
}

Write-Host ""
Write-Host "Artifacts:" -ForegroundColor Cyan
Write-Host "  MemoryStar-Setup-v$script:Version.exe   (versioned installer)" -ForegroundColor Gray
Write-Host "  MemoryStar-Windows-v$script:Version.zip  (versioned package)" -ForegroundColor Gray
