"""
MemoryStar MCP Server
Author: Przemyslaw Lusina <usulaco.developer@gmail.com>
"""

SPEC = r"""
QuantumStorage - experimental agent-native memory layer for MemoryStar.

This is NOT a human-readable note store. It is a memory substrate designed for
AI agents: dense, append-only, self-describing, embedding-indexed, and
periodically consolidated the way a brain consolidates memory during sleep
("dream optimization").

==============================================================================
AGENT SPECIFICATION (read this once; it fully describes the format)
==============================================================================

WHY
  - Token is the unit of cost, not the byte. Records are compact.
  - Agents grep then read a window. Every record is self-contained.
  - Agents append well but edit badly. The store is APPEND-ONLY; a change is a
    new record that supersedes an old one (event sourcing). Nothing is mutated
    in place, so it is crash-safe and the full build history is replayable.
  - The natural index of an AI is a vector. Each record body is a clean,
    coherent, embeddable chunk.

SOURCE OF TRUTH
  - A binary append-only log: <data_dir>/quantum/quantum.qslog
  - SQLite (table qs_records) and the Chroma vector collection are DERIVED
    caches, fully rebuildable from the log via reindex(). They never disagree
    with the log because the log is authoritative.

BINARY FRAME (one per record, little-endian):
    magic    4 bytes  = b'QSR1'
    version  1 byte   = 1
    flags    1 byte   bit0 => payload is zlib-compressed
    ts       8 bytes  float64 unix epoch seconds (UTC)
    id_len   1 byte
    id       id_len bytes (utf-8)
    p_len    4 bytes  uint32 payload length
    payload  p_len bytes  (UTF-8 JSON, optionally zlib-compressed)
    crc32    4 bytes  uint32  zlib.crc32 of the (compressed) payload

PAYLOAD (decoded JSON object) - the AMF record:
    id      str   stable short id (also the Chroma/SQLite key)
    project str
    type    str   one of: ev dec fact bug task file note sum
                  ev=event dec=decision/ADR fact bug task file note sum=summary
    sub     str   free subtype (e.g. "arch", "build", "ui")
    state   str   cur | sup | wip | done | drop
                  cur=current sup=superseded drop=forgotten/archived
    summary str   <=160 char headline (lexical anchor + embedding anchor)
    body    str   detailed natural-language content (embedding fuel)
    tags    list[str]
    edges   list[[relation, target_id, weight]]
                  relations: dep impl ref parent cause related
    sal     float importance 0..5 (decays over time; boosted on access)
    conf    float confidence 0..1
    src     str   provenance: agent | tool:<name> | inferred | user
    sup     str   id this record supersedes ("" if none)
    ts      float unix epoch seconds (UTC)

OPERATIONS (the methods on this class):
    write(...)   append one atomic record; supersede via sup=<id>
    read(id)     fetch one record (boosts its salience = "recall strengthens")
    search(...)  semantic (vector) | text (lexical) | combined
    reindex()    rebuild SQLite + Chroma from the binary log
    stats()      counts, sizes, distributions
    spec()       returns this specification string
    dream(...)   consolidation pass (see below)

DREAM OPTIMIZATION (memory consolidation, brain-inspired, project-focused):
    1. DECAY     salience *= f(age, last_access); recall keeps memories alive.
    2. CLUSTER   group active records by embedding cosine similarity.
    3. CONSOLIDATE  each dense cluster yields one 'sum/insight' record (the
                 gist), linked parent-> members; near-duplicate episodics are
                 superseded by it.
    4. HEBBIAN   records that co-activate in a cluster get/strengthen 'related'
                 edges ("fire together, wire together").
    5. FORGET    low-salience, old, episodic records (ev/note) drop to state
                 'drop' and leave the vector index. Decisions/bugs are sticky.
    6. DIGEST    one 'sum/dream-digest' record summarizes what changed.
    The agent may call dream() on demand or let the server run it on a timer.

RULE: append-only. To change a record, write a new one with sup=<old-id>.
The current view of any subject = the latest 'cur' record about it.
==============================================================================
"""

import json
import os
import struct
import threading
import time
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

logger_name = "memorystar.quantum"
import logging

logger = logging.getLogger(logger_name)

# ---- binary frame constants ----
_MAGIC = b"QSR1"
_VERSION = 1
_FLAG_ZLIB = 0x01
_HEAD = struct.Struct("<4sBBdB")   # magic, version, flags, ts, id_len
_U32 = struct.Struct("<I")
_COMPRESS_OVER = 256               # zlib payloads larger than this many bytes

_VALID_TYPES = {"ev", "dec", "fact", "bug", "task", "file", "note", "sum"}
_VALID_STATES = {"cur", "sup", "wip", "done", "drop"}
_EPISODIC_TYPES = {"ev", "note"}        # safe to forget
_STICKY_TYPES = {"dec", "bug", "sum"}   # never auto-forgotten

_QS_SCHEMA = """
CREATE TABLE IF NOT EXISTS qs_records (
    id          TEXT PRIMARY KEY,
    project     TEXT NOT NULL DEFAULT 'default',
    type        TEXT NOT NULL DEFAULT 'note',
    sub         TEXT NOT NULL DEFAULT '',
    state       TEXT NOT NULL DEFAULT 'cur',
    summary     TEXT NOT NULL DEFAULT '',
    body        TEXT NOT NULL DEFAULT '',
    tags        TEXT NOT NULL DEFAULT '',
    salience    REAL NOT NULL DEFAULT 1.0,
    confidence  REAL NOT NULL DEFAULT 1.0,
    source      TEXT NOT NULL DEFAULT 'agent',
    supersedes  TEXT NOT NULL DEFAULT '',
    ts          REAL NOT NULL DEFAULT 0,
    byte_offset INTEGER NOT NULL DEFAULT 0,
    access_count INTEGER NOT NULL DEFAULT 0,
    last_access REAL NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_qs_project ON qs_records(project);
CREATE INDEX IF NOT EXISTS idx_qs_type    ON qs_records(type);
CREATE INDEX IF NOT EXISTS idx_qs_state   ON qs_records(state);
CREATE INDEX IF NOT EXISTS idx_qs_salience ON qs_records(salience);

CREATE TABLE IF NOT EXISTS qs_edges (
    source_id  TEXT NOT NULL,
    target_id  TEXT NOT NULL,
    relation   TEXT NOT NULL DEFAULT 'related',
    weight     REAL NOT NULL DEFAULT 1.0,
    created_at TEXT NOT NULL,
    UNIQUE(source_id, target_id, relation)
);
CREATE INDEX IF NOT EXISTS idx_qs_edge_src ON qs_edges(source_id);
CREATE INDEX IF NOT EXISTS idx_qs_edge_tgt ON qs_edges(target_id);

CREATE TABLE IF NOT EXISTS qs_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
"""


def _now_ts() -> float:
    return datetime.now(timezone.utc).timestamp()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _short_id() -> str:
    """Short, URL-safe, sortable-ish id (time prefix + random)."""
    import base64
    raw = struct.pack("<dH", _now_ts(), int.from_bytes(os.urandom(2), "little"))
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")[:12]


class QuantumStore:
    """Experimental agent-native memory layer. Wraps MemoryStar's db (SQLite +
    Chroma) and adds a binary append-only log plus dream consolidation."""

    COLLECTION = "memorystar_quantum"

    def __init__(self, db):
        self._db = db
        self._lock = threading.RLock()
        self._collection = None
        self._ready = False

    # ---- lifecycle ----------------------------------------------------------

    @property
    def log_path(self) -> Path:
        from config import config
        return Path(config.data_dir) / "quantum" / "quantum.qslog"

    def ensure(self):
        """Lazy init: tables, log dir, dedicated Chroma collection."""
        if self._ready:
            return
        with self._lock:
            if self._ready:
                return
            self._db.ensure_connected()
            self._db.sqlite.executescript(_QS_SCHEMA)
            self._db.sqlite.commit()
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            self.log_path.touch(exist_ok=True)
            try:
                self._collection = self._db.chroma.get_or_create_collection(
                    name=self.COLLECTION,
                    embedding_function=self._db._embedding_fn,
                    metadata={"hnsw:space": "cosine"},
                )
            except Exception as e:
                logger.warning("Quantum Chroma collection init failed: %s", e)
                self._collection = None
            self._ready = True
            logger.info("QuantumStore ready (log=%s)", self.log_path)

    # ---- binary frame codec -------------------------------------------------

    @staticmethod
    def _encode(record: dict) -> bytes:
        payload = json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        flags = 0
        if len(payload) > _COMPRESS_OVER:
            payload = zlib.compress(payload, 6)
            flags |= _FLAG_ZLIB
        rid = record["id"].encode("utf-8")
        head = _HEAD.pack(_MAGIC, _VERSION, flags, float(record.get("ts", _now_ts())), len(rid))
        return head + rid + _U32.pack(len(payload)) + payload + _U32.pack(zlib.crc32(payload))

    @staticmethod
    def _read_frame(fh) -> Optional[dict]:
        head = fh.read(_HEAD.size)
        if not head or len(head) < _HEAD.size:
            return None
        magic, ver, flags, ts, id_len = _HEAD.unpack(head)
        if magic != _MAGIC:
            raise ValueError(f"bad frame magic: {magic!r}")
        rid = fh.read(id_len)
        (p_len,) = _U32.unpack(fh.read(_U32.size))
        payload = fh.read(p_len)
        (crc,) = _U32.unpack(fh.read(_U32.size))
        if zlib.crc32(payload) != crc:
            raise ValueError(f"crc mismatch for record {rid!r}")
        if flags & _FLAG_ZLIB:
            payload = zlib.decompress(payload)
        rec = json.loads(payload.decode("utf-8"))
        rec["_ts_frame"] = ts
        return rec

    def _append(self, record: dict) -> int:
        """Append a frame to the log; return its byte offset."""
        frame = self._encode(record)
        with self._lock:
            with open(self.log_path, "ab") as fh:
                offset = fh.tell()
                fh.write(frame)
                fh.flush()
                os.fsync(fh.fileno())
        return offset

    # ---- indexing -----------------------------------------------------------

    def _index_sqlite(self, rec: dict, offset: int):
        now = _now_iso()
        sq = self._db.sqlite
        sq.execute(
            """
            INSERT INTO qs_records(id, project, type, sub, state, summary, body, tags,
                salience, confidence, source, supersedes, ts, byte_offset,
                access_count, last_access, created_at, updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,0,?,?)
            ON CONFLICT(id) DO UPDATE SET
                project=excluded.project, type=excluded.type, sub=excluded.sub,
                state=excluded.state, summary=excluded.summary, body=excluded.body,
                tags=excluded.tags, salience=excluded.salience,
                confidence=excluded.confidence, source=excluded.source,
                supersedes=excluded.supersedes, ts=excluded.ts,
                byte_offset=excluded.byte_offset, updated_at=excluded.updated_at
            """,
            (
                rec["id"], rec.get("project", "default"), rec.get("type", "note"),
                rec.get("sub", ""), rec.get("state", "cur"), rec.get("summary", ""),
                rec.get("body", ""), " ".join(rec.get("tags", [])),
                float(rec.get("sal", 1.0)), float(rec.get("conf", 1.0)),
                rec.get("src", "agent"), rec.get("sup", ""), float(rec.get("ts", _now_ts())),
                offset, now, now,
            ),
        )
        for edge in rec.get("edges", []):
            try:
                rel, tgt = edge[0], edge[1]
                w = float(edge[2]) if len(edge) > 2 else 1.0
            except (IndexError, ValueError, TypeError):
                continue
            sq.execute(
                """INSERT INTO qs_edges(source_id, target_id, relation, weight, created_at)
                   VALUES (?,?,?,?,?)
                   ON CONFLICT(source_id, target_id, relation)
                   DO UPDATE SET weight=excluded.weight""",
                (rec["id"], tgt, rel, w, now),
            )
        sq.commit()

    def _index_vector(self, rec: dict):
        if self._collection is None:
            return
        text = (rec.get("summary", "") + "\n" + rec.get("body", "")).strip() or rec.get("summary", "id")
        try:
            self._collection.upsert(
                ids=[rec["id"]],
                documents=[text],
                metadatas=[{
                    "project": rec.get("project", "default"),
                    "type": rec.get("type", "note"),
                    "state": rec.get("state", "cur"),
                    "sal": float(rec.get("sal", 1.0)),
                }],
            )
        except Exception as e:
            logger.warning("Quantum vector upsert failed (non-fatal): %s", e)

    def _vector_delete(self, ids: list[str]):
        if self._collection is None or not ids:
            return
        try:
            self._collection.delete(ids=ids)
        except Exception as e:
            logger.warning("Quantum vector delete failed (non-fatal): %s", e)

    # ---- public API ---------------------------------------------------------

    def write(
        self,
        summary: str,
        body: str = "",
        project: str = "default",
        type: str = "note",
        sub: str = "",
        tags: Optional[list] = None,
        edges: Optional[list] = None,
        salience: float = 1.0,
        confidence: float = 1.0,
        source: str = "agent",
        supersedes: str = "",
        state: str = "cur",
        record_id: Optional[str] = None,
    ) -> dict:
        """Append one atomic record. To revise an existing record, pass
        supersedes=<old-id>; the old record is flipped to state='sup'."""
        self.ensure()
        rtype = type if type in _VALID_TYPES else "note"
        rstate = state if state in _VALID_STATES else "cur"
        rec = {
            "id": record_id or _short_id(),
            "project": project,
            "type": rtype,
            "sub": sub,
            "state": rstate,
            "summary": summary[:160],
            "body": body,
            "tags": list(tags or []),
            "edges": list(edges or []),
            "sal": float(salience),
            "conf": float(confidence),
            "src": source,
            "sup": supersedes or "",
            "ts": _now_ts(),
        }
        with self._lock:
            offset = self._append(rec)
            self._index_sqlite(rec, offset)
            self._index_vector(rec)
            if supersedes:
                self._supersede(supersedes)
            # Count only agent/tool writes toward the dream trigger; records the
            # dream pass itself emits (insights, digests) must not feed the loop.
            if source != "dream":
                self._inc_writes()
        logger.info("quantum.write id=%s type=%s/%s", rec["id"], rtype, sub)
        return self._public(rec["id"]) or rec

    def _supersede(self, old_id: str):
        """Flip an old record to state='sup' (append a tombstone-ish marker is
        unnecessary: the new record's sup field already records the link)."""
        self._db.sqlite.execute(
            "UPDATE qs_records SET state='sup', updated_at=? WHERE id=? AND state='cur'",
            (_now_iso(), old_id),
        )
        self._db.sqlite.commit()
        self._vector_delete([old_id])

    def read(self, record_id: str, boost: float = 0.25) -> Optional[dict]:
        """Fetch a record. Reading strengthens it (salience boost), mirroring
        memory recall. Returns None if unknown."""
        self.ensure()
        row = self._db.sqlite.execute(
            "SELECT * FROM qs_records WHERE id=?", (record_id,)
        ).fetchone()
        if row is None:
            return None
        with self._lock:
            self._db.sqlite.execute(
                "UPDATE qs_records SET access_count=access_count+1, last_access=?, "
                "salience=MIN(5.0, salience+?) WHERE id=?",
                (_now_ts(), boost, record_id),
            )
            self._db.sqlite.commit()
        return self._public(record_id)

    def search(
        self,
        query: str,
        mode: str = "combined",
        project: Optional[str] = None,
        type: Optional[str] = None,
        include_forgotten: bool = False,
        limit: int = 10,
    ) -> list[dict]:
        """semantic | text | combined search over records."""
        self.ensure()
        results: list[dict] = []
        seen: set[str] = set()

        if mode in ("semantic", "combined") and self._collection is not None:
            where: dict = {}
            if project:
                where["project"] = project
            if type:
                where["type"] = type
            try:
                qr = self._collection.query(
                    query_texts=[query],
                    n_results=limit,
                    where=where or None,
                    include=["distances"],
                )
                if qr and qr.get("ids") and qr["ids"][0]:
                    for i, rid in enumerate(qr["ids"][0]):
                        pub = self._public(rid)
                        if not pub:
                            continue
                        if pub["state"] == "drop" and not include_forgotten:
                            continue
                        pub["_distance"] = qr["distances"][0][i] if qr.get("distances") else None
                        pub["_match"] = "semantic"
                        results.append(pub)
                        seen.add(rid)
            except Exception as e:
                logger.warning("Quantum semantic search failed: %s", e)

        if mode in ("text", "combined"):
            conds = ["(summary LIKE ? OR body LIKE ? OR tags LIKE ?)"]
            like = f"%{query}%"
            params: list = [like, like, like]
            if project:
                conds.append("project=?")
                params.append(project)
            if type:
                conds.append("type=?")
                params.append(type)
            if not include_forgotten:
                conds.append("state!='drop'")
            rows = self._db.sqlite.execute(
                f"SELECT id FROM qs_records WHERE {' AND '.join(conds)} "
                f"ORDER BY salience DESC, ts DESC LIMIT ?",
                params + [limit],
            ).fetchall()
            for r in rows:
                if r["id"] in seen:
                    continue
                pub = self._public(r["id"])
                if pub:
                    pub["_match"] = "text"
                    results.append(pub)
                    seen.add(r["id"])

        return results[:limit]

    def reindex(self) -> dict:
        """Rebuild SQLite + Chroma entirely from the binary log (source of
        truth). Use after corruption, schema change, or manual log edits."""
        self.ensure()
        with self._lock:
            sq = self._db.sqlite
            sq.execute("DELETE FROM qs_records")
            sq.execute("DELETE FROM qs_edges")
            sq.commit()
            if self._collection is not None:
                try:
                    self._db.chroma.delete_collection(self.COLLECTION)
                except Exception:
                    pass
                self._collection = self._db.chroma.get_or_create_collection(
                    name=self.COLLECTION,
                    embedding_function=self._db._embedding_fn,
                    metadata={"hnsw:space": "cosine"},
                )

            count = 0
            errors = 0
            # Replay log. Later frames for the same id overwrite earlier ones,
            # so the final SQLite state reflects the newest record per id.
            states: dict[str, dict] = {}
            offsets: dict[str, int] = {}
            with open(self.log_path, "rb") as fh:
                while True:
                    offset = fh.tell()
                    try:
                        rec = self._read_frame(fh)
                    except ValueError as e:
                        logger.warning("Quantum reindex stopping at bad frame: %s", e)
                        errors += 1
                        break
                    if rec is None:
                        break
                    states[rec["id"]] = rec
                    offsets[rec["id"]] = offset
                    # Honor supersede chains during replay.
                    sup = rec.get("sup")
                    if sup and sup in states:
                        states[sup]["state"] = "sup"
                    count += 1

            for rid, rec in states.items():
                self._index_sqlite(rec, offsets[rid])
                if rec.get("state") != "drop":
                    self._index_vector(rec)

        return {
            "status": "reindexed",
            "frames_read": count,
            "unique_records": len(states),
            "errors": errors,
            "log": str(self.log_path),
        }

    def stats(self) -> dict:
        self.ensure()
        sq = self._db.sqlite
        total = sq.execute("SELECT COUNT(*) FROM qs_records").fetchone()[0]
        by_type = sq.execute(
            "SELECT type, COUNT(*) c FROM qs_records GROUP BY type ORDER BY c DESC"
        ).fetchall()
        by_state = sq.execute(
            "SELECT state, COUNT(*) c FROM qs_records GROUP BY state ORDER BY c DESC"
        ).fetchall()
        edges = sq.execute("SELECT COUNT(*) FROM qs_edges").fetchone()[0]
        try:
            vectors = self._collection.count() if self._collection else -1
        except Exception:
            vectors = -1
        log_size = self.log_path.stat().st_size if self.log_path.exists() else 0
        from config import config
        return {
            "total_records": total,
            "by_type": {r["type"]: r["c"] for r in by_type},
            "by_state": {r["state"]: r["c"] for r in by_state},
            "edges": edges,
            "vectors": vectors,
            "log_bytes": log_size,
            "log_path": str(self.log_path),
            "writes_since_dream": self._meta_get_int("writes_since_dream"),
            "dream_every_writes": config.dream_every_writes,
        }

    def spec(self) -> str:
        return SPEC

    # ---- dream optimization -------------------------------------------------

    def dream(
        self,
        project: Optional[str] = None,
        decay: float = 0.85,
        cluster_threshold: float = 0.82,
        min_cluster: int = 3,
        forget_below: float = 0.15,
        forget_age_days: float = 14.0,
        max_records: int = 2000,
    ) -> dict:
        """Brain-inspired consolidation pass. See module spec for the stages.
        Safe to run repeatedly; deterministic given the same data."""
        self.ensure()
        report = {
            "project": project or "(all)",
            "decayed": 0,
            "clusters": 0,
            "insights_created": 0,
            "superseded": 0,
            "links_strengthened": 0,
            "forgotten": 0,
        }
        with self._lock:
            self._decay(project, decay, report)
            active = self._load_active(project, max_records)
            if len(active) >= min_cluster:
                clusters = self._cluster(active, cluster_threshold, min_cluster)
                report["clusters"] = len(clusters)
                for members in clusters:
                    self._consolidate_cluster(active, members, project, report)
            self._forget(project, forget_below, forget_age_days, report)
            digest = self._write_digest(project, report)
            # Any dream pass (manual, timed, or write-count) clears the trigger.
            self._meta_set("writes_since_dream", 0)
        report["digest_id"] = digest
        logger.info("quantum.dream %s -> %s", project or "(all)", report)
        return report

    def _decay(self, project, decay, report):
        sq = self._db.sqlite
        cond = "state='cur'"
        params: list = []
        if project:
            cond += " AND project=?"
            params.append(project)
        rows = sq.execute(
            f"SELECT id, salience, last_access, ts FROM qs_records WHERE {cond}", params
        ).fetchall()
        now = _now_ts()
        for r in rows:
            ref = r["last_access"] or r["ts"] or now
            age_days = max(0.0, (now - ref) / 86400.0)
            # Exponential decay per ~week of inactivity.
            factor = decay ** (age_days / 7.0)
            new_sal = round(max(0.0, r["salience"] * factor), 4)
            if abs(new_sal - r["salience"]) > 1e-4:
                sq.execute("UPDATE qs_records SET salience=? WHERE id=?", (new_sal, r["id"]))
                report["decayed"] += 1
        sq.commit()

    def _load_active(self, project, limit) -> list[dict]:
        cond = "state IN ('cur','wip','done')"
        params: list = []
        if project:
            cond += " AND project=?"
            params.append(project)
        rows = self._db.sqlite.execute(
            f"SELECT id, summary, body, type, salience FROM qs_records WHERE {cond} "
            f"ORDER BY ts DESC LIMIT ?",
            params + [limit],
        ).fetchall()
        return [dict(r) for r in rows]

    def _embeddings_for(self, ids: list[str]):
        """Fetch embeddings from Chroma; returns dict id->vector (np.ndarray)."""
        if self._collection is None or not ids:
            return {}
        try:
            got = self._collection.get(ids=ids, include=["embeddings"])
        except Exception as e:
            logger.warning("Quantum embedding fetch failed: %s", e)
            return {}
        out = {}
        got_ids = got.get("ids")
        embs = got.get("embeddings")
        if got_ids is None or embs is None:
            return out
        for i, rid in enumerate(got_ids):
            if i < len(embs) and embs[i] is not None:
                out[rid] = embs[i]
        return out

    def _cluster(self, active: list[dict], threshold: float, min_cluster: int) -> list[list[int]]:
        import numpy as np

        ids = [a["id"] for a in active]
        emap = self._embeddings_for(ids)
        idx = [i for i, a in enumerate(active) if a["id"] in emap]
        if len(idx) < min_cluster:
            return []
        V = np.array([emap[active[i]["id"]] for i in idx], dtype=float)
        norms = np.linalg.norm(V, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        Vn = V / norms

        assigned = [False] * len(idx)
        clusters: list[list[int]] = []
        for a in range(len(idx)):
            if assigned[a]:
                continue
            sims = Vn @ Vn[a]
            members = [b for b in range(len(idx)) if not assigned[b] and sims[b] >= threshold]
            if len(members) >= min_cluster:
                for b in members:
                    assigned[b] = True
                clusters.append([idx[b] for b in members])
            else:
                assigned[a] = True
        return clusters

    def _consolidate_cluster(self, active, members, project, report):
        """Create one insight record summarizing a cluster; link to members;
        supersede near-duplicate episodics; strengthen Hebbian links."""
        recs = [active[m] for m in members]
        # Extractive gist: highest-salience summaries, de-duplicated.
        recs_sorted = sorted(recs, key=lambda r: r.get("salience", 0), reverse=True)
        seen_sum = set()
        gist_lines = []
        for r in recs_sorted:
            s = (r.get("summary") or "").strip()
            key = s.lower()
            if s and key not in seen_sum:
                seen_sum.add(key)
                gist_lines.append("- " + s)
            if len(gist_lines) >= 6:
                break
        member_ids = [r["id"] for r in recs]
        edges = [["parent", mid, 1.0] for mid in member_ids]
        insight_id = self.write(
            summary=f"insight: {recs_sorted[0].get('summary','')[:120]}",
            body="Consolidated from %d related memories:\n%s" % (len(recs), "\n".join(gist_lines)),
            project=project or "default",
            type="sum",
            sub="insight",
            tags=["dream", "insight"],
            edges=edges,
            salience=min(5.0, 2.0 + 0.2 * len(recs)),
            source="dream",
        )
        report["insights_created"] += 1

        # Hebbian: connect co-activated members pairwise (related), capped.
        now = _now_iso()
        sq = self._db.sqlite
        for i in range(len(member_ids)):
            for j in range(i + 1, min(len(member_ids), i + 4)):
                sq.execute(
                    """INSERT INTO qs_edges(source_id, target_id, relation, weight, created_at)
                       VALUES (?,?,?,?,?)
                       ON CONFLICT(source_id, target_id, relation)
                       DO UPDATE SET weight=weight+0.5""",
                    (member_ids[i], member_ids[j], "related", 1.0, now),
                )
                report["links_strengthened"] += 1

        # Supersede near-duplicate episodics (identical summary) by the insight.
        sums: dict[str, str] = {}
        for r in recs:
            if r.get("type") in _EPISODIC_TYPES:
                k = (r.get("summary") or "").strip().lower()
                if not k:
                    continue
                if k in sums:
                    self._supersede(r["id"])
                    report["superseded"] += 1
                else:
                    sums[k] = r["id"]
        sq.commit()

    def _forget(self, project, forget_below, forget_age_days, report):
        sq = self._db.sqlite
        now = _now_ts()
        cutoff = now - forget_age_days * 86400.0
        type_list = ",".join("'%s'" % t for t in _EPISODIC_TYPES)
        cond = f"state='cur' AND type IN ({type_list}) AND salience < ? AND ts < ?"
        params: list = [forget_below, cutoff]
        if project:
            cond += " AND project=?"
            params.append(project)
        rows = sq.execute(f"SELECT id FROM qs_records WHERE {cond}", params).fetchall()
        ids = [r["id"] for r in rows]
        for rid in ids:
            sq.execute("UPDATE qs_records SET state='drop', updated_at=? WHERE id=?", (_now_iso(), rid))
        sq.commit()
        self._vector_delete(ids)
        report["forgotten"] = len(ids)

    def _write_digest(self, project, report) -> str:
        body = json.dumps({k: v for k, v in report.items() if k != "digest_id"}, ensure_ascii=False)
        rec = self.write(
            summary="dream digest: %d clusters, %d insights, %d forgotten" % (
                report["clusters"], report["insights_created"], report["forgotten"]),
            body=body,
            project=project or "default",
            type="sum",
            sub="dream-digest",
            tags=["dream", "digest"],
            salience=2.5,
            source="dream",
        )
        return rec["id"]

    # ---- write-count dream trigger -----------------------------------------

    def _meta_get_int(self, key: str, default: int = 0) -> int:
        row = self._db.sqlite.execute("SELECT value FROM qs_meta WHERE key=?", (key,)).fetchone()
        if row is None:
            return default
        try:
            return int(row["value"])
        except (ValueError, TypeError):
            return default

    def _meta_set(self, key: str, value) -> None:
        self._db.sqlite.execute(
            "INSERT INTO qs_meta(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )
        self._db.sqlite.commit()

    def _inc_writes(self) -> int:
        n = self._meta_get_int("writes_since_dream") + 1
        self._meta_set("writes_since_dream", n)
        return n

    def writes_since_dream(self) -> int:
        self.ensure()
        return self._meta_get_int("writes_since_dream")

    def due_for_dream(self, threshold: int) -> bool:
        """True when enough agent writes have accumulated since the last dream.
        threshold <= 0 disables the write-count trigger."""
        if threshold <= 0:
            return False
        return self.writes_since_dream() >= threshold

    def reset_write_counter(self) -> None:
        with self._lock:
            self._meta_set("writes_since_dream", 0)

    # ---- helpers ------------------------------------------------------------

    def _public(self, record_id: str) -> Optional[dict]:
        row = self._db.sqlite.execute(
            "SELECT * FROM qs_records WHERE id=?", (record_id,)
        ).fetchone()
        if row is None:
            return None
        d = dict(row)
        d["tags"] = d.get("tags", "").split() if d.get("tags") else []
        edges = self._db.sqlite.execute(
            "SELECT target_id, relation, weight FROM qs_edges WHERE source_id=?",
            (record_id,),
        ).fetchall()
        d["edges"] = [[e["relation"], e["target_id"], e["weight"]] for e in edges]
        return d


# Singleton, bound to the shared MemoryStar db.
from database import db as _db  # noqa: E402

quantum = QuantumStore(_db)
