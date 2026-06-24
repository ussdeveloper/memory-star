# MemoryStar dist build — sync payload from repo + optional Setup EXE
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
    $files = @("server.py", "database.py", "config.py", "ui.html", "requirements.txt")
    foreach ($f in $files) {
        $src = Join-Path $RepoRoot $f
        if (-not (Test-Path $src)) { throw "Missing source file: $src" }
        Copy-Item $src (Join-Path $payload $f) -Force
        Write-Host "  synced $f" -ForegroundColor Gray
    }
    Copy-Item (Join-Path $RepoRoot "AGENTS.md") (Join-Path $DistRoot "AGENTS.md") -Force
    Write-Host "[OK] Payload synced" -ForegroundColor Green
}

if ($SkipExe) {
    Write-Host "[SKIP] EXE build" -ForegroundColor Yellow
    exit 0
}

$setupPs1 = Join-Path $DistRoot "MemoryStar-Setup.ps1"
$setupExe = Join-Path $DistRoot "MemoryStar-Setup.exe"
if (-not (Test-Path $setupPs1)) { throw "Missing $setupPs1" }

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
            Move-Item $pyExe $setupExe -Force
            $built = $true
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

$sizeMb = [math]::Round((Get-Item $setupExe).Length / 1MB, 2)
Write-Host "[OK] $setupExe ($sizeMb MB)" -ForegroundColor Green

$zipPath = Join-Path $DistRoot "MemoryStar-Windows.zip"
if (Test-Path $zipPath) { Remove-Item $zipPath -Force }
$toZip = @(
    "MemoryStar-Setup.exe",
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
} finally {
    Pop-Location
}
