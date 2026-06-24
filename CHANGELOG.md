# Changelog

All notable changes to this project are documented here.

Format based on [Keep a Changelog](https://keepachangelog.com/).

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
