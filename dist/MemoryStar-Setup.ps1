# MemoryStar Project Installer (Windows)
# Picks a project folder + IDE, copies runtime, creates venv, writes MCP config.
#
# Usage:
#   Double-click MemoryStar-Setup.bat
#   or: powershell -ExecutionPolicy Bypass -File MemoryStar-Setup.ps1

param(
    [string]$ProjectPath = "",
    [ValidateSet("", "cursor", "vscode", "opencode", "all")]
    [string]$Ide = "",
    [switch]$Force
)

$ErrorActionPreference = "Stop"

function Write-Title($text) {
    Write-Host ""
    Write-Host "========================================" -ForegroundColor Cyan
    Write-Host "  $text" -ForegroundColor Cyan
    Write-Host "========================================" -ForegroundColor Cyan
}

function Convert-ToSlashPath([string]$Path) {
    if (-not $Path) { return "" }
    return ($Path.TrimEnd('\') -replace '\\', '/')
}

function Invoke-VenvPython {
    param(
        [string]$RuntimeRoot,
        [Parameter(ValueFromRemainingArguments = $true)]
        [string[]]$PyArgs
    )
    $exe = Join-Path $RuntimeRoot ".venv\Scripts\python.exe"
    if (-not (Test-Path -LiteralPath $exe)) {
        throw "venv python not found: $exe"
    }
    & $exe @PyArgs
    if ($LASTEXITCODE -ne 0) {
        throw "python exited with code $LASTEXITCODE"
    }
}

function Resolve-Python {
    # Prefer Python 3.10-3.13 (chromadb/onnxruntime wheels); avoid 3.14+ when possible.
    if (Get-Command py -ErrorAction SilentlyContinue) {
        foreach ($minor in @(13, 12, 11, 10)) {
            $tag = "3.$minor"
            $verLine = & py "-$tag" -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}')" 2>$null
            if ($LASTEXITCODE -eq 0 -and $verLine) {
                $display = "Python $verLine".Trim()
                return [ordered]@{
                    Launcher  = "py"
                    VersionArg = "-$tag"
                    Display   = $display
                    Risky     = $false
                }
            }
        }
    }
    $verText = (python --version 2>&1).ToString().Trim()
    if ($verText -match 'Python 3\.(\d+)') {
        $minor = [int]$Matches[1]
        if ($minor -ge 10 -and $minor -le 13) {
            return [ordered]@{
                Launcher   = "python"
                VersionArg = $null
                Display    = $verText
                Risky      = $false
            }
        }
        if ($minor -ge 14) {
            return [ordered]@{
                Launcher   = "python"
                VersionArg = $null
                Display    = $verText
                Risky      = $true
            }
        }
    }
    return $null
}

function Invoke-SystemPython {
    param(
        [hashtable]$Py,
        [Parameter(ValueFromRemainingArguments = $true)]
        [string[]]$PyArgs
    )
    if ($Py.Launcher -eq "py") {
        & py $Py.VersionArg @PyArgs
    } else {
        & python @PyArgs
    }
    if ($LASTEXITCODE -ne 0) {
        throw "python exited with code $LASTEXITCODE"
    }
}

function Install-VenvDependencies {
    param(
        [string]$RuntimeRoot,
        [string]$ReqFile
    )
    Write-Host "      Upgrading pip..." -ForegroundColor Gray
    Invoke-VenvPython -RuntimeRoot $RuntimeRoot -PyArgs @(
        '-m', 'pip', 'install', '--upgrade', 'pip', '--no-cache-dir'
    )
    Write-Host "      Installing dependencies (first run: 2-5 min, please wait)..." -ForegroundColor Gray
    Invoke-VenvPython -RuntimeRoot $RuntimeRoot -PyArgs @(
        '-m', 'pip', 'install', '-r', $ReqFile, '--no-cache-dir'
    )
    Write-Host "      Verifying imports..." -ForegroundColor Gray
    Invoke-VenvPython -RuntimeRoot $RuntimeRoot -PyArgs @(
        '-c', 'import mcp, chromadb, aiohttp; print("imports ok")'
    )
}

function Ensure-GitIgnoreLine([string]$GitIgnorePath, [string]$Line) {
    if (Test-Path $GitIgnorePath) {
        $raw = Get-Content -Path $GitIgnorePath -Raw -ErrorAction SilentlyContinue
        if ($raw -and ($raw -split "`n" | ForEach-Object { $_.Trim() }) -contains $Line.Trim()) {
            return $false
        }
        Add-Content -Path $GitIgnorePath -Value "`n$Line"
        return $true
    }
    Set-Content -Path $GitIgnorePath -Value $Line -Encoding UTF8
    return $true
}

function Pick-ProjectFolder {
    param([string]$Suggested = "")
    Add-Type -AssemblyName System.Windows.Forms | Out-Null
    $dialog = New-Object System.Windows.Forms.FolderBrowserDialog
    $dialog.Description = "Select the project folder where MemoryStar should be installed"
    $dialog.ShowNewFolderButton = $true
    if ($Suggested -and (Test-Path $Suggested)) {
        $dialog.SelectedPath = $Suggested
    }
    $result = $dialog.ShowDialog()
    if ($result -ne [System.Windows.Forms.DialogResult]::OK) {
        return $null
    }
    return $dialog.SelectedPath
}

function Pick-Ide {
    Write-Host ""
    Write-Host "Which IDE should be configured?" -ForegroundColor White
    Write-Host "  [1] Cursor" -ForegroundColor Gray
    Write-Host "  [2] VS Code / GitHub Copilot" -ForegroundColor Gray
    Write-Host "  [3] OpenCode" -ForegroundColor Gray
    Write-Host "  [4] All of the above" -ForegroundColor Gray
    Write-Host ""
    $choice = Read-Host "Enter 1-4 (default: 4)"
    if (-not $choice) { $choice = "4" }
    switch ($choice) {
        "1" { return @("cursor") }
        "2" { return @("vscode") }
        "3" { return @("opencode") }
        "4" { return @("cursor", "vscode", "opencode") }
        default {
            Write-Host "Invalid choice, using All." -ForegroundColor Yellow
            return @("cursor", "vscode", "opencode")
        }
    }
}

function Get-MemoryStarEnv([string]$DataDirSlash) {
    return [ordered]@{
        MEMORYSTAR_DATA_DIR                   = $DataDirSlash
        MEMORYSTAR_PROJECT_PATH               = '${workspaceFolder}'
        MEMORYSTAR_CONTEXT_THRESHOLD          = "0.85"
        MEMORYSTAR_WEBHOOK_ENABLED            = "1"
        MEMORYSTAR_AUTO_SYNC                  = "1"
        MEMORYSTAR_AUTO_WATCH                 = "1"
        MEMORYSTAR_AUTO_WATCH_INTERVAL        = "15"
        MEMORYSTAR_WEBHOOK_DEBOUNCE           = "3"
        PYTHONUNBUFFERED                      = "1"
        MEMORYSTAR_UI_ENABLED                 = "1"
        MEMORYSTAR_UI_PORT                    = "7988"
        MEMORYSTAR_ENABLE_CORE                = "1"
        MEMORYSTAR_ENABLE_ARCHIVE             = "1"
        MEMORYSTAR_ENABLE_GRAPH               = "1"
        MEMORYSTAR_ENABLE_LIST                = "1"
        MEMORYSTAR_ENABLE_CONTEXT             = "1"
        MEMORYSTAR_ENABLE_SCAN                = "1"
        MEMORYSTAR_ENABLE_GIT                 = "1"
        MEMORYSTAR_ENABLE_FILE_STRUCTURE      = "1"
        MEMORYSTAR_ENABLE_SYNC                = "1"
        MEMORYSTAR_ENABLE_WATCHER             = "1"
        MEMORYSTAR_ENABLE_ANALYTICS           = "1"
        MEMORYSTAR_ENABLE_PROGRESS            = "1"
        MEMORYSTAR_ENABLE_CHANGELOG           = "1"
        MEMORYSTAR_ENABLE_TRENDS              = "1"
        MEMORYSTAR_MAX_MEMORIES               = "0"
        MEMORYSTAR_MAX_FILES_TRACKED          = "0"
        MEMORYSTAR_MAX_CHANGELOG              = "0"
        MEMORYSTAR_MAX_PROGRESS               = "0"
    }
}

function Write-CursorConfig {
    param(
        [string]$ProjectRoot,
        [string]$PythonExeSlash,
        [string]$RuntimeSlash,
        [string]$DataDirSlash
    )
    $cursorDir = Join-Path $ProjectRoot ".cursor"
    $hooksDir = Join-Path $cursorDir "hooks"
    New-Item -ItemType Directory -Path $hooksDir -Force | Out-Null

    $hookSource = Join-Path $script:BundleRoot "install\hooks"
    Copy-Item -Path (Join-Path $hookSource "memorystar-file-changed.py") -Destination $hooksDir -Force
    Copy-Item -Path (Join-Path $hookSource "memorystar-stop.py") -Destination $hooksDir -Force

    $mcpPath = Join-Path $cursorDir "mcp.json"
    if ((Test-Path $mcpPath) -and -not $script:Force) {
        Write-Host "[SKIP] .cursor/mcp.json exists (use -Force to overwrite)" -ForegroundColor Yellow
    } else {
        $envBlock = Get-MemoryStarEnv $DataDirSlash
        $mcp = [ordered]@{
            mcpServers = [ordered]@{
                memorystar = [ordered]@{
                    type    = "stdio"
                    command = $PythonExeSlash
                    args    = @("-u", "server.py")
                    cwd     = $RuntimeSlash
                    env     = $envBlock
                }
            }
        }
        ($mcp | ConvertTo-Json -Depth 6) | Set-Content -Path $mcpPath -Encoding UTF8
        Write-Host "[OK] Created .cursor/mcp.json" -ForegroundColor Green
    }

    $hooksPath = Join-Path $cursorDir "hooks.json"
    if ((Test-Path $hooksPath) -and -not $script:Force) {
        Write-Host "[SKIP] .cursor/hooks.json exists" -ForegroundColor Yellow
    } else {
        $hookCmdEdit = "$PythonExeSlash .cursor/hooks/memorystar-file-changed.py"
        $hookCmdStop = "$PythonExeSlash .cursor/hooks/memorystar-stop.py"
        $hooks = [ordered]@{
            version = 1
            hooks   = [ordered]@{
                afterFileEdit = @(@{ command = $hookCmdEdit })
                stop          = @(@{ command = $hookCmdStop })
            }
        }
        ($hooks | ConvertTo-Json -Depth 5) | Set-Content -Path $hooksPath -Encoding UTF8
        Write-Host "[OK] Created .cursor/hooks.json" -ForegroundColor Green
    }
}

function Write-VscodeConfig {
    param(
        [string]$ProjectRoot,
        [string]$PythonExeSlash,
        [string]$RuntimeSlash,
        [string]$DataDirSlash
    )
    $vscodeDir = Join-Path $ProjectRoot ".vscode"
    New-Item -ItemType Directory -Path $vscodeDir -Force | Out-Null
    $mcpPath = Join-Path $vscodeDir "mcp.json"

    if ((Test-Path $mcpPath) -and -not $script:Force) {
        Write-Host "[SKIP] .vscode/mcp.json exists" -ForegroundColor Yellow
        return
    }

    $envBlock = Get-MemoryStarEnv $DataDirSlash
    # VS Code: use absolute project path (may not expand workspaceFolder everywhere)
    $envBlock["MEMORYSTAR_PROJECT_PATH"] = (Convert-ToSlashPath $ProjectRoot)

    $mcp = [ordered]@{
        servers = [ordered]@{
            memorystar = [ordered]@{
                command = $PythonExeSlash
                args    = @("-u", "server.py")
                cwd     = $RuntimeSlash
                env     = $envBlock
            }
        }
    }
    ($mcp | ConvertTo-Json -Depth 6) | Set-Content -Path $mcpPath -Encoding UTF8
    Write-Host "[OK] Created .vscode/mcp.json" -ForegroundColor Green
}

function Write-OpenCodeConfig {
    param(
        [string]$ProjectRoot,
        [string]$PythonExeSlash,
        [string]$ServerPySlash,
        [string]$DataDirSlash
    )
    $cfgPath = Join-Path $ProjectRoot "opencode.json"
    $projectSlash = Convert-ToSlashPath $ProjectRoot

    $memorystar = [ordered]@{
        type        = "local"
        command     = @($PythonExeSlash, "-u", $ServerPySlash)
        enabled     = $true
        environment = [ordered]@{
            MEMORYSTAR_DATA_DIR           = $DataDirSlash
            MEMORYSTAR_PROJECT_PATH       = $projectSlash
            MEMORYSTAR_CONTEXT_THRESHOLD  = "0.85"
            MEMORYSTAR_WEBHOOK_ENABLED    = "1"
            MEMORYSTAR_AUTO_SYNC          = "1"
            MEMORYSTAR_AUTO_WATCH         = "1"
            MEMORYSTAR_AUTO_WATCH_INTERVAL = "15"
            MEMORYSTAR_WEBHOOK_DEBOUNCE   = "3"
            PYTHONUNBUFFERED              = "1"
            MEMORYSTAR_UI_ENABLED         = "1"
            MEMORYSTAR_UI_PORT            = "7988"
        }
    }

    if (Test-Path $cfgPath) {
        if (-not $script:Force) {
            Write-Host "[SKIP] opencode.json exists - merging memorystar entry only" -ForegroundColor Yellow
        }
        try {
            $existing = Get-Content $cfgPath -Raw | ConvertFrom-Json
        } catch {
            Write-Host "[WARN] opencode.json invalid JSON - writing new file" -ForegroundColor Yellow
            $existing = [PSCustomObject]@{}
        }
        if (-not $existing.'$schema') {
            $existing | Add-Member -NotePropertyName '$schema' -NotePropertyValue 'https://opencode.ai/config.json' -Force
        }
        if (-not $existing.mcp) {
            $existing | Add-Member -NotePropertyName mcp -NotePropertyValue ([PSCustomObject]@{}) -Force
        }
        $existing.mcp | Add-Member -NotePropertyName memorystar -NotePropertyValue $memorystar -Force
        ($existing | ConvertTo-Json -Depth 8) | Set-Content -Path $cfgPath -Encoding UTF8
    } else {
        $cfg = [ordered]@{
            '$schema' = 'https://opencode.ai/config.json'
            mcp       = [ordered]@{ memorystar = $memorystar }
        }
        ($cfg | ConvertTo-Json -Depth 8) | Set-Content -Path $cfgPath -Encoding UTF8
    }
    Write-Host "[OK] Updated opencode.json" -ForegroundColor Green
}

# --- main ---

$script:BundleRoot = $PSScriptRoot
$script:Force = [bool]$Force
$PayloadSource = Join-Path $script:BundleRoot "memorystar"

Write-Title "MemoryStar Installer"

if (-not (Test-Path $PayloadSource)) {
    Write-Host "[ERROR] Missing payload folder: $PayloadSource" -ForegroundColor Red
    exit 1
}

# Python check — prefer 3.10-3.13 (wheels for chromadb / onnxruntime)
$script:Python = Resolve-Python
if (-not $script:Python) {
    Write-Host "[ERROR] Python 3.10+ not found. Install from https://python.org" -ForegroundColor Red
    Write-Host "        On Windows you can also run: py install 3.12" -ForegroundColor Gray
    exit 1
}
Write-Host "[OK] $($script:Python.Display)" -ForegroundColor Green
if ($script:Python.Risky) {
    Write-Host "[WARN] Python 3.14+ may fail to install chromadb/onnxruntime (no prebuilt wheels yet)." -ForegroundColor Yellow
    Write-Host "       Recommended: install Python 3.12 and re-run, or: py install 3.12" -ForegroundColor Yellow
    $cont = Read-Host "Continue anyway? [y/N]"
    if ($cont -notmatch '^[yY]') {
        Write-Host "Cancelled." -ForegroundColor Yellow
        exit 0
    }
}

if (-not $ProjectPath) {
    $startDir = if ($PWD.Path) { $PWD.Path } else { [Environment]::GetFolderPath("Desktop") }
    $ProjectPath = Pick-ProjectFolder -Suggested $startDir
}
if (-not $ProjectPath) {
    Write-Host "Cancelled - no folder selected." -ForegroundColor Yellow
    exit 0
}
if (-not (Test-Path $ProjectPath)) {
    New-Item -ItemType Directory -Path $ProjectPath -Force | Out-Null
}
$ProjectPath = (Resolve-Path $ProjectPath).Path
Write-Host "[OK] Project: $ProjectPath" -ForegroundColor Green

$ides = if ($Ide -eq "all" -or -not $Ide) {
    if ($Ide -eq "all") { @("cursor", "vscode", "opencode") } else { Pick-Ide }
} elseif ($Ide) {
    @($Ide)
} else {
    Pick-Ide
}
Write-Host "[OK] IDE(s): $($ides -join ', ')" -ForegroundColor Green

$RuntimeDir = Join-Path $ProjectPath ".memorystar"
$VenvPython = Join-Path $RuntimeDir ".venv\Scripts\python.exe"
$DataDir = Join-Path $RuntimeDir "data"

# Migrate legacy layout: project/memorystar_data -> .memorystar/data
$legacyData = Join-Path $ProjectPath "memorystar_data"
if ((Test-Path $legacyData) -and -not (Test-Path $DataDir)) {
    Write-Host "[...] Migrating memorystar_data/ -> .memorystar/data/" -ForegroundColor Yellow
    New-Item -ItemType Directory -Path (Split-Path $DataDir -Parent) -Force | Out-Null
    Move-Item -Path $legacyData -Destination $DataDir
    Write-Host "[OK] Data migrated to .memorystar/data/" -ForegroundColor Green
}

Write-Host ""
Write-Host "[...] Copying MemoryStar runtime to .memorystar/" -ForegroundColor Yellow
if (Test-Path $RuntimeDir) {
    Write-Host "      Updating existing installation" -ForegroundColor Gray
} else {
    New-Item -ItemType Directory -Path $RuntimeDir -Force | Out-Null
}
Copy-Item -Path (Join-Path $PayloadSource "*") -Destination $RuntimeDir -Recurse -Force
Write-Host "[OK] Runtime copied" -ForegroundColor Green

Write-Host "[...] Creating virtualenv and installing dependencies (may take a few minutes)..." -ForegroundColor Yellow
$venvPath = Join-Path $RuntimeDir ".venv"
$prevEap = $ErrorActionPreference
$ErrorActionPreference = "Continue"
try {
    if (-not (Test-Path (Join-Path $venvPath "Scripts\python.exe"))) {
        Invoke-SystemPython -Py $script:Python -PyArgs @('-m', 'venv', $venvPath)
    }
    $reqFile = Join-Path $RuntimeDir 'requirements.txt'
    Install-VenvDependencies -RuntimeRoot $RuntimeDir -ReqFile $reqFile
} catch {
    Write-Host "[ERROR] $_" -ForegroundColor Red
    if ($script:Python.Risky) {
        Write-Host "[HINT] Install Python 3.12 from https://python.org then re-run this installer." -ForegroundColor Yellow
    } else {
        Write-Host "[HINT] If you saw pip cache warnings, they are harmless. Re-run the installer." -ForegroundColor Yellow
        Write-Host "       For a clean retry: remove .memorystar\.venv and run again." -ForegroundColor Yellow
    }
    exit 1
} finally {
    $ErrorActionPreference = $prevEap
}
$VenvPython = Join-Path $RuntimeDir ".venv\Scripts\python.exe"
Write-Host "[OK] Python environment ready" -ForegroundColor Green

$PythonExeSlash = Convert-ToSlashPath $VenvPython
$RuntimeSlash = Convert-ToSlashPath $RuntimeDir
$ServerPySlash = Convert-ToSlashPath (Join-Path $RuntimeDir "server.py")
$DataDirSlash = Convert-ToSlashPath $DataDir

New-Item -ItemType Directory -Path $DataDir -Force | Out-Null

Write-Host ""
Write-Host "[...] Writing IDE configuration..." -ForegroundColor Yellow
if ($ides -contains "cursor") { Write-CursorConfig $ProjectPath $PythonExeSlash $RuntimeSlash $DataDirSlash }
if ($ides -contains "vscode") { Write-VscodeConfig $ProjectPath $PythonExeSlash $RuntimeSlash $DataDirSlash }
if ($ides -contains "opencode") { Write-OpenCodeConfig $ProjectPath $PythonExeSlash $ServerPySlash $DataDirSlash }

$agentsSrc = Join-Path $script:BundleRoot "AGENTS.md"
$agentsInRuntime = Join-Path $RuntimeDir "AGENTS.md"
if (Test-Path $agentsSrc) {
    Copy-Item $agentsSrc $agentsInRuntime -Force
    Write-Host "[OK] AGENTS.md in .memorystar/" -ForegroundColor Green
}
# Cursor reads AGENTS.md from project root — install a short pointer if missing
$agentsRoot = Join-Path $ProjectPath "AGENTS.md"
if ((-not (Test-Path $agentsRoot)) -or $script:Force) {
    @"
# MemoryStar

Agent instructions live in [.memorystar/AGENTS.md](.memorystar/AGENTS.md).
"@ | Set-Content -Path $agentsRoot -Encoding UTF8
    Write-Host "[OK] Root AGENTS.md pointer (for Cursor)" -ForegroundColor Green
}

$gi = Join-Path $ProjectPath ".gitignore"
Ensure-GitIgnoreLine $gi ".memorystar/data/" | Out-Null
Ensure-GitIgnoreLine $gi ".memorystar/.venv/" | Out-Null
Ensure-GitIgnoreLine $gi "memorystar_data/" | Out-Null
Write-Host "[OK] .gitignore updated" -ForegroundColor Green

Write-Title "Installation complete"
Write-Host "  Project:  $ProjectPath" -ForegroundColor White
Write-Host "  Runtime:  $RuntimeDir" -ForegroundColor White
Write-Host "  Database: $DataDir" -ForegroundColor White
Write-Host "  UI:       http://127.0.0.1:7988" -ForegroundColor White
Write-Host ""
Write-Host "  Next steps:" -ForegroundColor White
Write-Host "  1. Open this folder in your IDE" -ForegroundColor Gray
Write-Host "  2. Reload Window (Ctrl+Shift+P, then Developer: Reload Window)" -ForegroundColor Gray
Write-Host "  3. Confirm MCP server memorystar is connected" -ForegroundColor Gray
Write-Host ""
