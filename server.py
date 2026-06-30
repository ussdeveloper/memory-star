#!/usr/bin/env python3
"""
MemoryStar MCP Server
=====================
A local semantic memory server for AI agents working on code projects.

Tools provided:
  - memory_save                 Create or overwrite a memory entry
  - memory_load                 Load a single memory by ID
  - memory_update               Partially update an existing memory
  - memory_search               Combined full-text + semantic vector search
  - memory_archive              Archive (soft-delete) a memory
  - memory_unarchive            Restore an archived memory
  - memory_link                 Create a relationship link between two memories
  - memory_get_links            Get all links for a memory
  - memory_list                 List memories by project/scope
  - memory_stats                View database statistics
  - memory_context_check        Check context usage & auto-save summary if >=threshold
  - memory_scan_project         Scan codebase: detect languages, frameworks, directory tree
  - memory_git_history          Read recent git commit history from a repository
  - memory_git_branch_status    Detect current git branch, branch switches & this branch's open tasks
  - memory_update_file_structure  Hash files, extract symbols, detect changes, store per-file descriptions
  - memory_get_file_info        Retrieve stored metadata & symbols for a single file
  - memory_list_files           List all tracked files with descriptions & filters
  - memory_sync_project         Full orchestration: scan + file structure + git history in one call
  - memory_check_for_changes    Quick hook: SHA256 comparison, detect file/dir changes (post-cycle)
  - memory_process_changes      Process hook: extract symbols & update DB for detected changes
  - memory_analyze_logs         Parse logs, extract patterns, generate inferences & conclusions
  - memory_track_progress       Record a progress milestone (feature, fix, refactor...)
  - memory_progress_update      Update milestone status (started/in-progress/completed/blocked)
  - memory_get_progress         View progress history & stats for a project
  - memory_changelog_add        Add a changelog entry (version, type, files, details)
  - memory_changelog_get        Retrieve changelog entries with filters
  - memory_changelog_trends     Analyze changelog activity trends (velocity, type distribution)
  - memory_trends               Cross-data dashboard: memory + files + progress + changelog summary
  - memory_clear                 Backup entire database to files, then clear all tables
  - memory_restore               Restore database from a timestamped backup
  - memory_list_backups          List available backup files in the backups/ directory
  - memory_suggest_scan          Analyze database gaps, recommend which scans to run
  - memory_check_update          Check GitHub for a newer MemoryStar version (read-only)
  - memory_update_memorystar     Update runtime code from GitHub (confirm required; never touches the DB)

The database (SQLite + ChromaDB) is created automatically on first connection.

Author: Przemyslaw Lusina <usulaco.developer@gmail.com>
"""


import asyncio
import json
import logging
import os
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
# Force UTF-8 on stderr so non-ASCII log characters don't turn into mojibake
# on the Windows console (cp1252), which surfaces as "?" in the IDE MCP log.
try:
    sys.stderr.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
except (AttributeError, ValueError):
    pass

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
    stream=sys.stderr,  # MCP uses stdout for protocol - keep logs on stderr
)
logger = logging.getLogger("memorystar")

# ---------------------------------------------------------------------------
# Early imports
# ---------------------------------------------------------------------------
from mcp.server.fastmcp import FastMCP
from mcp.types import TextContent

from config import config
from database import db, _now_iso

# ---------------------------------------------------------------------------
# MCP Server instance
# ---------------------------------------------------------------------------
mcp = FastMCP(
    "MemoryStar",
    instructions=(
        "Local semantic memory server - save, search, and manage project knowledge for AI agents. "
        "On startup: auto-sync and background file watcher run when MEMORYSTAR_AUTO_SYNC/AUTO_WATCH=1. "
        "After editing files: memory_check_for_changes then memory_process_changes (or rely on auto-watcher). "
        "Search memory_search before starting new tasks."
    ),
)

# HTTP thread coordination — watcher + debounced webhooks run on this loop
_http_loop: Optional[asyncio.AbstractEventLoop] = None
_http_loop_ready = threading.Event()
_watcher_tasks: dict = {}
_pending_file_changes: dict[str, set[str]] = {}
_debounce_tasks: dict[str, asyncio.Task] = {}

# ---------------------------------------------------------------------------
# Feature gating & quota helpers
# ---------------------------------------------------------------------------

def _disabled(feature_name: str) -> str:
    """Return a JSON error response when a feature group is disabled."""
    return json.dumps(
        {
            "error": f"Feature group '{feature_name}' is disabled.",
            "hint": f"Set MEMORYSTAR_ENABLE_{feature_name.upper().replace('-','_')}=1 in .vscode/mcp.json env.",
        },
        ensure_ascii=False,
    )

def _quota_exceeded(resource: str, max_count: int) -> str:
    """Return a JSON error response when a quota limit is reached."""
    return json.dumps(
        {
            "error": f"Quota exceeded: {resource} limit of {max_count} reached.",
            "hint": f"Increase MEMORYSTAR_MAX_{resource.upper()}=N in .vscode/mcp.json (0=unlimited).",
        },
        ensure_ascii=False,
    )


def _schedule_on_http_loop(coro):
    """Schedule a coroutine on the HTTP server thread's event loop (thread-safe)."""
    if not _http_loop_ready.wait(timeout=15):
        logger.warning("HTTP event loop not ready - cannot schedule background task.")
        return False
    if _http_loop is None:
        return False
    asyncio.run_coroutine_threadsafe(coro, _http_loop)
    return True


def _resolve_project_root(project_path: str = "") -> Optional[Path]:
    """Resolve project root from arg or MEMORYSTAR_PROJECT_PATH env."""
    raw = (project_path or config.project_path or "").strip()
    if not raw:
        return None
    root = Path(raw).resolve()
    return root if root.is_dir() else None

# ===================================================================
# CORE TOOLS
# ===================================================================

@mcp.tool()
def memory_save(
    key: str,
    content: str,
    project: str = "default",
    scope: str = "general",
    metadata: str = "{}",
    tags: str = "",
    memory_id: Optional[str] = None,
) -> str:
    """
    Save (create or overwrite) a memory entry in the local database.

    Use this to persist any project knowledge: architecture notes, API specs,
    dependency info, code patterns, decisions, bug notes, etc.

    Args:
        key:        Short title/identifier for this memory (e.g. "auth-architecture")
        content:    Full text content of the memory entry
        project:    Project name (default: "default") - use your project name
        scope:      Category/scope - e.g. "architecture", "api", "dependencies",
                    "notes", "decisions", "patterns", "bugs"
        metadata:   JSON string with extra structured data (e.g. '{"version":"1.2"}')
        tags:       Space-separated tags for filtering (e.g. "critical backend auth")
        memory_id:  Optional custom ID; auto-generated UUID if omitted
    """
    if not config.enable_core:
        return _disabled("core")
    try:
        meta_dict = json.loads(metadata) if metadata else {}
    except json.JSONDecodeError:
        return json.dumps({"error": f"Invalid metadata JSON: {metadata}"})

    result = db.save(
        key=key,
        content=content,
        project=project,
        scope=scope,
        metadata=meta_dict,
        tags=tags,
        memory_id=memory_id,
    )
    logger.info("Saved memory id=%s key=%s scope=%s", result.get("id"), key, scope)
    return json.dumps(result, ensure_ascii=False, indent=2)


@mcp.tool()
def memory_load(memory_id: str) -> str:
    """

    Load a single memory entry by its ID.

    Args:
        memory_id: The UUID of the memory to retrieve
    """
    if not config.enable_core:
        return _disabled("core")
    result = db.load(memory_id)
    if result is None:
        return json.dumps({"error": f"Memory not found: {memory_id}"})
    return json.dumps(result, ensure_ascii=False, indent=2)


@mcp.tool()
def memory_update(
    memory_id: str,
    content: Optional[str] = None,
    key: Optional[str] = None,
    scope: Optional[str] = None,
    metadata: Optional[str] = None,
    tags: Optional[str] = None,
) -> str:
    """
    Partially update an existing memory entry. Only provided fields are changed.

    Args:
        memory_id:  UUID of the memory to update
        content:    New full text (if changing)
        key:        New title/identifier (if changing)
        scope:      New category (if changing)
        metadata:   New JSON metadata (if changing) - replaces entirely
        tags:       New space-separated tags (if changing) - replaces entirely
    """
    if not config.enable_core:
        return _disabled("core")
    meta_dict = None
    if metadata is not None:
        try:
            meta_dict = json.loads(metadata)
        except json.JSONDecodeError:
            return json.dumps({"error": f"Invalid metadata JSON: {metadata}"})

    result = db.update(
        memory_id=memory_id,
        content=content,
        key=key,
        scope=scope,
        metadata=meta_dict,
        tags=tags,
    )
    if result is None:
        return json.dumps({"error": f"Memory not found or archived: {memory_id}"})
    logger.info("Updated memory id=%s", memory_id)
    return json.dumps(result, ensure_ascii=False, indent=2)


@mcp.tool()
def memory_search(
    query: str,
    mode: str = "combined",
    project: Optional[str] = None,
    scope: Optional[str] = None,
    tags: Optional[str] = None,
    limit: int = 10,
) -> str:
    """
    Search memories using text and/or semantic (vector) search.

    Args:
        query:   Search phrase or keywords
        mode:    "text" (FTS5 full-text), "semantic" (vector embedding),
                 or "combined" (both, merged - default)
        project: Optional filter by project name
        scope:   Optional filter by scope/category
        tags:    Optional filter by tags (matches any)
        limit:   Maximum results (default 10)
    """
    if not config.enable_core:
        return _disabled("core")
    if mode == "text":
        results = db.search_text(query, project, scope, tags, limit)
        return json.dumps({"results": results, "total": len(results)}, ensure_ascii=False, indent=2)
    elif mode == "semantic":
        results = db.search_semantic(query, project, scope, limit)
        return json.dumps({"results": results, "total": len(results)}, ensure_ascii=False, indent=2)
    else:
        result = db.search_combined(query, project, scope, tags, limit)
        return json.dumps(result, ensure_ascii=False, indent=2)


@mcp.tool()
def memory_archive(memory_id: str) -> str:
    """
    Archive (soft-delete) a memory. It is hidden from normal searches but kept in DB.
    Use memory_unarchive to restore it.

    Args:
        memory_id: UUID of the memory to archive
    """
    if not config.enable_archive:
        return _disabled("archive")
    ok = db.archive(memory_id)
    if ok:
        logger.info("Archived memory id=%s", memory_id)
        return json.dumps({"status": "archived", "id": memory_id})
    return json.dumps({"error": f"Memory not found or already archived: {memory_id}"})


@mcp.tool()
def memory_unarchive(memory_id: str) -> str:
    """
    Restore a previously archived memory.

    Args:
        memory_id: UUID of the archived memory to restore
    """
    if not config.enable_archive:
        return _disabled("archive")
    ok = db.unarchive(memory_id)
    if ok:
        logger.info("Unarchived memory id=%s", memory_id)
        return json.dumps({"status": "unarchived", "id": memory_id})
    return json.dumps({"error": f"Memory not found or not archived: {memory_id}"})


# ===================================================================
# GRAPH / LINK TOOLS
# ===================================================================

@mcp.tool()
def memory_link(
    source_id: str,
    target_id: str,
    relation: str = "related",
    weight: float = 1.0,
) -> str:
    """
    Create a directed relationship link between two memories.

    Use for building a knowledge graph: "this depends on that",
    "this is a parent of that", etc.

    Args:
        source_id:  UUID of the source memory
        target_id:  UUID of the target memory
        relation:   Relationship type - e.g. "depends_on", "parent_of",
                    "references", "implements", "related" (default)
        weight:     Relationship strength (0.0 - 1.0)
    """
    if not config.enable_graph:
        return _disabled("graph")
    ok = db.link(source_id, target_id, relation, weight)
    if ok:
        logger.info("Linked %s -[%s]-> %s", source_id, relation, target_id)
        return json.dumps({
            "status": "linked",
            "source": source_id,
            "target": target_id,
            "relation": relation,
        })
    return json.dumps({"error": "Link failed - check that both IDs exist."})


@mcp.tool()
def memory_get_links(memory_id: str) -> str:
    """
    Get all incoming and outgoing relationship links for a memory.

    Args:
        memory_id: UUID of the memory
    """
    if not config.enable_graph:
        return _disabled("graph")
    links = db.get_links(memory_id)
    return json.dumps(links, ensure_ascii=False, indent=2)


# ===================================================================
# PROJECT SCANNER - scan_project / init
# ===================================================================

# Language detection by extension
LANG_MAP = {
    ".py": "Python", ".js": "JavaScript", ".ts": "TypeScript", ".tsx": "TypeScript React",
    ".jsx": "JavaScript React", ".go": "Go", ".rs": "Rust", ".java": "Java",
    ".kt": "Kotlin", ".swift": "Swift", ".c": "C", ".cpp": "C++", ".h": "C/C++ Header",
    ".cs": "C#", ".rb": "Ruby", ".php": "PHP", ".scala": "Scala", ".r": "R",
    ".sql": "SQL", ".sh": "Shell", ".ps1": "PowerShell", ".bat": "Batch",
    ".html": "HTML", ".css": "CSS", ".scss": "SCSS", ".less": "Less",
    ".vue": "Vue", ".svelte": "Svelte", ".json": "JSON", ".yaml": "YAML", ".yml": "YAML",
    ".xml": "XML", ".toml": "TOML", ".md": "Markdown", ".dockerfile": "Dockerfile",
    ".tf": "Terraform", ".proto": "Protobuf", ".graphql": "GraphQL",
}

# Known config/build files that signal frameworks/tooling
SIGNATURE_FILES = {
    "package.json": "Node.js / npm",
    "package-lock.json": "npm lockfile",
    "yarn.lock": "Yarn",
    "pnpm-lock.yaml": "pnpm",
    "tsconfig.json": "TypeScript",
    "requirements.txt": "Python / pip",
    "pyproject.toml": "Python / Poetry/setuptools",
    "Pipfile": "Python / Pipenv",
    "setup.py": "Python / setuptools",
    "setup.cfg": "Python / setuptools",
    "Cargo.toml": "Rust / Cargo",
    "Cargo.lock": "Rust / Cargo lock",
    "go.mod": "Go modules",
    "go.sum": "Go checksums",
    "pom.xml": "Java / Maven",
    "build.gradle": "Java / Gradle",
    "build.gradle.kts": "Java / Gradle Kotlin DSL",
    "settings.gradle": "Java / Gradle",
    "Gemfile": "Ruby / Bundler",
    "Rakefile": "Ruby / Rake",
    "composer.json": "PHP / Composer",
    "CMakeLists.txt": "C/C++ / CMake",
    "Makefile": "Make build system",
    "Dockerfile": "Docker",
    "docker-compose.yml": "Docker Compose",
    ".gitignore": "Git",
    ".github/workflows": "GitHub Actions CI",
    ".gitlab-ci.yml": "GitLab CI",
    "Jenkinsfile": "Jenkins CI",
    "next.config.js": "Next.js",
    "next.config.ts": "Next.js",
    "vite.config.js": "Vite",
    "vite.config.ts": "Vite",
    "webpack.config.js": "Webpack",
    "tailwind.config.js": "Tailwind CSS",
    "tailwind.config.ts": "Tailwind CSS",
    "eslint.config.js": "ESLint",
    ".eslintrc.js": "ESLint",
    ".eslintrc.json": "ESLint",
    "prettier.config.js": "Prettier",
    ".prettierrc": "Prettier",
    "jest.config.js": "Jest",
    "jest.config.ts": "Jest",
    "vitest.config.ts": "Vitest",
    "playwright.config.ts": "Playwright",
}

# Directories to skip during scan
SKIP_DIRS = {
    "node_modules", ".git", "__pycache__", ".venv", "venv", ".tox",
    "dist", "build", ".next", ".nuxt", "target", "out", ".idea",
    ".vscode", ".vs", "coverage", ".pytest_cache", ".mypy_cache",
    ".ruff_cache", "vendor", "bower_components", ".terraform",
}


def _scan_project_tree(project_path: str, max_depth: int = 4) -> dict:
    """Walk a project directory and build a detailed analysis."""
    root = Path(project_path).resolve()
    if not root.is_dir():
        return {"error": f"Not a directory: {project_path}"}

    # Load .gitignore patterns if present
    gitignore_patterns = _load_gitignore(root)

    lang_counts: dict[str, int] = {}
    signatures_found: list[str] = []
    total_files = 0
    total_dirs = 0
    tree_lines: list[str] = []

    def _should_skip(name: str, is_dir: bool) -> bool:
        if is_dir and name in SKIP_DIRS:
            return True
        if name.startswith(".") and name not in (".env.example", ".gitignore", ".editorconfig"):
            if is_dir:
                return True
        return False

    def _walk(dir_path: Path, prefix: str = "", depth: int = 0):
        nonlocal total_files, total_dirs
        if depth > max_depth:
            tree_lines.append(f"{prefix}... (max depth)")
            return
        try:
            entries = sorted(dir_path.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))
        except PermissionError:
            tree_lines.append(f"{prefix}[permission denied]")
            return

        for i, entry in enumerate(entries):
            is_last = i == len(entries) - 1
            connector = "└── " if is_last else "├── "
            name = entry.name

            if _should_skip(name, entry.is_dir()):
                continue

            if any(gitignore_patterns) and _is_ignored(str(entry.relative_to(root)), gitignore_patterns, entry.is_dir()):
                continue

            # Check for signature files
            if entry.is_file() and name in SIGNATURE_FILES:
                signatures_found.append(f"{name} → {SIGNATURE_FILES[name]}")

            if entry.is_dir():
                total_dirs += 1
                tree_lines.append(f"{prefix}{connector}{name}/")
                _walk(entry, prefix + ("    " if is_last else "│   "), depth + 1)
            else:
                total_files += 1
                ext = entry.suffix.lower()
                if ext:
                    lang_counts[ext] = lang_counts.get(ext, 0) + 1
                tree_lines.append(f"{prefix}{connector}{name}")

    _walk(root)

    # Map extensions to language names
    languages = {}
    for ext, count in sorted(lang_counts.items(), key=lambda x: -x[1]):
        lang_name = LANG_MAP.get(ext, ext)
        if lang_name in languages:
            languages[lang_name] += count
        else:
            languages[lang_name] = count

    return {
        "project_root": str(root),
        "total_files": total_files,
        "total_directories": total_dirs,
        "languages": languages,
        "signatures": sorted(set(signatures_found)),
        "directory_tree": "\n".join(tree_lines),
    }

def _load_gitignore(root: Path) -> list:
    """Parse .gitignore into simple glob patterns."""
    gi = root / ".gitignore"
    if not gi.is_file():
        return []
    patterns = []
    for line in gi.read_text(errors="ignore").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            patterns.append(line)
    return patterns


def _is_ignored(rel_path: str, patterns: list, is_dir: bool) -> bool:
    """Check if a relative path matches any gitignore pattern (simplified)."""
    from fnmatch import fnmatch
    for pat in patterns:
        p = pat.strip()
        if not p:
            continue
        # Handle negation
        negate = p.startswith("!")
        if negate:
            p = p[1:]
        # Normalize
        if p.endswith("/"):
            if not is_dir:
                continue
            p = p[:-1]
        if fnmatch(rel_path, p) or fnmatch(rel_path, f"{p}/*") or fnmatch(rel_path.split("/")[-1], p):
            return not negate
    return False

@mcp.tool()
def memory_scan_project(
    project_path: str,
    project_name: str = "",
    max_depth: int = 4,
) -> str:
    """
    Scan a project directory and save its structure, languages, frameworks,
    and build system details to MemoryStar. Think of this as 'init' -
    it learns the rules of the project from its code and file structure.

    Call this once when starting work on a project so the agent's memory
    is populated with project-specific knowledge.

    Args:
        project_path: Absolute path to the project root directory
        project_name: Name for this project in MemoryStar (auto-detected if empty)
        max_depth:    Maximum directory depth for the tree (default 4)
    """
    if not config.enable_scan:
        return _disabled("scan")
    if not project_path or not Path(project_path).is_dir():
        return json.dumps({"error": f"Project path not found: {project_path}"}, ensure_ascii=False)

    pname = project_name or Path(project_path).resolve().name
    analysis = _scan_project_tree(project_path, max_depth)

    if "error" in analysis:
        return json.dumps(analysis, ensure_ascii=False)

    saved_ids = []

    # 1. Save project overview
    overview_content = f"""## Project Overview: {pname}

**Root:** {analysis['project_root']}
**Total files:** {analysis['total_files']}
**Total directories:** {analysis['total_directories']}

### Languages Detected
"""
    for lang, count in analysis["languages"].items():
        overview_content += f"- **{lang}**: {count} files\n"

    overview_content += "\n### Build System & Tooling\n"
    for sig in analysis["signatures"]:
        overview_content += f"- {sig}\n"

    r1 = db.save(
        key="project-overview",
        content=overview_content,
        project=pname,
        scope="project-init",
        tags="auto-scanned overview init",
        metadata={"type": "project-overview", "source": "scan_project"},
    )
    saved_ids.append(r1["id"])

    # 2. Save directory tree
    tree_content = f"## Directory Tree - {pname} (depth {max_depth})\n\n```\n{analysis['project_root']}/\n{analysis['directory_tree']}\n```"
    r2 = db.save(
        key="directory-tree",
        content=tree_content,
        project=pname,
        scope="project-init",
        tags="auto-scanned tree structure",
        metadata={"type": "directory-tree", "source": "scan_project"},
    )
    saved_ids.append(r2["id"])

    # 3. Save per-framework signatures
    if analysis["signatures"]:
        sig_content = "## Detected Frameworks & Tools\n\n"
        for sig in analysis["signatures"]:
            sig_content += f"- {sig}\n"
        r3 = db.save(
            key="frameworks-tools",
            content=sig_content,
            project=pname,
            scope="project-init",
            tags="auto-scanned frameworks tools",
            metadata={"type": "frameworks", "source": "scan_project"},
        )
        saved_ids.append(r3["id"])

    # Link overview -> tree and overview -> frameworks
    if len(saved_ids) >= 2:
        db.link(saved_ids[0], saved_ids[1], "parent_of")
    if len(saved_ids) >= 3:
        db.link(saved_ids[0], saved_ids[2], "parent_of")

    logger.info(
        "Scanned project '%s': %d files, %d languages, %d signatures -> %d memories saved",
        pname,
        analysis["total_files"],
        len(analysis["languages"]),
        len(analysis["signatures"]),
        len(saved_ids),
    )

    return json.dumps(
        {
            "status": "scanned",
            "project": pname,
            "files": analysis["total_files"],
            "directories": analysis["total_directories"],
            "languages": analysis["languages"],
            "frameworks_tools": analysis["signatures"],
            "memories_saved": len(saved_ids),
            "memory_ids": saved_ids,
        },
        ensure_ascii=False,
        indent=2,
    )

# ===================================================================
# GIT HISTORY TOOL
# ===================================================================

def _run_git(project_path: str, args: list[str], timeout: int = 10) -> Optional[str]:
    """Run a git command in project_path; return stripped stdout or None on failure."""
    import subprocess

    try:
        result = subprocess.run(
            ["git", "-C", project_path, *args],
            capture_output=True, text=True, timeout=timeout,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip()


def _run_git_branch(project_path: str) -> str:
    """Current git branch name (empty if not a repo / detached / git missing)."""
    name = _run_git(project_path, ["rev-parse", "--abbrev-ref", "HEAD"])
    if not name:
        return ""
    # Detached HEAD reports "HEAD"; fall back to short commit for a stable label.
    if name == "HEAD":
        short = _run_git(project_path, ["rev-parse", "--short", "HEAD"]) or ""
        return f"(detached:{short})" if short else "(detached)"
    return name


def _run_git_head_commit(project_path: str) -> str:
    """Short HEAD commit hash (empty if unavailable)."""
    return _run_git(project_path, ["rev-parse", "--short", "HEAD"]) or ""


def _resolve_branch_for(project_path: str = "") -> str:
    """Best-effort current branch for a project path or MEMORYSTAR_PROJECT_PATH."""
    root = _resolve_project_root(project_path)
    if root is None or not (root / ".git").is_dir():
        return ""
    try:
        return _run_git_branch(str(root))
    except Exception:
        return ""


def _run_git_log(project_path: str, max_entries: int = 50, since: str = "") -> list[dict]:
    """Run `git log` in the given directory and return parsed entries."""
    import subprocess

    cmd = ["git", "-C", project_path, "log", "--oneline", "--max-count", str(max_entries)]
    if since:
        cmd.extend(["--since", since])
    cmd.append("--")  # end of options

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return []
    if result.returncode != 0:
        return []

    commits = []
    for line in result.stdout.strip().splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(" ", 1)
        if len(parts) == 2:
            commits.append({"hash": parts[0], "message": parts[1]})
        else:
            commits.append({"hash": parts[0], "message": ""})
    return commits


@mcp.tool()
def memory_git_history(
    project_path: str,
    project_name: str = "",
    max_entries: int = 50,
    since: str = "",
) -> str:
    """
    Read recent git commit history from a project and save it to MemoryStar.
    This gives the agent awareness of recent changes and development activity.

    Args:
        project_path: Absolute path to the project (must be a git repo)
        project_name: Project name in MemoryStar (auto-detected if empty)
        max_entries:  Maximum number of recent commits to pull (default 50)
        since:        Optional date filter, e.g. '2 weeks ago', '2026-01-01'
    """
    if not config.enable_git:
        return _disabled("git")
    if not project_path or not (Path(project_path) / ".git").is_dir():
        return json.dumps({"error": f"Not a git repository: {project_path}"}, ensure_ascii=False)

    pname = project_name or Path(project_path).resolve().name
    commits = _run_git_log(project_path, max_entries, since)

    if not commits:
        return json.dumps({"status": "no_history", "project": pname, "commits": 0}, ensure_ascii=False)

    # Build a readable summary
    content = f"## Git History - {pname}\n\n"
    content += f"**Total commits (recent):** {len(commits)}\n"
    if since:
        content += f"**Since:** {since}\n"
    content += f"**Scanned at:** {_now_iso()}\n\n"
    content += "| Hash | Message |\n|------|--------|\n"
    for c in commits:
        msg = c["message"].replace("|", "\\|")[:120]
        content += f"| `{c['hash']}` | {msg} |\n"

    result = db.save(
        key="git-history",
        content=content,
        project=pname,
        scope="git-history",
        tags="auto-scanned git history commits",
        metadata={
            "type": "git-history",
            "source": "memory_git_history",
            "commit_count": len(commits),
            "since": since if since else None,
        },
    )

    logger.info("Git history for '%s': %d commits saved -> %s", pname, len(commits), result["id"])
    return json.dumps(
        {
            "status": "saved",
            "project": pname,
            "commits_saved": len(commits),
            "memory_id": result["id"],
        },
        ensure_ascii=False,
        indent=2,
    )


def _branch_status_impl(project_path: str = "", project_name: str = "") -> dict:
    """Detect the current git branch, record it, and surface this branch's open
    tasks. Shared by the MCP tool, auto-bootstrap, and sync.

    Returns a dict (never raises); status='disabled'/'not_git' when unavailable.
    """
    if not config.enable_git:
        return {"status": "disabled", "reason": "git toolset disabled"}

    root = _resolve_project_root(project_path)
    if root is None:
        return {"status": "no_project", "reason": "set MEMORYSTAR_PROJECT_PATH or pass project_path"}
    if not (root / ".git").is_dir():
        return {"status": "not_git", "project": project_name or root.name, "branch": ""}

    pname = project_name or root.name
    branch = _run_git_branch(str(root))
    head = _run_git_head_commit(str(root))

    state = db.branch_record(pname, branch, head)

    open_tasks = []
    if config.enable_progress and branch:
        open_tasks = [
            t for t in db.progress_list(pname, limit=100, branch=branch)
            if t.get("status") in ("started", "in-progress", "blocked")
        ]

    result = {
        "status": "ok",
        "project": pname,
        "branch": branch,
        "head_commit": head,
        "previous_branch": state["previous_branch"],
        "switched": state["switched"],
        "first_seen": state["first_seen"],
        "open_tasks_on_branch": [
            {"id": t["id"], "milestone": t["milestone"], "status": t["status"], "category": t["category"]}
            for t in open_tasks
        ],
        "open_task_count": len(open_tasks),
    }
    if config.enable_progress:
        result["open_by_branch"] = db.progress_branch_counts(pname, open_only=True)

    if state["switched"]:
        logger.info(
            "Branch switch detected for '%s': %s -> %s (%d open tasks on new branch)",
            pname, state["previous_branch"], branch, len(open_tasks),
        )
    return result


@mcp.tool()
def memory_git_branch_status(project_path: str = "", project_name: str = "") -> str:
    """
    Report the project's current git branch and make MemoryStar aware of branch
    switches. Call this at the start of a session and after a checkout/branch
    switch so task context stays aligned with the active branch.

    What it does:
      - Detects the current branch (and HEAD commit) of the repo.
      - Compares against the last branch MemoryStar saw -> sets `switched: true`
        on the first call after a checkout, reporting the `previous_branch`.
      - Lists OPEN tasks (started/in-progress/blocked) recorded for THIS branch,
        so you immediately see what was in flight here.
      - Returns `open_by_branch`: open-task counts across every branch.

    Args:
        project_path: Absolute path to the git repo. Empty = MEMORYSTAR_PROJECT_PATH.
        project_name: MemoryStar project name. Empty = repo folder name.

    Returns:
        JSON: {status, project, branch, head_commit, previous_branch, switched,
               first_seen, open_tasks_on_branch:[...], open_task_count, open_by_branch:[...]}
    """
    return json.dumps(_branch_status_impl(project_path, project_name), ensure_ascii=False, indent=2)


# ===================================================================
# FILE STRUCTURE TRACKING - hash-based change detection
# ===================================================================

import hashlib
import re

# Regex patterns for symbol extraction (lightweight, no AST required)
SYMBOL_PATTERNS = {
    "Python": {
        "class": re.compile(r"^\s*class\s+(\w+)", re.MULTILINE),
        "function": re.compile(r"^\s*def\s+(\w+)", re.MULTILINE),
        "async_function": re.compile(r"^\s*async\s+def\s+(\w+)", re.MULTILINE),
        "import": re.compile(r"^\s*(?:from\s+(\S+)|import\s+(\S+))", re.MULTILINE),
    },
    "JavaScript": {
        "class": re.compile(r"^\s*class\s+(\w+)", re.MULTILINE),
        "function": re.compile(r"(?:^\s*(?:export\s+)?function\s+(\w+)|^\s*(?:export\s+)?const\s+(\w+)\s*=\s*(?:async\s*)?\(|^\s*(?:export\s+)?const\s+(\w+)\s*=\s*(?:async\s+)?function)", re.MULTILINE),
        "arrow": re.compile(r"(?:^\s*(?:export\s+)?const\s+(\w+)\s*=\s*(?:async\s*)?\([^)]*\)\s*=>)", re.MULTILINE),
        "import": re.compile(r"^\s*import\s+.*?from\s+['\"]([^'\"]+)['\"]", re.MULTILINE),
    },
    "TypeScript": {
        "class": re.compile(r"^\s*(?:export\s+)?(?:abstract\s+)?class\s+(\w+)", re.MULTILINE),
        "function": re.compile(r"^\s*(?:export\s+)?(?:async\s+)?function\s+(\w+)", re.MULTILINE),
        "interface": re.compile(r"^\s*(?:export\s+)?interface\s+(\w+)", re.MULTILINE),
        "type": re.compile(r"^\s*(?:export\s+)?type\s+(\w+)\s*=", re.MULTILINE),
        "arrow": re.compile(r"(?:^\s*(?:export\s+)?const\s+(\w+)\s*(?::\s*\S+)?\s*=\s*(?:async\s*)?\([^)]*\)\s*(?::\s*\S+)?\s*=>)", re.MULTILINE),
        "import": re.compile(r"^\s*import\s+.*?from\s+['\"]([^'\"]+)['\"]", re.MULTILINE),
    },
    "Go": {
        "function": re.compile(r"^\s*func\s+(?:\([^)]*\)\s+)?(\w+)", re.MULTILINE),
        "struct": re.compile(r"^\s*type\s+(\w+)\s+struct", re.MULTILINE),
        "interface": re.compile(r"^\s*type\s+(\w+)\s+interface", re.MULTILINE),
        "import": re.compile(r"^\s*\"([^\"]+)\"", re.MULTILINE),
    },
    "Rust": {
        "struct": re.compile(r"^\s*(?:pub\s+)?struct\s+(\w+)", re.MULTILINE),
        "function": re.compile(r"^\s*(?:pub\s+)?fn\s+(\w+)", re.MULTILINE),
        "enum": re.compile(r"^\s*(?:pub\s+)?enum\s+(\w+)", re.MULTILINE),
        "trait": re.compile(r"^\s*(?:pub\s+)?trait\s+(\w+)", re.MULTILINE),
        "impl": re.compile(r"^\s*impl\s+(\w+)", re.MULTILINE),
        "import": re.compile(r"^\s*use\s+(\S+)", re.MULTILINE),
    },
    "Java": {
        "class": re.compile(r"^\s*(?:public\s+|private\s+|protected\s+)?(?:abstract\s+|final\s+)?class\s+(\w+)", re.MULTILINE),
        "interface": re.compile(r"^\s*(?:public\s+|private\s+)?interface\s+(\w+)", re.MULTILINE),
        "method": re.compile(r"^\s*(?:public\s+|private\s+|protected\s+)?(?:static\s+)?(?:final\s+)?(?:\w+(?:<[^>]+>)?\s+)(\w+)\s*\([^)]*\)", re.MULTILINE),
        "import": re.compile(r"^\s*import\s+(\S+)", re.MULTILINE),
    },
    "C#": {
        "class": re.compile(r"^\s*(?:public\s+|private\s+|protected\s+|internal\s+)?(?:static\s+|abstract\s+|sealed\s+)?class\s+(\w+)", re.MULTILINE),
        "interface": re.compile(r"^\s*(?:public\s+|private\s+)?interface\s+(\w+)", re.MULTILINE),
        "method": re.compile(r"^\s*(?:public\s+|private\s+|protected\s+|internal\s+)?(?:static\s+)?(?:async\s+)?(?:\w+(?:<[^>]+>)?\s+)(\w+)\s*\([^)]*\)", re.MULTILINE),
        "import": re.compile(r"^\s*using\s+(\S+)", re.MULTILINE),
    },
}

FILE_EXT_TO_LANG = {
    ".py": "Python", ".pyi": "Python",
    ".js": "JavaScript", ".mjs": "JavaScript", ".cjs": "JavaScript",
    ".ts": "TypeScript", ".tsx": "TypeScript", ".jsx": "JavaScript",
    ".go": "Go", ".rs": "Rust", ".java": "Java", ".kt": "Kotlin",
    ".cs": "C#", ".rb": "Ruby", ".php": "PHP", ".swift": "Swift",
    ".c": "C", ".cpp": "C++", ".h": "C/C++ Header", ".hpp": "C++ Header",
    ".scala": "Scala", ".r": "R", ".sql": "SQL",
    ".sh": "Shell", ".bash": "Shell", ".zsh": "Shell",
    ".ps1": "PowerShell", ".psm1": "PowerShell",
    ".html": "HTML", ".css": "CSS", ".scss": "SCSS", ".less": "Less",
    ".vue": "Vue", ".svelte": "Svelte",
    ".json": "JSON", ".yaml": "YAML", ".yml": "YAML", ".xml": "XML",
    ".toml": "TOML", ".md": "Markdown", ".mdx": "MDX",
    ".tf": "Terraform", ".proto": "Protobuf", ".graphql": "GraphQL",
}

# Files worth tracking (source code, config, docs - skip binaries & generated)
TRACKABLE_EXTENSIONS = set(FILE_EXT_TO_LANG.keys()) | {
    ".env.example", ".editorconfig", ".gitignore", ".dockerignore",
    "Dockerfile", "Makefile", "LICENSE",
}

SKIP_FILE_NAMES = {
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "Cargo.lock",
    "go.sum", "Gemfile.lock", "poetry.lock", "Pipfile.lock",
    ".eslintcache", ".prettierignore",
}


def _hash_file(file_path: Path) -> str:
    """Compute SHA256 hash of a file's content for change detection."""
    try:
        return hashlib.sha256(file_path.read_bytes()).hexdigest()
    except (OSError, PermissionError):
        return ""

def _detect_lang(file_path: Path) -> str:
    """Detect programming language from file extension."""
    ext = file_path.suffix.lower()
    if ext:
        return FILE_EXT_TO_LANG.get(ext, "")
    # Special files without extension
    name = file_path.name
    if name == "Dockerfile":
        return "Dockerfile"
    if name == "Makefile":
        return "Makefile"
    return ""


def _extract_symbols(file_path: Path, language: str) -> tuple[list[dict], list[str]]:
    """
    Extract code symbols (classes, functions, methods, interfaces, type aliases, etc.)
    and import/dependency references from a source file.
    Returns (symbols_list, imports_list) - each symbol has {name, kind, line}.
    Works for 8+ languages via regex (no AST dependency).
    """
    patterns = SYMBOL_PATTERNS.get(language)
    if not patterns:
        return [], []

    try:
        text = file_path.read_text(errors="ignore")
    except (OSError, PermissionError):
        return [], []

    lines = text.splitlines()
    symbols = []

    for kind, regex in patterns.items():
        if kind == "import":
            continue  # handled separately
        for match in regex.finditer(text):
            # Some patterns have multiple groups; take the first non-None
            name = next((g for g in match.groups() if g is not None), None)
            if not name:
                continue
            # Find line number
            line_no = text[:match.start()].count("\n") + 1
            symbols.append({
                "name": name,
                "kind": kind,
                "line": line_no,
            })

    # Extract imports
    import_regex = patterns.get("import")
    imports = []
    if import_regex:
        for match in import_regex.finditer(text):
            imp = next((g for g in match.groups() if g is not None), None)
            if imp and imp not in imports:
                imports.append(imp)

    return symbols, imports


def _generate_file_description(file_path: Path, language: str, symbols: list[dict]) -> str:
    """
    Generate a human-readable, agent-friendly description of what a file does,
    based on its path, language, and extracted symbols.
    This is a heuristic description - the agent can refine it via memory_update.
    """
    name = file_path.name
    parent = file_path.parent.name if file_path.parent.name else "root"

    parts = [f"File: `{name}` in `{parent}/`"]
    if language:
        parts.append(f"Language: {language}")

    if symbols:
        classes = [s["name"] for s in symbols if s["kind"] == "class"]
        funcs = [s["name"] for s in symbols if s["kind"] in ("function", "async_function", "method")]
        ifaces = [s["name"] for s in symbols if s["kind"] == "interface"]
        types = [s["name"] for s in symbols if s["kind"] in ("type", "struct", "enum", "trait")]
        consts = [s["name"] for s in symbols if s["kind"] == "arrow"]

        if classes:
            parts.append(f"Defines class(es): {', '.join(classes[:10])}")
        if funcs:
            parts.append(f"Defines function(s)/method(s): {', '.join(funcs[:15])}")
        if ifaces:
            parts.append(f"Declares interface(s): {', '.join(ifaces[:8])}")
        if types:
            parts.append(f"Declares type(s): {', '.join(types[:8])}")
        if consts:
            parts.append(f"Arrow/constant(s): {', '.join(consts[:8])}")
    else:
        parts.append("No top-level code symbols detected (may be config, data, or generated file).")

    # Heuristic classification based on path/name
    name_lower = name.lower()
    if "test" in name_lower or "spec" in name_lower:
        parts.append("This appears to be a test file.")
    elif "config" in name_lower or "settings" in name_lower:
        parts.append("This appears to be a configuration file.")
    elif "schema" in name_lower or "model" in name_lower:
        parts.append("This appears to define data models or schemas.")
    elif "util" in name_lower or "helper" in name_lower:
        parts.append("This appears to be a utility/helper module.")
    elif "router" in name_lower or "controller" in name_lower or "handler" in name_lower:
        parts.append("This appears to be a route/controller/handler module.")
    elif "middleware" in name_lower:
        parts.append("This appears to be a middleware module.")
    elif "service" in name_lower:
        parts.append("This appears to be a service layer module.")
    elif "repository" in name_lower or "dao" in name_lower:
        parts.append("This appears to be a data access layer module.")
    elif "dto" in name_lower or "types" in name_lower:
        parts.append("This appears to define data transfer objects or type definitions.")
    elif "index" in name_lower:
        parts.append("This appears to be a barrel/index re-export file.")
    elif name == "Dockerfile":
        parts.append("Container image build instructions.")
    elif name == "Makefile":
        parts.append("Build automation targets.")

    return " | ".join(parts)


# ===================================================================
# FILE STRUCTURE TOOLS
# ===================================================================

@mcp.tool()
def memory_update_file_structure(
    project_path: str,
    project_name: str = "",
    file_pattern: str = "",
    force_rescan_all: bool = False,
    max_files: int = 200,
) -> str:
    """
    Scan the project's file tree, compute SHA256 hashes of all trackable source files,
    detect programming languages, extract code symbols (classes, functions, interfaces,
    imports), generate human-readable descriptions of each file's purpose, and store
    everything in the file_structure database table.

    This tool performs CHANGE DETECTION: it compares current file hashes against
    previously stored hashes. Only new, modified, or deleted files are updated.
    Use force_rescan_all=true to re-analyze every file regardless of hash.

    After running this tool, use memory_list_files to browse tracked files,
    and memory_get_file_info to inspect a specific file's stored metadata.

    This is the HOOK for file changes - call it after git pull, branch switch,
    or any code modification to keep the agent's file-level knowledge current.

    Args:
        project_path:    Absolute path to the project root directory to scan.
        project_name:    Project identifier in MemoryStar (auto-detected from
                         directory name if empty).
        file_pattern:    Optional glob to restrict scanning to matching files,
                         e.g. "src/**/*.py" or "*.ts". Empty = scan all trackable files.
        force_rescan_all: If true, re-hash and re-analyze every file even if the
                          stored hash matches (default: false = incremental).
        max_files:       Safety cap on number of files scanned per call (default 200).
                         Set higher for large projects, lower for quick updates.

    Returns:
        JSON with change summary: {added, modified, deleted, unchanged, total_scanned,
        files_skipped, project, language_breakdown, memory_ids_of_saved_summaries}
    """
    if not config.enable_file_structure:
        return _disabled("file_structure")
    root = Path(project_path).resolve()
    if not root.is_dir():
        return json.dumps({"error": f"Not a directory: {project_path}"}, ensure_ascii=False)

    pname = project_name or root.name

    # Walk project collecting trackable files
    gitignore_pats = _load_gitignore(root)
    files_to_scan: list[Path] = []
    skipped = 0

    for entry in root.rglob("*"):
        if not entry.is_file():
            continue
        # Skip noise
        if any(p in entry.parts for p in SKIP_DIRS):
            skipped += 1
            continue
        if entry.name in SKIP_FILE_NAMES:
            skipped += 1
            continue
        if entry.suffix.lower() not in TRACKABLE_EXTENSIONS and entry.name not in ("Dockerfile", "Makefile"):
            continue
        # Gitignore check
        try:
            rel = str(entry.relative_to(root))
        except ValueError:
            continue
        if gitignore_pats and _is_ignored(rel, gitignore_pats, False):
            continue
        # File pattern filter
        if file_pattern:
            from fnmatch import fnmatch
            if not fnmatch(rel, file_pattern):
                continue
        files_to_scan.append(entry)
        if len(files_to_scan) >= max_files:
            break

    # Hash & compare
    current_hashes: dict[str, str] = {}
    for fp in files_to_scan:
        try:
            rel = str(fp.relative_to(root))
        except ValueError:
            continue
        h = _hash_file(fp)
        if h:
            current_hashes[rel] = h

    changes = db.get_changed_files(pname, current_hashes)
    files_to_process = []
    if force_rescan_all:
        files_to_process = list(current_hashes.keys())
    else:
        files_to_process = changes["added"] + changes["modified"]

    # Process new/modified files
    processed = 0
    lang_counts: dict[str, int] = {}
    symbol_total = 0
    file_ids: list[str] = []

    for rel_path in files_to_process:
        fp = root / rel_path
        if not fp.is_file():
            continue
        lang = _detect_lang(fp)
        symbols, imports = _extract_symbols(fp, lang)
        desc = _generate_file_description(fp, lang, symbols)
        size = fp.stat().st_size if fp.exists() else 0
        h = current_hashes.get(rel_path, "")

        row = db.upsert_file(
            project=pname,
            file_path=rel_path,
            file_hash=h,
            language=lang,
            description=desc,
            symbols=symbols,
            imports=imports,
            size_bytes=size,
        )
        file_ids.append(row["id"])
        processed += 1
        symbol_total += len(symbols)
        if lang:
            lang_counts[lang] = lang_counts.get(lang, 0) + 1

    # Delete removed files from tracking
    for rel_path in changes["deleted"]:
        db.delete_file(pname, rel_path)

    # Save change summary as a memory entry for agent context
    summary_lines = [
        f"## File Structure Update - {pname}",
        f"**Scanned at:** {_now_iso()}",
        f"**Total files tracked:** {len(current_hashes)}",
        f"**Files processed this run:** {processed}",
        f"",
        f"| Category | Count |",
        f"|----------|-------|",
        f"| Added    | {len(changes['added'])} |",
        f"| Modified | {len(changes['modified'])} |",
        f"| Deleted  | {len(changes['deleted'])} |",
        f"| Unchanged| {changes['unchanged']} |",
        f"| Skipped  | {skipped} |",
    ]
    if lang_counts:
        summary_lines.append("")
        summary_lines.append("### Language Breakdown")
        for lang, cnt in sorted(lang_counts.items(), key=lambda x: -x[1]):
            summary_lines.append(f"- **{lang}**: {cnt} files")
    if symbol_total:
        summary_lines.append(f"\n**Total code symbols extracted:** {symbol_total}")

    summary_id = None
    if processed > 0 or changes["deleted"]:
        result = db.save(
            key="file-structure-update",
            content="\n".join(summary_lines),
            project=pname,
            scope="file-structure",
            tags="auto-generated file-structure change-detection",
            metadata={
                "type": "file-structure-update",
                "source": "memory_update_file_structure",
                "added": len(changes["added"]),
                "modified": len(changes["modified"]),
                "deleted": len(changes["deleted"]),
                "unchanged": changes["unchanged"],
            },
        )
        summary_id = result["id"]

    logger.info(
        "File structure for '%s': +%d ~%d -%d =%d (skipped %d, %d symbols)",
        pname,
        len(changes["added"]), len(changes["modified"]), len(changes["deleted"]),
        changes["unchanged"], skipped, symbol_total,
    )

    return json.dumps(
        {
            "status": "updated",
            "project": pname,
            "total_tracked": len(current_hashes),
            "added": len(changes["added"]),
            "modified": len(changes["modified"]),
            "deleted": len(changes["deleted"]),
            "unchanged": changes["unchanged"],
            "files_scanned_this_run": processed,
            "files_skipped": skipped,
            "symbols_extracted": symbol_total,
            "language_breakdown": lang_counts,
            "summary_memory_id": summary_id,
            "updated_file_ids": file_ids[:50],  # first 50 IDs for reference
        },
        ensure_ascii=False,
        indent=2,
    )


@mcp.tool()
def memory_get_file_info(
    project_path: str,
    file_path: str,
    project_name: str = "",
) -> str:
    """
    Retrieve the stored metadata for a single tracked file from the file_structure
    database. Returns the file's SHA256 hash (for change verification), detected
    programming language, AI-generated description of what the file does, extracted
    code symbols (classes, functions, interfaces, etc.), and its import dependencies.

    Use this when the agent needs to understand a specific file's purpose and
    structure without reading the file from disk every time. The data was stored
    by a previous call to memory_update_file_structure.

    Args:
        project_path: Absolute path to the project root (used to detect project name).
        file_path:    Relative path to the file from the project root,
                      e.g. "src/auth/login.ts" or "server.py".
        project_name: Project name in MemoryStar (auto-detected from directory
                      name if empty).

    Returns:
        JSON with the file's stored metadata including: id, file_path, file_hash,
        language, description (human-readable summary of what this file does),
        symbols (array of {name, kind, line}), imports (array of module names),
        size_bytes, last_scanned timestamp.
    """
    if not config.enable_file_structure:
        return _disabled("file_structure")
    root = Path(project_path).resolve()
    pname = project_name or root.name

    info = db.get_file_info(pname, file_path)
    if info is None:
        return json.dumps({
            "error": f"File not found in tracking database: {file_path}",
            "hint": "Run memory_update_file_structure first to scan and track files.",
        }, ensure_ascii=False)

    return json.dumps(info, ensure_ascii=False, indent=2)


@mcp.tool()
def memory_list_files(
    project_path: str,
    project_name: str = "",
    language: str = "",
    search: str = "",
    limit: int = 100,
) -> str:
    """
    List all files currently tracked in the file_structure database for a project.
    Supports filtering by programming language and full-text search across file paths
    and descriptions.

    Use this to get an overview of what files the system knows about, find files
    by language, or search for files whose description/path matches a keyword.

    Args:
        project_path: Absolute path to the project root (used to detect project name).
        project_name: Project name in MemoryStar (auto-detected from directory
                      name if empty).
        language:     Optional filter by programming language, e.g. "Python",
                      "TypeScript", "Go". Case-sensitive exact match.
        search:       Optional FTS5 full-text search across file paths and
                      descriptions, e.g. "authentication" or "database model".
        limit:        Maximum number of files to return (default 100).

    Returns:
        JSON with {files: [...], total: N, project: "..."} where each file entry
        contains id, file_path, language, description (summary), size_bytes,
        last_scanned timestamp, and symbol_count (number of code symbols extracted).
    """
    if not config.enable_file_structure:
        return _disabled("file_structure")
    root = Path(project_path).resolve()
    pname = project_name or root.name

    files = db.list_files(pname, language=language or None, search=search or None, limit=limit)

    # Add symbol count for convenience
    for f in files:
        f["symbol_count"] = len(f.get("symbols", []))

    return json.dumps(
        {"files": files, "total": len(files), "project": pname},
        ensure_ascii=False,
        indent=2,
    )


# ===================================================================
# ORCHESTRATION - full project sync in one call
# ===================================================================

@mcp.tool()
def memory_sync_project(
    project_path: str,
    project_name: str = "",
    full_scan: bool = False,
    max_depth: int = 4,
    max_files: int = 200,
    git_max_entries: int = 30,
    git_since: str = "",
) -> str:
    """
    ORCHESTRATION TOOL - Run a complete project synchronization in a single call.
    This is the recommended entry point when the agent first starts working on
    a project, or after any significant batch of changes (pull, merge, refactor).

    Executes the following pipeline sequentially:
      1. memory_scan_project  - detect languages, frameworks, directory tree
      2. memory_update_file_structure - hash files, extract symbols, store per-file descriptions
      3. memory_git_history   - pull recent git commit log (if .git exists)

    All results are linked via the knowledge graph for fast cross-referencing.

    Args:
        project_path:    Absolute path to the project root directory.
        project_name:    Project identifier in MemoryStar (auto-detected from
                         directory name if empty).
        full_scan:       If true, force re-scan of all files regardless of hash
                         (like force_rescan_all on file structure). Default false
                         = incremental change detection.
        max_depth:       Maximum directory tree depth for scan_project (default 4).
        max_files:       Maximum files to hash/analyze per run (default 200).
        git_max_entries: Number of recent git commits to pull (default 30).
        git_since:       Optional date filter for git log, e.g. "1 week ago".

    Returns:
        JSON with combined results from all three steps: scan_summary,
        file_structure_summary, git_summary, and a list of saved memory_ids
        that can be used with memory_load or memory_search.
    """
    if not config.enable_sync:
        return _disabled("sync")
    root = Path(project_path).resolve()
    if not root.is_dir():
        return json.dumps({"error": f"Not a directory: {project_path}"}, ensure_ascii=False)

    pname = project_name or root.name
    results = {"project": pname, "steps": {}}

    # Step 1: Scan project structure (languages, frameworks, tree)
    logger.info("SYNC [%s] Step 1/3: scanning project structure...", pname)
    scan_raw = memory_scan_project(str(root), pname, max_depth)
    scan_result = json.loads(scan_raw) if isinstance(scan_raw, str) else scan_raw
    results["steps"]["scan_project"] = {
        "status": scan_result.get("status", "ok"),
        "files": scan_result.get("files", 0),
        "languages": scan_result.get("languages", {}),
        "frameworks": scan_result.get("frameworks_tools", []),
        "memory_ids": scan_result.get("memory_ids", []),
    }

    # Step 2: Update file structure (hashes, symbols, per-file descriptions)
    logger.info("SYNC [%s] Step 2/3: updating file structure...", pname)
    fs_raw = memory_update_file_structure(
        str(root), pname,
        force_rescan_all=full_scan,
        max_files=max_files,
    )
    fs_result = json.loads(fs_raw) if isinstance(fs_raw, str) else fs_raw
    results["steps"]["file_structure"] = fs_result

    # Step 3: Git history + current branch awareness
    git_result = {}
    if (root / ".git").is_dir():
        logger.info("SYNC [%s] Step 3/3: pulling git history...", pname)
        git_raw = memory_git_history(str(root), pname, git_max_entries, git_since)
        git_result = json.loads(git_raw) if isinstance(git_raw, str) else git_raw
        try:
            results["steps"]["git_branch"] = _branch_status_impl(str(root), pname)
        except Exception as e:
            results["steps"]["git_branch"] = {"status": "error", "reason": str(e)}
    else:
        git_result = {"status": "skipped", "reason": "No .git directory found"}
    results["steps"]["git_history"] = git_result

    # Collect all memory IDs
    all_ids = []
    for step in results["steps"].values():
        ids = step.get("memory_ids", [])
        if ids:
            all_ids.extend(ids)
        sid = step.get("summary_memory_id")
        if sid:
            all_ids.append(sid)

    results["total_memories_saved"] = len(all_ids)
    results["memory_ids"] = all_ids

    logger.info("SYNC [%s] complete: %d memories saved across 3 steps.", pname, len(all_ids))
    return json.dumps(results, ensure_ascii=False, indent=2)


# ===================================================================
# QUICK CHANGE DETECTION - hook for agent response cycles
# ===================================================================

def _quick_scan_fs(root: Path, gitignore_pats: list, max_files: int = 500) -> tuple[dict[str, str], set[str]]:
    """
    Fast scan: only collect file paths + SHA256 hashes. No symbol extraction.
    Returns (file_hashes_dict, all_directories_set).
    """
    file_hashes: dict[str, str] = {}
    all_dirs: set[str] = set()

    for entry in root.rglob("*"):
        if entry.is_dir():
            if any(p in entry.parts for p in SKIP_DIRS):
                continue
            try:
                rel = str(entry.relative_to(root))
                all_dirs.add(rel)
            except ValueError:
                pass
            continue

        if any(p in entry.parts for p in SKIP_DIRS):
            continue
        if entry.name in SKIP_FILE_NAMES:
            continue
        if entry.suffix.lower() not in TRACKABLE_EXTENSIONS and entry.name not in ("Dockerfile", "Makefile"):
            continue

        try:
            rel = str(entry.relative_to(root))
        except ValueError:
            continue
        if gitignore_pats and _is_ignored(rel, gitignore_pats, False):
            continue

        h = _hash_file(entry)
        if h:
            file_hashes[rel] = h
        if len(file_hashes) >= max_files:
            break

    return file_hashes, all_dirs


@mcp.tool()
def memory_check_for_changes(
    project_path: str,
    project_name: str = "",
    max_files: int = 500,
) -> str:
    """
    HOOK for change detection - call this after every agent response cycle,
    after git pull, branch switch, or any file modification done by the agent
    or by external tools (formatters, linters, code generators).

    This is a LIGHTWEIGHT pre-check: it only computes SHA256 hashes of all
    trackable files and compares them against the stored database. It does NOT
    extract symbols or generate descriptions - use memory_update_file_structure
    for that after changes are confirmed.

    It also detects NEW and DELETED directories, so the agent is aware of
    structural reorganizations.

    The agent SHOULD call this tool:
      - At the START of a task (to see what changed since last session)
      - After making edits (to confirm what was modified)
      - After running generators/scaffolding (to detect new files)
      - On a timer/poll if running autonomously

    Args:
        project_path: Absolute path to the project root.
        project_name: Project identifier (auto-detected from directory name if empty).
        max_files:    Maximum files to hash (default 500). Set higher for large projects.

    Returns:
        JSON with {project, changes: {added: [...], modified: [...], deleted: [...]},
        new_dirs: [...], deleted_dirs: [...], total_tracked, total_dirs,
        has_changes: bool (true if anything changed)}
    """
    if not config.enable_file_structure:
        return _disabled("file_structure")
    root = Path(project_path).resolve()
    if not root.is_dir():
        return json.dumps({"error": f"Not a directory: {project_path}"}, ensure_ascii=False)

    pname = project_name or root.name
    gitignore_pats = _load_gitignore(root)

    # Quick scan current state
    current_hashes, current_dirs = _quick_scan_fs(root, gitignore_pats, max_files)

    # Compare file hashes
    file_changes = db.get_changed_files(pname, current_hashes)

    # Compare directories: get previously stored dirs from file_structure paths
    # (we derive directories from stored file paths)
    stored_rows = db.sqlite.execute(
        "SELECT DISTINCT file_path FROM file_structure WHERE project=?",
        (pname,),
    ).fetchall()
    stored_dirs: set[str] = set()
    for r in stored_rows:
        parent = str(Path(r["file_path"]).parent)
        if parent and parent != ".":
            stored_dirs.add(parent)
            # Also add ancestor dirs
            parts = Path(parent).parts
            for i in range(1, len(parts)):
                stored_dirs.add(str(Path(*parts[:i])))

    new_dirs = sorted(current_dirs - stored_dirs)
    deleted_dirs = sorted(stored_dirs - current_dirs)

    has_changes = bool(
        file_changes["added"] or file_changes["modified"] or
        file_changes["deleted"] or new_dirs or deleted_dirs
    )

    # If changes detected, save a lightweight summary note
    summary_id = None
    if has_changes:
        lines = [
            f"## Change Detection - {pname}",
            f"**Checked at:** {_now_iso()}",
            f"**Total files tracked:** {len(current_hashes)}",
            f"**Total directories:** {len(current_dirs)}",
            f"",
            f"| Change Type | Count |",
            f"|-------------|-------|",
            f"| Files Added    | {len(file_changes['added'])} |",
            f"| Files Modified | {len(file_changes['modified'])} |",
            f"| Files Deleted  | {len(file_changes['deleted'])} |",
            f"| Files Unchanged| {file_changes['unchanged']} |",
        ]
        if new_dirs:
            lines.append(f"\n**New directories ({len(new_dirs)}):**")
            for d in new_dirs[:20]:
                lines.append(f"- `{d}/`")
        if deleted_dirs:
            lines.append(f"\n**Deleted directories ({len(deleted_dirs)}):**")
            for d in deleted_dirs[:20]:
                lines.append(f"- `{d}/` (may have been removed)")

        result = db.save(
            key="change-detection",
            content="\n".join(lines),
            project=pname,
            scope="file-structure",
            tags="auto-generated change-detection hook",
            metadata={
                "type": "change-detection",
                "source": "memory_check_for_changes",
                "files_added": len(file_changes["added"]),
                "files_modified": len(file_changes["modified"]),
                "files_deleted": len(file_changes["deleted"]),
                "new_dirs": len(new_dirs),
                "deleted_dirs": len(deleted_dirs),
            },
        )
        summary_id = result["id"]

    logger.info(
        "Change check [%s]: +%d ~%d -%d =%d | dirs +%d -%d | changed=%s",
        pname,
        len(file_changes["added"]), len(file_changes["modified"]),
        len(file_changes["deleted"]), file_changes["unchanged"],
        len(new_dirs), len(deleted_dirs),
        has_changes,
    )

    return json.dumps(
        {
            "project": pname,
            "total_tracked": len(current_hashes),
            "total_dirs": len(current_dirs),
            "has_changes": has_changes,
            "changes": {
                "added": file_changes["added"][:30],
                "modified": file_changes["modified"][:30],
                "deleted": file_changes["deleted"][:30],
            },
            "counts": {
                "added": len(file_changes["added"]),
                "modified": len(file_changes["modified"]),
                "deleted": len(file_changes["deleted"]),
                "unchanged": file_changes["unchanged"],
            },
            "new_dirs": new_dirs[:20],
            "deleted_dirs": deleted_dirs[:20],
            "summary_memory_id": summary_id,
        },
        ensure_ascii=False,
        indent=2,
    )


@mcp.tool()
def memory_process_changes(
    project_path: str,
    project_name: str = "",
    max_files: int = 200,
) -> str:
    """
    FULL CHANGE PROCESSING HOOK - call this when memory_check_for_changes
    reports has_changes=true. This performs the complete update cycle:

    1. Re-hashes all changed (added/modified) files
    2. Extracts code symbols (classes, functions, interfaces, imports)
    3. Generates updated per-file descriptions
    4. Removes deleted files from tracking
    5. Saves a detailed change summary memory

    Think of this as the "commit" step after "diff" (memory_check_for_changes).
    Together they form the full change-detection cycle.

    The agent workflow is:
      memory_check_for_changes  →  "what changed?"
      memory_process_changes    →  "update the knowledge base with those changes"

    Args:
        project_path: Absolute path to the project root.
        project_name: Project identifier (auto-detected from directory name if empty).
        max_files:    Maximum files to process in this call (default 200).

    Returns:
        JSON with processing summary: files_added, files_modified, files_deleted,
        symbols_extracted, language_breakdown, memory_ids.
    """
    if not config.enable_file_structure:
        return _disabled("file_structure")
    root = Path(project_path).resolve()
    if not root.is_dir():
        return json.dumps({"error": f"Not a directory: {project_path}"}, ensure_ascii=False)

    pname = project_name or root.name
    payload = _run_process_changes(str(root), pname, max_files)
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _process_file_at_path(
    root: Path, pname: str, rel_path: str, file_hash: str = ""
) -> Optional[dict]:
    """Hash, extract symbols, and upsert a single file. Returns stats or None."""
    fp = root / rel_path
    if not fp.is_file():
        return None
    h = file_hash or _hash_file(fp)
    lang = _detect_lang(fp)
    symbols, imports = _extract_symbols(fp, lang)
    desc = _generate_file_description(fp, lang, symbols)
    size = fp.stat().st_size if fp.exists() else 0
    row = db.upsert_file(
        project=pname,
        file_path=rel_path,
        file_hash=h,
        language=lang,
        description=desc,
        symbols=symbols,
        imports=imports,
        size_bytes=size,
    )
    return {"row": row, "lang": lang, "symbols": len(symbols)}


def _run_process_changes(
    project_path: str,
    project_name: str = "",
    max_files: int = 200,
) -> dict:
    """Sync change-processing core — shared by MCP tool, watcher, and webhooks."""
    db.ensure_connected()
    root = Path(project_path).resolve()
    pname = project_name or root.name
    gitignore_pats = _load_gitignore(root)

    current_hashes, _ = _quick_scan_fs(root, gitignore_pats, max_files)
    changes = db.get_changed_files(pname, current_hashes)

    files_to_process = changes["added"] + changes["modified"]
    if not files_to_process and not changes["deleted"]:
        return {"status": "no_changes", "project": pname, "message": "Nothing to process."}

    processed = 0
    symbol_total = 0
    lang_counts: dict[str, int] = {}
    file_ids: list[str] = []

    for rel_path in files_to_process:
        info = _process_file_at_path(
            root, pname, rel_path, current_hashes.get(rel_path, "")
        )
        if not info:
            continue
        file_ids.append(info["row"]["id"])
        processed += 1
        symbol_total += info["symbols"]
        lang = info["lang"]
        if lang:
            lang_counts[lang] = lang_counts.get(lang, 0) + 1

    for rel_path in changes["deleted"]:
        db.delete_file(pname, rel_path)

    summary_lines = [
        f"## Processed Changes - {pname}",
        f"**Processed at:** {_now_iso()}",
        f"**Files processed:** {processed}",
        f"**Symbols extracted:** {symbol_total}",
        "",
        "| Type | Count |",
        "|------|-------|",
        f"| Added    | {len(changes['added'])} |",
        f"| Modified | {len(changes['modified'])} |",
        f"| Deleted  | {len(changes['deleted'])} |",
    ]
    if lang_counts:
        summary_lines.append("\n### Language Breakdown")
        for lang, cnt in sorted(lang_counts.items(), key=lambda x: -x[1]):
            summary_lines.append(f"- **{lang}**: {cnt} files")

    result = db.save(
        key="processed-changes",
        content="\n".join(summary_lines),
        project=pname,
        scope="file-structure",
        tags="auto-generated change-processing hook",
        metadata={
            "type": "process-changes",
            "source": "memory_process_changes",
            "added": len(changes["added"]),
            "modified": len(changes["modified"]),
            "deleted": len(changes["deleted"]),
            "symbols": symbol_total,
        },
    )

    logger.info(
        "Processed changes [%s]: +%d ~%d -%d → %d symbols",
        pname,
        len(changes["added"]),
        len(changes["modified"]),
        len(changes["deleted"]),
        symbol_total,
    )

    return {
        "status": "processed",
        "project": pname,
        "files_added": len(changes["added"]),
        "files_modified": len(changes["modified"]),
        "files_deleted": len(changes["deleted"]),
        "files_processed": processed,
        "symbols_extracted": symbol_total,
        "language_breakdown": lang_counts,
        "summary_memory_id": result["id"],
        "updated_file_ids": file_ids[:50],
    }


# ===================================================================
# BACKGROUND FILE WATCHER (via webhook server)
# ===================================================================

# Last known modification timestamps for polling-based change detection
_watcher_last_state: dict = {}  # project_name -> {file_path: mtime}


def _poll_project_changes(root: Path, pname: str) -> dict:
    """
    Poll a project directory for file changes using mtime comparison.
    Returns {added, modified, deleted} like get_changed_files but cheaper than hashing.
    Used by background watcher for near-real-time detection.
    """
    global _watcher_last_state
    prev = _watcher_last_state.get(pname, {})
    current = {}
    gitignore_pats = _load_gitignore(root)

    for entry in root.rglob("*"):
        if not entry.is_file():
            continue
        if any(p in entry.parts for p in SKIP_DIRS):
            continue
        if entry.suffix.lower() not in TRACKABLE_EXTENSIONS and entry.name not in ("Dockerfile", "Makefile"):
            continue
        try:
            rel = str(entry.relative_to(root))
        except ValueError:
            continue
        if gitignore_pats and _is_ignored(rel, gitignore_pats, False):
            continue
        current[rel] = entry.stat().st_mtime

    added = [p for p in current if p not in prev]
    modified = [p for p in current if p in prev and current[p] != prev[p]]
    deleted = [p for p in prev if p not in current]

    _watcher_last_state[pname] = current
    return {"added": added, "modified": modified, "deleted": deleted}


async def background_file_watcher(root: Path, pname: str, poll_interval: float = 30.0):
    """
    Background coroutine: polls project for file changes every poll_interval seconds.
    When changes are detected, runs hash+symbol extraction automatically.
    Requires MEMORYSTAR_ENABLE_WATCHER=1 and MEMORYSTAR_WEBHOOK_ENABLED=1.
    """
    import asyncio as aio

    logger.info("Background watcher started for '%s' (interval: %.0fs)", pname, poll_interval)
    while True:
        try:
            await aio.sleep(poll_interval)
            changes = _poll_project_changes(root, pname)
            total = len(changes["added"]) + len(changes["modified"]) + len(changes["deleted"])
            if total > 0:
                logger.info(
                    "Watcher [%s]: %d changes (+%d ~%d -%d) -> processing...",
                    pname,
                    total,
                    len(changes["added"]),
                    len(changes["modified"]),
                    len(changes["deleted"]),
                )
                db.ensure_connected()
                current_hashes, _ = _quick_scan_fs(root, _load_gitignore(root), 500)
                for rel in changes["added"] + changes["modified"]:
                    _process_file_at_path(
                        root, pname, rel, current_hashes.get(rel, "")
                    )
                for rel in changes["deleted"]:
                    db.delete_file(pname, rel)
                logger.info("Watcher [%s]: auto-processed %d files.", pname, total)
        except aio.CancelledError:
            logger.info("Background watcher for '%s' stopped.", pname)
            break
        except Exception as e:
            logger.error("Watcher [%s] error: %s", pname, e)


async def _start_watcher_on_loop(root: Path, pname: str, interval: float):
    """Start (or restart) a watcher coroutine on the HTTP event loop."""
    if pname in _watcher_tasks:
        old = _watcher_tasks[pname]
        old.cancel()
        try:
            await old
        except asyncio.CancelledError:
            pass
        logger.info("Stopped previous watcher for '%s'.", pname)

    task = asyncio.get_event_loop().create_task(
        background_file_watcher(root, pname, interval)
    )
    _watcher_tasks[pname] = task
    logger.info("Background watcher started for '%s' (poll every %.0fs).", pname, interval)


async def _debounced_process_project(project_path: str):
    """Debounce rapid file edits (Cursor hooks) into a single process cycle."""
    import asyncio as aio

    key = str(Path(project_path).resolve())
    await aio.sleep(config.webhook_debounce_seconds)
    pending = _pending_file_changes.pop(key, set())
    _debounce_tasks.pop(key, None)

    loop = aio.get_event_loop()
    result = await loop.run_in_executor(
        None, lambda: _run_process_changes(project_path)
    )
    logger.info(
        "Debounced process [%s]: %s (%d files queued)",
        Path(project_path).name,
        result.get("status"),
        len(pending),
    )
    return result


def _queue_debounced_process(project_path: str, file_path: str = ""):
    """Queue a debounced change-processing run on the HTTP loop."""
    root = Path(project_path).resolve()
    key = str(root)
    if file_path:
        try:
            rel = str(Path(file_path).resolve().relative_to(root))
            _pending_file_changes.setdefault(key, set()).add(rel)
        except ValueError:
            pass

    async def _kick():
        import asyncio as aio

        existing = _debounce_tasks.get(key)
        if existing and not existing.done():
            existing.cancel()
            try:
                await existing
            except aio.CancelledError:
                pass
        _debounce_tasks[key] = aio.get_event_loop().create_task(
            _debounced_process_project(str(root))
        )

    _schedule_on_http_loop(_kick())


async def _auto_bootstrap():
    """Auto-sync and auto-watch the configured project on MCP startup."""
    root = _resolve_project_root()
    if root is None:
        logger.info(
            "Auto-bootstrap skipped — set MEMORYSTAR_PROJECT_PATH to enable auto-sync/watch."
        )
        return

    pname = root.name
    logger.info("Auto-bootstrap for project '%s' at %s", pname, root)

    # Record the current git branch up front so the agent is branch-aware from
    # the first message (and any switch since last run is logged).
    if config.enable_git and (root / ".git").is_dir():
        try:
            status = _branch_status_impl(str(root), pname)
            if status.get("status") == "ok":
                logger.info(
                    "Branch awareness: '%s' on '%s' (%d open tasks)%s",
                    pname, status.get("branch") or "?", status.get("open_task_count", 0),
                    " [SWITCHED from %s]" % status.get("previous_branch") if status.get("switched") else "",
                )
        except Exception as e:
            logger.warning("Branch detection failed for '%s': %s", pname, e)

    if config.auto_sync and config.enable_sync:
        loop = asyncio.get_event_loop()
        try:
            await loop.run_in_executor(
                None,
                lambda: memory_sync_project(str(root), pname),
            )
            logger.info("Auto-sync complete for '%s'.", pname)
        except Exception as e:
            logger.error("Auto-sync failed for '%s': %s", pname, e)

    if (
        config.auto_watch
        and config.enable_watcher
        and config.webhook_enabled
    ):
        interval = max(5.0, config.auto_watch_interval)
        await _start_watcher_on_loop(root, pname, interval)


@mcp.tool()
def memory_start_watcher(
    project_path: str,
    project_name: str = "",
    poll_interval: float = 30.0,
) -> str:
    """
    Start a BACKGROUND FILE WATCHER for a project. The watcher polls the
    project directory every poll_interval seconds for file changes (new,
    modified, or deleted files). When changes are detected, it automatically
    runs hash computation, symbol extraction, and updates the file_structure
    database - all without the agent needing to call any tool.

    The watcher runs inside the webhook HTTP server process. It requires
    MEMORYSTAR_WEBHOOK_ENABLED=1 in the environment/.vscode/mcp.json.

    Only ONE watcher per project_name is allowed. Calling again stops the
    old watcher and starts a new one.

    Args:
        project_path:   Absolute path to the project root to watch.
        project_name:   Project identifier (auto-detected from directory name if empty).
        poll_interval:  Seconds between polls (default 30.0). Lower = faster
                        detection but more CPU. Minimum 5 seconds.

    Returns:
        JSON with {status, project, poll_interval, watcher_active}
    """
    if not config.enable_watcher:
        return _disabled("watcher")

    root = Path(project_path).resolve()
    if not root.is_dir():
        return json.dumps({"error": f"Not a directory: {project_path}"}, ensure_ascii=False)

    if not config.webhook_enabled:
        return json.dumps(
            {
                "error": "Webhook server is not enabled. Set MEMORYSTAR_WEBHOOK_ENABLED=1 in mcp.json."
            },
            ensure_ascii=False,
        )

    pname = project_name or root.name
    interval = max(5.0, float(poll_interval))

    if not _schedule_on_http_loop(_start_watcher_on_loop(root, pname, interval)):
        return json.dumps(
            {
                "error": "HTTP server not ready. Wait a few seconds after MCP connects and retry."
            },
            ensure_ascii=False,
        )

    return json.dumps(
        {
            "status": "started",
            "project": pname,
            "project_path": str(root),
            "poll_interval_seconds": interval,
            "watcher_active": True,
            "note": "Watcher runs on HTTP thread. File changes are auto-detected and processed.",
        },
        ensure_ascii=False,
        indent=2,
    )


@mcp.tool()
def memory_stop_watcher(project_name: str) -> str:
    """
    Stop a running background file watcher for a project.

    Args:
        project_name: Project identifier whose watcher to stop.
    """
    if not config.enable_watcher:
        return _disabled("watcher")
    if project_name in _watcher_tasks:
        task = _watcher_tasks.pop(project_name)

        async def _cancel():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        if _http_loop_ready.is_set() and _http_loop is not None:
            asyncio.run_coroutine_threadsafe(_cancel(), _http_loop)
        else:
            task.cancel()
        logger.info("Watcher stopped for '%s'.", project_name)
        return json.dumps({"status": "stopped", "project": project_name})
    return json.dumps({"status": "not_running", "project": project_name})


# ===================================================================
# ANALYTICS ENGINE – log analysis & inference
# ===================================================================

import re
from collections import Counter

# Common log patterns for error/warning extraction
LOG_PATTERNS = {
    "error": re.compile(r"(?i)\b(error|fatal|critical|fail|exception|traceback)\b"),
    "warning": re.compile(r"(?i)\b(warn(?:ing)?|deprecated|notice)\b"),
    "info": re.compile(r"(?i)\b(info|debug|trace|verbose)\b"),
    "http_status": re.compile(r"\b([1-5]\d{2})\b"),
    "timestamp": re.compile(r"(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2})"),
    "path": re.compile(r"(?:File\s+\"([^\"]+)\"|at\s+(\S+:\d+:\d+))"),
    "exception": re.compile(r"(?i)(\w+(?:Error|Exception|Warning|Fault))"),
}

LOG_SEVERITY_ORDER = {"error": 3, "warning": 2, "info": 1}


def _analyze_log_content(log_text: str) -> dict:
    """
    Parse raw log text and extract structured insights:
    - Error/warning/info frequencies
    - Top exceptions/error types
    - File paths mentioned in errors
    - Time distribution (if timestamps present)
    - HTTP status code distribution
    Returns a detailed analysis dict suitable for inference.
    """
    lines = log_text.splitlines()
    total_lines = len(lines)

    severity_counts = Counter()
    exceptions_found = Counter()
    files_mentioned = Counter()
    status_codes = Counter()
    timestamps = []

    for line in lines:
        # Severity
        for sev, pat in LOG_PATTERNS.items():
            if sev == "timestamp" or sev == "path" or sev == "http_status" or sev == "exception":
                continue
            if pat.search(line):
                severity_counts[sev] += 1
                break  # only count primary severity per line

        # Exception types
        for m in LOG_PATTERNS["exception"].finditer(line):
            exceptions_found[m.group(1)] += 1

        # File paths in errors
        for m in LOG_PATTERNS["path"].finditer(line):
            fpath = next((g for g in m.groups() if g), None)
            if fpath:
                files_mentioned[fpath] += 1

        # HTTP status codes
        for m in LOG_PATTERNS["http_status"].finditer(line):
            code = int(m.group(1))
            if 100 <= code <= 599:
                status_codes[str(code)] += 1

        # Timestamps
        for m in LOG_PATTERNS["timestamp"].finditer(line):
            timestamps.append(m.group(1))

    # Time distribution
    time_slots: dict[str, int] = {}
    if timestamps:
        for ts in timestamps:
            slot = ts[:13]  # hour-level grouping YYYY-MM-DDTHH
            time_slots[slot] = time_slots.get(slot, 0) + 1

    # Compute inference
    inferences = _generate_log_inferences(
        total_lines, severity_counts, exceptions_found, files_mentioned, status_codes
    )

    return {
        "total_lines": total_lines,
        "severity": dict(severity_counts.most_common()),
        "top_exceptions": dict(exceptions_found.most_common(15)),
        "top_error_files": dict(files_mentioned.most_common(10)),
        "http_status_codes": dict(status_codes.most_common()),
        "time_slots": dict(sorted(time_slots.items())[-24:]),  # last 24 hours
        "inferences": inferences,
    }


def _generate_log_inferences(
    total: int,
    severity: Counter,
    exceptions: Counter,
    files: Counter,
    status_codes: Counter,
) -> list[str]:
    """Generate human-readable inferences from log analysis data."""
    inf = []

    if total == 0:
        return ["No log data to analyze."]

    error_count = severity.get("error", 0)
    warn_count = severity.get("warning", 0)
    info_count = severity.get("info", 0)

    if total > 0:
        err_pct = round(error_count / total * 100, 1)
        if err_pct > 20:
            inf.append(f"HIGH ERROR RATE: {err_pct}% of {total} lines are errors. Immediate investigation recommended.")
        elif err_pct > 5:
            inf.append(f"MODERATE ERROR RATE: {err_pct}% of lines are errors. Review error patterns.")
        elif err_pct > 0:
            inf.append(f"LOW ERROR RATE: {err_pct}% error lines. Generally healthy.")
        else:
            inf.append("CLEAN: No errors detected in log sample.")

        if warn_count > total * 0.1:
            inf.append(f"Warning frequency is elevated ({warn_count} warnings). Check deprecation or configuration issues.")

    if exceptions:
        top_ex = exceptions.most_common(3)
        inf.append(f"Top exceptions: {', '.join(f'{name} (x{count})' for name, count in top_ex)}.")
        if len(exceptions) > 5:
            inf.append(f"Diverse error profile: {len(exceptions)} unique exception types detected. Consider categorizing.")

    if files:
        top_file, top_count = files.most_common(1)[0]
        inf.append(f"Most frequent source of errors: `{top_file}` ({top_count} occurrences). Focus debugging there.")
        if len(files) > 3:
            inf.append(f"Errors distributed across {len(files)} files. Problem may be systemic, not localized.")

    if status_codes:
        s5xx = sum(int(c) for c, _ in status_codes.items() if c.startswith("5"))
        s4xx = sum(int(c) for c, _ in status_codes.items() if c.startswith("4"))
        if s5xx > 0:
            inf.append(f"SERVER ERRORS: {s5xx} HTTP 5xx responses detected. Check service health.")
        if s4xx > 0:
            inf.append(f"CLIENT ERRORS: {s4xx} HTTP 4xx responses. May indicate API misuse or auth issues.")

    if not inf:
        inf.append("No significant patterns detected. Logs appear routine.")

    return inf

@mcp.tool()
def memory_analyze_logs(
    log_content: str = "",
    log_file_path: str = "",
    project_name: str = "default",
    save_conclusions: bool = True,
) -> str:
    """
    ANALYTICS ENGINE - Analyze project log content (build logs, runtime logs,
    error logs, CI/CD output, or any textual log data) and extract structured
    insights with automatic inference.

    This tool parses raw logs and produces:
      - Severity breakdown (errors, warnings, info)
      - Top exception/error types with frequencies
      - Most error-prone source files
      - HTTP status code distribution (if present)
      - Time-slot distribution of events
      - HUMAN-READABLE INFERENCES: error rate assessment, health diagnosis,
        systemic vs localized problem detection, server/client error analysis

    When save_conclusions=true (default), the full analysis and inferences are
    saved as a memory entry for future reference and trend comparison.

    Args:
        log_content:      Raw log text to analyze (use this OR log_file_path).
        log_file_path:    Absolute path to a log file to read and analyze.
        project_name:     Project name in MemoryStar.
        save_conclusions: If true, saves analysis results as a scoped memory entry.

    Returns:
        JSON with {total_lines, severity, top_exceptions, top_error_files,
        http_status_codes, time_slots, inferences (array of conclusions),
        memory_id (if saved)}
    """
    if not config.enable_analytics:
        return _disabled("analytics")
    # Get log text
    if log_file_path:
        try:
            log_content = Path(log_file_path).read_text(errors="ignore")
        except (OSError, FileNotFoundError):
            return json.dumps({"error": f"Cannot read log file: {log_file_path}"}, ensure_ascii=False)

    if not log_content or not log_content.strip():
        return json.dumps({"error": "No log content provided. Use log_content or log_file_path."}, ensure_ascii=False)

    analysis = _analyze_log_content(log_content)

    memory_id = None
    if save_conclusions and analysis["total_lines"] > 0:
        # Build a memory entry with the analysis
        content = f"## Log Analysis - {project_name}\n\n"
        content += f"**Analyzed at:** {_now_iso()}\n"
        content += f"**Total lines:** {analysis['total_lines']}\n\n"

        content += "### Severity Breakdown\n"
        for sev, cnt in analysis["severity"].items():
            content += f"- **{sev}**: {cnt}\n"

        if analysis["top_exceptions"]:
            content += "\n### Top Exceptions\n"
            for ex, cnt in list(analysis["top_exceptions"].items())[:10]:
                content += f"- `{ex}`: {cnt}\n"

        if analysis["inferences"]:
            content += "\n### Inferences & Conclusions\n"
            for i, inf in enumerate(analysis["inferences"], 1):
                content += f"{i}. {inf}\n"

        result = db.save(
            key="log-analysis",
            content=content,
            project=project_name,
            scope="analytics",
            tags="auto-generated log-analysis inference",
            metadata={
                "type": "log-analysis",
                "source": "memory_analyze_logs",
                "total_lines": analysis["total_lines"],
                "error_count": analysis["severity"].get("error", 0),
                "warning_count": analysis["severity"].get("warning", 0),
            },
        )
        memory_id = result["id"]
        logger.info("Log analysis for '%s': %d lines, %d inferences -> %s",
                     project_name, analysis["total_lines"], len(analysis["inferences"]), memory_id)

    analysis["memory_id"] = memory_id
    return json.dumps(analysis, ensure_ascii=False, indent=2)

# ===================================================================
# PROGRESS TRACKING
# ===================================================================

@mcp.tool()
def memory_track_progress(
    project_name: str,
    milestone: str,
    status: str = "in-progress",
    category: str = "general",
    description: str = "",
    branch: str = "",
) -> str:
    """
    Record a progress milestone for a project. Use this to track task completion,
    feature progress, bug fixes, or any work-in-progress the agent is handling.

    Milestones flow through statuses: started -> in-progress -> completed (or blocked/abandoned).
    Use memory_get_progress to view the full progress history and trends.

    Tasks are tied to a git branch so context survives branch switches. Pass an
    explicit branch, leave empty to auto-detect the current branch, or pass "-"
    to record a branch-agnostic task.

    Args:
        project_name: Project identifier in MemoryStar.
        milestone:    Short name of the milestone, e.g. "Add JWT auth", "Fix memory leak #42".
        status:       Current status: "started", "in-progress" (default), "completed",
                      "blocked", "abandoned".
        category:     Type of work: "feature", "fix", "refactor", "docs", "test", "infra",
                      "general" (default).
        description:  Optional detailed description or notes about this milestone.
        branch:       Git branch this task belongs to. Empty = auto-detect current
                      branch from MEMORYSTAR_PROJECT_PATH. "-" = branch-agnostic.

    Returns:
        JSON with the created milestone entry including its ID for later updates.
    """
    if not config.enable_progress:
        return _disabled("progress")
    valid_statuses = {"started", "in-progress", "completed", "blocked", "abandoned"}
    if status not in valid_statuses:
        return json.dumps({"error": f"Invalid status '{status}'. Use: {sorted(valid_statuses)}"}, ensure_ascii=False)

    if branch == "-":
        resolved_branch = ""
    elif branch:
        resolved_branch = branch
    else:
        resolved_branch = _resolve_branch_for()

    result = db.progress_add(
        project=project_name,
        milestone=milestone,
        status=status,
        category=category,
        description=description,
        branch=resolved_branch,
    )
    logger.info(
        "Progress [%s@%s]: '%s' -> %s (%s)",
        project_name, resolved_branch or "-", milestone, status, category,
    )
    return json.dumps(result, ensure_ascii=False, indent=2)

@mcp.tool()
def memory_progress_update(
    progress_id: str,
    status: str,
    description: str = "",
) -> str:
    """
    Update the status of an existing progress milestone. When status is set to
    'completed', the completed_at timestamp is automatically recorded.

    Args:
        progress_id: The UUID of the milestone (from memory_track_progress).
        status:      New status: "started", "in-progress", "completed", "blocked", "abandoned".
        description: Optional updated description or completion notes.

    Returns:
        JSON with the updated milestone entry.
    """
    if not config.enable_progress:
        return _disabled("progress")
    valid_statuses = {"started", "in-progress", "completed", "blocked", "abandoned"}
    if status not in valid_statuses:
        return json.dumps({"error": f"Invalid status '{status}'. Use: {sorted(valid_statuses)}"}, ensure_ascii=False)

    result = db.progress_update(progress_id, status, description)
    if result is None:
        return json.dumps({"error": f"Milestone not found: {progress_id}"}, ensure_ascii=False)
    logger.info("Progress updated: '%s' -> %s", result["milestone"], status)
    return json.dumps(result, ensure_ascii=False, indent=2)

@mcp.tool()
def memory_get_progress(
    project_name: str,
    status: str = "",
    category: str = "",
    limit: int = 50,
    branch: str = "",
) -> str:
    """
    View progress history and current milestones for a project. Supports
    filtering by status, category, and git branch. Returns milestones ordered
    by most recently updated first.

    Use this to get an overview of what's been done and what's pending.

    Args:
        project_name: Project identifier.
        status:       Optional filter: "started", "in-progress", "completed",
                      "blocked", "abandoned". Empty = all statuses.
        category:     Optional filter: "feature", "fix", "refactor", "docs",
                      "test", "infra", "general". Empty = all categories.
        limit:        Maximum milestones to return (default 50).
        branch:       Optional branch filter. Empty = all branches.
                      "current" = auto-detect and filter to the active branch.
                      "-" = only branch-agnostic tasks.

    Returns:
        JSON with {milestones: [...], stats: {by_status, by_category},
        open_by_branch: [...], branch_filter, total}.
    """
    if not config.enable_progress:
        return _disabled("progress")

    if branch == "current":
        branch_filter = _resolve_branch_for()
    elif branch == "-":
        branch_filter = ""
    elif branch:
        branch_filter = branch
    else:
        branch_filter = None

    milestones = db.progress_list(project_name, status or None, category or None, limit, branch_filter)
    stats = db.progress_stats(project_name)
    return json.dumps(
        {
            "milestones": milestones,
            "stats": stats,
            "open_by_branch": db.progress_branch_counts(project_name, open_only=True),
            "branch_filter": branch_filter,
            "total": len(milestones),
        },
        ensure_ascii=False,
        indent=2,
    )

# ===================================================================
# CHANGELOG & VERSION TRACKING
# ===================================================================

@mcp.tool()
def memory_changelog_add(
    project_name: str,
    summary: str,
    version: str = "",
    change_type: str = "change",
    details: str = "",
    files_changed: str = "[]",
    related_memories: str = "[]",
) -> str:
    """
    Add an entry to the project changelog. Tracks: what changed, which version,
    what type of change (feature, fix, refactor, breaking, docs, perf, security),
    which files were affected, and which memory entries are related.

    Use this after every meaningful code change to build a structured, queryable
    history of project evolution. The changelog database enables trend analysis
    (memory_changelog_trends) and version-to-version comparisons.

    Args:
        project_name:     Project identifier.
        summary:          One-line description of the change, e.g. "Added Redis caching layer".
        version:          Optional version tag, e.g. "1.2.0", "v2-beta". Empty = no version.
        change_type:      Type of change: "feature", "fix", "refactor", "breaking",
                          "docs", "perf", "security", "change" (default).
        details:          Full markdown description of the change, what was done and why.
        files_changed:    JSON array of file paths affected, e.g. '["src/auth.py","tests/test_auth.py"]'.
        related_memories: JSON array of memory IDs related to this change.

    Returns:
        JSON with the created changelog entry including its ID.
    """
    if not config.enable_changelog:
        return _disabled("changelog")
    valid_types = {"feature", "fix", "refactor", "breaking", "docs", "perf", "security", "change"}
    if change_type not in valid_types:
        return json.dumps({"error": f"Invalid change_type '{change_type}'. Use: {sorted(valid_types)}"}, ensure_ascii=False)

    try:
        fc = json.loads(files_changed) if isinstance(files_changed, str) else files_changed
    except json.JSONDecodeError:
        return json.dumps({"error": f"Invalid JSON for files_changed: {files_changed}"}, ensure_ascii=False)
    try:
        rm = json.loads(related_memories) if isinstance(related_memories, str) else related_memories
    except json.JSONDecodeError:
        return json.dumps({"error": f"Invalid JSON for related_memories: {related_memories}"}, ensure_ascii=False)

    result = db.changelog_add(
        project=project_name,
        summary=summary,
        version=version,
        change_type=change_type,
        details=details,
        files_changed=fc,
        related_memories=rm,
    )
    logger.info("Changelog [%s]: %s%s -> %s", project_name,
                f"v{version} " if version else "", change_type, summary)
    return json.dumps(result, ensure_ascii=False, indent=2)

@mcp.tool()
def memory_changelog_get(
    project_name: str,
    version: str = "",
    change_type: str = "",
    limit: int = 50,
) -> str:
    """
    Retrieve changelog entries for a project. Filter by version tag and/or
    change type. Returns entries ordered most recent first.

    Args:
        project_name: Project identifier.
        version:      Optional filter by version, e.g. "1.2.0".
        change_type:  Optional filter: "feature", "fix", "refactor", "breaking",
                      "docs", "perf", "security", "change".
        limit:        Maximum entries (default 50).

    Returns:
        JSON with {entries: [...], total: N}.
    """
    if not config.enable_changelog:
        return _disabled("changelog")
    entries = db.changelog_list(project_name, version or None, change_type or None, limit)
    return json.dumps({"entries": entries, "total": len(entries)}, ensure_ascii=False, indent=2)

@mcp.tool()
def memory_changelog_trends(
    project_name: str,
    days: int = 30,
) -> str:
    """
    ANALYZE CHANGELOG TRENDS over a time window. Computes:
      - Activity frequency and pace (avg entries per active day)
      - Change type distribution (features vs fixes vs refactors)
      - Trend direction (accelerating, steady, or slowing development)
      - Daily breakdown (last 14 active days)
      - Peak activity day

    Use this to understand project velocity, whether the team is
    accelerating or slowing down, and what kind of work dominates.

    Args:
        project_name: Project identifier.
        days:         Time window in days to analyze (default 30).

    Returns:
        JSON with {project, period_days, total_entries, active_days,
        avg_per_active_day, max_single_day, by_type, activity_trend,
        daily_breakdown}.
    """
    if not config.enable_changelog:
        return _disabled("changelog")
    trends = db.changelog_trends(project_name, days)
    return json.dumps(trends, ensure_ascii=False, indent=2)

# ===================================================================
# CROSS-DATA TRENDS & INFERENCE
# ===================================================================

@mcp.tool()
def memory_trends(
    project_name: str,
) -> str:
    """
    CROSS-DATA TREND ANALYSIS - Gather and correlate data from ALL tracking
    subsystems (memories, file structure, progress, changelog) to produce a
    holistic project health and activity overview.

    Returns a single dashboard-style report with:
      - Memory stats (total, active, archived, by scope)
      - File tracking stats (total files, languages)
      - Progress stats (milestones completed/in-progress)
      - Changelog trends (recent activity, type distribution)
      - Combined inference summary

    Call this at the start of a new session, before planning, or during
    retrospectives for a 360-degree view of project state.

    Args:
        project_name: Project identifier to analyze.

    Returns:
        JSON with sections: memory, files, progress, changelog, summary.
    """
    if not config.enable_trends:
        return _disabled("trends")
    # Gather all stats
    mem_stats = db.stats()
    file_stats = db.file_stats(project_name)
    prog_stats = db.progress_stats(project_name)
    changelog_trends = db.changelog_trends(project_name, days=30)

    # Build summary
    summary_lines = []
    active_mem = mem_stats.get("active", 0)
    if active_mem > 20:
        summary_lines.append(f"Large memory base ({active_mem} active entries). Consider reviewing for stale data.")
    elif active_mem == 0:
        summary_lines.append("No memories stored yet. Run memory_sync_project to initialize.")

    fcount = file_stats.get("total_files", 0)
    if fcount > 0:
        langs = [f"{r['language']} ({r['cnt']})" for r in file_stats.get("by_language", [])[:3]]
        summary_lines.append(f"Tracking {fcount} files. Top languages: {', '.join(langs) if langs else 'none'}.")
    else:
        summary_lines.append("No file structure data yet. Run memory_update_file_structure.")

    completed = sum(1 for r in prog_stats.get("by_status", []) if r["status"] == "completed")
    in_progress = sum(1 for r in prog_stats.get("by_status", []) if r["status"] == "in-progress")
    if completed or in_progress:
        summary_lines.append(f"Progress: {completed} completed, {in_progress} in-progress milestones.")

    ct = changelog_trends.get("total_entries", 0)
    if ct > 0:
        summary_lines.append(f"Changelog: {ct} entries in 30d, trend: {changelog_trends.get('activity_trend', 'N/A')}.")

    return json.dumps(
        {
            "project": project_name,
            "memory": {
                "total": mem_stats.get("total_memories", 0),
                "active": mem_stats.get("active", 0),
                "archived": mem_stats.get("archived", 0),
                "by_scope": {s["scope"]: s["cnt"] for s in mem_stats.get("scopes", [])},
            },
            "files": file_stats,
            "progress": prog_stats,
            "changelog_30d": changelog_trends,
            "summary": summary_lines,
        },
        ensure_ascii=False,
        indent=2,
    )


# ===================================================================
# DATABASE MAINTENANCE – backup, clear, restore
# ===================================================================

@mcp.tool()
def memory_clear(
    project_name: str = "default",
) -> str:
    """
    BACKUP AND CLEAR the entire MemoryStar database. This tool performs
    a complete reset cycle:

    1. Creates a timestamped backup of the SQLite database file (.db)
       in the backups/ subdirectory of the data folder.
    2. Creates a timestamped backup of the ChromaDB vector store directory.
    3. Clears ALL main tables: memories, memory_links, file_structure,
       progress_log, changelog.
    4. Rebuilds FTS5 search indexes for optimal performance.
    5. Clears the ChromaDB vector collection.

    Backups are stored permanently and can be restored with memory_restore.
    Use memory_list_backups to see available backup files.

    This is useful for:
      - Starting fresh on a new project while keeping old data archived
      - Cleaning up accumulated test/stale data
      - Preparing the database for a new phase of development

    Args:
        project_name: Project identifier (used for logging only; all data
                      across all projects is cleared).

    Returns:
        JSON with backup file paths and counts of cleared entries per table.
    """
    if not config.enable_list:
        return _disabled("list")

    result = db.backup_and_clear()
    logger.info("Database cleared for '%s': %d memories, %d files removed. Backups saved.",
                project_name,
                result["cleared"]["memories"],
                result["cleared"]["files_tracked"])
    return json.dumps(result, ensure_ascii=False, indent=2)


@mcp.tool()
def memory_restore(
    sqlite_backup_path: str,
    chroma_backup_path: str = "",
) -> str:
    """
    RESTORE the database from a previously created backup. This COMPLETELY
    REPLACES the current database with the backup content.

    WARNING: All current data will be lost. Use memory_clear to backup first
    if you want to preserve current state.

    Args:
        sqlite_backup_path: Absolute path to the backup .db file
                            (e.g. .../backups/memorystar_20260624_120000.db).
        chroma_backup_path: Absolute path to the backup chroma/ directory
                            (optional; if empty, only SQLite is restored).

    Returns:
        JSON with restore confirmation and paths used.
    """
    if not config.enable_list:
        return _disabled("list")

    if not Path(sqlite_backup_path).exists():
        return json.dumps({"error": f"SQLite backup not found: {sqlite_backup_path}"}, ensure_ascii=False)

    result = db.restore_from_backup(sqlite_backup_path, chroma_backup_path)
    logger.info("Database restored from: %s", sqlite_backup_path)
    return json.dumps(result, ensure_ascii=False, indent=2)


@mcp.tool()
def memory_list_backups() -> str:
    """
    List all available database backup files in the backups/ directory.
    Returns file paths, timestamps, and file sizes for each backup.

    Use this to find the backup you want to restore with memory_restore.

    Returns:
        JSON array of backup entries with {type, path, timestamp, size_bytes}.
    """
    if not config.enable_list:
        return _disabled("list")

    backups = db.list_backups()
    return json.dumps({"backups": backups, "total": len(backups)}, ensure_ascii=False, indent=2)


@mcp.tool()
def memory_suggest_scan(
    project_path: str,
    project_name: str = "",
) -> str:
    """
    INTELLIGENT DATA GAP DETECTION - Analyzes the current database state
    for a project and suggests what scans are needed. The agent should call
    this tool at the start of a session to determine if the project needs
    initialization or updates.

    Checks:
      - Are there any memories for this project? If not, suggests sync_project.
      - Are there file structure entries? If not, suggests update_file_structure.
      - Is git history present? If not, suggests git_history (if .git exists).
      - Are there recent file changes not yet processed?

    This enables intelligent agent collaboration: instead of blindly running
    all scans, the agent runs only what's needed based on data gaps.

    Args:
        project_path: Absolute path to the project root.
        project_name: Project identifier (auto-detected from directory name if empty).

    Returns:
        JSON with {project, recommendations: [...], data_gaps: {...}, has_git}
    """
    root = Path(project_path).resolve()
    if not root.is_dir():
        return json.dumps({"error": f"Not a directory: {project_path}"}, ensure_ascii=False)

    pname = project_name or root.name
    has_git = (root / ".git").is_dir()

    # Check data coverage
    memories = db.list_by_scope(project=pname, limit=1)
    mem_count = len(memories)

    files = db.list_files(pname, limit=1)
    file_count = len(files)

    milestones = db.progress_list(pname, limit=1)
    prog_count = len(milestones)

    has_changelog = len(db.changelog_list(pname, limit=1)) > 0

    # Build recommendations
    recommendations = []
    data_gaps = {}

    if mem_count == 0:
        recommendations.append({
            "priority": "high",
            "action": "memory_sync_project",
            "reason": "No memories found for this project. Full initialization recommended.",
            "call": f'memory_sync_project(project_path="{project_path}", project_name="{pname}")',
        })
        data_gaps["memories"] = "empty"
    else:
        data_gaps["memories"] = f"{mem_count}+ entries"

    if file_count == 0:
        recommendations.append({
            "priority": "high",
            "action": "memory_update_file_structure",
            "reason": "No file structure data. Run to enable per-file tracking, symbol extraction, and change detection.",
            "call": f'memory_update_file_structure(project_path="{project_path}", project_name="{pname}")',
        })
        data_gaps["file_structure"] = "empty"
    else:
        # Check for unprocessed changes
        gitignore_pats = _load_gitignore(root)
        current_hashes, _ = _quick_scan_fs(root, gitignore_pats, 500)
        changes = db.get_changed_files(pname, current_hashes)
        pending = len(changes["added"]) + len(changes["modified"]) + len(changes["deleted"])
        data_gaps["file_structure"] = f"{file_count}+ files tracked"
        if pending > 0:
            recommendations.append({
                "priority": "medium",
                "action": "memory_process_changes",
                "reason": f"{pending} file changes detected but not yet processed. Run to update symbols and descriptions.",
                "call": f'memory_process_changes(project_path="{project_path}", project_name="{pname}")',
            })
            data_gaps["pending_changes"] = pending

    if has_git and not has_changelog:
        recommendations.append({
            "priority": "low",
            "action": "memory_git_history",
            "reason": "Git repository detected but no git history in database.",
            "call": f'memory_git_history(project_path="{project_path}", project_name="{pname}", max_entries=30)',
        })
        data_gaps["git_history"] = "empty"

    if prog_count == 0:
        data_gaps["progress"] = "no milestones"

    # If everything is fine
    if not recommendations:
        recommendations.append({
            "priority": "none",
            "action": "none",
            "reason": f"Project '{pname}' appears well-initialized. {mem_count}+ memories, {file_count}+ files tracked.",
        })

    logger.info("Suggest scan [%s]: %d recommendations, gaps: %s", pname, len(recommendations), list(data_gaps.keys()))

    return json.dumps(
        {
            "project": pname,
            "project_path": str(root),
            "has_git": has_git,
            "data_gaps": data_gaps,
            "recommendations": recommendations,
        },
        ensure_ascii=False,
        indent=2,
    )


# ===================================================================
# LISTING & STATS
# ===================================================================

@mcp.tool()
def memory_list(
    project: Optional[str] = None,
    scope: Optional[str] = None,
    include_archived: bool = False,
    limit: int = 50,
) -> str:
    """
    List memories, optionally filtered by project and/or scope.

    Args:
        project:          Filter by project name
        scope:            Filter by scope
        include_archived: Include archived memories (default: false)
        limit:            Max results (default 50)
    """
    if not config.enable_list:
        return _disabled("list")
    results = db.list_by_scope(project, scope, include_archived, limit)
    return json.dumps({"results": results, "total": len(results)}, ensure_ascii=False, indent=2)

@mcp.tool()
def memory_stats() -> str:
    """
Get database statistics: counts, projects, scopes, vector store size."""
    if not config.enable_list:
        return _disabled("list")
    stats = db.stats()
    return json.dumps(stats, ensure_ascii=False, indent=2)


# ===================================================================
# QUANTUM STORAGE TOOLS (experimental agent-native memory layer)
# ===================================================================

def _quantum():
    """Lazy import so a quantum failure never blocks the rest of the server."""
    from quantum_storage import quantum
    return quantum


def _maybe_trigger_dream():
    """If enough agent writes accumulated, run a dream pass in the BACKGROUND
    (on the HTTP loop) so the write call returns immediately."""
    if not (config.enable_quantum and config.dream_enabled):
        return
    try:
        q = _quantum()
        if not q.due_for_dream(config.dream_every_writes):
            return
        # Reset now so concurrent writes don't queue multiple dream passes.
        q.reset_write_counter()
    except Exception as e:
        logger.warning("Dream trigger check failed: %s", e)
        return

    async def _run():
        try:
            from quantum_storage import quantum
            root = _resolve_project_root()
            project = root.name if root else None
            loop = asyncio.get_event_loop()
            report = await loop.run_in_executor(None, lambda: quantum.dream(project))
            logger.info("Dream (write-count trigger): %s", report)
        except Exception as e:
            logger.error("Write-triggered dream failed: %s", e)

    # Fall back to a thread if the HTTP loop isn't running (UI/webhook disabled).
    if not _schedule_on_http_loop(_run()):
        try:
            from quantum_storage import quantum
            root = _resolve_project_root()
            project = root.name if root else None
            threading.Thread(
                target=lambda: quantum.dream(project),
                daemon=True, name="memorystar-dream",
            ).start()
        except Exception as e:
            logger.error("Fallback dream thread failed: %s", e)


@mcp.tool()
def quantum_write(
    summary: str,
    body: str = "",
    project: str = "default",
    type: str = "note",
    sub: str = "",
    tags: str = "",
    salience: float = 1.0,
    confidence: float = 1.0,
    source: str = "agent",
    supersedes: str = "",
) -> str:
    """
    Append one atomic record to QuantumStorage (experimental agent-native memory).

    Unlike memory_save, this is an APPEND-ONLY event log: to revise a record,
    pass supersedes=<old-id> instead of editing. Records are embedding-indexed
    and periodically consolidated by the "dream" optimizer.

    Args:
        summary:    <=160 char headline (lexical + semantic anchor). Required.
        body:       Detailed natural-language content (embedding fuel).
        project:    Project name.
        type:       ev | dec | fact | bug | task | file | note | sum
        sub:        Free subtype, e.g. "arch", "build", "ui".
        tags:       Space-separated tags.
        salience:   Importance 0..5 (decays over time, boosted on read).
        confidence: 0..1.
        source:     agent | tool:<name> | inferred | user.
        supersedes: id of a record this one replaces (old flips to state 'sup').
    """
    if not config.enable_quantum:
        return _disabled("quantum")
    try:
        rec = _quantum().write(
            summary=summary, body=body, project=project, type=type, sub=sub,
            tags=tags.split() if tags else [], salience=salience,
            confidence=confidence, source=source, supersedes=supersedes,
        )
        _maybe_trigger_dream()
        return json.dumps(rec, ensure_ascii=False, indent=2)
    except Exception as e:
        return json.dumps({"error": f"quantum_write failed: {e}"}, ensure_ascii=False)


@mcp.tool()
def quantum_read(record_id: str) -> str:
    """
    Read one QuantumStorage record by id. Reading boosts its salience
    (recall strengthens memory). Returns the record with its outgoing edges.
    """
    if not config.enable_quantum:
        return _disabled("quantum")
    try:
        rec = _quantum().read(record_id)
        if rec is None:
            return json.dumps({"error": f"record not found: {record_id}"})
        return json.dumps(rec, ensure_ascii=False, indent=2)
    except Exception as e:
        return json.dumps({"error": f"quantum_read failed: {e}"}, ensure_ascii=False)


@mcp.tool()
def quantum_search(
    query: str,
    mode: str = "combined",
    project: Optional[str] = None,
    type: Optional[str] = None,
    include_forgotten: bool = False,
    limit: int = 10,
) -> str:
    """
    Search QuantumStorage. mode = "semantic" (vector) | "text" (lexical) |
    "combined". Optionally filter by project/type. Forgotten (state 'drop')
    records are excluded unless include_forgotten=True.
    """
    if not config.enable_quantum:
        return _disabled("quantum")
    try:
        results = _quantum().search(
            query=query, mode=mode, project=project, type=type,
            include_forgotten=include_forgotten, limit=limit,
        )
        return json.dumps({"results": results, "total": len(results)}, ensure_ascii=False, indent=2)
    except Exception as e:
        return json.dumps({"error": f"quantum_search failed: {e}"}, ensure_ascii=False)


@mcp.tool()
def quantum_dream(
    project: Optional[str] = None,
    cluster_threshold: float = 0.82,
    min_cluster: int = 3,
) -> str:
    """
    Run a "dream" consolidation pass over QuantumStorage: decay stale salience,
    cluster related memories, synthesize insight records, strengthen Hebbian
    links, and forget low-value episodics. Returns a report of what changed.

    Safe to run on demand; the server also runs it periodically when
    MEMORYSTAR_DREAM_ENABLED=1.
    """
    if not config.enable_quantum:
        return _disabled("quantum")
    try:
        report = _quantum().dream(
            project=project, cluster_threshold=cluster_threshold, min_cluster=min_cluster,
        )
        return json.dumps(report, ensure_ascii=False, indent=2)
    except Exception as e:
        return json.dumps({"error": f"quantum_dream failed: {e}"}, ensure_ascii=False)


@mcp.tool()
def quantum_reindex() -> str:
    """Rebuild the QuantumStorage SQLite + vector indexes from the binary log
    (the source of truth). Use after corruption or manual log edits."""
    if not config.enable_quantum:
        return _disabled("quantum")
    try:
        return json.dumps(_quantum().reindex(), ensure_ascii=False, indent=2)
    except Exception as e:
        return json.dumps({"error": f"quantum_reindex failed: {e}"}, ensure_ascii=False)


@mcp.tool()
def quantum_stats() -> str:
    """QuantumStorage stats: record counts by type/state, edges, vectors,
    binary log size."""
    if not config.enable_quantum:
        return _disabled("quantum")
    try:
        return json.dumps(_quantum().stats(), ensure_ascii=False, indent=2)
    except Exception as e:
        return json.dumps({"error": f"quantum_stats failed: {e}"}, ensure_ascii=False)


@mcp.tool()
def quantum_spec() -> str:
    """Return the full QuantumStorage specification (format, operations, dream
    optimization). Read this once to understand how to use the quantum_* tools."""
    if not config.enable_quantum:
        return _disabled("quantum")
    try:
        return _quantum().spec()
    except Exception as e:
        return json.dumps({"error": f"quantum_spec failed: {e}"}, ensure_ascii=False)


# ===================================================================
# CONTEXT MONITORING TOOL
# ===================================================================

@mcp.tool()
def memory_context_check(
    context_usage_pct: float,
    project: str = "default",
    auto_summary: bool = True,
) -> str:
    """

    Check if model context usage is approaching the threshold (default 85%).
    If exceeded and auto_summary=True, suggests archiving strategy or
    triggers a summary save automatically.

    Call this periodically from your agent loop to monitor context pressure.

    Args:
        context_usage_pct:  Current context usage as percentage (0.0 - 100.0)
        project:            Project name to scope the summary
        auto_summary:       If true and threshold exceeded, automatically
                            saves a context-pressure summary entry
    """
    if not config.enable_context:
        return _disabled("context")
    threshold_pct = config.context_threshold * 100  # e.g. 85.0

    response = {
        "context_usage_pct": context_usage_pct,
        "threshold_pct": threshold_pct,
        "threshold_exceeded": context_usage_pct >= threshold_pct,
        "action_taken": None,
    }

    if context_usage_pct >= threshold_pct and auto_summary:
        # Auto-save a context-pressure summary
        now = _now_iso()
        summary_key = f"context-pressure-{now[:19]}"
        summary_content = (
            f"## Auto-Saved Context Pressure Summary\n\n"
            f"- **Context usage:** {context_usage_pct:.1f}% (threshold: {threshold_pct:.0f}%)\n"
            f"- **Timestamp:** {now}\n"
            f"- **Project:** {project}\n\n"
            f"Agent context was approaching capacity. Review active memories "
            f"and archive stale entries to free up context space."
        )
        result = db.save(
            key=summary_key,
            content=summary_content,
            project=project,
            scope="context-monitor",
            tags="auto-generated context-pressure",
        )
        response["action_taken"] = "auto_saved_summary"
        response["summary_id"] = result.get("id")
        logger.warning(
            "Context at %.1f%% - auto-saved summary id=%s",
            context_usage_pct,
            result.get("id"),
        )

    # Periodic update notification: piggy-backs on the summary/context hook so
    # the developer is told about a newer MemoryStar at most once per interval.
    if config.update_check_enabled:
        try:
            upd = _do_update_check(force=False)
            if upd.get("update_available"):
                response["memorystar_update"] = {
                    "current_version": upd.get("current_version"),
                    "latest_version": upd.get("latest_version"),
                    "message": (
                        f"MemoryStar {upd.get('latest_version')} is available "
                        f"(you have {upd.get('current_version')}). "
                        f"Run memory_update_memorystar(confirm=true) to update "
                        f"(your database is never touched)."
                    ),
                }
        except Exception as e:
            logger.debug("Update check during context_check failed: %s", e)

    return json.dumps(response, ensure_ascii=False, indent=2)


# ===================================================================
# SELF-UPDATE / VERSION CHECK
# ===================================================================
# Checks https://github.com/<repo> for a newer MemoryStar and updates the
# runtime CODE files in place. The database (data/) and venv (.venv/) are NEVER
# touched - the update only refreshes a fixed allowlist of source files.

import urllib.request
import urllib.error

# The ONLY files the updater may overwrite. Note the deliberate absence of any
# data/ or .venv/ path - the database can never be reached from here.
_UPDATE_FILE_ALLOWLIST = (
    "server.py",
    "database.py",
    "config.py",
    "quantum_storage.py",
    "ui.html",
    "requirements.txt",
)


def _parse_semver(text: str) -> tuple:
    """Parse 'x.y.z' (ignoring any leading 'v') into a comparable tuple."""
    if not text:
        return (0, 0, 0)
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", text)
    if not m:
        return (0, 0, 0)
    return tuple(int(g) for g in m.groups())


def _extract_changelog_version(changelog_text: str) -> str:
    """Return the newest version from a Keep-a-Changelog style file."""
    m = re.search(r"##\s*\[?(\d+\.\d+\.\d+)\]?", changelog_text)
    return m.group(1) if m else ""


def _github_raw_url(rel_path: str) -> str:
    repo = config.update_repo.strip().strip("/")
    branch = config.update_branch.strip() or "main"
    return f"https://raw.githubusercontent.com/{repo}/{branch}/{rel_path}"


def _http_get_text(url: str, timeout: float = 8.0) -> Optional[str]:
    """GET a text resource. Returns None on any network/HTTP failure."""
    req = urllib.request.Request(url, headers={"User-Agent": "MemoryStar-Updater"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as e:
        logger.debug("HTTP GET failed for %s: %s", url, e)
        return None


def _http_get_bytes(url: str, timeout: float = 20.0) -> Optional[bytes]:
    req = urllib.request.Request(url, headers={"User-Agent": "MemoryStar-Updater"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as e:
        logger.debug("HTTP GET (bytes) failed for %s: %s", url, e)
        return None


def _resolve_runtime_dir() -> Path:
    """Directory that holds the runtime code files (server.py, ui.html, ...)."""
    env_runtime = (config.runtime_dir or os.environ.get("MEMORYSTAR_RUNTIME_DIR", "")).strip()
    if env_runtime and Path(env_runtime).is_dir():
        return Path(env_runtime).resolve()
    return Path(__file__).resolve().parent


def _update_cache_path() -> Path:
    return Path(config.data_dir) / ".update_check.json"


def _read_update_cache() -> dict:
    try:
        p = _update_cache_path()
        if p.is_file():
            return json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:
        logger.debug("Could not read update cache: %s", e)
    return {}


def _write_update_cache(data: dict) -> None:
    try:
        Path(config.data_dir).mkdir(parents=True, exist_ok=True)
        _update_cache_path().write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except Exception as e:
        logger.debug("Could not write update cache: %s", e)


def _do_update_check(force: bool = False) -> dict:
    """Compare the local version against the remote CHANGELOG. Rate-limited via
    a small cache file in data/ so summaries don't hit the network every time.
    Never raises - returns a dict describing the result.
    """
    current = config.version
    now = datetime.now(timezone.utc)
    cache = _read_update_cache()

    if not force and cache.get("checked_at"):
        try:
            last = datetime.fromisoformat(cache["checked_at"])
            age_h = (now - last).total_seconds() / 3600.0
            if age_h < max(0.0, config.update_check_interval_hours):
                cache["from_cache"] = True
                cache["current_version"] = current
                cache["update_available"] = _parse_semver(
                    cache.get("latest_version", "")
                ) > _parse_semver(current)
                return cache
        except Exception:
            pass

    changelog_url = _github_raw_url("CHANGELOG.md")
    text = _http_get_text(changelog_url)
    if text is None:
        result = {
            "status": "check_failed",
            "current_version": current,
            "latest_version": cache.get("latest_version"),
            "update_available": False,
            "reason": "Could not reach GitHub (offline or blocked).",
            "checked_at": now.isoformat(),
            "from_cache": False,
        }
        # Keep the previous successful info but stamp the attempt time.
        merged = {**cache, **result}
        _write_update_cache(merged)
        return merged

    latest = _extract_changelog_version(text)
    update_available = _parse_semver(latest) > _parse_semver(current)
    result = {
        "status": "ok",
        "current_version": current,
        "latest_version": latest,
        "update_available": update_available,
        "repo": config.update_repo,
        "branch": config.update_branch,
        "source": "CHANGELOG.md",
        "checked_at": now.isoformat(),
        "from_cache": False,
    }
    _write_update_cache(result)
    if update_available:
        logger.info(
            "MemoryStar update available: %s -> %s (repo %s)",
            current, latest, config.update_repo,
        )
    return result


@mcp.tool()
def memory_check_update(force: bool = False) -> str:
    """
    Check whether a newer MemoryStar version is published on GitHub.

    Compares the local version (config.MEMORYSTAR_VERSION) against the newest
    entry in the remote CHANGELOG.md on the configured repo/branch
    (default: ussdeveloper/memory-star @ main). Result is cached in
    data/.update_check.json and refreshed at most once per
    MEMORYSTAR_UPDATE_CHECK_INTERVAL_HOURS (default 24h) unless force=True.

    This is read-only - it never modifies the project or the database.

    Args:
        force: Bypass the cache and query GitHub immediately.

    Returns:
        JSON: {status, current_version, latest_version, update_available,
               repo, branch, checked_at, from_cache}.
    """
    return json.dumps(_do_update_check(force=force), ensure_ascii=False, indent=2)


def _perform_update(runtime_dir: Path) -> dict:
    """Download the allowlisted code files from GitHub and replace them in
    runtime_dir. Writes a .bak of each replaced file. NEVER touches data/ or
    .venv/. Returns a summary dict.
    """
    updated, skipped, failed = [], [], []
    requirements_changed = False

    for fname in _UPDATE_FILE_ALLOWLIST:
        # Hard safety: only ever a flat code file inside the runtime dir.
        if "/" in fname or "\\" in fname or fname in (".", ".."):
            skipped.append({"file": fname, "reason": "invalid name"})
            continue
        dest = (runtime_dir / fname).resolve()
        # Refuse to write anywhere under a data/ or .venv/ directory.
        parts = {p.lower() for p in dest.parts}
        if "data" in parts or ".venv" in parts:
            skipped.append({"file": fname, "reason": "protected path"})
            continue

        data = _http_get_bytes(_github_raw_url(fname))
        if data is None:
            failed.append({"file": fname, "reason": "download failed"})
            continue

        try:
            old = dest.read_bytes() if dest.is_file() else b""
            if old == data:
                skipped.append({"file": fname, "reason": "unchanged"})
                continue
            if fname == "requirements.txt" and old != data:
                requirements_changed = True
            if dest.is_file():
                dest.with_suffix(dest.suffix + ".bak").write_bytes(old)
            tmp = dest.with_suffix(dest.suffix + ".new")
            tmp.write_bytes(data)
            os.replace(tmp, dest)
            updated.append(fname)
        except Exception as e:
            failed.append({"file": fname, "reason": str(e)})

    return {
        "updated": updated,
        "skipped": skipped,
        "failed": failed,
        "requirements_changed": requirements_changed,
    }


@mcp.tool()
def memory_update_memorystar(confirm: bool = False, project_path: str = "") -> str:
    """
    Update MemoryStar's runtime CODE to the latest version from GitHub.

    SAFETY: this NEVER touches your database (data/) or virtualenv (.venv/).
    Only a fixed allowlist of source files is refreshed (server.py, database.py,
    config.py, quantum_storage.py, ui.html, requirements.txt). A .bak copy of
    each replaced file is kept.

    DEVELOPER CONFIRMATION REQUIRED: the first call (confirm=False) only
    PREVIEWS the update and returns what would change. You must call again with
    confirm=true to actually apply it.

    After updating, Reload the IDE window so the MCP server restarts on the new
    code. If requirements changed, reinstall deps in the runtime venv (or run
    the installer's Repair).

    Args:
        confirm:      Must be true to actually apply the update. False = preview.
        project_path: Optional; reserved for resolving the runtime when not set
                      via MEMORYSTAR_RUNTIME_DIR.

    Returns:
        JSON describing the preview or the applied update.
    """
    info = _do_update_check(force=True)
    runtime_dir = _resolve_runtime_dir()

    if info.get("status") == "check_failed":
        return json.dumps({
            "status": "check_failed",
            "reason": info.get("reason"),
            "current_version": info.get("current_version"),
        }, ensure_ascii=False, indent=2)

    if not info.get("update_available"):
        return json.dumps({
            "status": "up_to_date",
            "current_version": info.get("current_version"),
            "latest_version": info.get("latest_version"),
            "message": "MemoryStar is already up to date.",
        }, ensure_ascii=False, indent=2)

    if not confirm:
        return json.dumps({
            "status": "confirmation_required",
            "current_version": info.get("current_version"),
            "latest_version": info.get("latest_version"),
            "runtime_dir": str(runtime_dir),
            "files_to_update": list(_UPDATE_FILE_ALLOWLIST),
            "database_safety": "Your database (data/) and venv (.venv/) will NOT be touched.",
            "action_required": (
                "Review the change, then call "
                "memory_update_memorystar(confirm=true) to apply. "
                "Reload the IDE window afterwards."
            ),
        }, ensure_ascii=False, indent=2)

    result = _perform_update(runtime_dir)
    payload = {
        "status": "updated" if result["updated"] else "no_changes_applied",
        "from_version": info.get("current_version"),
        "to_version": info.get("latest_version"),
        "runtime_dir": str(runtime_dir),
        **result,
        "database_safety": "Database (data/) and venv (.venv/) were not touched.",
        "next_step": "Reload the IDE window so the MCP server restarts on the new code.",
    }
    if result["requirements_changed"]:
        venv_py = runtime_dir / ".venv" / "Scripts" / "python.exe"
        payload["pip_update_needed"] = True
        payload["pip_command"] = (
            f'"{venv_py}" -m pip install -r "{runtime_dir / "requirements.txt"}"'
        )
    logger.info(
        "Self-update applied: %s -> %s (%d files)",
        info.get("current_version"), info.get("latest_version"), len(result["updated"]),
    )
    return json.dumps(payload, ensure_ascii=False, indent=2)


# ===================================================================
# WEBHOOK HTTP ENDPOINT (runs alongside MCP)
# ===================================================================

from aiohttp import web


async def handle_webhook(request: web.Request) -> web.Response:
    """HTTP POST /webhook/context - receive context pressure alerts from agents."""
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "Invalid JSON"}, status=400)

    context_pct = body.get("context_usage_pct", 0)
    project = body.get("project", "default")
    auto = body.get("auto_summary", True)

    threshold_pct = config.context_threshold * 100  # e.g. 85.0

    response_data = {
        "context_usage_pct": context_pct,
        "threshold_pct": threshold_pct,
        "threshold_exceeded": context_pct >= threshold_pct,
        "action_taken": None,
    }

    if context_pct >= threshold_pct and auto:
        now = _now_iso()
        summary_key = f"webhook-context-pressure-{now[:19]}"
        summary_content = (
            f"## Webhook Context Pressure Summary\n\n"
            f"- **Context usage:** {context_pct:.1f}% (threshold: {threshold_pct:.0f}%)\n"
            f"- **Timestamp:** {now}\n"
            f"- **Project:** {project}\n\n"
            f"Agent context approaching capacity."
        )
        result = db.save(
            key=summary_key,
            content=summary_content,
            project=project,
            scope="context-monitor",
            tags="auto-generated webhook context-pressure",
        )
        response_data["action_taken"] = "auto_saved_summary"
        response_data["summary_id"] = result.get("id")
        logger.warning("Webhook: context at %.1f%% - summary saved", context_pct)

    return web.json_response(response_data)

async def handle_webhook_stats(request: web.Request) -> web.Response:
    """HTTP GET /webhook/stats - quick stats."""
    return web.json_response(db.stats())


_UI_VERSION = "5"


def _resolve_ui_html_path() -> Path:
    """Locate ui.html next to the runtime (MCP cwd or MEMORYSTAR_RUNTIME_DIR)."""
    import os as _os  # local import: must not rely on module-level import (old installs)

    env_runtime = _os.environ.get("MEMORYSTAR_RUNTIME_DIR", "").strip()
    candidates = [
        Path(__file__).resolve().parent / "ui.html",
    ]
    if env_runtime:
        candidates.append(Path(env_runtime) / "ui.html")
    cwd_candidate = Path.cwd() / "ui.html"
    if cwd_candidate not in candidates:
        candidates.append(cwd_candidate)
    for p in candidates:
        if p.is_file():
            return p
    return candidates[0]


async def handle_health(request: web.Request) -> web.Response:
    """HTTP GET /health"""
    try:
        ui_path = _resolve_ui_html_path()
        ui_found = ui_path.is_file()
        ui_str = str(ui_path)
    except Exception as e:
        ui_found = False
        ui_str = f"resolve error: {e}"
    return web.json_response({
        "status": "ok",
        "server": "MemoryStar",
        "version": config.version,
        "ui_version": _UI_VERSION,
        "ui_port": config.ui_port,
        "webhook_port": config.webhook_port,
        "ui_html": ui_str,
        "ui_html_found": ui_found,
        "api": ["stats", "tree", "browse", "overview", "graph", "search", "memory", "file", "save"],
        "http_loop_ready": _http_loop_ready.is_set(),
        "watchers_active": list(_watcher_tasks.keys()),
        "project_path": config.project_path or None,
        "git_branch": _resolve_branch_for() or None,
    })


async def handle_file_changed(request: web.Request) -> web.Response:
    """HTTP POST /webhook/file-changed — Cursor hooks + external editors."""
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "Invalid JSON"}, status=400)

    project_path = body.get("project_path") or config.project_path
    file_path = body.get("file_path", "")
    if not project_path:
        return web.json_response(
            {"error": "project_path required (or set MEMORYSTAR_PROJECT_PATH)"},
            status=400,
        )

    root = Path(project_path).resolve()
    if not root.is_dir():
        return web.json_response({"error": f"Not a directory: {project_path}"}, status=400)

    if not config.enable_file_structure:
        return web.json_response({"error": "file_structure feature disabled"}, status=503)

    db.ensure_connected()
    _queue_debounced_process(str(root), file_path)
    return web.json_response({
        "status": "queued",
        "project": root.name,
        "file_path": file_path,
        "debounce_seconds": config.webhook_debounce_seconds,
    })


async def handle_flush_changes(request: web.Request) -> web.Response:
    """HTTP POST /webhook/flush-changes — force immediate change processing."""
    body: dict = {}
    if request.content_length:
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON"}, status=400)

    project_path = body.get("project_path") or config.project_path
    if not project_path:
        return web.json_response({"error": "project_path required"}, status=400)

    root = Path(project_path).resolve()
    if not root.is_dir():
        return web.json_response({"error": f"Not a directory: {project_path}"}, status=400)

    db.ensure_connected()
    loop = asyncio.get_event_loop()
    result = await loop.run_in_executor(None, lambda: _run_process_changes(str(root)))
    return web.json_response(result)


def create_webhook_app() -> web.Application:
    app = web.Application()
    _register_webhook_routes(app)
    app.router.add_get("/health", handle_health)
    return app


def _register_webhook_routes(app: web.Application) -> None:
    app.router.add_post("/webhook/context", handle_webhook)
    app.router.add_post("/webhook/file-changed", handle_file_changed)
    app.router.add_post("/webhook/flush-changes", handle_flush_changes)
    app.router.add_get("/webhook/stats", handle_webhook_stats)


def _register_ui_routes(app: web.Application) -> None:
    app.router.add_get("/", handle_ui_index)
    app.router.add_post("/api/search", handle_ui_search)
    app.router.add_get("/api/stats", handle_ui_stats)
    app.router.add_get("/api/graph", handle_ui_graph)
    app.router.add_get("/api/tree", handle_ui_tree)
    app.router.add_get("/api/overview", handle_ui_overview)
    app.router.add_get("/api/browse", handle_ui_browse)
    app.router.add_get("/api/memory/{id}", handle_ui_memory)
    app.router.add_get("/api/file/{id}", handle_ui_file)
    app.router.add_post("/api/save", handle_ui_save)


def create_combined_app() -> web.Application:
    """UI dashboard + webhooks on the same routes (works on UI and webhook ports)."""
    app = web.Application()
    _register_webhook_routes(app)
    _register_ui_routes(app)
    app.router.add_get("/health", handle_health)
    return app


async def run_http_servers():
    """Bind the combined app on UI and webhook ports so / always works."""
    if not config.webhook_enabled and not config.ui_enabled:
        return
    app = create_combined_app()
    runner = web.AppRunner(app)
    await runner.setup()
    ports: list[int] = []
    if config.ui_enabled:
        ports.append(config.ui_port)
    if config.webhook_enabled and config.webhook_port not in ports:
        ports.append(config.webhook_port)
    if not ports:
        ports = [config.ui_port]
    for port in ports:
        site = web.TCPSite(runner, config.webhook_host, port)
        await site.start()
        logger.info(
            "MemoryStar HTTP listening on http://%s:%d (UI + webhooks)",
            config.webhook_host,
            port,
        )
    try:
        ui_path = _resolve_ui_html_path()
        if not ui_path.is_file():
            logger.error("ui.html NOT FOUND at %s - GET / will return 404", ui_path)
        else:
            logger.info("ui.html ready at %s", ui_path)
    except Exception as e:
        logger.error("ui.html startup check failed: %s", e)


async def run_webhook():
    """Deprecated: use run_http_servers(). Kept for compatibility."""
    await run_http_servers()


# ===================================================================
# UI SERVER (VS Code-style dashboard on port 7988)
# ===================================================================

async def handle_ui_index(request: web.Request) -> web.Response:
    """Serve the MemoryStar UI dashboard."""
    try:
        ui_path = _resolve_ui_html_path()
        html = ui_path.read_text(encoding="utf-8")
        return web.Response(
            text=html,
            content_type="text/html",
            charset="utf-8",
            headers={
                "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
                "Pragma": "no-cache",
                "X-MemoryStar-UI-Version": _UI_VERSION,
            },
        )
    except FileNotFoundError:
        return web.Response(text="<h2>ui.html not found in server directory</h2>", content_type="text/html", status=404)
    except Exception as e:
        logger.error("UI index error: %s", e)
        return web.Response(text=f"<h2>UI Error</h2><pre>{e}</pre>", content_type="text/html", status=500)

async def handle_ui_search(request: web.Request) -> web.Response:
    """POST /api/search - proxy semantic search to memory_search tool."""
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "Invalid JSON"}, status=400)

    query = body.get("query", "")
    mode = body.get("mode", "combined")
    scope = body.get("scope")
    limit = body.get("limit", 20)

    if mode == "text":
        results = db.search_text(query, scope=scope, limit=limit)
        return web.json_response({"results": results, "total": len(results)})
    elif mode == "semantic":
        results = db.search_semantic(query, scope=scope, limit=limit)
        return web.json_response({"results": results, "total": len(results)})
    else:
        result = db.search_combined(query, scope=scope, limit=limit)
        return web.json_response(result)


async def handle_ui_stats(request: web.Request) -> web.Response:
    """GET /api/stats - database statistics for the dashboard."""
    return web.json_response(db.stats())


async def handle_ui_save(request: web.Request) -> web.Response:
    """POST /api/save - create or update a memory via the UI."""
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "Invalid JSON"}, status=400)

    memory_id = body.get("id")
    key = body.get("key", "")
    content = body.get("content", "")
    project = body.get("project", "default")
    scope = body.get("scope", "notes")
    tags = body.get("tags", "")
    metadata = body.get("metadata", {})

    if not key or not content:
        return web.json_response({"error": "key and content are required"}, status=400)

    if memory_id:
        result = db.update(memory_id, content=content, key=key, scope=scope, tags=tags, metadata=metadata)
        if result is None:
            return web.json_response({"error": f"Memory not found: {memory_id}"}, status=404)
    else:
        result = db.save(key=key, content=content, project=project, scope=scope, tags=tags, metadata=metadata, memory_id=memory_id)
    return web.json_response({"status": "saved", "memory": result})


async def handle_ui_graph(request: web.Request) -> web.Response:
    """GET /api/graph - return memory nodes + links for graph visualization."""
    project = request.query.get("project", "")
    limit = int(request.query.get("limit", "100"))

    # Get memories as nodes
    memories = db.list_by_scope(project=project or None, limit=limit)
    nodes = []
    for m in memories:
        nodes.append({
            "id": m["id"],
            "key": m["key"],
            "scope": m.get("scope", "general"),
            "project": m.get("project", "default"),
            "tags": m.get("tags", ""),
            "preview": (m.get("content", "") or "")[:80],
        })

    # Get all links between these nodes
    node_ids = {n["id"] for n in nodes}
    all_links = []
    for nid in node_ids:
        links_data = db.get_links(nid)
        for link in links_data.get("outgoing", []):
            if link["target_id"] in node_ids:
                all_links.append({
                    "source": link["source_id"],
                    "target": link["target_id"],
                    "relation": link.get("relation", "related"),
                })

    # Also include file structure nodes from all projects
    projects_seen = {n.get("project", "default") for n in nodes}
    for proj in projects_seen:
        try:
            proj_files = db.list_files(project=proj, limit=200)
            for f in proj_files:
                fid = f"file::{f['id']}"
                # Avoid duplicates
                if any(n["id"] == fid for n in nodes):
                    continue
                nodes.append({
                    "id": fid,
                    "key": f.get("file_path", "unknown"),
                    "scope": "file",
                    "project": f.get("project", proj),
                    "tags": f"lang:{f.get('language','')}",
                    "preview": f.get("description", "")[:100],
                    "is_file": True,
                })
                # Link to project-init memories
                for mem_node in nodes:
                    if not mem_node.get("is_file") and mem_node.get("project") == proj:
                        if mem_node.get("scope") in ("project-init", "file-structure"):
                            all_links.append({
                                "source": mem_node["id"],
                                "target": fid,
                                "relation": "contains",
                            })
                            break
        except Exception:
            pass

    return web.json_response({"nodes": nodes, "links": all_links})


def _enrich_memory_links(links: dict) -> dict:
    """Resolve link peer IDs to human-readable keys for the UI."""

    def _peer(row: dict, id_field: str) -> dict:
        peer_id = row.get(id_field, "")
        peer = db.load(peer_id) if peer_id else None
        return {
            **dict(row),
            "peer_id": peer_id,
            "peer_key": (peer or {}).get("key", peer_id[:12] + "…" if peer_id else "?"),
            "peer_scope": (peer or {}).get("scope", ""),
            "peer_preview": ((peer or {}).get("content", "") or "")[:100],
        }

    return {
        "outgoing": [_peer(r, "target_id") for r in links.get("outgoing", [])],
        "incoming": [_peer(r, "source_id") for r in links.get("incoming", [])],
    }


def _group_symbols(symbols: list) -> dict:
    """Group code symbols by kind for nested UI display."""
    groups: dict[str, list] = {}
    for sym in symbols or []:
        kind = sym.get("kind", "other") or "other"
        groups.setdefault(kind, []).append(sym)
    for kind in groups:
        groups[kind].sort(key=lambda s: s.get("line", 0))
    return groups


def _file_tree_node() -> dict:
    return {"name": "", "type": "dir", "path": "", "_children": {}}


def _insert_file_into_tree(root: dict, file_row: dict) -> None:
    """Insert a file leaf into a nested directory tree."""
    rel = file_row.get("file_path", "").replace("\\", "/")
    parts = [p for p in rel.split("/") if p]
    if not parts:
        return
    node = root
    built_path: list[str] = []
    for i, part in enumerate(parts):
        built_path.append(part)
        path_str = "/".join(built_path)
        if i == len(parts) - 1:
            node["_children"][part] = {
                "name": part,
                "type": "file",
                "path": path_str,
                "id": f"file::{file_row['id']}",
                "kind": "file",
                "key": rel,
                "language": file_row.get("language", ""),
                "preview": (file_row.get("description", "") or "")[:120],
                "symbol_count": len(file_row.get("symbols") or []),
            }
        else:
            if part not in node["_children"]:
                node["_children"][part] = {
                    "name": part,
                    "type": "dir",
                    "path": path_str,
                    "_children": {},
                }
            node = node["_children"][part]


def _finalize_tree(node: dict) -> dict:
    """Convert internal _children dicts to sorted children arrays."""
    if node.get("type") == "file":
        return {k: v for k, v in node.items() if not k.startswith("_")}
    children = node.get("_children", {})
    finalized = []
    for name in sorted(children.keys(), key=lambda x: (children[x].get("type") != "dir", x.lower())):
        finalized.append(_finalize_tree(children[name]))
    out = {k: v for k, v in node.items() if not k.startswith("_")}
    out["children"] = finalized
    out["child_count"] = len(finalized)
    return out


STRUCTURE_SCOPES = frozenset({
    "project-init", "file-structure", "architecture", "git-history",
})
STRUCTURE_PRIORITY = {
    "directory-tree": 0,
    "project-overview": 1,
    "file-structure-summary": 2,
    "processed-changes": 3,
}


def _canonical_projects(stats: dict) -> list[str]:
    """Merge project names that differ only by case."""
    groups: dict[str, list[tuple[str, int]]] = {}
    for p in stats.get("projects", []):
        key = p["project"].lower()
        groups.setdefault(key, []).append((p["project"], p["cnt"]))
    canonical = []
    for variants in groups.values():
        variants.sort(key=lambda x: (-x[1], x[0]))
        canonical.append(variants[0][0])
    canonical.sort(key=str.lower)
    return canonical


def _project_aliases(canonical: str, all_names: list[str]) -> list[str]:
    low = canonical.lower()
    return [n for n in all_names if n.lower() == low] or [canonical]


def _memory_leaf(m: dict, pname: str) -> dict:
    return {
        "name": m.get("key", "?"),
        "type": "memory",
        "id": m["id"],
        "kind": "memory",
        "key": m.get("key", ""),
        "scope": m.get("scope", "general"),
        "project": pname,
        "preview": (m.get("content", "") or "")[:120],
        "tags": m.get("tags", ""),
        "updated_at": m.get("updated_at", ""),
    }


async def handle_ui_overview(request: web.Request) -> web.Response:
    """GET /api/overview - key structure memories for dashboard auto-open."""
    db.ensure_connected()
    stats = db.stats()
    all_names = [p["project"] for p in stats.get("projects", [])]
    highlights = []
    directory_tree_id = None
    project_overview_id = None

    for canonical in _canonical_projects(stats):
        for alias in _project_aliases(canonical, all_names):
            for m in db.list_by_scope(project=alias, limit=200):
                if m.get("scope") not in STRUCTURE_SCOPES:
                    continue
                key = m.get("key", "")
                highlights.append({
                    "id": m["id"],
                    "key": key,
                    "scope": m.get("scope"),
                    "project": canonical,
                    "preview": (m.get("content", "") or "")[:200],
                    "content_length": len(m.get("content", "") or ""),
                })
                if key == "directory-tree":
                    directory_tree_id = m["id"]
                elif key == "project-overview":
                    project_overview_id = m["id"]

    highlights.sort(key=lambda h: (
        STRUCTURE_PRIORITY.get(h["key"], 99),
        h.get("scope", ""),
        h.get("key", ""),
    ))

    file_count = stats.get("files_tracked", 0)
    return web.json_response({
        "projects": _canonical_projects(stats),
        "directory_tree_id": directory_tree_id,
        "project_overview_id": project_overview_id,
        "structure_highlights": highlights[:20],
        "files_tracked": file_count,
        "stats": stats,
    })


async def handle_ui_tree(request: web.Request) -> web.Response:
    """GET /api/tree - hierarchical project → scope / directory tree."""
    db.ensure_connected()
    project = request.query.get("project", "")
    kind = request.query.get("kind", "all")
    search = request.query.get("search", "").strip().lower()
    limit = min(int(request.query.get("limit", "500")), 1000)

    stats = db.stats()
    all_names = [p["project"] for p in stats.get("projects", [])]
    if project:
        canonical_list = [project]
    else:
        canonical_list = _canonical_projects(stats)
    if not canonical_list:
        canonical_list = ["default"]

    tree_projects = []
    flat_index: list[dict] = []

    for canonical in canonical_list:
        aliases = _project_aliases(canonical, all_names)
        proj_node: dict = {
            "name": canonical,
            "type": "project",
            "path": canonical,
            "aliases": aliases,
            "children": [],
        }

        # Collect memories from all aliases (dedupe by id)
        seen_mem: set[str] = set()
        all_memories: list[dict] = []
        for alias in aliases:
            for m in db.list_by_scope(project=alias, limit=limit):
                if m["id"] in seen_mem:
                    continue
                seen_mem.add(m["id"])
                hay = f"{m.get('key', '')} {m.get('content', '')}".lower()
                if search and search not in hay:
                    continue
                all_memories.append(m)

        structure_mems: list[dict] = []
        knowledge_scopes: dict[str, list] = {}

        if kind in ("all", "memories"):
            for m in all_memories:
                leaf = _memory_leaf(m, canonical)
                flat_index.append(leaf)
                scope = m.get("scope", "general")
                if scope in STRUCTURE_SCOPES:
                    structure_mems.append(leaf)
                else:
                    knowledge_scopes.setdefault(scope, []).append(leaf)

            structure_mems.sort(
                key=lambda x: (STRUCTURE_PRIORITY.get(x["key"], 99), x["key"])
            )

            if structure_mems:
                proj_node["children"].append({
                    "name": "Project structure",
                    "type": "section",
                    "path": f"{canonical}/__structure",
                    "section": "structure",
                    "child_count": len(structure_mems),
                    "children": structure_mems,
                })

            for scope_name in sorted(knowledge_scopes.keys()):
                mems = knowledge_scopes[scope_name]
                proj_node["children"].append({
                    "name": scope_name,
                    "type": "scope",
                    "path": f"{canonical}/{scope_name}",
                    "scope": scope_name,
                    "child_count": len(mems),
                    "children": mems,
                })

        if kind in ("all", "files"):
            seen_files: set[str] = set()
            merged_files: list[dict] = []
            for alias in aliases:
                for f in db.list_files(project=alias, search=search or None, limit=limit):
                    fdict = f if isinstance(f, dict) else db._fs_row_to_dict(f)
                    fp = fdict.get("file_path", "")
                    if fp in seen_files:
                        continue
                    seen_files.add(fp)
                    merged_files.append(fdict)

            root = _file_tree_node()
            for fdict in merged_files:
                _insert_file_into_tree(root, fdict)
            file_tree = _finalize_tree(root)
            if file_tree.get("children"):
                file_leaves = []
                for fdict in merged_files:
                    leaf = {
                        "id": f"file::{fdict['id']}",
                        "kind": "file",
                        "key": fdict.get("file_path", ""),
                        "name": Path(fdict.get("file_path", "")).name,
                        "scope": "file",
                        "project": canonical,
                        "preview": (fdict.get("description", "") or "")[:120],
                    }
                    file_leaves.append(leaf)
                    flat_index.append(leaf)

                proj_node["children"].append({
                    "name": f"Source files ({len(merged_files)})",
                    "type": "section",
                    "path": f"{canonical}/__files",
                    "section": "files",
                    "child_count": len(merged_files),
                    "children": file_tree["children"],
                })

        if proj_node["children"]:
            proj_node["child_count"] = sum(
                c.get("child_count", len(c.get("children", [])))
                for c in proj_node["children"]
            )
            tree_projects.append(proj_node)

    return web.json_response({
        "projects": tree_projects,
        "flat_index": flat_index,
        "total": len(flat_index),
        "canonical_projects": canonical_list,
    })


async def handle_ui_browse(request: web.Request) -> web.Response:
    """GET /api/browse - list memories and/or files for the Browse panel."""
    db.ensure_connected()
    project = request.query.get("project", "")
    scope = request.query.get("scope", "")
    kind = request.query.get("kind", "all")
    search = request.query.get("search", "").strip()
    limit = min(int(request.query.get("limit", "200")), 500)

    items: list[dict] = []

    if kind in ("all", "memories"):
        memories = db.list_by_scope(
            project=project or None,
            scope=scope or None,
            limit=limit,
        )
        for m in memories:
            hay = f"{m.get('key', '')} {m.get('content', '')} {m.get('tags', '')}".lower()
            if search and search.lower() not in hay:
                continue
            items.append({
                "id": m["id"],
                "kind": "memory",
                "key": m.get("key", ""),
                "scope": m.get("scope", "general"),
                "project": m.get("project", "default"),
                "tags": m.get("tags", ""),
                "preview": (m.get("content", "") or "")[:160],
                "updated_at": m.get("updated_at", ""),
            })

    if kind in ("all", "files"):
        projects = [project] if project else [
            p["project"] for p in db.stats().get("projects", [])
        ]
        if not projects:
            projects = ["default"]
        per_project = max(10, limit // max(len(projects), 1))
        for proj in projects:
            files = db.list_files(
                project=proj,
                search=search or None,
                limit=per_project,
            )
            for f in files:
                items.append({
                    "id": f"file::{f['id']}",
                    "kind": "file",
                    "key": f.get("file_path", ""),
                    "scope": "file",
                    "project": f.get("project", proj),
                    "tags": f"lang:{f.get('language', '')}",
                    "preview": (f.get("description", "") or "")[:160],
                    "updated_at": f.get("updated_at", ""),
                    "language": f.get("language", ""),
                })

    items.sort(key=lambda x: x.get("updated_at", ""), reverse=True)
    return web.json_response({
        "items": items[:limit],
        "total": len(items),
        "filters": {"project": project, "scope": scope, "kind": kind, "search": search},
    })


async def handle_ui_memory(request: web.Request) -> web.Response:
    """GET /api/memory/{id} - full memory content for detail view."""
    db.ensure_connected()
    memory_id = request.match_info.get("id", "")
    mem = db.load(memory_id)
    if not mem:
        return web.json_response({"error": "Memory not found"}, status=404)
    links = db.get_links(memory_id)
    enriched = _enrich_memory_links(links)
    # Related memories in same scope
    scope = mem.get("scope", "")
    related = db.list_by_scope(project=mem.get("project"), scope=scope, limit=8)
    related = [r for r in related if r["id"] != memory_id][:5]
    return web.json_response({
        "memory": mem,
        "links": enriched,
        "related_same_scope": [
            {"id": r["id"], "key": r.get("key"), "scope": r.get("scope"), "preview": (r.get("content") or "")[:80]}
            for r in related
        ],
    })


async def handle_ui_file(request: web.Request) -> web.Response:
    """GET /api/file/{id} - full file metadata for detail view."""
    db.ensure_connected()
    fid = request.match_info.get("id", "")
    row = db.sqlite.execute(
        "SELECT * FROM file_structure WHERE id=?", (fid,)
    ).fetchone()
    if not row:
        return web.json_response({"error": "File not found"}, status=404)
    f = db._fs_row_to_dict(row)
    project = f.get("project", "")
    file_path = f.get("file_path", "")
    parent = str(Path(file_path).parent).replace("\\", "/")

    # Siblings in same directory
    siblings = []
    if parent and parent != ".":
        srows = db.sqlite.execute(
            "SELECT id, file_path, language, description FROM file_structure "
            "WHERE project=? AND id!=? AND (file_path LIKE ? OR file_path LIKE ?) "
            "ORDER BY file_path LIMIT 30",
            (project, fid, parent + "/%", parent + "\\%"),
        ).fetchall()
        siblings = [
            {
                "id": f"file::{r['id']}",
                "file_path": r["file_path"],
                "language": r["language"],
                "preview": (r["description"] or "")[:60],
            }
            for r in srows
        ]

    # Memories referencing this file path
    mem_refs = db.sqlite.execute(
        "SELECT id, key, scope, content FROM memories "
        "WHERE archived=0 AND project=? AND (content LIKE ? OR key LIKE ?) "
        "ORDER BY updated_at DESC LIMIT 5",
        (project, f"%{file_path}%", f"%{Path(file_path).name}%"),
    ).fetchall()
    memory_refs = [
        {"id": r["id"], "key": r["key"], "scope": r["scope"], "preview": (r["content"] or "")[:80]}
        for r in mem_refs
    ]

    return web.json_response({
        "file": f,
        "symbol_groups": _group_symbols(f.get("symbols") or []),
        "imports": f.get("imports") or [],
        "breadcrumbs": ["", project] + [p for p in file_path.replace("\\", "/").split("/") if p],
        "siblings": siblings,
        "related_memories": memory_refs,
    })


def create_ui_app() -> web.Application:
    """Create the UI aiohttp app (legacy helper)."""
    app = web.Application()
    _register_ui_routes(app)
    app.router.add_get("/health", handle_health)
    return app


async def run_ui_server():
    """Deprecated: use run_http_servers(). Kept for compatibility."""
    await run_http_servers()


# ===================================================================
# MAIN ENTRY POINT
# ===================================================================


async def _dream_loop():
    """Periodically run QuantumStorage 'dream' consolidation on the HTTP loop.
    Project-focused: targets the configured project when one is set."""
    interval = max(60.0, config.dream_interval)
    # First pass is delayed so it never competes with startup bootstrap.
    await asyncio.sleep(min(interval, 300.0))
    while True:
        try:
            from quantum_storage import quantum

            root = _resolve_project_root()
            project = root.name if root else None
            loop = asyncio.get_event_loop()
            report = await loop.run_in_executor(None, lambda: quantum.dream(project))
            logger.info("Dream consolidation: %s", report)
        except Exception as e:
            logger.error("Dream consolidation failed (loop continues): %s", e)
        await asyncio.sleep(interval)


def _start_http_servers():
    """Run webhook + UI HTTP servers in a background thread with their own event loop."""
    import threading

    def _run():
        global _http_loop
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        _http_loop = loop

        async def _start_servers():
            # One combined app on UI + webhook ports so GET / always works on the
            # configured UI port even when only webhooks were expected there.
            if config.webhook_enabled or config.ui_enabled:
                try:
                    await run_http_servers()
                except Exception as e:
                    logger.error("HTTP server failed to start: %s", e)

        async def _bootstrap_safe():
            # Runs after servers are live; never allowed to kill the loop.
            try:
                await _auto_bootstrap()
            except Exception as e:
                logger.error("Auto-bootstrap failed (servers stay up): %s", e)

        try:
            # Bind HTTP servers first, then keep the loop running forever so the
            # UI/webhook stay responsive. Auto-bootstrap (project scan, embedding
            # model download, watcher) runs as a background task and must not gate
            # or crash the event loop.
            loop.run_until_complete(_start_servers())
            _http_loop_ready.set()
            loop.create_task(_bootstrap_safe())
            if config.enable_quantum and config.dream_enabled:
                loop.create_task(_dream_loop())
            loop.run_forever()
        except Exception as e:
            logger.error("HTTP server thread error: %s", e)
        finally:
            _http_loop_ready.set()

    t = threading.Thread(target=_run, daemon=True, name="memorystar-http")
    t.start()
    logger.info("HTTP servers starting in background thread...")


def main():
    """Entry point - run via `python server.py` or `memorystar` console script."""
    db.connect()
    logger.info("=" * 60)
    logger.info("  MemoryStar MCP Server starting...")
    logger.info("  Data dir:  %s", config.data_dir)
    logger.info("  SQLite:    %s", config.sqlite_path)
    logger.info("  ChromaDB:  %s", config.chroma_path)
    logger.info("  Project:   %s", config.project_path or "(not set)")
    logger.info("  Context threshold: %.0f%%", config.context_threshold * 100)
    logger.info("  Auto-sync: %s | Auto-watch: %s", config.auto_sync, config.auto_watch)
    logger.info("=" * 60)

    if config.webhook_enabled or config.ui_enabled:
        _start_http_servers()
    else:
        logger.info("HTTP servers disabled (webhook and UI are both off).")

    logger.info("MemoryStar is ready. Waiting for MCP connections...")

    try:
        mcp.run(transport="stdio")
    except KeyboardInterrupt:
        logger.info("Shutting down...")
    finally:
        db.close()
        logger.info("MemoryStar stopped.")


if __name__ == "__main__":
    main()
