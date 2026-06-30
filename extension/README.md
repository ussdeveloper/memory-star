# MemoryStar UI (Cursor / VS Code extension)

Adds a **MemoryStar** button to:

- the **status bar** (bottom-right)
- the **editor title toolbar** (top-right when a file is open)

Click opens the MemoryStar dashboard in an editor tab. The port is read from `.memorystar/runtime.json` or MCP config.

Installed automatically by `MemoryStar-Setup.exe` when Cursor is selected.

Manual install:

```powershell
cursor --install-extension path\to\memorystar-ui.vsix --force
```

Then **Reload Window** in Cursor.
