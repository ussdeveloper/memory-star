# Package memorystar-ui.vsix for the Windows installer bundle.
param(
    [string]$OutDir = ""
)

$ErrorActionPreference = "Stop"
$ExtRoot = $PSScriptRoot
$RepoRoot = Split-Path $ExtRoot -Parent
if (-not $OutDir) {
    $OutDir = Join-Path $RepoRoot "dist\install\extension"
}
New-Item -ItemType Directory -Path $OutDir -Force | Out-Null
$OutVsix = Join-Path $OutDir "memorystar-ui.vsix"
if (Test-Path $OutVsix) { Remove-Item $OutVsix -Force }

Write-Host "[...] Packaging memorystar-ui.vsix ..." -ForegroundColor Yellow
Push-Location $ExtRoot
try {
    $npx = Get-Command npx -ErrorAction SilentlyContinue
    if (-not $npx) {
        throw "npx not found. Install Node.js from https://nodejs.org"
    }
    & npx --yes @vscode/vsce@latest package --allow-missing-repository --out $OutVsix
    if ($LASTEXITCODE -ne 0) { throw "vsce package failed with exit $LASTEXITCODE" }
} finally {
    Pop-Location
}

$sizeKb = [math]::Round((Get-Item $OutVsix).Length / 1KB, 1)
Write-Host "[OK] $OutVsix ($sizeKb KB)" -ForegroundColor Green
