"""Rebuildable private offset index for the append-only request JSONL.

The original log is the authority. The index stores only filter metadata and
byte ranges, and catches up after a crash or restart without modifying the log.
Historical versions support a stable page snapshot while workers keep writing.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path

from .private_storage import secure_private_sqlite_files

MAX_LINE_BYTES = 32 * 1024 * 1024
_DUE_RECOVERY_PAGE_SQL = (
    "SELECT r.deadline,r.pos,v.length FROM archive_recovery r "
    "JOIN archive_versions v ON v.pos=r.pos "
    "WHERE r.status='recovering' AND r.deadline<=? "
    "AND (r.deadline,r.pos)>(?,?) ORDER BY r.deadline,r.pos LIMIT ?"
)


class ArchiveSnapshotExpired(ValueError):
    pass


class RequestArchiveIndex:
    def __init__(self, path: Path, open_history, summarize, *,
                 key_field="request_id", db_name="request_history_index_v1.sqlite3"):
        self.path = path.with_name(db_name)
        self.open_history = open_history
        self.summarize = summarize
        self.key_field = key_field
        self.lock = threading.RLock()

    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        secure_private_sqlite_files(self.path, create_database=True)
        conn = sqlite3.connect(self.path, timeout=30)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=FULL")
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS archive_state (
                    id INTEGER PRIMARY KEY CHECK(id=1), identity TEXT NOT NULL,
                    generation TEXT NOT NULL, indexed_end INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS archive_versions (
                    pos INTEGER PRIMARY KEY, row_key TEXT NOT NULL,
                    length INTEGER NOT NULL, summary TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS archive_versions_by_key
                    ON archive_versions(row_key, pos DESC);
                CREATE TABLE IF NOT EXISTS archive_latest (
                    row_key TEXT PRIMARY KEY, pos INTEGER NOT NULL);
                CREATE INDEX IF NOT EXISTS archive_latest_by_pos
                    ON archive_latest(pos DESC);
                CREATE TABLE IF NOT EXISTS archive_recovery (
                    row_key TEXT PRIMARY KEY, pos INTEGER NOT NULL,
                    status TEXT NOT NULL, deadline REAL);
                CREATE INDEX IF NOT EXISTS archive_recovery_status_pos
                    ON archive_recovery(status, pos);
                CREATE INDEX IF NOT EXISTS archive_recovery_status_deadline_pos
                    ON archive_recovery(status, deadline, pos);
                CREATE TABLE IF NOT EXISTS archive_recovery_initialized (
                    id INTEGER PRIMARY KEY CHECK(id=1));
            """)
            secure_private_sqlite_files(self.path)
            return conn
        except Exception:
            conn.close()
            raise

    @staticmethod
    def _state(conn):
        return conn.execute(
            "SELECT identity,generation,indexed_end FROM archive_state WHERE id=1"
        ).fetchone()

    @staticmethod
    def _remember_recovery(conn, key, pos, row):
        status = str(row.get("status") or "").lower()
        if not key.startswith("id:") or row.get("web_chat_mode") is not True or status not in {"running", "recovering"}:
            conn.execute("DELETE FROM archive_recovery WHERE row_key=?", (key,))
            return
        diagnostics = row.get("diagnostics")
        deadline = diagnostics.get("web_chat_recovery_deadline_at") if isinstance(diagnostics, dict) else None
        conn.execute("INSERT OR REPLACE INTO archive_recovery VALUES(?,?,?,?)",
                     (key, pos, status, deadline if type(deadline) in (int, float) else None))

    def _catch_up(self, conn, log):
        meta = os.fstat(log.fileno())
        identity = f"{meta.st_dev}:{meta.st_ino}"
        state = self._state(conn)
        rebuild = not state or state[0] != identity or state[2] > meta.st_size
        if rebuild:
            conn.execute("DELETE FROM archive_recovery")
            conn.execute("DELETE FROM archive_latest")
            conn.execute("DELETE FROM archive_versions")
            generation, start = uuid.uuid4().hex, 0
        else:
            generation, start = state[1], state[2]
        if not conn.execute("SELECT 1 FROM archive_recovery_initialized WHERE id=1").fetchone():
            # One-time migration from the latest index; decode only unresolved
            # historical rows, never store full bodies in the projection.
            candidates = conn.execute(
                "SELECT l.row_key,v.pos,v.length FROM archive_latest l "
                "JOIN archive_versions v ON v.pos=l.pos "
                "WHERE lower(json_extract(v.summary,'$.status')) IN ('running','recovering')"
            )
            for key, pos, length in candidates:
                self._remember_recovery(conn, key, pos, self._read(log, pos, length))
            conn.execute("INSERT INTO archive_recovery_initialized VALUES(1)")
        indexed_end = start
        log.seek(start)
        while log.tell() < meta.st_size:
            pos = log.tell()
            raw = log.readline(min(MAX_LINE_BYTES + 1, meta.st_size - pos))
            if not raw:
                break
            if not raw.endswith(b"\n"):
                if len(raw) > MAX_LINE_BYTES:
                    # Discard an oversized line incrementally. Only
                    # advance the durable cursor at a complete line.
                    while log.tell() < meta.st_size and not raw.endswith(b"\n"):
                        raw = log.readline(min(65536, meta.st_size - log.tell()))
                        if not raw:
                            break
                    if raw.endswith(b"\n"):
                        start = log.tell()
                        continue
                break
            start = log.tell()
            if len(raw) > MAX_LINE_BYTES:
                continue
            try:
                row = json.loads(raw)
            except (ValueError, UnicodeDecodeError):
                continue
            if not isinstance(row, dict):
                continue
            rid = str(row.get(self.key_field) or "")
            key = "id:" + rid if rid else "legacy:" + str(pos)
            summary = json.dumps(self.summarize(row), ensure_ascii=False, separators=(",", ":"))
            conn.execute("INSERT OR REPLACE INTO archive_versions VALUES(?,?,?,?)",
                         (pos, key, len(raw), summary))
            conn.execute("INSERT OR REPLACE INTO archive_latest VALUES(?,?)", (key, pos))
            self._remember_recovery(conn, key, pos, row)
        if rebuild or start != indexed_end:
            conn.execute("INSERT OR REPLACE INTO archive_state VALUES(1,?,?,?)",
                         (identity, generation, start))
        return identity, generation

    @contextmanager
    def _snapshot(self):
        # Phase 1 catches up under the writer lock. Phase 2 pins a WAL read
        # transaction, so a large historical scan doesn't block future point
        # lookups or another process indexing new appends.
        for _ in range(3):
            with ExitStack() as resources:
                with self.lock:
                    conn = resources.enter_context(closing(self._connect()))
                    with conn:
                        conn.execute("BEGIN IMMEDIATE")
                        # Open the log only after acquiring the writer lock.
                        # Another process may have indexed a replacement while
                        # this connection waited; don't restore an older inode.
                        try:
                            fd = self.open_history()
                        except FileNotFoundError:
                            log = None
                        else:
                            log = resources.enter_context(os.fdopen(fd, "rb"))
                            identity, generation = self._catch_up(conn, log)
                if log is None:
                    yield None, None, "", 0
                    return

                # A SELECT pins SQLite's view. Concurrent appends between
                # transactions may advance indexed_end, but may not switch
                # the generation behind this open history descriptor.
                with conn:
                    conn.execute("BEGIN")
                    state = self._state(conn)
                    if not state or state[:2] != (identity, generation):
                        continue
                    yield conn, log, generation, state[2]
                    return
        raise ArchiveSnapshotExpired("Request history changed; refresh the list")

    @staticmethod
    def _read(log, pos, length):
        log.seek(pos)
        raw = log.read(length)
        if len(raw) != length:
            raise RuntimeError("Request history changed while reading its index")
        row = json.loads(raw)
        if not isinstance(row, dict):
            raise RuntimeError("Indexed request record is invalid")
        return row

    def get_many(self, ids):
        keys = ["id:" + rid for rid in ids if rid]
        found = {}
        if not keys:
            return found
        with self._snapshot() as (conn, log, _, __):
            if conn is None:
                return found
            for start in range(0, len(keys), 400):
                batch = keys[start:start+400]
                placeholders = ",".join("?" for _ in batch)
                for key, pos, length in conn.execute(
                    "SELECT l.row_key,v.pos,v.length FROM archive_latest l "
                    "JOIN archive_versions v ON v.pos=l.pos "
                    f"WHERE l.row_key IN ({placeholders})", batch
                ):
                    found[key[3:]] = self._read(log, pos, length)
        return found

    def recovery_page(self, status, after=-1, *, limit=64):
        with self._snapshot() as (conn, log, _, __):
            if conn is None:
                return []
            return [(pos, self._read(log, pos, length)) for pos, length in conn.execute(
                "SELECT r.pos,v.length FROM archive_recovery r "
                "JOIN archive_versions v ON v.pos=r.pos WHERE r.status=? AND r.pos>? "
                "ORDER BY r.pos LIMIT ?", (status, after, limit),
            )]

    def startup_control_page(self, status, after=-1, *, limit=64):
        """Walk latest control rows once at startup, independent of the display cache.

        The append-only latest-position index bounds each page and excludes
        superseded versions. Only matching bodies are decoded; no separate
        schema migration or background full-history scan is needed.
        """
        if status not in {"queued", "paused"}:
            raise ValueError("Unsupported startup control status")
        with self._snapshot() as (conn, log, _, __):
            if conn is None:
                return []
            return [(pos, self._read(log, pos, length)) for pos, length in conn.execute(
                "SELECT l.pos,v.length FROM archive_latest l "
                "JOIN archive_versions v ON v.pos=l.pos WHERE l.pos>? "
                "AND lower(json_extract(v.summary,'$.status'))=? "
                "ORDER BY l.pos LIMIT ?", (after, status, limit),
            )]

    def due_recovery_page(self, now, after=None, *, limit=64):
        # Deadlines are ordered first, so even a large backlog of future
        # recoveries costs no row visits until it becomes eligible.
        deadline, pos = after if after is not None else (float("-inf"), -1)
        with self._snapshot() as (conn, log, _, __):
            if conn is None:
                return []
            return [((due, pos), self._read(log, pos, length))
                    for due, pos, length in conn.execute(
                        _DUE_RECOVERY_PAGE_SQL, (now, deadline, pos, limit))]

    def summaries(self):
        with self._snapshot() as (conn, _, __, ___):
            if conn is None:
                return []
            return [json.loads(row[0]) for row in conn.execute(
                "SELECT v.summary FROM archive_latest l JOIN archive_versions v ON v.pos=l.pos ORDER BY l.pos DESC")]

    def query(self, matches, limit, offset, snapshot=None):
        with self._snapshot() as (conn, log, generation, end):
            if conn is None:
                if snapshot:
                    raise ArchiveSnapshotExpired("Request history snapshot expired; refresh the list")
                return [], 0, None
            cutoff = end
            if snapshot:
                try:
                    supplied_generation, raw_end = snapshot.split(":", 1)
                    cutoff = int(raw_end)
                except (ValueError, TypeError, AttributeError):
                    raise ArchiveSnapshotExpired("Invalid request history snapshot") from None
                if supplied_generation != generation or not 0 <= cutoff <= end:
                    raise ArchiveSnapshotExpired("Request history snapshot expired; refresh the list")
            if cutoff == end:
                cursor = conn.execute(
                    "SELECT v.pos,v.length,v.summary FROM archive_latest l "
                    "JOIN archive_versions v ON v.pos=l.pos ORDER BY l.pos DESC")
            else:
                cursor = conn.execute(
                    "SELECT v.pos,v.length,v.summary FROM archive_versions v JOIN "
                    "(SELECT MAX(pos) AS pos FROM archive_versions WHERE pos < ? GROUP BY row_key) old "
                    "ON old.pos=v.pos ORDER BY v.pos DESC", (cutoff,))
            selected = []
            total = 0
            for pos, length, summary in cursor:
                if not matches(json.loads(summary)):
                    continue
                if offset <= total < offset + limit:
                    selected.append((pos, length))
                total += 1
            return [self._read(log, pos, length) for pos, length in selected], total, f"{generation}:{cutoff}"
