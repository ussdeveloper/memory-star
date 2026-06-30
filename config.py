"""
MemoryStar MCP Server
Author: Przemyslaw Lusina <usulaco.developer@gmail.com>
"""

"""
MemoryStar configuration - auto-loaded from env or defaults.
Database files are created automatically on first server connection.
"""

import os
from pathlib import Path
from dataclasses import dataclass, field


# Canonical MemoryStar version. Keep in sync with the installer
# ($script:InstallerVersion in dist/MemoryStar-Setup.ps1) and the top
# CHANGELOG.md entry - the update checker compares against the remote CHANGELOG.
MEMORYSTAR_VERSION = "1.7.0"


@dataclass
class Config:
    # ---- paths ----
    data_dir: str = field(
        default_factory=lambda: os.environ.get(
            "MEMORYSTAR_DATA_DIR",
            str(Path(__file__).parent / "data"),
        )
    )

    # ---- SQLite ----
    @property
    def sqlite_path(self) -> str:
        return str(Path(self.data_dir) / "memorystar.db")

    # ---- ChromaDB vector store ----
    @property
    def chroma_path(self) -> str:
        return str(Path(self.data_dir) / "chroma")

    # ---- embedding model ----
    embedding_model: str = field(
        default_factory=lambda: os.environ.get(
            "MEMORYSTAR_EMBEDDING_MODEL",
            "all-MiniLM-L6-v2",  # small, fast, good quality
        )
    )

    # ---- context monitor ----
    context_threshold: float = field(
        default_factory=lambda: float(
            os.environ.get("MEMORYSTAR_CONTEXT_THRESHOLD", "0.85")
        )
    )

    # ---- webhook ----
    webhook_enabled: bool = field(
        default_factory=lambda: os.environ.get("MEMORYSTAR_WEBHOOK_ENABLED", "0") == "1"
    )
    webhook_host: str = field(
        default_factory=lambda: os.environ.get("MEMORYSTAR_WEBHOOK_HOST", "127.0.0.1")
    )
    webhook_port: int = field(
        default_factory=lambda: int(os.environ.get("MEMORYSTAR_WEBHOOK_PORT", "9120"))
    )

    # ---- feature toggles (1=enabled, 0=disabled) ----
    enable_core: bool = field(
        default_factory=lambda: os.environ.get("MEMORYSTAR_ENABLE_CORE", "1") == "1"
    )
    enable_archive: bool = field(
        default_factory=lambda: os.environ.get("MEMORYSTAR_ENABLE_ARCHIVE", "1") == "1"
    )
    enable_graph: bool = field(
        default_factory=lambda: os.environ.get("MEMORYSTAR_ENABLE_GRAPH", "1") == "1"
    )
    enable_list: bool = field(
        default_factory=lambda: os.environ.get("MEMORYSTAR_ENABLE_LIST", "1") == "1"
    )
    enable_context: bool = field(
        default_factory=lambda: os.environ.get("MEMORYSTAR_ENABLE_CONTEXT", "1") == "1"
    )
    enable_scan: bool = field(
        default_factory=lambda: os.environ.get("MEMORYSTAR_ENABLE_SCAN", "1") == "1"
    )
    enable_git: bool = field(
        default_factory=lambda: os.environ.get("MEMORYSTAR_ENABLE_GIT", "1") == "1"
    )
    enable_file_structure: bool = field(
        default_factory=lambda: os.environ.get("MEMORYSTAR_ENABLE_FILE_STRUCTURE", "1") == "1"
    )
    enable_sync: bool = field(
        default_factory=lambda: os.environ.get("MEMORYSTAR_ENABLE_SYNC", "1") == "1"
    )
    enable_watcher: bool = field(
        default_factory=lambda: os.environ.get("MEMORYSTAR_ENABLE_WATCHER", "1") == "1"
    )
    enable_analytics: bool = field(
        default_factory=lambda: os.environ.get("MEMORYSTAR_ENABLE_ANALYTICS", "1") == "1"
    )
    enable_progress: bool = field(
        default_factory=lambda: os.environ.get("MEMORYSTAR_ENABLE_PROGRESS", "1") == "1"
    )
    enable_changelog: bool = field(
        default_factory=lambda: os.environ.get("MEMORYSTAR_ENABLE_CHANGELOG", "1") == "1"
    )
    enable_trends: bool = field(
        default_factory=lambda: os.environ.get("MEMORYSTAR_ENABLE_TRENDS", "1") == "1"
    )

    # ---- QuantumStorage (experimental agent-native memory layer) ----
    enable_quantum: bool = field(
        default_factory=lambda: os.environ.get("MEMORYSTAR_ENABLE_QUANTUM", "1") == "1"
    )
    # Periodic "dream" consolidation run on the HTTP background loop.
    dream_enabled: bool = field(
        default_factory=lambda: os.environ.get("MEMORYSTAR_DREAM_ENABLED", "1") == "1"
    )
    dream_interval: float = field(
        default_factory=lambda: float(
            os.environ.get("MEMORYSTAR_DREAM_INTERVAL", "1800")  # seconds (30 min)
        )
    )
    # Run a dream pass automatically after this many agent writes (0 = off).
    dream_every_writes: int = field(
        default_factory=lambda: int(
            os.environ.get("MEMORYSTAR_DREAM_EVERY_WRITES", "100")
        )
    )

    # ---- automation (auto-sync / auto-watch on MCP startup) ----
    auto_sync: bool = field(
        default_factory=lambda: os.environ.get("MEMORYSTAR_AUTO_SYNC", "1") == "1"
    )
    auto_watch: bool = field(
        default_factory=lambda: os.environ.get("MEMORYSTAR_AUTO_WATCH", "1") == "1"
    )
    project_path: str = field(
        default_factory=lambda: os.environ.get("MEMORYSTAR_PROJECT_PATH", "")
    )
    auto_watch_interval: float = field(
        default_factory=lambda: float(
            os.environ.get("MEMORYSTAR_AUTO_WATCH_INTERVAL", "15")
        )
    )
    webhook_debounce_seconds: float = field(
        default_factory=lambda: float(
            os.environ.get("MEMORYSTAR_WEBHOOK_DEBOUNCE", "3")
        )
    )

    # ---- UI (web dashboard) ----
    ui_enabled: bool = field(
        default_factory=lambda: os.environ.get("MEMORYSTAR_UI_ENABLED", "1") == "1"
    )
    ui_port: int = field(
        default_factory=lambda: int(os.environ.get("MEMORYSTAR_UI_PORT", "7988"))
    )

    # ---- self-update / version checking ----
    version: str = MEMORYSTAR_VERSION
    # Runtime directory (where server.py/ui.html live). Set by the installer so
    # the updater can refresh code files in place without touching data/.venv.
    runtime_dir: str = field(
        default_factory=lambda: os.environ.get("MEMORYSTAR_RUNTIME_DIR", "")
    )
    # GitHub repo to check for newer versions (owner/name) + branch.
    update_repo: str = field(
        default_factory=lambda: os.environ.get(
            "MEMORYSTAR_UPDATE_REPO", "ussdeveloper/memory-star"
        )
    )
    update_branch: str = field(
        default_factory=lambda: os.environ.get("MEMORYSTAR_UPDATE_BRANCH", "main")
    )
    # Periodic update notification (during summaries / context checks).
    update_check_enabled: bool = field(
        default_factory=lambda: os.environ.get("MEMORYSTAR_UPDATE_CHECK", "1") == "1"
    )
    update_check_interval_hours: float = field(
        default_factory=lambda: float(
            os.environ.get("MEMORYSTAR_UPDATE_CHECK_INTERVAL_HOURS", "24")
        )
    )

    # ---- quotas (0 = unlimited) ----
    quota_max_memories: int = field(
        default_factory=lambda: int(os.environ.get("MEMORYSTAR_MAX_MEMORIES", "0"))
    )
    quota_max_files: int = field(
        default_factory=lambda: int(os.environ.get("MEMORYSTAR_MAX_FILES_TRACKED", "0"))
    )
    quota_max_changelog: int = field(
        default_factory=lambda: int(os.environ.get("MEMORYSTAR_MAX_CHANGELOG", "0"))
    )
    quota_max_progress: int = field(
        default_factory=lambda: int(os.environ.get("MEMORYSTAR_MAX_PROGRESS", "0"))
    )

    # ---- defaults ----
    max_search_results: int = 10
    auto_archive_days: int = 30  # days after which unchanged entries are auto-archived

    def ensure_dirs(self):
        """Create data directories on first run."""
        Path(self.data_dir).mkdir(parents=True, exist_ok=True)
        Path(self.chroma_path).mkdir(parents=True, exist_ok=True)


# Singleton
config = Config()
