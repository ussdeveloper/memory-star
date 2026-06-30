# Changelog

All notable changes to this project are documented here.

Format based on [Keep a Changelog](https://keepachangelog.com/).

## [1.7.0] - 2026-06-30

### Added

- **Per-branch task tracking + branch-switch awareness.** MemoryStar now knows
  which git branch it is on and ties tasks to that branch.
  - New MCP tool `memory_git_branch_status(project_path, project_name)` — reports
    the current branch + HEAD commit, detects switches since the last call
    (`switched`, `previous_branch`), and lists OPEN tasks for the active branch
    (`open_tasks_on_branch`) plus `open_by_branch` counts.
  - `memory_track_progress` gains a `branch` arg (empty = auto-detect current
    branch, `"-"` = branch-agnostic) and stamps each milestone with its branch.
  - `memory_get_progress` gains a `branch` filter (`"current"` auto-detects).
  - Current branch is surfaced in `/health` (`git_branch`), recorded on
    auto-bootstrap (logs switches), and added as a `git_branch` step in
    `memory_sync_project`.

- **Self-update from GitHub.** MemoryStar can now tell you when a newer version
  is published and update itself in place.
  - `memory_check_update(force)` — compares the local version against the newest
    entry in the remote `CHANGELOG.md` (repo `ussdeveloper/memory-star`, branch
    `main`; both overridable via `MEMORYSTAR_UPDATE_REPO`/`_BRANCH`). Result is
    cached in `data/.update_check.json` and refreshed at most once per
    `MEMORYSTAR_UPDATE_CHECK_INTERVAL_HOURS` (default 24h).
  - `memory_context_check` now piggy-backs a rate-limited update check, so a
    `memorystar_update` notice surfaces during summaries when an update exists.
  - `memory_update_memorystar(confirm)` — refreshes a fixed allowlist of code
    files (server.py, database.py, config.py, quantum_storage.py, ui.html,
    requirements.txt) from GitHub. **Requires `confirm=true`** (developer
    confirmation; first call only previews) and **never touches the database
    (`data/`) or venv (`.venv/`)**. Keeps a `.bak` of each replaced file.
  - `config.MEMORYSTAR_VERSION` is the canonical version; `/health` now reports
    `version`.

### Database

- `progress_log` gains a `branch` column (auto-migrated on existing databases)
  and a new `branch_state` table tracks the current/previous branch per project.

## [1.6.7] - 2026-06-29

### Fixed

- **Installer repair aborted with exit 1** on a successful install: the post-install
  UI self-test loaded `server.py` without putting the runtime dir on `sys.path`, so the
  module-level `from config import config` raised `ModuleNotFoundError: No module named 'config'`.
  The self-test now inserts the runtime dir into `sys.path` and `chdir`s into it before loading.
- UI self-test is now **non-fatal**: a test-harness hiccup warns instead of aborting a
  good install (the runtime works because it always runs with its own dir as cwd).

## [1.6.6] - 2026-06-29

### Fixed

- **UI HTTP 500** (root cause): `_resolve_ui_html_path()` was called **outside** the `try` in
  `handle_ui_index` — any error became aiohttp's generic "Server got itself in trouble" 500
- `_resolve_ui_html_path` now uses a **local** `import os` so old/cached server copies still work
- `/health` no longer crashes when UI path resolution fails
- Installer runs a **UI self-test** after pip install (`server.py` + `ui.html` must resolve)
- Build artifacts are always version-stamped: `MemoryStar-Setup-vX.Y.Z.exe`

## [1.6.5] - 2026-06-29

### Fixed

- **UI HTTP 500**: `server.py` was missing `import os` in `_resolve_ui_html_path()` — every `GET /` crashed with `NameError` and returned 500

## [1.6.4] - 2026-06-29

### Fixed

- Cursor extension install no longer shows scary red PowerShell errors for harmless Node `DeprecationWarning` stderr from `cursor.cmd` (install still reports success)

## [1.6.3] - 2026-06-29

### Fixed

- **UI 404 after install**: HTTP server now serves UI + webhooks on **both** UI and webhook ports (one combined app), so `GET /` works on the configured UI port
- **ui.html resolution**: server searches `__file__`, `MEMORYSTAR_RUNTIME_DIR`, and cwd; logs an error at startup if missing
- **Repair no longer risks database data**: runtime update copies only source files (`server.py`, `ui.html`, etc.) and **never touches** `.memorystar/data/`, `.venv/`, or quantum logs
- Repair migration keeps existing database files instead of overwriting them
- MCP env now includes `MEMORYSTAR_RUNTIME_DIR` for reliable UI path resolution

## [1.6.2] - 2026-06-29

### Fixed

- Installer now **intelligently merges** into an existing `.cursor/mcp.json` / `.vscode/mcp.json` instead of skipping it: the `memorystar` server is added (or refreshed) while **all other servers are preserved**
- A one-time `.bak` backup of any existing MCP config is created before merging; invalid JSON is backed up and recreated
- Fresh installs still create the full file when none exists

### Added

- `build.ps1` now **validates installer PowerShell syntax** (AST parse) before building the EXE, in addition to the non-ASCII check

## [1.6.1] - 2026-06-29

### Added

- QuantumStorage **dream trigger by write count**: a dream pass runs automatically after every N agent writes (`MEMORYSTAR_DREAM_EVERY_WRITES`, default 100), in addition to the time-based loop
- Trigger runs in the background (HTTP loop, or a fallback thread) so `quantum_write` returns immediately
- Persistent write counter (`qs_meta`); dream-origin writes (insights/digests) do not count toward the trigger
- `quantum_stats` now reports `writes_since_dream` and `dream_every_writes`

## [1.6.0] - 2026-06-29

### Added

- **QuantumStorage** - experimental agent-native memory layer (`quantum_storage.py`):
  - Binary append-only log (`data/quantum/quantum.qslog`) as source of truth; SQLite + Chroma are rebuildable indexes
  - Self-describing record format (AMF) with an embedded spec for agents (`quantum_spec`)
  - New MCP tools: `quantum_write`, `quantum_read`, `quantum_search`, `quantum_dream`, `quantum_reindex`, `quantum_stats`, `quantum_spec`
  - **Dream optimization**: brain-inspired periodic consolidation (salience decay, semantic clustering, insight synthesis, Hebbian link strengthening, forgetting of stale episodics, dream digest)
  - Background dream loop on the HTTP thread, gated by `MEMORYSTAR_DREAM_ENABLED` / `MEMORYSTAR_DREAM_INTERVAL`
- Config toggles: `MEMORYSTAR_ENABLE_QUANTUM`, `MEMORYSTAR_DREAM_ENABLED`, `MEMORYSTAR_DREAM_INTERVAL`
- Navigation: installer folder picker now roots at "This PC" so any drive is reachable

## [1.5.0] - 2026-06-28

### Added

- Installer **auto-installs Python 3.12** when missing (winget, or silent python.org download as fallback)
- Installer **pre-downloads the ONNX embedding model** during setup so semantic search works on first run
- Probes common Python install paths after winget install (PATH may not refresh in the same session)

### Changed

- Missing Python no longer aborts immediately — user is prompted to install automatically (or `-Force` skips the prompt)

## [1.4.2] - 2026-06-28

### Added

- Installer now writes a full **transcript log to the Desktop** (`MemoryStar-Setup.log`)
- EXE **keeps the window open** ("Press Enter to close") so errors can be read/copied even on failure
- Terminating errors are caught and shown in a clear `INSTALL FAILED` block with the log path

## [1.4.1] - 2026-06-28

### Fixed

- Installer **would not run** on some Windows machines: em-dash character in a string caused PowerShell parse errors (cascade of syntax errors on launch)
- Extension install is now optional and wrapped in try/catch so it cannot abort the main install

## [1.4.0] - 2026-06-28

### Added

- **Cursor/VS Code extension** `memorystar-ui` — status bar + editor toolbar icon opens MemoryStar UI in an editor tab
- Installer auto-installs the extension when Cursor is selected (`cursor --install-extension`)

## [1.3.0] - 2026-06-28

### Added

- Installer now **prompts for the UI port** during interactive install; default is a **random free port in 12000-12999**
- Port prompt happens **before** the slow dependency install (no more blocking on input after a multi-minute pip step)
- Webhook port is grouped next to the chosen UI port so each project keeps a unique pair

### Changed

- `-UiPort` still overrides the prompt for silent installs; repair reuses ports from `.memorystar/runtime.json`

## [1.2.0] - 2026-06-25

### Added

- Installer auto-assigns **unique UI + webhook ports** per project (free-port detection from 7988 / 9120) — multiple installs no longer collide
- `MEMORYSTAR_WEBHOOK_PORT` written to every IDE config; `-UiPort` flag to override the UI port
- `.memorystar/runtime.json` records the chosen ports; Cursor hooks read it so each project's hook reaches its own server

### Fixed

- Cross-project hook cross-talk: hooks previously always targeted port 9120 regardless of the running server

### Changed

- Distribution payload (`dist/memorystar/`, `dist/AGENTS.md`, `dist/LICENSE`) is now a build artifact regenerated by `dist/build.ps1` instead of being tracked in git (single source of truth = repo root)
- Removed stale `memorystar_data/` from the repository

## [1.1.0] - 2026-06-25

### Added

- Installer **Repair mode** — fixes old installs: MCP `server.py` path, `memorystar_data` migration to `.memorystar/data/`
- Interactive menu: New install vs Repair

### Fixed

- MCP config uses **absolute** path to `.memorystar/server.py` (Cursor ignores `cwd`)
- Data directory unified under `.memorystar/data/`

## [1.0.0] - 2026-06-24

### Added

- MCP server with 33 tools: semantic memory, knowledge graph, file tracking, git history
- SQLite + FTS5 + ChromaDB hybrid search
- Web UI dashboard on port 7988 (graph, browse, search)
- Webhook server on port 9120 (watcher, context monitor)
- Cursor hooks for auto-sync after file edits
- Windows installer (`dist/MemoryStar-Setup.exe`) for Cursor, VS Code, OpenCode
- Per-project install layout: `.memorystar/` (runtime, venv, `data/`)
- `memory_suggest_scan` for intelligent session onboarding
- Feature toggles and quotas via environment variables

### Changed

- Data directory moved from `memorystar_data/` to `.memorystar/data/` for installed projects
