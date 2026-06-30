# MemoryStar Project Installer (Windows) v1.7.0
# New install or repair broken layouts from older installers.
# Auto-installs every required component: Python 3.12 (via winget/python.org),
# all pip dependencies, and the ONNX embedding model.
# Ships QuantumStorage (experimental agent-native memory + dream consolidation).
#
# Interactive install asks for the UI port (default: random free 12000-12999).
#
# Usage:
#   MemoryStar-Setup.exe
#   powershell -ExecutionPolicy Bypass -File MemoryStar-Setup.ps1 -Repair -ProjectPath "C:\Projects\MyApp"
#   powershell -ExecutionPolicy Bypass -File MemoryStar-Setup.ps1 -ProjectPath "C:\Projects\MyApp" -UiPort 12000

param(
    [string]$ProjectPath = "",
    [ValidateSet("", "cursor", "vscode", "opencode", "all")]
    [string]$Ide = "",
    [int]$UiPort = 0,
    [switch]$Force,
    [switch]$Repair
)

$ErrorActionPreference = "Stop"
$script:InstallerVersion = "1.7.0"

# --- Logging: record everything to a file on the Desktop so failures are copyable ---
$script:DesktopDir = [Environment]::GetFolderPath('Desktop')
if (-not $script:DesktopDir -or -not (Test-Path $script:DesktopDir)) {
    $script:DesktopDir = $env:USERPROFILE
}
$script:LogPath = Join-Path $script:DesktopDir "MemoryStar-Setup.log"
try {
    Start-Transcript -Path $script:LogPath -Force | Out-Null
    $script:Transcribing = $true
} catch {
    $script:Transcribing = $false
}

# Catch any terminating error, show it clearly, and keep it in the log.
trap {
    Write-Host ""
    Write-Host "========================================" -ForegroundColor Red
    Write-Host "  INSTALL FAILED" -ForegroundColor Red
    Write-Host "========================================" -ForegroundColor Red
    Write-Host "  $($_.Exception.Message)" -ForegroundColor Red
    if ($_.InvocationInfo) {
        Write-Host "  at line $($_.InvocationInfo.ScriptLineNumber): $($_.InvocationInfo.Line.Trim())" -ForegroundColor DarkGray
    }
    Write-Host ""
    Write-Host "  Log saved to: $script:LogPath" -ForegroundColor Yellow
    Write-Host "  Please copy the text above (or send the log file)." -ForegroundColor Yellow
    if ($script:Transcribing) { try { Stop-Transcript | Out-Null } catch {} }
    exit 1
}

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

function Test-PortFree([int]$Port) {
    try {
        $listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, $Port)
        $listener.Start()
        $listener.Stop()
        return $true
    } catch {
        return $false
    }
}

function Get-FreePort {
    param(
        [int]$Start,
        [int[]]$Avoid = @()
    )
    for ($p = $Start; $p -lt ($Start + 500); $p++) {
        if ($Avoid -contains $p) { continue }
        if (Test-PortFree $p) { return $p }
    }
    return $Start
}

function Get-RandomUiPort {
    # Default UI port: a random free port in 12000-12999.
    for ($i = 0; $i -lt 80; $i++) {
        $p = Get-Random -Minimum 12000 -Maximum 13000
        if (Test-PortFree $p) { return $p }
    }
    return (Get-FreePort -Start 12000)
}

function Pick-UiPort {
    param([int]$Default)
    Write-Host ""
    Write-Host "Which port should the MemoryStar UI use?" -ForegroundColor White
    Write-Host "  Default is a random free port: $Default" -ForegroundColor Gray
    $choice = Read-Host "Enter port 1024-65535 (Enter = $Default)"
    if (-not $choice) { return $Default }
    $parsed = 0
    if ([int]::TryParse($choice.Trim(), [ref]$parsed) -and $parsed -ge 1024 -and $parsed -le 65535) {
        if (-not (Test-PortFree $parsed)) {
            Write-Host "[WARN] Port $parsed looks busy; using it as requested." -ForegroundColor Yellow
        }
        return $parsed
    }
    Write-Host "[WARN] Invalid port '$choice', using $Default." -ForegroundColor Yellow
    return $Default
}

function Read-RuntimePorts([string]$RuntimeDir) {
    $path = Join-Path $RuntimeDir "runtime.json"
    if (-not (Test-Path $path)) { return $null }
    try {
        $data = Get-Content $path -Raw | ConvertFrom-Json
        if ($data.ui_port -and $data.webhook_port) {
            return [ordered]@{ UiPort = [int]$data.ui_port; WebhookPort = [int]$data.webhook_port }
        }
    } catch {}
    return $null
}

function Write-UiShortcut {
    param(
        [string]$ProjectRoot,
        [int]$UiPort
    )
    $url = "http://127.0.0.1:$UiPort/"
    $urlFile = Join-Path $ProjectRoot "MemoryStar UI.url"
    @(
        "[InternetShortcut]"
        "URL=$url"
        "IconIndex=0"
    ) | Set-Content -Path $urlFile -Encoding ASCII
    Write-Host "[OK] MemoryStar UI.url -> $url" -ForegroundColor Green
}

function Write-RuntimePorts {
    param(
        [string]$RuntimeDir,
        [int]$UiPort,
        [int]$WebhookPort,
        [string]$Version
    )
    $obj = [ordered]@{
        ui_port           = $UiPort
        webhook_port      = $WebhookPort
        installer_version = $Version
    }
    ($obj | ConvertTo-Json) | Set-Content -Path (Join-Path $RuntimeDir "runtime.json") -Encoding UTF8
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

function Test-PythonExe([string]$Exe) {
    # Return runtime info if $Exe is a usable Python 3.10-3.13, else $null.
    if (-not (Test-Path -LiteralPath $Exe)) { return $null }
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = 'SilentlyContinue'
    $v = & $Exe -c "import sys;print('%d.%d.%d'%sys.version_info[:3])" 2>$null
    $exit = $LASTEXITCODE
    $ErrorActionPreference = $prevEap
    if ($exit -eq 0 -and $v -match '^3\.(\d+)\.') {
        $minor = [int]$Matches[1]
        if ($minor -ge 10 -and $minor -le 13) {
            return [ordered]@{
                Launcher   = "exe"
                ExePath    = $Exe
                VersionArg = $null
                Display    = "Python $($v.Trim())"
                Risky      = $false
            }
        }
    }
    return $null
}

function Resolve-Python {
    if (Get-Command py -ErrorAction SilentlyContinue) {
        foreach ($minor in @(13, 12, 11, 10)) {
            $tag = "3.$minor"
            $prevEap = $ErrorActionPreference
            $ErrorActionPreference = 'SilentlyContinue'
            $verLine = & py "-$tag" -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}')" 2>$null
            $exit = $LASTEXITCODE
            $ErrorActionPreference = $prevEap
            if ($exit -eq 0 -and $verLine) {
                return [ordered]@{
                    Launcher   = "py"
                    VersionArg = "-$tag"
                    Display    = "Python $verLine".Trim()
                    Risky      = $false
                }
            }
        }
    }
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = 'SilentlyContinue'
    $verText = (python --version 2>&1).ToString().Trim()
    $ErrorActionPreference = $prevEap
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

    # Probe common explicit install locations (handles fresh winget/python.org
    # installs that are not yet on PATH in this process).
    foreach ($minor in @(13, 12, 11, 10)) {
        foreach ($cand in @(
            (Join-Path $env:LOCALAPPDATA "Programs\Python\Python3$minor\python.exe"),
            "C:\Python3$minor\python.exe",
            (Join-Path $env:ProgramFiles "Python3$minor\python.exe")
        )) {
            $info = Test-PythonExe $cand
            if ($info) { return $info }
        }
    }
    return $null
}

function Install-PythonAuto {
    Write-Host "[...] Installing Python 3.12 (a few minutes)..." -ForegroundColor Yellow
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        if (Get-Command winget -ErrorAction SilentlyContinue) {
            Write-Host "      Using winget..." -ForegroundColor Gray
            & winget install --id Python.Python.3.12 -e --source winget --accept-package-agreements --accept-source-agreements --scope user 2>&1 | Out-Host
            return
        }
        $ver = "3.12.7"
        $url = "https://www.python.org/ftp/python/$ver/python-$ver-amd64.exe"
        $tmp = Join-Path $env:TEMP "python-$ver-amd64.exe"
        Write-Host "      winget not found; downloading $url" -ForegroundColor Gray
        Invoke-WebRequest -Uri $url -OutFile $tmp -UseBasicParsing
        Write-Host "      Running silent Python install..." -ForegroundColor Gray
        Start-Process -FilePath $tmp -ArgumentList @(
            '/quiet', 'InstallAllUsers=0', 'PrependPath=1', 'Include_launcher=1', 'Include_pip=1'
        ) -Wait
    } catch {
        Write-Host "[WARN] Automatic Python install failed: $_" -ForegroundColor Yellow
    } finally {
        $ErrorActionPreference = $prevEap
    }
}

function Invoke-SystemPython {
    param(
        [hashtable]$Py,
        [Parameter(ValueFromRemainingArguments = $true)]
        [string[]]$PyArgs
    )
    if ($Py.Launcher -eq "py") {
        & py $Py.VersionArg @PyArgs
    } elseif ($Py.Launcher -eq "exe") {
        & $Py.ExePath @PyArgs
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
        [string]$ReqFile,
        [switch]$SkipPipUpgrade
    )
    if (-not $SkipPipUpgrade) {
        Write-Host "      Upgrading pip..." -ForegroundColor Gray
        Invoke-VenvPython -RuntimeRoot $RuntimeRoot -PyArgs @(
            '-m', 'pip', 'install', '--upgrade', 'pip', '--no-cache-dir'
        )
    }
    Write-Host "      Installing dependencies (first run: 2-5 min, please wait)..." -ForegroundColor Gray
    Invoke-VenvPython -RuntimeRoot $RuntimeRoot -PyArgs @(
        '-m', 'pip', 'install', '-r', $ReqFile, '--no-cache-dir'
    )
    Write-Host "      Verifying imports..." -ForegroundColor Gray
    # NOTE: keep this -c argument free of spaces+quotes; PowerShell mangles embedded
    # double quotes when invoking a native exe, which corrupts the statement.
    Invoke-VenvPython -RuntimeRoot $RuntimeRoot -PyArgs @(
        '-c', 'import mcp,chromadb,aiohttp'
    )

    # Pre-download the ONNX embedding model so semantic search works on first run
    # (no surprise download/delay later). Run from a temp .py file to avoid the
    # PowerShell native-exe quoting issue. Never fails the install.
    Write-Host "      Preparing embedding model (first run only, ~80 MB)..." -ForegroundColor Gray
    $warm = Join-Path $env:TEMP "memorystar_warmup.py"
    $warmBody = @(
        'try:'
        '    from chromadb.utils.embedding_functions import ONNXMiniLM_L6_V2'
        '    ONNXMiniLM_L6_V2(preferred_providers=["CPUExecutionProvider"])(["warmup"])'
        '    print("[OK] embedding model ready")'
        'except Exception as e:'
        '    print("[WARN] embedding warmup skipped:", e)'
    )
    Set-Content -Path $warm -Value $warmBody -Encoding UTF8
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $venvExe = Join-Path $RuntimeRoot ".venv\Scripts\python.exe"
        & $venvExe $warm 2>&1 | Out-Host
    } catch {
        Write-Host "[WARN] Embedding warmup skipped: $_" -ForegroundColor Yellow
    } finally {
        $ErrorActionPreference = $prevEap
        Remove-Item -LiteralPath $warm -Force -ErrorAction SilentlyContinue
    }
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
    param(
        [string]$Suggested = "",
        [string]$Description = "Select the project folder"
    )
    Add-Type -AssemblyName System.Windows.Forms | Out-Null
    $dialog = New-Object System.Windows.Forms.FolderBrowserDialog
    $dialog.Description = $Description
    $dialog.ShowNewFolderButton = $true
    # Root the tree at "This PC" so every drive (C:, D:, USB, network) is reachable,
    # instead of being trapped under the Desktop node.
    $dialog.RootFolder = [System.Environment+SpecialFolder]::MyComputer
    if ($Suggested -and (Test-Path $Suggested)) {
        $dialog.SelectedPath = $Suggested
    }
    $result = $dialog.ShowDialog()
    if ($result -ne [System.Windows.Forms.DialogResult]::OK) {
        return $null
    }
    return $dialog.SelectedPath
}

function Pick-InstallMode {
    Write-Host ""
    Write-Host "What do you want to do?" -ForegroundColor White
    Write-Host "  [1] New installation" -ForegroundColor Gray
    Write-Host "  [2] Repair existing installation" -ForegroundColor Gray
    Write-Host "      (fixes: wrong MCP paths, memorystar_data in wrong place," -ForegroundColor DarkGray
    Write-Host "       relative server.py, outdated runtime files)" -ForegroundColor DarkGray
    Write-Host ""
    $choice = Read-Host "Enter 1-2 (default: 1)"
    if (-not $choice) { $choice = "1" }
    return ($choice -eq "2")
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

function Get-DetectedIdes([string]$ProjectRoot) {
    $ides = @()
    if (Test-Path (Join-Path $ProjectRoot ".cursor\mcp.json")) { $ides += "cursor" }
    if (Test-Path (Join-Path $ProjectRoot ".vscode\mcp.json")) { $ides += "vscode" }
    if (Test-Path (Join-Path $ProjectRoot "opencode.json")) { $ides += "opencode" }
    return $ides
}

function Get-InstallIssues {
    param(
        [string]$ProjectRoot,
        [string]$RuntimeDir,
        [string]$DataDir
    )
    $issues = @()

    $legacyRoot = Join-Path $ProjectRoot "memorystar_data"
    if (Test-Path $legacyRoot) {
        $issues += "memorystar_data/ exists at project root (should be .memorystar/data/)"
    }

    $legacyInside = Join-Path $RuntimeDir "memorystar_data"
    if (Test-Path $legacyInside) {
        $issues += ".memorystar/memorystar_data/ exists (should be .memorystar/data/)"
    }

    if (-not (Test-Path (Join-Path $RuntimeDir "server.py"))) {
        $issues += ".memorystar/server.py missing"
    }

    $venvPy = Join-Path $RuntimeDir ".venv\Scripts\python.exe"
    if (-not (Test-Path $venvPy)) {
        $issues += ".memorystar/.venv missing or broken"
    }

    foreach ($rel in @(".cursor\mcp.json", ".vscode\mcp.json")) {
        $path = Join-Path $ProjectRoot $rel
        if (-not (Test-Path $path)) { continue }
        try {
            $raw = Get-Content $path -Raw | ConvertFrom-Json
            $server = $null
            if ($raw.mcpServers.memorystar) {
                $server = $raw.mcpServers.memorystar
            } elseif ($raw.servers.memorystar) {
                $server = $raw.servers.memorystar
            }
            if ($server) {
                $serverArgs = @($server.args)
                if ($serverArgs -contains "server.py") {
                    $issues += "$rel uses relative server.py (Cursor ignores cwd - MCP will fail)"
                }
                $dataEnv = $server.env.MEMORYSTAR_DATA_DIR
                if ($dataEnv -and $dataEnv -notmatch '/\.memorystar/data$' -and $dataEnv -match 'memorystar_data') {
                    $issues += "$rel MEMORYSTAR_DATA_DIR points to old memorystar_data path"
                }
            }
        } catch {
            $issues += "$rel is invalid JSON"
        }
    }

    if ((Test-Path $DataDir) -eq $false -and ((Test-Path $legacyRoot) -or (Test-Path $legacyInside))) {
        $issues += ".memorystar/data/ missing but legacy data folder found"
    }

    return $issues
}

function Update-RuntimePayload {
    # Copy only runtime source files. NEVER touch data/, .venv/, or quantum/ logs.
    param(
        [string]$PayloadSource,
        [string]$RuntimeDir
    )
    $files = @(
        'server.py', 'database.py', 'config.py', 'quantum_storage.py',
        'ui.html', 'requirements.txt'
    )
    foreach ($name in $files) {
        $src = Join-Path $PayloadSource $name
        if (-not (Test-Path -LiteralPath $src)) {
            throw "Missing payload file: $src"
        }
        Copy-Item -LiteralPath $src -Destination (Join-Path $RuntimeDir $name) -Force
    }
    $ui = Join-Path $RuntimeDir 'ui.html'
    if (-not (Test-Path -LiteralPath $ui)) {
        throw "ui.html missing after runtime update"
    }
}

function Test-RuntimeUi {
    param([string]$RuntimeRoot)
    $py = Join-Path $RuntimeRoot ".venv\Scripts\python.exe"
    if (-not (Test-Path $py)) {
        Write-Host "[WARN] UI self-test skipped (venv not ready yet)" -ForegroundColor Yellow
        return
    }
    $snippet = @'
import importlib.util, sys, os
from pathlib import Path
runtime = Path(sys.argv[1])
# server.py uses sibling imports (config, database, quantum_storage); make them resolvable.
sys.path.insert(0, str(runtime))
os.chdir(str(runtime))
spec = importlib.util.spec_from_file_location("ms_check", runtime / "server.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
path = mod._resolve_ui_html_path()
if not path.is_file():
    raise SystemExit(f"ui.html not found: {path}")
print("UI_CHECK_OK")
'@
    $tmp = Join-Path $env:TEMP "memorystar_ui_check.py"
    Set-Content -Path $tmp -Value $snippet -Encoding UTF8
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $out = & $py $tmp $RuntimeRoot 2>&1
        $out | Out-Host
        if ($LASTEXITCODE -ne 0 -or ($out -notmatch 'UI_CHECK_OK')) {
            # Non-fatal: the install itself already succeeded. A self-test hiccup
            # (e.g. import sandbox quirks) must not abort a good install.
            Write-Host "[WARN] UI self-test did not pass (exit $LASTEXITCODE) - install still completed." -ForegroundColor Yellow
            Write-Host "       Open the UI from the tray/shortcut to confirm it loads." -ForegroundColor Yellow
        } else {
            Write-Host "[OK] UI self-test passed (server.py + ui.html)" -ForegroundColor Green
        }
    } finally {
        $ErrorActionPreference = $prevEap
        Remove-Item $tmp -Force -ErrorAction SilentlyContinue
    }
}

function Repair-DataLayout {
    param(
        [string]$ProjectRoot,
        [string]$RuntimeDir,
        [string]$DataDir
    )
    $fixed = @()
    Write-Host "[OK] Repair preserves .memorystar/data/ (database is never deleted)" -ForegroundColor Green

    $legacyRoot = Join-Path $ProjectRoot "memorystar_data"
    $legacyInside = Join-Path $RuntimeDir "memorystar_data"

    New-Item -ItemType Directory -Path $DataDir -Force | Out-Null

    if (Test-Path $legacyRoot) {
        Write-Host "[...] Moving project/memorystar_data/ -> .memorystar/data/" -ForegroundColor Yellow
        Get-ChildItem -Path $legacyRoot -Force | ForEach-Object {
            $dest = Join-Path $DataDir $_.Name
            if (Test-Path $dest) {
                Write-Host "      [OK] keep existing data: $($_.Name)" -ForegroundColor Gray
            } else {
                Move-Item -LiteralPath $_.FullName -Destination $dest
            }
        }
        if (-not (Get-ChildItem -Path $legacyRoot -Force)) {
            Remove-Item -Path $legacyRoot -Force -Recurse -ErrorAction SilentlyContinue
        }
        $fixed += "migrated project/memorystar_data/"
    }

    if (Test-Path $legacyInside) {
        Write-Host "[...] Moving .memorystar/memorystar_data/ -> .memorystar/data/" -ForegroundColor Yellow
        Get-ChildItem -Path $legacyInside -Force | ForEach-Object {
            $dest = Join-Path $DataDir $_.Name
            if (Test-Path $dest) {
                Write-Host "      [OK] keep existing data: $($_.Name)" -ForegroundColor Gray
            } else {
                Move-Item -LiteralPath $_.FullName -Destination $dest
            }
        }
        if (-not (Get-ChildItem -Path $legacyInside -Force)) {
            Remove-Item -Path $legacyInside -Force -Recurse -ErrorAction SilentlyContinue
        }
        $fixed += "migrated .memorystar/memorystar_data/"
    }

    return $fixed
}

function Get-MemoryStarEnv {
    param(
        [string]$DataDirSlash,
        [string]$RuntimeSlash = "",
        [int]$UiPort = 7988,
        [int]$WebhookPort = 9120
    )
    return [ordered]@{
        MEMORYSTAR_DATA_DIR            = $DataDirSlash
        MEMORYSTAR_RUNTIME_DIR         = $(if ($RuntimeSlash) { $RuntimeSlash } else { $DataDirSlash -replace '/data/?$', '' })
        MEMORYSTAR_PROJECT_PATH        = '${workspaceFolder}'
        MEMORYSTAR_CONTEXT_THRESHOLD   = "0.85"
        MEMORYSTAR_WEBHOOK_ENABLED     = "1"
        MEMORYSTAR_WEBHOOK_PORT        = "$WebhookPort"
        MEMORYSTAR_AUTO_SYNC           = "1"
        MEMORYSTAR_AUTO_WATCH          = "1"
        MEMORYSTAR_AUTO_WATCH_INTERVAL = "15"
        MEMORYSTAR_WEBHOOK_DEBOUNCE    = "3"
        PYTHONUNBUFFERED               = "1"
        MEMORYSTAR_UI_ENABLED          = "1"
        MEMORYSTAR_UI_PORT             = "$UiPort"
        MEMORYSTAR_ENABLE_CORE         = "1"
        MEMORYSTAR_ENABLE_ARCHIVE      = "1"
        MEMORYSTAR_ENABLE_GRAPH        = "1"
        MEMORYSTAR_ENABLE_LIST         = "1"
        MEMORYSTAR_ENABLE_CONTEXT      = "1"
        MEMORYSTAR_ENABLE_SCAN         = "1"
        MEMORYSTAR_ENABLE_GIT          = "1"
        MEMORYSTAR_ENABLE_FILE_STRUCTURE = "1"
        MEMORYSTAR_ENABLE_SYNC         = "1"
        MEMORYSTAR_ENABLE_WATCHER      = "1"
        MEMORYSTAR_ENABLE_ANALYTICS    = "1"
        MEMORYSTAR_ENABLE_PROGRESS     = "1"
        MEMORYSTAR_ENABLE_CHANGELOG    = "1"
        MEMORYSTAR_ENABLE_TRENDS       = "1"
        MEMORYSTAR_MAX_MEMORIES        = "0"
        MEMORYSTAR_MAX_FILES_TRACKED   = "0"
        MEMORYSTAR_MAX_CHANGELOG       = "0"
        MEMORYSTAR_MAX_PROGRESS        = "0"
    }
}

function Install-CursorExtension {
    $vsix = Join-Path $script:BundleRoot "install\extension\memorystar-ui.vsix"
    if (-not (Test-Path $vsix)) {
        Write-Host "[SKIP] memorystar-ui.vsix not in installer bundle" -ForegroundColor Yellow
        return
    }

    $cursorCmd = $null
    if (Get-Command cursor -ErrorAction SilentlyContinue) {
        $cursorCmd = "cursor"
    } else {
        foreach ($candidate in @(
            "$env:LOCALAPPDATA\Programs\cursor\Cursor.exe",
            "$env:LOCALAPPDATA\Programs\Cursor\Cursor.exe",
            "$env:ProgramFiles\Cursor\Cursor.exe"
        )) {
            if (Test-Path $candidate) {
                $cursorCmd = $candidate
                break
            }
        }
    }

    if (-not $cursorCmd) {
        Write-Host "[WARN] Cursor CLI not found - install extension manually:" -ForegroundColor Yellow
        Write-Host ('       cursor --install-extension "' + $vsix + '" --force') -ForegroundColor Gray
        return
    }

    Write-Host "[...] Installing MemoryStar UI toolbar extension..." -ForegroundColor Yellow
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        # Cursor CLI prints Node deprecation warnings to stderr; PowerShell treats
        # those as errors even when install succeeds. Capture and filter them.
        $output = @()
        if ($cursorCmd -eq "cursor") {
            $output = @(cursor --install-extension $vsix --force 2>&1)
        } else {
            $output = @(& $cursorCmd --install-extension $vsix --force 2>&1)
        }
        $installed = $false
        foreach ($line in $output) {
            $msg = if ($line -is [System.Management.Automation.ErrorRecord]) {
                $line.ToString()
            } else {
                [string]$line
            }
            if ($msg -match 'successfully installed') { $installed = $true }
            if ($msg -match 'DeprecationWarning|DEP00\d+|DEP0169|punycode|url\.parse|trace-deprecation') {
                continue
            }
            if ($msg.Trim()) {
                Write-Host "      $msg" -ForegroundColor DarkGray
            }
        }
        if ($installed -or $LASTEXITCODE -eq 0) {
            Write-Host "[OK] Toolbar icon: status bar + editor title (Reload Window)" -ForegroundColor Green
        } else {
            Write-Host "[WARN] Extension install failed (optional). Manual:" -ForegroundColor Yellow
            Write-Host ('       cursor --install-extension "' + $vsix + '" --force') -ForegroundColor Gray
        }
    } catch {
        Write-Host "[WARN] Extension install skipped: $_" -ForegroundColor Yellow
    } finally {
        $ErrorActionPreference = $prevEap
    }
}

function Merge-McpJson {
    # Intelligently upsert the 'memorystar' server into an existing MCP config,
    # preserving any other servers the user already configured. Creates the file
    # if missing. $ContainerKey is 'mcpServers' (Cursor) or 'servers' (VS Code).
    param(
        [string]$Path,
        [string]$ContainerKey,
        $ServerObject
    )
    $name = [System.IO.Path]::GetFileName($Path)
    if (-not (Test-Path $Path)) {
        $root = [ordered]@{ $ContainerKey = [ordered]@{ memorystar = $ServerObject } }
        ($root | ConvertTo-Json -Depth 8) | Set-Content -Path $Path -Encoding UTF8
        Write-Host "[OK] Created $name" -ForegroundColor Green
        return
    }

    $root = $null
    try {
        $raw = Get-Content $Path -Raw -Encoding UTF8
        if ($raw -and $raw.Trim()) { $root = $raw | ConvertFrom-Json }
    } catch {
        $bak = "$Path.bak"
        Copy-Item $Path $bak -Force
        Write-Host "[WARN] $name has invalid JSON - backed up to $name.bak and recreating" -ForegroundColor Yellow
        $root = $null
    }
    if ($null -eq $root) { $root = [PSCustomObject]@{} }

    # Back up the existing config once before we modify it.
    if (-not (Test-Path "$Path.bak")) {
        Copy-Item $Path "$Path.bak" -Force -ErrorAction SilentlyContinue
    }

    if (-not ($root.PSObject.Properties.Name -contains $ContainerKey) -or $null -eq $root.$ContainerKey) {
        $root | Add-Member -NotePropertyName $ContainerKey -NotePropertyValue ([PSCustomObject]@{}) -Force
    }

    $hadServer = ($root.$ContainerKey.PSObject.Properties.Name -contains 'memorystar')
    $root.$ContainerKey | Add-Member -NotePropertyName 'memorystar' -NotePropertyValue $ServerObject -Force

    ($root | ConvertTo-Json -Depth 8) | Set-Content -Path $Path -Encoding UTF8
    if ($hadServer) {
        Write-Host "[OK] Updated 'memorystar' in $name (other servers preserved)" -ForegroundColor Green
    } else {
        Write-Host "[OK] Merged 'memorystar' into existing $name (other servers preserved)" -ForegroundColor Green
    }
}

function Write-CursorConfig {
    param(
        [string]$ProjectRoot,
        [string]$PythonExeSlash,
        [string]$RuntimeSlash,
        [string]$ServerPySlash,
        [string]$DataDirSlash,
        [int]$UiPort,
        [int]$WebhookPort,
        [switch]$Overwrite
    )
    $cursorDir = Join-Path $ProjectRoot ".cursor"
    $hooksDir = Join-Path $cursorDir "hooks"
    New-Item -ItemType Directory -Path $hooksDir -Force | Out-Null

    $hookSource = Join-Path $script:BundleRoot "install\hooks"
    Copy-Item -Path (Join-Path $hookSource "memorystar-file-changed.py") -Destination $hooksDir -Force
    Copy-Item -Path (Join-Path $hookSource "memorystar-stop.py") -Destination $hooksDir -Force

    $mcpPath = Join-Path $cursorDir "mcp.json"
    $envBlock = Get-MemoryStarEnv -DataDirSlash $DataDirSlash -RuntimeSlash $RuntimeSlash -UiPort $UiPort -WebhookPort $WebhookPort
    $serverObj = [ordered]@{
        type    = "stdio"
        command = $PythonExeSlash
        args    = @("-u", $ServerPySlash)
        cwd     = $RuntimeSlash
        env     = $envBlock
    }
    # Always merge: add or refresh 'memorystar' while keeping any other servers.
    Merge-McpJson -Path $mcpPath -ContainerKey "mcpServers" -ServerObject $serverObj

    $hooksPath = Join-Path $cursorDir "hooks.json"
    if ((Test-Path $hooksPath) -and -not $Overwrite) {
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
        Write-Host "[OK] .cursor/hooks.json" -ForegroundColor Green
    }
}

function Write-VscodeConfig {
    param(
        [string]$ProjectRoot,
        [string]$PythonExeSlash,
        [string]$RuntimeSlash,
        [string]$ServerPySlash,
        [string]$DataDirSlash,
        [int]$UiPort,
        [int]$WebhookPort,
        [switch]$Overwrite
    )
    $vscodeDir = Join-Path $ProjectRoot ".vscode"
    New-Item -ItemType Directory -Path $vscodeDir -Force | Out-Null
    $mcpPath = Join-Path $vscodeDir "mcp.json"

    $envBlock = Get-MemoryStarEnv -DataDirSlash $DataDirSlash -RuntimeSlash $RuntimeSlash -UiPort $UiPort -WebhookPort $WebhookPort
    $envBlock["MEMORYSTAR_PROJECT_PATH"] = (Convert-ToSlashPath $ProjectRoot)

    $serverObj = [ordered]@{
        command = $PythonExeSlash
        args    = @("-u", $ServerPySlash)
        cwd     = $RuntimeSlash
        env     = $envBlock
    }
    # VS Code uses the top-level 'servers' key. Always merge, preserving others.
    Merge-McpJson -Path $mcpPath -ContainerKey "servers" -ServerObject $serverObj
}

function Write-OpenCodeConfig {
    param(
        [string]$ProjectRoot,
        [string]$PythonExeSlash,
        [string]$ServerPySlash,
        [string]$DataDirSlash,
        [int]$UiPort,
        [int]$WebhookPort
    )
    $cfgPath = Join-Path $ProjectRoot "opencode.json"
    $projectSlash = Convert-ToSlashPath $ProjectRoot

    $memorystar = [ordered]@{
        type        = "local"
        command     = @($PythonExeSlash, "-u", $ServerPySlash)
        enabled     = $true
        environment = [ordered]@{
            MEMORYSTAR_DATA_DIR            = $DataDirSlash
            MEMORYSTAR_PROJECT_PATH        = $projectSlash
            MEMORYSTAR_CONTEXT_THRESHOLD   = "0.85"
            MEMORYSTAR_WEBHOOK_ENABLED     = "1"
            MEMORYSTAR_WEBHOOK_PORT        = "$WebhookPort"
            MEMORYSTAR_AUTO_SYNC           = "1"
            MEMORYSTAR_AUTO_WATCH          = "1"
            MEMORYSTAR_AUTO_WATCH_INTERVAL = "15"
            MEMORYSTAR_WEBHOOK_DEBOUNCE    = "3"
            PYTHONUNBUFFERED               = "1"
            MEMORYSTAR_UI_ENABLED          = "1"
            MEMORYSTAR_UI_PORT             = "$UiPort"
        }
    }

    if (Test-Path $cfgPath) {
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
    Write-Host "[OK] opencode.json" -ForegroundColor Green
}

function Update-GitIgnore([string]$ProjectRoot) {
    $gi = Join-Path $ProjectRoot ".gitignore"
    Ensure-GitIgnoreLine $gi ".memorystar/data/" | Out-Null
    Ensure-GitIgnoreLine $gi ".memorystar/.venv/" | Out-Null
    Ensure-GitIgnoreLine $gi "memorystar_data/" | Out-Null
    Write-Host "[OK] .gitignore" -ForegroundColor Green
}

function Install-Agents([string]$ProjectRoot, [string]$RuntimeDir, [switch]$Overwrite) {
    $agentsSrc = Join-Path $script:BundleRoot "AGENTS.md"
    if (-not (Test-Path $agentsSrc)) { return }
    Copy-Item $agentsSrc (Join-Path $RuntimeDir "AGENTS.md") -Force
    $agentsRoot = Join-Path $ProjectRoot "AGENTS.md"
    if ($Overwrite -or -not (Test-Path $agentsRoot)) {
        Copy-Item $agentsSrc $agentsRoot -Force
    }
    Write-Host "[OK] AGENTS.md" -ForegroundColor Green
}

# --- main ---

$script:BundleRoot = $PSScriptRoot
$script:RepairMode = [bool]$Repair
if ($Repair) { $script:Force = $true }
$script:Force = [bool]$Force
$PayloadSource = Join-Path $script:BundleRoot "memorystar"

Write-Title "MemoryStar Installer v$script:InstallerVersion"

if (-not (Test-Path $PayloadSource)) {
    Write-Host "[ERROR] Missing payload folder: $PayloadSource" -ForegroundColor Red
    exit 1
}

$script:Python = Resolve-Python
if (-not $script:Python) {
    Write-Host "[WARN] Python 3.10-3.13 not found on this machine." -ForegroundColor Yellow
    $doInstall = $true
    if (-not $Force) {
        $ans = Read-Host "Install Python 3.12 automatically now? [Y/n]"
        if ($ans -match '^[nN]') { $doInstall = $false }
    }
    if ($doInstall) {
        Install-PythonAuto
        $script:Python = Resolve-Python
    }
}
if (-not $script:Python) {
    Write-Host "[ERROR] Python 3.10-3.13 still not found." -ForegroundColor Red
    Write-Host "        Install manually from https://python.org (or: winget install Python.Python.3.12)" -ForegroundColor Gray
    Write-Host "        then re-run this installer." -ForegroundColor Gray
    exit 1
}
Write-Host "[OK] $($script:Python.Display)" -ForegroundColor Green
if ($script:Python.Risky) {
    Write-Host "[WARN] Python 3.14+ may fail (no chromadb wheels). Use 3.12." -ForegroundColor Yellow
    $cont = Read-Host "Continue anyway? [y/N]"
    if ($cont -notmatch '^[yY]') { exit 0 }
}

if (-not $script:RepairMode -and -not $ProjectPath) {
    $script:RepairMode = Pick-InstallMode
}

if ($script:RepairMode) {
    Write-Host ""
    Write-Host "[MODE] Repair existing installation" -ForegroundColor Cyan
}

if (-not $ProjectPath) {
    $hint = if ($script:RepairMode) {
        "Select project with existing .memorystar/ folder"
    } else {
        "Select the project folder where MemoryStar should be installed"
    }
    $startDir = if ($PWD.Path) { $PWD.Path } else { [Environment]::GetFolderPath("Desktop") }
    $ProjectPath = Pick-ProjectFolder -Suggested $startDir -Description $hint
}
if (-not $ProjectPath) {
    Write-Host "Cancelled." -ForegroundColor Yellow
    exit 0
}
if (-not (Test-Path $ProjectPath)) {
    if ($script:RepairMode) {
        Write-Host "[ERROR] Project folder not found for repair." -ForegroundColor Red
        exit 1
    }
    New-Item -ItemType Directory -Path $ProjectPath -Force | Out-Null
}
$ProjectPath = (Resolve-Path $ProjectPath).Path
Write-Host "[OK] Project: $ProjectPath" -ForegroundColor Green

$RuntimeDir = Join-Path $ProjectPath ".memorystar"
$DataDir = Join-Path $RuntimeDir "data"

if ($script:RepairMode -and -not (Test-Path $RuntimeDir)) {
    Write-Host "[ERROR] No .memorystar/ in this project. Use New installation instead." -ForegroundColor Red
    exit 1
}

$issues = Get-InstallIssues -ProjectRoot $ProjectPath -RuntimeDir $RuntimeDir -DataDir $DataDir
if ($script:RepairMode -and $issues.Count -gt 0) {
    Write-Host ""
    Write-Host "Issues detected:" -ForegroundColor Yellow
    foreach ($i in $issues) { Write-Host "  - $i" -ForegroundColor Gray }
    Write-Host ""
}

$overwriteConfig = $script:Force -or $script:RepairMode

$ides = if ($Ide -eq "all") {
    @("cursor", "vscode", "opencode")
} elseif ($Ide) {
    @($Ide)
} elseif ($script:RepairMode) {
    $detected = Get-DetectedIdes $ProjectPath
    if ($detected.Count -gt 0) {
        Write-Host "[OK] Repair IDE configs: $($detected -join ', ')" -ForegroundColor Green
        $detected
    } else {
        Pick-Ide
    }
} elseif (-not $script:RepairMode) {
    Pick-Ide
} else {
    @("cursor")
}
Write-Host "[OK] IDE(s): $($ides -join ', ')" -ForegroundColor Green

# Resolve ports up front (before the slow pip step) so we never block on input
# after a long install. Reuse existing on repair, honor -UiPort, otherwise ask
# the user (default = random free port 12000-12999). Each project gets a unique
# UI + webhook pair so multiple installs never collide.
$existingPorts = if ($script:RepairMode) { Read-RuntimePorts $RuntimeDir } else { $null }
if ($UiPort -gt 0) {
    $resolvedUiPort = $UiPort
} elseif ($existingPorts) {
    $resolvedUiPort = $existingPorts.UiPort
    Write-Host "[OK] Reusing UI port from runtime.json: $resolvedUiPort" -ForegroundColor Green
} else {
    $resolvedUiPort = Pick-UiPort -Default (Get-RandomUiPort)
}
if ($existingPorts -and $UiPort -le 0) {
    $resolvedWebhookPort = $existingPorts.WebhookPort
} else {
    # Group the webhook next to the chosen UI port so each project's pair stays unique.
    $resolvedWebhookPort = Get-FreePort -Start ($resolvedUiPort + 1) -Avoid @($resolvedUiPort)
}
Write-Host "[OK] Ports: UI $resolvedUiPort / webhook $resolvedWebhookPort" -ForegroundColor Green

Write-Host ""
if ($script:RepairMode) {
    $dataFixes = Repair-DataLayout -ProjectRoot $ProjectPath -RuntimeDir $RuntimeDir -DataDir $DataDir
    foreach ($f in $dataFixes) { Write-Host "[OK] $f" -ForegroundColor Green }
}

Write-Host "[...] Updating runtime in .memorystar/" -ForegroundColor Yellow
New-Item -ItemType Directory -Path $RuntimeDir -Force | Out-Null
Update-RuntimePayload -PayloadSource $PayloadSource -RuntimeDir $RuntimeDir
Write-Host "[OK] Runtime updated" -ForegroundColor Green

Write-Host "[...] Python environment..." -ForegroundColor Yellow
$venvPath = Join-Path $RuntimeDir ".venv"
$venvExists = Test-Path (Join-Path $venvPath "Scripts\python.exe")
$prevEap = $ErrorActionPreference
$ErrorActionPreference = "Continue"
try {
    if (-not $venvExists) {
        Invoke-SystemPython -Py $script:Python -PyArgs @('-m', 'venv', $venvPath)
    }
    $reqFile = Join-Path $RuntimeDir 'requirements.txt'
    $skipPipUpgrade = $script:RepairMode -and $venvExists
    if ($script:RepairMode -and $venvExists) {
        Write-Host "      Repair: refreshing packages only..." -ForegroundColor Gray
    }
    Install-VenvDependencies -RuntimeRoot $RuntimeDir -ReqFile $reqFile -SkipPipUpgrade:$skipPipUpgrade
    Test-RuntimeUi -RuntimeRoot $RuntimeDir
} catch {
    Write-Host "[ERROR] $_" -ForegroundColor Red
    Write-Host "[HINT] Remove .memorystar\.venv and run again." -ForegroundColor Yellow
    exit 1
} finally {
    $ErrorActionPreference = $prevEap
}
Write-Host "[OK] Python environment ready" -ForegroundColor Green

$PythonExeSlash = Convert-ToSlashPath (Join-Path $RuntimeDir ".venv\Scripts\python.exe")
$RuntimeSlash = Convert-ToSlashPath $RuntimeDir
$ServerPySlash = Convert-ToSlashPath (Join-Path $RuntimeDir "server.py")
$DataDirSlash = Convert-ToSlashPath $DataDir
New-Item -ItemType Directory -Path $DataDir -Force | Out-Null

# Persist the ports resolved earlier (runtime.json + clickable UI shortcut).
Write-RuntimePorts -RuntimeDir $RuntimeDir -UiPort $resolvedUiPort -WebhookPort $resolvedWebhookPort -Version $script:InstallerVersion
Write-UiShortcut -ProjectRoot $ProjectPath -UiPort $resolvedUiPort

Write-Host ""
Write-Host "[...] IDE configuration..." -ForegroundColor Yellow
if ($ides -contains "cursor") {
    Write-CursorConfig -ProjectRoot $ProjectPath -PythonExeSlash $PythonExeSlash -RuntimeSlash $RuntimeSlash -ServerPySlash $ServerPySlash -DataDirSlash $DataDirSlash -UiPort $resolvedUiPort -WebhookPort $resolvedWebhookPort -Overwrite:$overwriteConfig
    Install-CursorExtension
}
if ($ides -contains "vscode") {
    Write-VscodeConfig -ProjectRoot $ProjectPath -PythonExeSlash $PythonExeSlash -RuntimeSlash $RuntimeSlash -ServerPySlash $ServerPySlash -DataDirSlash $DataDirSlash -UiPort $resolvedUiPort -WebhookPort $resolvedWebhookPort -Overwrite:$overwriteConfig
}
if ($ides -contains "opencode") {
    Write-OpenCodeConfig -ProjectRoot $ProjectPath -PythonExeSlash $PythonExeSlash -ServerPySlash $ServerPySlash -DataDirSlash $DataDirSlash -UiPort $resolvedUiPort -WebhookPort $resolvedWebhookPort
}

Install-Agents -ProjectRoot $ProjectPath -RuntimeDir $RuntimeDir -Overwrite:$overwriteConfig
Update-GitIgnore $ProjectPath

$title = if ($script:RepairMode) { "Repair complete" } else { "Installation complete" }
Write-Title $title
Write-Host "  Project:  $ProjectPath" -ForegroundColor White
Write-Host "  Runtime:  $RuntimeDir" -ForegroundColor White
Write-Host "  Database: $DataDir" -ForegroundColor White
Write-Host "  UI:       http://127.0.0.1:$resolvedUiPort" -ForegroundColor White
Write-Host "  Webhook:  http://127.0.0.1:$resolvedWebhookPort" -ForegroundColor White
if ($script:RepairMode) {
    Write-Host ""
    Write-Host "  Fixed:" -ForegroundColor White
    Write-Host "  - MCP uses absolute path to .memorystar/server.py" -ForegroundColor Gray
    Write-Host "  - Data in .memorystar/data/" -ForegroundColor Gray
    Write-Host "  - Unique UI/webhook ports (no multi-project collisions)" -ForegroundColor Gray
    Write-Host "  - Runtime files refreshed (data/ untouched)" -ForegroundColor Gray
    Write-Host "  - Database preserved in .memorystar/data/" -ForegroundColor Gray
}
Write-Host ""
Write-Host "  Next: Reload Window in your IDE (Ctrl+Shift+P)" -ForegroundColor Gray
if ($ides -contains "cursor") {
    Write-Host "  Toolbar: click MemoryStar on the status bar or editor title" -ForegroundColor Gray
}
Write-Host "  Log: $script:LogPath" -ForegroundColor DarkGray
Write-Host ""

if ($script:Transcribing) { try { Stop-Transcript | Out-Null } catch {} }


