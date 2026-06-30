# MemoryStar — Windows distribution

Local MCP semantic memory for AI coding agents (Cursor, VS Code / GitHub Copilot, OpenCode).

**Author:** Przemyslaw Lusina  
**License:** MIT (see [LICENSE](LICENSE))

---

## Quick install (recommended)

1. Requires **Python 3.10–3.13** on PATH (`python --version`). **3.14+ is not recommended** — chromadb/onnxruntime may lack wheels.
2. Run **`MemoryStar-Setup.exe`** (or double-click `MemoryStar-Setup.bat`).
3. Pick your **project folder**.
4. Pick **IDE**: Cursor / VS Code / OpenCode / All.
5. Open the project in your IDE → **Reload Window**.
6. Dashboard: http://127.0.0.1:7988

The installer creates in your project:

| Path | Purpose |
|------|---------|
| `.memorystar/` | MCP server, Python venv, SQLite + ChromaDB (`data/`) |
| `.memorystar/data/` | Database files (per project) |
| `.cursor/mcp.json` | Cursor MCP config |
| `.cursor/hooks.json` | Auto-sync after edits |
| `.vscode/mcp.json` | VS Code / Copilot |
| `opencode.json` | OpenCode (merged if exists) |
| `AGENTS.md` | Agent instructions |

Add to `.gitignore` (installer does this automatically):

```
.memorystar/data/
.memorystar/.venv/
memorystar_data/
```

---

## Package contents

```
dist/
  MemoryStar-Setup.exe    Installer (GUI)
  MemoryStar-Setup.bat    Installer (script launcher)
  MemoryStar-Setup.ps1    Installer source
  LICENSE
  README.md
  AGENTS.md
  build.ps1               Rebuild sync + EXE (developers)
  setup_launcher.py       PyInstaller entry for Setup EXE
  MemoryStar-Setup.spec   PyInstaller spec
  memorystar/             Server payload
    server.py
    database.py
    config.py
    ui.html
    requirements.txt
  install/hooks/          Cursor hook scripts
  examples/               Manual MCP config templates
```

---

## Silent install (CLI)

```powershell
# New install
powershell -ExecutionPolicy Bypass -File MemoryStar-Setup.ps1 `
  -ProjectPath "C:\Projects\MyApp" `
  -Ide all `
  -Force

# Repair broken install (old installer: wrong MCP paths, memorystar_data in root)
powershell -ExecutionPolicy Bypass -File MemoryStar-Setup.ps1 `
  -ProjectPath "C:\Projects\MyApp" `
  -Repair `
  -Force
```

Interactive: run `MemoryStar-Setup.exe` and choose **[2] Repair existing installation**.

`-Ide`: `cursor` | `vscode` | `opencode` | `all` (repair auto-detects from existing configs)

---

## Manual MCP config

If you skip the installer, see `examples/` and replace `YOUR_PROJECT` with your absolute path (use `/` slashes).

Prefer the installer — it creates the venv and writes correct paths.

---

## Rebuild from source repo

From the MemoryStar repository root:

```powershell
cd dist
.\build.ps1
```

Produces updated `memorystar/` payload and `MemoryStar-Setup.exe` (via PyInstaller; ps2exe if installed).

---

## Ports

| Service | Default |
|---------|---------|
| UI dashboard | 7988 |
| Webhook / watcher | 9120 |

Set `MEMORYSTAR_UI_PORT` in MCP env to change UI port.

---

## Support

Issues and docs: project repository README.
