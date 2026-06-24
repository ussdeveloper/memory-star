# MCP configuration examples

## Develop MemoryStar (this repository)

Copy to your IDE config after `python -m venv .venv` and `pip install -r requirements.txt`:

| File | Destination |
|------|-------------|
| `dev-cursor.mcp.json` | `.cursor/mcp.json` |
| `dev-vscode.mcp.json` | `.vscode/mcp.json` |

Data is stored in `data/` at the repo root (gitignored).

## Install into another project (Windows)

Use **`dist/MemoryStar-Setup.exe`** — see [dist/README.md](../dist/README.md).

Manual templates for post-install layout (`.memorystar/`):

| File | Destination |
|------|-------------|
| `../dist/examples/cursor.mcp.json` | `.cursor/mcp.json` |
| `../dist/examples/vscode.mcp.json` | `.vscode/mcp.json` |
| `../dist/examples/opencode.json` | merge into `opencode.json` |

Replace `YOUR_PROJECT` with the absolute project path (forward slashes).
