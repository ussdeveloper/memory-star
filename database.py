"""
MemoryStar MCP Server
Author: Przemyslaw Lusina <usulaco.developer@gmail.com>
"""

"""
MemoryStar Database Layer
- SQLite + FTS5 for structured & full-text search
- ChromaDB for vector / semantic search
- Automatic schema creation on first connect
"""

import json
import sqlite3
import uuid
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Any

import chromadb
from chromadb.utils.embedding_functions import ONNXMiniLM_L6_V2, DefaultEmbeddingFunction

from config import config

logger = logging.getLogger("memorystar.db")

# ---------------------------------------------------------------------------
# SQLite schema - created automatically on first use
# ---------------------------------------------------------------------------
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS memories (
    id          TEXT PRIMARY KEY,
    project     TEXT NOT NULL DEFAULT 'default',
    scope       TEXT NOT NULL DEFAULT 'general',   -- e.g. architecture, dependencies, api, notes
    key         TEXT NOT NULL,                      -- short identifier / title
    content     TEXT NOT NULL DEFAULT '',           -- full text body
    metadata    TEXT NOT NULL DEFAULT '{}',         -- JSON blob for tags, links, etc.
    tags        TEXT NOT NULL DEFAULT '',           -- space-separated tags for quick filtering
    archived    INTEGER NOT NULL DEFAULT 0,         -- 0=active, 1=archived
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
    id UNINDEXED,
    project,
    scope,
    key,
    content,
    tags,
    content=memories,
    content_rowid=rowid
);

-- Triggers to keep FTS in sync
CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
    INSERT INTO memories_fts(rowid, id, project, scope, key, content, tags)
    VALUES (new.rowid, new.id, new.project, new.scope, new.key, new.content, new.tags);
END;

CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
    INSERT INTO memories_fts(memories_fts, rowid, id, project, scope, key, content, tags)
    VALUES ('delete', old.rowid, old.id, old.project, old.scope, old.key, old.content, old.tags);
END;

CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE ON memories BEGIN
    INSERT INTO memories_fts(memories_fts, rowid, id, project, scope, key, content, tags)
    VALUES ('delete', old.rowid, old.id, old.project, old.scope, old.key, old.content, old.tags);
    INSERT INTO memories_fts(rowid, id, project, scope, key, content, tags)
    VALUES (new.rowid, new.id, new.project, new.scope, new.key, new.content, new.tags);
END;

CREATE INDEX IF NOT EXISTS idx_memories_project ON memories(project);
CREATE INDEX IF NOT EXISTS idx_memories_scope  ON memories(scope);
CREATE INDEX IF NOT EXISTS idx_memories_tags   ON memories(tags);
CREATE INDEX IF NOT EXISTS idx_memories_archived ON memories(archived);
CREATE INDEX IF NOT EXISTS idx_memories_updated ON memories(updated_at);

-- Graph edges table (simple relationship links between memories)
CREATE TABLE IF NOT EXISTS memory_links (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id   TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    target_id   TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    relation    TEXT NOT NULL DEFAULT 'related',  -- e.g. depends_on, parent_of, references
    weight      REAL NOT NULL DEFAULT 1.0,
    created_at  TEXT NOT NULL,
    UNIQUE(source_id, target_id, relation)
);

CREATE INDEX IF NOT EXISTS idx_links_source ON memory_links(source_id);
CREATE INDEX IF NOT EXISTS idx_links_target ON memory_links(target_id);

-- File structure tracking - per-project file inventory with hashes & descriptions
CREATE TABLE IF NOT EXISTS file_structure (
    id          TEXT PRIMARY KEY,
    project     TEXT NOT NULL,
    file_path   TEXT NOT NULL,                     -- relative path from project root
    file_hash   TEXT NOT NULL DEFAULT '',          -- SHA256 of content (change detection)
    language    TEXT NOT NULL DEFAULT '',           -- e.g. Python, TypeScript
    description TEXT NOT NULL DEFAULT '',           -- AI-generated summary of what this file does
    symbols     TEXT NOT NULL DEFAULT '[]',         -- JSON array of {name, kind, line} (classes/functions/exports)
    imports     TEXT NOT NULL DEFAULT '[]',         -- JSON array of imported modules/files
    size_bytes  INTEGER NOT NULL DEFAULT 0,
    last_scanned TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    UNIQUE(project, file_path)
);

CREATE INDEX IF NOT EXISTS idx_fs_project ON file_structure(project);
CREATE INDEX IF NOT EXISTS idx_fs_language ON file_structure(language);
CREATE INDEX IF NOT EXISTS idx_fs_hash ON file_structure(file_hash);

-- File structure FTS index for searching file descriptions & paths
CREATE VIRTUAL TABLE IF NOT EXISTS file_structure_fts USING fts5(
    id UNINDEXED,
    project,
    file_path,
    language,
    description,
    content=file_structure,
    content_rowid=rowid
);

CREATE TRIGGER IF NOT EXISTS fs_ai AFTER INSERT ON file_structure BEGIN
    INSERT INTO file_structure_fts(rowid, id, project, file_path, language, description)
    VALUES (new.rowid, new.id, new.project, new.file_path, new.language, new.description);
END;

CREATE TRIGGER IF NOT EXISTS fs_ad AFTER DELETE ON file_structure BEGIN
    INSERT INTO file_structure_fts(file_structure_fts, rowid, id, project, file_path, language, description)
    VALUES ('delete', old.rowid, old.id, old.project, old.file_path, old.language, old.description);
END;

CREATE TRIGGER IF NOT EXISTS fs_au AFTER UPDATE ON file_structure BEGIN
    INSERT INTO file_structure_fts(file_structure_fts, rowid, id, project, file_path, language, description)
    VALUES ('delete', old.rowid, old.id, old.project, old.file_path, old.language, old.description);
    INSERT INTO file_structure_fts(rowid, id, project, file_path, language, description)
    VALUES (new.rowid, new.id, new.project, new.file_path, new.language, new.description);
END;

-- Progress tracking - milestones, tasks, status over time
CREATE TABLE IF NOT EXISTS progress_log (
    id            TEXT PRIMARY KEY,
    project       TEXT NOT NULL,
    milestone     TEXT NOT NULL,                     -- e.g. "Add auth module", "Fix memory leak"
    status        TEXT NOT NULL DEFAULT 'in-progress', -- started, in-progress, completed, blocked, abandoned
    category      TEXT NOT NULL DEFAULT 'general',   -- feature, fix, refactor, docs, test, infra
    description   TEXT NOT NULL DEFAULT '',
    branch        TEXT NOT NULL DEFAULT '',          -- git branch the task belongs to (empty = any/unknown)
    started_at    TEXT,
    completed_at  TEXT,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_progress_project ON progress_log(project);
CREATE INDEX IF NOT EXISTS idx_progress_status ON progress_log(status);
CREATE INDEX IF NOT EXISTS idx_progress_branch ON progress_log(project, branch);

-- Per-project git branch state - lets MemoryStar notice branch switches
CREATE TABLE IF NOT EXISTS branch_state (
    project         TEXT PRIMARY KEY,
    current_branch  TEXT NOT NULL DEFAULT '',
    previous_branch TEXT NOT NULL DEFAULT '',
    head_commit     TEXT NOT NULL DEFAULT '',
    switched_at     TEXT,                            -- last time the branch actually changed
    updated_at      TEXT NOT NULL
);

-- Changelog / version tracking - what changed, when, and why
CREATE TABLE IF NOT EXISTS changelog (
    id              TEXT PRIMARY KEY,
    project         TEXT NOT NULL,
    version         TEXT,                            -- e.g. "1.2.0", "v2-beta"
    change_type     TEXT NOT NULL DEFAULT 'change',  -- feature, fix, refactor, breaking, docs, perf, security
    summary         TEXT NOT NULL,                   -- one-line description
    details         TEXT NOT NULL DEFAULT '',        -- full markdown details
    files_changed   TEXT NOT NULL DEFAULT '[]',       -- JSON array of changed file paths
    related_memories TEXT NOT NULL DEFAULT '[]',      -- JSON array of related memory IDs
    created_at      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_changelog_project ON changelog(project);
CREATE INDEX IF NOT EXISTS idx_changelog_version ON changelog(version);
CREATE INDEX IF NOT EXISTS idx_changelog_type ON changelog(change_type);
CREATE INDEX IF NOT EXISTS idx_changelog_created ON changelog(created_at);
"""

# ---------------------------------------------------------------------------
# Database manager
# ---------------------------------------------------------------------------
class MemoryStarDB:
    """Manages SQLite (+FTS5) and ChromaDB stores."""

    def __init__(self):
        config.ensure_dirs()
        self._sqlite: Optional[sqlite3.Connection] = None
        self._chroma_client: Optional[chromadb.PersistentClient] = None
        self._chroma_collection: Optional[Any] = None
        self._embedding_fn: Optional[Any] = None

    # ---- connect / init ----

    def connect(self):
        """Open (or create) all stores. Called once at server startup."""
        if self._sqlite is not None:
            return
        self._init_sqlite()
        self._init_chroma()
        logger.info("MemoryStarDB connected - SQLite + ChromaDB ready.")

    def ensure_connected(self):
        """Lazy connect - safe to call from any tool or webhook handler."""
        if self._sqlite is None:
            self.connect()

    def _init_sqlite(self):
        path = Path(config.sqlite_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._sqlite = sqlite3.connect(str(path), check_same_thread=False)
        self._sqlite.row_factory = sqlite3.Row
        self._sqlite.execute("PRAGMA journal_mode=WAL;")
        self._sqlite.execute("PRAGMA foreign_keys=ON;")
        self._sqlite.executescript(SCHEMA_SQL)
        self._migrate_schema()
        self._sqlite.commit()
        logger.info("SQLite ready at %s", path)

    def _migrate_schema(self):
        """Idempotent migrations for databases created by older versions."""
        # progress_log.branch was added for per-branch task tracking.
        cols = {r["name"] for r in self._sqlite.execute("PRAGMA table_info(progress_log)").fetchall()}
        if "branch" not in cols:
            self._sqlite.execute(
                "ALTER TABLE progress_log ADD COLUMN branch TEXT NOT NULL DEFAULT ''"
            )
            self._sqlite.execute(
                "CREATE INDEX IF NOT EXISTS idx_progress_branch ON progress_log(project, branch)"
            )
            logger.info("Migrated progress_log: added 'branch' column")

    def _init_chroma(self):
        self._chroma_client = chromadb.PersistentClient(path=config.chroma_path)
        # Use ONNX-based embedding - no PyTorch/sentence-transformers required
        try:
            self._embedding_fn = ONNXMiniLM_L6_V2(preferred_providers=["CPUExecutionProvider"])
            logger.info("ChromaDB embedding: ONNX MiniLM-L6-v2")
        except Exception:
            logger.warning(
                "Could not load ONNX embedding model. Falling back to Chroma default."
            )
            self._embedding_fn = DefaultEmbeddingFunction()

        self._chroma_collection = self._chroma_client.get_or_create_collection(
            name="memorystar_memories",
            embedding_function=self._embedding_fn,
            metadata={"hnsw:space": "cosine"},
        )
        logger.info("ChromaDB ready at %s", config.chroma_path)

    @property
    def sqlite(self) -> sqlite3.Connection:
        self.ensure_connected()
        return self._sqlite

    @property
    def chroma(self) -> chromadb.PersistentClient:
        self.ensure_connected()
        return self._chroma_client

    @property
    def collection(self):
        self.ensure_connected()
        return self._chroma_collection

    # ---- CRUD operations ----

    def save(
        self,
        key: str,
        content: str,
        project: str = "default",
        scope: str = "general",
        metadata: Optional[dict] = None,
        tags: str = "",
        memory_id: Optional[str] = None,
    ) -> dict:
        """Create or overwrite a memory entry."""
        mid = memory_id or str(uuid.uuid4())
        now = _now_iso()
        meta_json = json.dumps(metadata or {}, ensure_ascii=False)

        # Quota check
        if config.quota_max_memories > 0:
            count = self.sqlite.execute("SELECT COUNT(*) FROM memories WHERE archived=0").fetchone()[0]
            if count >= config.quota_max_memories:
                logger.warning("Memory quota reached: %d/%d", count, config.quota_max_memories)

        # Upsert in SQLite
        self.sqlite.execute(
            """
            INSERT INTO memories(id, project, scope, key, content, metadata, tags, archived, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                project=excluded.project, scope=excluded.scope, key=excluded.key,
                content=excluded.content, metadata=excluded.metadata,
                tags=excluded.tags, updated_at=excluded.updated_at
            """,
            (mid, project, scope, key, content, meta_json, tags, now, now),
        )
        self.sqlite.commit()

        # Upsert in ChromaDB (vector embedding)
        try:
            self.collection.upsert(
                ids=[mid],
                documents=[content],
                metadatas=[{
                    "project": project,
                    "scope": scope,
                    "key": key,
                    "tags": tags,
                }],
            )
        except Exception as e:
            logger.warning("ChromaDB upsert failed (non-fatal): %s", e)

        return self._row_to_dict(mid)

    def load(self, memory_id: str) -> Optional[dict]:
        """Load a single memory by ID."""
        row = self.sqlite.execute(
            "SELECT * FROM memories WHERE id=? AND archived=0", (memory_id,)
        ).fetchone()
        return self._row_to_dict(row) if row else None

    def update(
        self,
        memory_id: str,
        content: Optional[str] = None,
        key: Optional[str] = None,
        scope: Optional[str] = None,
        metadata: Optional[dict] = None,
        tags: Optional[str] = None,
    ) -> Optional[dict]:
        """Partially update an existing memory entry."""
        existing = self.load(memory_id)
        if not existing:
            return None

        new_content = content if content is not None else existing["content"]
        new_key = key if key is not None else existing["key"]
        new_scope = scope if scope is not None else existing["scope"]
        new_metadata = (
            json.dumps(metadata, ensure_ascii=False)
            if metadata is not None
            else json.dumps(existing["metadata"], ensure_ascii=False)
        )
        new_tags = tags if tags is not None else existing["tags"]
        now = _now_iso()

        self.sqlite.execute(
            """
            UPDATE memories
            SET content=?, key=?, scope=?, metadata=?, tags=?, updated_at=?
            WHERE id=? AND archived=0
            """,
            (new_content, new_key, new_scope, new_metadata, new_tags, now, memory_id),
        )
        self.sqlite.commit()

        # Update vector
        try:
            self.collection.update(
                ids=[memory_id],
                documents=[new_content],
                metadatas=[{
                    "project": existing["project"],
                    "scope": new_scope,
                    "key": new_key,
                    "tags": new_tags,
                }],
            )
        except Exception as e:
            logger.warning("ChromaDB update failed (non-fatal): %s", e)

        return self.load(memory_id)

    def archive(self, memory_id: str) -> bool:
        """Archive (soft-delete) a memory."""
        cur = self.sqlite.execute(
            "UPDATE memories SET archived=1, updated_at=? WHERE id=? AND archived=0",
            (_now_iso(), memory_id),
        )
        self.sqlite.commit()
        if cur.rowcount > 0:
            try:
                self.collection.delete(ids=[memory_id])
            except Exception as e:
                logger.warning("ChromaDB delete on archive failed (non-fatal): %s", e)
            return True
        return False

    def unarchive(self, memory_id: str) -> bool:
        """Restore an archived memory."""
        cur = self.sqlite.execute(
            "UPDATE memories SET archived=0, updated_at=? WHERE id=? AND archived=1",
            (_now_iso(), memory_id),
        )
        self.sqlite.commit()
        if cur.rowcount > 0:
            existing = self.load(memory_id)
            if existing:
                try:
                    self.collection.upsert(
                        ids=[memory_id],
                        documents=[existing["content"]],
                        metadatas=[{
                            "project": existing["project"],
                            "scope": existing["scope"],
                            "key": existing["key"],
                            "tags": existing["tags"],
                        }],
                    )
                except Exception as e:
                    logger.warning("ChromaDB re-add on unarchive failed: %s", e)
            return True
        return False

    # ---- Search ----

    def search_text(
        self,
        query: str,
        project: Optional[str] = None,
        scope: Optional[str] = None,
        tags: Optional[str] = None,
        limit: int = 10,
        include_archived: bool = False,
    ) -> list[dict]:
        """Full-text search via FTS5 with optional filters."""
        conditions = []
        params: list = []

        if not include_archived:
            conditions.append("m.archived = 0")

        if project:
            conditions.append("m.project = ?")
            params.append(project)
        if scope:
            conditions.append("m.scope = ?")
            params.append(scope)
        if tags:
            for tag in tags.split():
                conditions.append("m.tags LIKE ?")
                params.append(f"%{tag}%")

        where = " AND ".join(conditions) if conditions else "1=1"

        # Escape FTS5 query: double any double-quotes, then wrap in quotes for phrase search
        safe_query = query.replace('"', '""')
        # Use simple token matching via FTS5 - wrap each word for partial matching
        fts_query = " OR ".join(
            f'"{word}"' for word in safe_query.split() if word
        )
        if not fts_query:
            fts_query = f'"{safe_query}"'

        sql = f"""
            SELECT m.*, rank
            FROM memories_fts f
            JOIN memories m ON m.rowid = f.rowid
            WHERE memories_fts MATCH ? AND {where}
            ORDER BY rank
            LIMIT ?
        """
        params_all = [fts_query] + params + [limit]

        rows = self.sqlite.execute(sql, params_all).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def search_semantic(
        self,
        query: str,
        project: Optional[str] = None,
        scope: Optional[str] = None,
        limit: int = 10,
    ) -> list[dict]:
        """Semantic (vector) search via ChromaDB, then enrich with SQLite data."""
        where_filter: dict = {}
        if project:
            where_filter["project"] = project
        if scope:
            where_filter["scope"] = scope

        try:
            results = self.collection.query(
                query_texts=[query],
                n_results=limit,
                where=where_filter if where_filter else None,
                include=["documents", "metadatas", "distances"],
            )
        except Exception as e:
            logger.error("Semantic search failed: %s", e)
            return []

        output = []
        if results and results.get("ids") and results["ids"][0]:
            for i, mid in enumerate(results["ids"][0]):
                row = self.sqlite.execute(
                    "SELECT * FROM memories WHERE id=? AND archived=0", (mid,)
                ).fetchone()
                if row:
                    item = self._row_to_dict(row)
                    item["_distance"] = (
                        results["distances"][0][i]
                        if results.get("distances")
                        else None
                    )
                    output.append(item)

        return output

    def search_combined(
        self,
        query: str,
        project: Optional[str] = None,
        scope: Optional[str] = None,
        tags: Optional[str] = None,
        limit: int = 10,
    ) -> dict:
        """Run both text + semantic search and merge results."""
        text_results = self.search_text(query, project, scope, tags, limit)
        semantic_results = self.search_semantic(query, project, scope, limit)

        # Merge by ID, semantic first then text
        seen = set()
        merged = []
        for r in semantic_results:
            if r["id"] not in seen:
                r["_source"] = "semantic"
                merged.append(r)
                seen.add(r["id"])
        for r in text_results:
            if r["id"] not in seen:
                r["_source"] = "text"
                merged.append(r)
                seen.add(r["id"])

        return {"results": merged[:limit], "total": len(merged)}

    # ---- Graph links ----

    def link(self, source_id: str, target_id: str, relation: str = "related", weight: float = 1.0) -> bool:
        """Create a directed link between two memories."""
        try:
            self.sqlite.execute(
                """
                INSERT OR REPLACE INTO memory_links(source_id, target_id, relation, weight, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (source_id, target_id, relation, weight, _now_iso()),
            )
            self.sqlite.commit()
            return True
        except sqlite3.IntegrityError:
            logger.warning("Link failed - one or both IDs do not exist.")
            return False

    def get_links(self, memory_id: str) -> dict:
        """Get all links (incoming & outgoing) for a memory."""
        outgoing = self.sqlite.execute(
            "SELECT * FROM memory_links WHERE source_id=?",
            (memory_id,),
        ).fetchall()
        incoming = self.sqlite.execute(
            "SELECT * FROM memory_links WHERE target_id=?",
            (memory_id,),
        ).fetchall()
        return {
            "outgoing": [dict(r) for r in outgoing],
            "incoming": [dict(r) for r in incoming],
        }

    # ---- listing & stats ----

    def list_by_scope(
        self,
        project: Optional[str] = None,
        scope: Optional[str] = None,
        include_archived: bool = False,
        limit: int = 50,
    ) -> list[dict]:
        """List memories, optionally filtered."""
        conditions = []
        params: list = []
        if not include_archived:
            conditions.append("archived = 0")
        if project:
            conditions.append("project = ?")
            params.append(project)
        if scope:
            conditions.append("scope = ?")
            params.append(scope)

        where = " AND ".join(conditions) if conditions else "1=1"
        rows = self.sqlite.execute(
            f"SELECT * FROM memories WHERE {where} ORDER BY updated_at DESC LIMIT ?",
            params + [limit],
        ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def stats(self) -> dict:
        """Quick stats about the database."""
        total = self.sqlite.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
        active = self.sqlite.execute("SELECT COUNT(*) FROM memories WHERE archived=0").fetchone()[0]
        archived = self.sqlite.execute("SELECT COUNT(*) FROM memories WHERE archived=1").fetchone()[0]
        links = self.sqlite.execute("SELECT COUNT(*) FROM memory_links").fetchone()[0]

        projects = self.sqlite.execute(
            "SELECT project, COUNT(*) as cnt FROM memories GROUP BY project ORDER BY cnt DESC"
        ).fetchall()
        scopes = self.sqlite.execute(
            "SELECT scope, COUNT(*) as cnt FROM memories GROUP BY scope ORDER BY cnt DESC"
        ).fetchall()

        try:
            chroma_count = self.collection.count()
        except Exception:
            chroma_count = -1

        files_tracked = self.sqlite.execute("SELECT COUNT(*) FROM file_structure").fetchone()[0]
        milestones = self.sqlite.execute("SELECT COUNT(*) FROM progress_log").fetchone()[0]
        changelog_entries = self.sqlite.execute("SELECT COUNT(*) FROM changelog").fetchone()[0]

        return {
            "total_memories": total,
            "active": active,
            "archived": archived,
            "total_links": links,
            "files_tracked": files_tracked,
            "milestones": milestones,
            "changelog_entries": changelog_entries,
            "chroma_vectors": chroma_count,
            "projects": [dict(r) for r in projects],
            "scopes": [dict(r) for r in scopes],
        }

    # ---- file structure tracking ----

    def upsert_file(
        self,
        project: str,
        file_path: str,
        file_hash: str = "",
        language: str = "",
        description: str = "",
        symbols: Optional[list] = None,
        imports: Optional[list] = None,
        size_bytes: int = 0,
    ) -> dict:
        """Insert or update a file entry. Returns the row as dict."""
        fid = str(uuid.uuid4())
        now = _now_iso()
        sym_json = json.dumps(symbols or [], ensure_ascii=False)
        imp_json = json.dumps(imports or [], ensure_ascii=False)

        # Quota check
        if config.quota_max_files > 0:
            count = self.sqlite.execute(
                "SELECT COUNT(*) FROM file_structure WHERE project=?", (project,)
            ).fetchone()[0]
            if count >= config.quota_max_files:
                logger.warning("File quota reached for '%s': %d/%d", project, count, config.quota_max_files)

        # Try insert, on conflict update
        self.sqlite.execute(
            """
            INSERT INTO file_structure(id, project, file_path, file_hash, language, description,
                                       symbols, imports, size_bytes, last_scanned, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(project, file_path) DO UPDATE SET
                file_hash=excluded.file_hash,
                language=excluded.language,
                description=excluded.description,
                symbols=excluded.symbols,
                imports=excluded.imports,
                size_bytes=excluded.size_bytes,
                last_scanned=excluded.last_scanned,
                updated_at=excluded.updated_at
            """,
            (fid, project, file_path, file_hash, language, description,
             sym_json, imp_json, size_bytes, now, now, now),
        )
        self.sqlite.commit()
        row = self.sqlite.execute(
            "SELECT * FROM file_structure WHERE project=? AND file_path=?",
            (project, file_path),
        ).fetchone()
        return self._fs_row_to_dict(row) if row else {}

    def get_file_hash(self, project: str, file_path: str) -> Optional[str]:
        """Get the stored hash for a file (for change detection)."""
        row = self.sqlite.execute(
            "SELECT file_hash FROM file_structure WHERE project=? AND file_path=?",
            (project, file_path),
        ).fetchone()
        return row["file_hash"] if row else None

    def get_file_info(self, project: str, file_path: str) -> Optional[dict]:
        """Get full stored info for a single file."""
        row = self.sqlite.execute(
            "SELECT * FROM file_structure WHERE project=? AND file_path=?",
            (project, file_path),
        ).fetchone()
        return self._fs_row_to_dict(row) if row else None

    def list_files(
        self,
        project: str,
        language: Optional[str] = None,
        search: Optional[str] = None,
        changed_only: bool = False,
        limit: int = 100,
    ) -> list[dict]:
        """List tracked files, optionally filtered."""
        if search:
            conditions = ["f.project = ?", "file_structure_fts MATCH ?"]
            params: list = [project, search]
            sql = """
                SELECT f.* FROM file_structure_fts ft
                JOIN file_structure f ON f.rowid = ft.rowid
                WHERE {}
                ORDER BY rank
                LIMIT ?
            """.format(" AND ".join(conditions))
            rows = self.sqlite.execute(sql, params + [limit]).fetchall()
        else:
            conditions = ["project = ?"]
            params = [project]
            if language:
                conditions.append("language = ?")
                params.append(language)
            sql = f"""
                SELECT * FROM file_structure
                WHERE {' AND '.join(conditions)}
                ORDER BY file_path
                LIMIT ?
            """
            rows = self.sqlite.execute(sql, params + [limit]).fetchall()

        return [self._fs_row_to_dict(r) for r in rows]

    def get_changed_files(self, project: str, current_hashes: dict) -> dict:
        """
        Compare current file hashes against stored hashes.
        Returns {added: [...], modified: [...], deleted: [...], unchanged: int}
        """
        # Get all stored paths for this project
        stored_rows = self.sqlite.execute(
            "SELECT file_path, file_hash FROM file_structure WHERE project=?",
            (project,),
        ).fetchall()
        stored_map = {r["file_path"]: r["file_hash"] for r in stored_rows}

        added = []
        modified = []
        unchanged = 0

        for path, h in current_hashes.items():
            if path not in stored_map:
                added.append(path)
            elif stored_map[path] != h:
                modified.append(path)
            else:
                unchanged += 1

        deleted = [p for p in stored_map if p not in current_hashes]

        return {
            "added": added,
            "modified": modified,
            "deleted": deleted,
            "unchanged": unchanged,
        }

    def delete_file(self, project: str, file_path: str) -> bool:
        """Remove a file entry from tracking."""
        cur = self.sqlite.execute(
            "DELETE FROM file_structure WHERE project=? AND file_path=?",
            (project, file_path),
        )
        self.sqlite.commit()
        return cur.rowcount > 0

    def file_stats(self, project: str) -> dict:
        """Stats about tracked files for a project."""
        total = self.sqlite.execute(
            "SELECT COUNT(*) FROM file_structure WHERE project=?", (project,)
        ).fetchone()[0]
        by_lang = self.sqlite.execute(
            "SELECT language, COUNT(*) as cnt FROM file_structure WHERE project=? GROUP BY language ORDER BY cnt DESC",
            (project,),
        ).fetchall()
        total_size = self.sqlite.execute(
            "SELECT COALESCE(SUM(size_bytes), 0) FROM file_structure WHERE project=?", (project,)
        ).fetchone()[0]

        return {
            "project": project,
            "total_files": total,
            "total_size_bytes": total_size,
            "by_language": [dict(r) for r in by_lang],
        }

    def _fs_row_to_dict(self, row) -> dict:
        """Convert a file_structure row (or id) to dict."""
        if isinstance(row, str):
            row = self.sqlite.execute(
                "SELECT * FROM file_structure WHERE id=?", (row,)
            ).fetchone()
        if row is None:
            return {}
        d = dict(row)
        for field in ("symbols", "imports"):
            try:
                d[field] = json.loads(d.get(field, "[]"))
            except (json.JSONDecodeError, TypeError):
                d[field] = []
        return d

    # ---- progress tracking ----

    def progress_add(
        self,
        project: str,
        milestone: str,
        status: str = "in-progress",
        category: str = "general",
        description: str = "",
        branch: str = "",
    ) -> dict:
        """Add a new progress milestone."""
        pid = str(uuid.uuid4())
        now = _now_iso()
        # Quota check
        if config.quota_max_progress > 0:
            count = self.sqlite.execute(
                "SELECT COUNT(*) FROM progress_log WHERE project=?", (project,)
            ).fetchone()[0]
            if count >= config.quota_max_progress:
                logger.warning("Progress quota reached for '%s': %d/%d", project, count, config.quota_max_progress)

        self.sqlite.execute(
            """INSERT INTO progress_log(id, project, milestone, status, category, description,
               branch, started_at, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (pid, project, milestone, status, category, description, branch or "", now, now, now),
        )
        self.sqlite.commit()
        return self._progress_row_to_dict(pid)

    def progress_update(self, progress_id: str, status: str, description: str = "") -> Optional[dict]:
        """Update milestone status. Sets completed_at when status='completed'."""
        row = self.sqlite.execute("SELECT * FROM progress_log WHERE id=?", (progress_id,)).fetchone()
        if not row:
            return None
        now = _now_iso()
        completed = row["completed_at"]
        if status == "completed" and not completed:
            completed = now
        desc = description if description else row["description"]
        self.sqlite.execute(
            "UPDATE progress_log SET status=?, description=?, completed_at=?, updated_at=? WHERE id=?",
            (status, desc, completed, now, progress_id),
        )
        self.sqlite.commit()
        return self._progress_row_to_dict(progress_id)

    def progress_list(
        self,
        project: str,
        status: Optional[str] = None,
        category: Optional[str] = None,
        limit: int = 50,
        branch: Optional[str] = None,
    ) -> list[dict]:
        """List milestones for a project, optionally filtered."""
        conds = ["project = ?"]
        params: list = [project]
        if status:
            conds.append("status = ?")
            params.append(status)
        if category:
            conds.append("category = ?")
            params.append(category)
        if branch is not None:
            conds.append("branch = ?")
            params.append(branch)
        rows = self.sqlite.execute(
            f"SELECT * FROM progress_log WHERE {' AND '.join(conds)} ORDER BY updated_at DESC LIMIT ?",
            params + [limit],
        ).fetchall()
        return [self._progress_row_to_dict(r) for r in rows]

    def progress_stats(self, project: str) -> dict:
        """Aggregated progress stats for a project."""
        total = self.sqlite.execute("SELECT COUNT(*) FROM progress_log WHERE project=?", (project,)).fetchone()[0]
        by_status = self.sqlite.execute(
            "SELECT status, COUNT(*) as cnt FROM progress_log WHERE project=? GROUP BY status", (project,)
        ).fetchall()
        by_category = self.sqlite.execute(
            "SELECT category, COUNT(*) as cnt FROM progress_log WHERE project=? GROUP BY category", (project,)
        ).fetchall()
        return {
            "project": project,
            "total_milestones": total,
            "by_status": [dict(r) for r in by_status],
            "by_category": [dict(r) for r in by_category],
        }

    def _progress_row_to_dict(self, row) -> dict:
        if isinstance(row, str):
            row = self.sqlite.execute("SELECT * FROM progress_log WHERE id=?", (row,)).fetchone()
        if row is None:
            return {}
        return dict(row)

    def progress_branch_counts(self, project: str, open_only: bool = True) -> list[dict]:
        """Open-task counts grouped by branch (used for branch-switch awareness)."""
        sql = "SELECT branch, COUNT(*) as cnt FROM progress_log WHERE project=?"
        params: list = [project]
        if open_only:
            sql += " AND status IN ('started','in-progress','blocked')"
        sql += " GROUP BY branch ORDER BY cnt DESC"
        rows = self.sqlite.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    # ---- git branch state (per-project) ----

    def branch_get_state(self, project: str) -> Optional[dict]:
        """Return the last recorded branch state for a project (or None)."""
        row = self.sqlite.execute(
            "SELECT * FROM branch_state WHERE project=?", (project,)
        ).fetchone()
        return dict(row) if row else None

    def branch_record(self, project: str, current_branch: str, head_commit: str = "") -> dict:
        """Upsert the current branch for a project and detect switches.

        Returns a dict with keys: current_branch, previous_branch, switched (bool),
        first_seen (bool), switched_at.
        """
        now = _now_iso()
        prev = self.branch_get_state(project)
        if prev is None:
            self.sqlite.execute(
                """INSERT INTO branch_state(project, current_branch, previous_branch,
                   head_commit, switched_at, updated_at)
                   VALUES (?, ?, '', ?, ?, ?)""",
                (project, current_branch, head_commit, now, now),
            )
            self.sqlite.commit()
            return {
                "current_branch": current_branch,
                "previous_branch": "",
                "switched": False,
                "first_seen": True,
                "switched_at": now,
            }

        old_branch = prev["current_branch"]
        switched = bool(current_branch) and current_branch != old_branch
        switched_at = now if switched else prev["switched_at"]
        previous_branch = old_branch if switched else prev["previous_branch"]
        self.sqlite.execute(
            """UPDATE branch_state SET current_branch=?, previous_branch=?,
               head_commit=?, switched_at=?, updated_at=? WHERE project=?""",
            (current_branch, previous_branch, head_commit, switched_at, now, project),
        )
        self.sqlite.commit()
        return {
            "current_branch": current_branch,
            "previous_branch": previous_branch,
            "switched": switched,
            "first_seen": False,
            "switched_at": switched_at,
        }

    # ---- changelog / version tracking ----

    def changelog_add(
        self,
        project: str,
        summary: str,
        version: str = "",
        change_type: str = "change",
        details: str = "",
        files_changed: Optional[list] = None,
        related_memories: Optional[list] = None,
    ) -> dict:
        """Add a changelog entry."""
        cid = str(uuid.uuid4())
        now = _now_iso()
        # Quota check
        if config.quota_max_changelog > 0:
            count = self.sqlite.execute(
                "SELECT COUNT(*) FROM changelog WHERE project=?", (project,)
            ).fetchone()[0]
            if count >= config.quota_max_changelog:
                logger.warning("Changelog quota reached for '%s': %d/%d", project, count, config.quota_max_changelog)

        fc_json = json.dumps(files_changed or [], ensure_ascii=False)
        rm_json = json.dumps(related_memories or [], ensure_ascii=False)
        self.sqlite.execute(
            """INSERT INTO changelog(id, project, version, change_type, summary, details,
               files_changed, related_memories, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (cid, project, version or None, change_type, summary, details, fc_json, rm_json, now),
        )
        self.sqlite.commit()
        return self._changelog_row_to_dict(cid)

    def changelog_list(
        self,
        project: str,
        version: Optional[str] = None,
        change_type: Optional[str] = None,
        limit: int = 50,
    ) -> list[dict]:
        """List changelog entries for a project."""
        conds = ["project = ?"]
        params: list = [project]
        if version:
            conds.append("version = ?")
            params.append(version)
        if change_type:
            conds.append("change_type = ?")
            params.append(change_type)
        rows = self.sqlite.execute(
            f"SELECT * FROM changelog WHERE {' AND '.join(conds)} ORDER BY created_at DESC LIMIT ?",
            params + [limit],
        ).fetchall()
        return [self._changelog_row_to_dict(r) for r in rows]

    def changelog_trends(self, project: str, days: int = 30) -> dict:
        """Analyze changelog trends: activity frequency, type distribution, pace."""
        rows = self.sqlite.execute(
            """SELECT change_type, created_at FROM changelog
               WHERE project=? AND created_at >= datetime('now', ?)
               ORDER BY created_at""",
            (project, f"-{days} days"),
        ).fetchall()

        if not rows:
            return {"project": project, "period_days": days, "total_entries": 0, "message": "No changelog entries in this period."}

        by_type: dict[str, int] = {}
        by_date: dict[str, int] = {}
        for r in rows:
            t = r["change_type"]
            by_type[t] = by_type.get(t, 0) + 1
            d = r["created_at"][:10]
            by_date[d] = by_date.get(d, 0) + 1

        # Compute pace (avg entries per active day)
        active_days = len(by_date)
        avg_per_day = round(len(rows) / max(active_days, 1), 2)
        max_day = max(by_date.values()) if by_date else 0

        # Simple trend direction
        sorted_dates = sorted(by_date.keys())
        if len(sorted_dates) >= 4:
            first_half = sum(by_date[d] for d in sorted_dates[:len(sorted_dates)//2])
            second_half = sum(by_date[d] for d in sorted_dates[len(sorted_dates)//2:])
            trend = "accelerating" if second_half > first_half else ("steady" if second_half == first_half else "slowing")
        else:
            trend = "insufficient_data"

        return {
            "project": project,
            "period_days": days,
            "total_entries": len(rows),
            "active_days": active_days,
            "avg_per_active_day": avg_per_day,
            "max_single_day": max_day,
            "by_type": by_type,
            "activity_trend": trend,
            "daily_breakdown": dict(sorted(by_date.items())[-14:]),  # last 14 days
        }

    def _changelog_row_to_dict(self, row) -> dict:
        if isinstance(row, str):
            row = self.sqlite.execute("SELECT * FROM changelog WHERE id=?", (row,)).fetchone()
        if row is None:
            return {}
        d = dict(row)
        for field in ("files_changed", "related_memories"):
            try:
                d[field] = json.loads(d.get(field, "[]"))
            except (json.JSONDecodeError, TypeError):
                d[field] = []
        return d

    # ---- backup / clear / restore ----

    def backup_and_clear(self) -> dict:
        """
        Create timestamped backups of SQLite DB and ChromaDB directory,
        then clear all main tables and reset the vector store.
        Returns paths to backups and stats about what was cleared.
        """
        import shutil
        from datetime import datetime

        now = datetime.now().strftime("%Y%m%d_%H%M%S")
        sqlite_path = Path(config.sqlite_path)
        chroma_path = Path(config.chroma_path)
        backup_dir = sqlite_path.parent / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)

        # Stats before clear
        mem_count = self.sqlite.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
        link_count = self.sqlite.execute("SELECT COUNT(*) FROM memory_links").fetchone()[0]
        fs_count = self.sqlite.execute("SELECT COUNT(*) FROM file_structure").fetchone()[0]
        prog_count = self.sqlite.execute("SELECT COUNT(*) FROM progress_log").fetchone()[0]
        cl_count = self.sqlite.execute("SELECT COUNT(*) FROM changelog").fetchone()[0]

        # Backup SQLite
        sqlite_backup = backup_dir / f"memorystar_{now}.db"
        if sqlite_path.exists():
            # Use SQLite backup API for consistency
            backup_conn = sqlite3.connect(str(sqlite_backup))
            self.sqlite.backup(backup_conn)
            backup_conn.close()
            logger.info("SQLite backup: %s", sqlite_backup)

        # Backup ChromaDB
        chroma_backup = backup_dir / f"chroma_{now}"
        if chroma_path.exists():
            shutil.copytree(chroma_path, chroma_backup, dirs_exist_ok=True)
            logger.info("ChromaDB backup: %s", chroma_backup)

        # Clear all tables
        self.sqlite.execute("DELETE FROM memories")
        self.sqlite.execute("DELETE FROM memory_links")
        self.sqlite.execute("DELETE FROM file_structure")
        self.sqlite.execute("DELETE FROM progress_log")
        self.sqlite.execute("DELETE FROM changelog")
        # Rebuild FTS indexes
        self.sqlite.execute("INSERT INTO memories_fts(memories_fts) VALUES ('optimize')")
        self.sqlite.execute("INSERT INTO file_structure_fts(file_structure_fts) VALUES ('optimize')")
        self.sqlite.commit()

        # Clear ChromaDB collection
        try:
            existing_ids = self.collection.get()["ids"]
            if existing_ids:
                self.collection.delete(ids=existing_ids)
        except Exception as e:
            logger.warning("ChromaDB clear warning: %s", e)

        logger.info("Database cleared: %d memories, %d links, %d files, %d milestones, %d changelog entries removed.",
                     mem_count, link_count, fs_count, prog_count, cl_count)

        return {
            "status": "cleared_and_backed_up",
            "backups": {
                "sqlite": str(sqlite_backup),
                "chromadb": str(chroma_backup),
                "backup_dir": str(backup_dir),
            },
            "cleared": {
                "memories": mem_count,
                "links": link_count,
                "files_tracked": fs_count,
                "milestones": prog_count,
                "changelog_entries": cl_count,
            },
        }

    def restore_from_backup(self, sqlite_backup_path: str, chroma_backup_path: str = "") -> dict:
        """
        Restore the database from a previously created backup.
        WARNING: This replaces ALL current data with the backup content.

        Args:
            sqlite_backup_path: Path to the backup .db file.
            chroma_backup_path: Path to the backup chroma/ directory (optional).
        """
        import shutil

        sqlite_backup = Path(sqlite_backup_path)
        if not sqlite_backup.exists():
            return {"error": f"SQLite backup not found: {sqlite_backup_path}"}

        # Close current connection
        if self._sqlite:
            self._sqlite.close()
            self._sqlite = None

        # Restore SQLite
        target = Path(config.sqlite_path)
        shutil.copy2(sqlite_backup, target)
        logger.info("SQLite restored from: %s", sqlite_backup)
        self._init_sqlite()  # Reconnect

        # Restore ChromaDB
        if chroma_backup_path:
            chroma_backup = Path(chroma_backup_path)
            if chroma_backup.exists():
                chroma_target = Path(config.chroma_path)
                if chroma_target.exists():
                    shutil.rmtree(chroma_target, ignore_errors=True)
                shutil.copytree(chroma_backup, chroma_target, dirs_exist_ok=True)
                # Re-init ChromaDB
                self._init_chroma()
                logger.info("ChromaDB restored from: %s", chroma_backup)

        return {
            "status": "restored",
            "sqlite_backup": str(sqlite_backup),
            "chromadb_backup": chroma_backup_path if chroma_backup_path else "not_provided",
        }

    def list_backups(self) -> list[dict]:
        """List available database backups with timestamps and sizes."""
        backup_dir = Path(config.data_dir) / "backups"
        if not backup_dir.exists():
            return []

        backups = []
        for entry in sorted(backup_dir.iterdir(), reverse=True):
            if entry.is_file() and entry.suffix == ".db":
                backups.append({
                    "type": "sqlite",
                    "path": str(entry),
                    "timestamp": entry.stem.replace("memorystar_", ""),
                    "size_bytes": entry.stat().st_size,
                })
        return backups

    # ---- helpers ----

    def _row_to_dict(self, row) -> dict:
        """Convert sqlite3.Row or memory_id string to dict."""
        if isinstance(row, str):
            row = self.sqlite.execute(
                "SELECT * FROM memories WHERE id=?", (row,)
            ).fetchone()
        if row is None:
            return {}
        d = dict(row)
        # Parse metadata JSON
        try:
            d["metadata"] = json.loads(d.get("metadata", "{}"))
        except (json.JSONDecodeError, TypeError):
            d["metadata"] = {}
        return d

    def close(self):
        if self._sqlite:
            self._sqlite.close()
        logger.info("MemoryStarDB closed.")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# Singleton instance
db = MemoryStarDB()
