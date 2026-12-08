"""Archive generated, downloadable files using the existing media storage settings.

Only bounded, explicitly marked, already fetched Worker file bytes are accepted.
No server-side arbitrary URL fetching and no shell, HTML, or SVG rendering.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import logging
import re
import secrets
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from .file_store import safe_name

# The Worker emits ![📎 filename](data:MIME;base64,...) as an internal
# completion-only handoff. The existing image SSE gate suppresses the full
# marker until it can be replaced with a stable first-party download link.
FILE_MARKER = re.compile(
    r"!\[📎 ([^\]\r\n]{1,180})\]\("
    r"(data:([a-z0-9.+-]+/[a-z0-9.+-]+);base64,([A-Za-z0-9+/=]+))\)",
    re.IGNORECASE,
)
MAX_FILE_BYTES = 12 * 1024 * 1024
MAX_INLINE_FILE_BYTES = 6 * 1024 * 1024
MAX_TOTAL_BYTES = 24 * 1024 * 1024
STAGED_MARKER = re.compile(
    r"!\[📎 ([^\]\r\n]{1,180})\]\(chat2api-staged:([a-f0-9]{32})\)",
    re.IGNORECASE,
)
# Five-file native replies (XLSX/PPTX/JSON/MD/ZIP) are valid.
# Retain the existing 24 MiB aggregate limit and per-file checks.
MAX_FILES_PER_RESPONSE = 8

# Documents/code are forced downloads; only signature-verified audio/video are served inline.
FILE_MIMES = {
    ".pdf": ("application/pdf",),
    ".docx": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document",),
    ".xlsx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",),
    ".pptx": ("application/vnd.openxmlformats-officedocument.presentationml.presentation",),
    ".csv": ("text/csv", "text/plain", "application/csv"),
    ".txt": ("text/plain",),
    ".md": ("text/markdown", "text/plain"),
    ".json": ("application/json", "text/json", "text/plain"),
    ".png": ("image/png",),
    ".jpg": ("image/jpeg",),
    ".jpeg": ("image/jpeg",),
    ".webp": ("image/webp",),
    ".gif": ("image/gif",),
    ".py": ("text/x-python", "text/plain", "application/octet-stream"),
    ".js": ("text/javascript", "application/javascript", "text/plain", "application/octet-stream"),
    ".ts": ("text/plain", "application/typescript", "application/octet-stream"),
    ".html": ("text/html", "text/plain"),
    ".zip": ("application/zip", "application/x-zip-compressed", "application/octet-stream"),
    ".mp3": ("audio/mpeg",),
    ".wav": ("audio/wav",),
    ".m4a": ("audio/mp4",),
    ".ogg": ("audio/ogg",),
    ".opus": ("audio/ogg",),
    ".flac": ("audio/flac",),
    ".mp4": ("video/mp4",),
    ".webm": ("video/webm",),
}

class GeneratedFileArchive:
    def __init__(self, media_archive):
        self.storage = media_archive
        self.db_path = media_archive.root / "generated_files.sqlite3"
        with self._db() as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS generated_files (
                id TEXT PRIMARY KEY, token TEXT NOT NULL UNIQUE, owner TEXT NOT NULL,
                request_id TEXT NOT NULL, filename TEXT NOT NULL, mime TEXT NOT NULL,
                size INTEGER NOT NULL, sha256 TEXT NOT NULL, backend TEXT NOT NULL,
                object_key TEXT NOT NULL, created_at TEXT NOT NULL
            )""")
            conn.execute("CREATE INDEX IF NOT EXISTS generated_files_request_idx ON generated_files(request_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS generated_files_owner_id_idx ON generated_files(owner,id)")

    def _db(self):
        conn = sqlite3.connect(self.db_path, timeout=20)
        conn.row_factory = sqlite3.Row
        return conn

    @staticmethod
    def validate(filename: str, mime: str, data: bytes):
        name = safe_name(filename)
        suffix = Path(name).suffix.lower()
        canonical = str(mime or "").strip().lower().split(";", 1)[0]
        if suffix not in FILE_MIMES or canonical not in FILE_MIMES[suffix]:
            raise ValueError("Unsupported generated file type")
        if not data or len(data) > MAX_FILE_BYTES:
            raise ValueError("Generated file exceeds transfer limit or is empty")
        if suffix == ".pdf" and not data.startswith(b"%PDF-"):
            raise ValueError("Generated PDF signature mismatch")
        if suffix in {".docx", ".xlsx", ".pptx", ".zip"} and not data.startswith(b"PK\x03\x04"):
            raise ValueError("Generated ZIP/Office signature mismatch")
        if suffix == ".png" and not data.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("Generated PNG signature mismatch")
        if suffix in {".jpg", ".jpeg"} and not data.startswith(b"\xff\xd8\xff"):
            raise ValueError("Generated JPEG signature mismatch")
        if suffix == ".webp" and not (
                len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"):
            raise ValueError("Generated WebP signature mismatch")
        if suffix == ".gif" and not data.startswith((b"GIF87a", b"GIF89a")):
            raise ValueError("Generated GIF signature mismatch")
        if suffix == ".mp3" and not (
                data.startswith(b"ID3") or
                (len(data) >= 2 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0)):
            raise ValueError("Generated MP3 signature mismatch")
        if suffix == ".wav" and not (len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE"):
            raise ValueError("Generated WAV signature mismatch")
        if suffix in {".m4a", ".mp4"} and not (len(data) >= 12 and data[4:8] == b"ftyp"):
            raise ValueError("Generated MP4/M4A signature mismatch")
        if suffix == ".ogg" and not data.startswith(b"OggS"):
            raise ValueError("Generated Ogg signature mismatch")
        if suffix == ".opus":
            segment_count = data[26] if len(data) > 26 else 0
            packet_offset = 27 + segment_count
            if (not data.startswith(b"OggS") or not 1 <= segment_count <= 64
                    or len(data) < packet_offset + 19 or data[27] < 19
                    or data[packet_offset:packet_offset + 8] != b"OpusHead"):
                raise ValueError("Generated Opus signature mismatch")
        if suffix == ".flac" and not data.startswith(b"fLaC"):
            raise ValueError("Generated FLAC signature mismatch")
        if suffix == ".webm" and not data.startswith(b"\x1A\x45\xDF\xA3"):
            raise ValueError("Generated WebM signature mismatch")
        if suffix in {".html", ".txt", ".md", ".py", ".js", ".ts", ".csv", ".json"}:
            if b"\x00" in data[:4096]:
                raise ValueError("Text file contains unexpected binary content")
        return name, canonical

    def _store_in_transaction(self, conn, cfg, data: bytes, name: str,
                              canonical: str, owner: str, request_id: str,
                              new_objects: list[tuple[dict, str]]):
        """One SQLite write lock owns replay deduplication and object metadata."""
        digest = hashlib.sha256(data).hexdigest()
        prior = conn.execute(
            """SELECT * FROM generated_files
               WHERE owner=? AND request_id=? AND filename=? AND mime=? AND sha256=?
               ORDER BY created_at ASC LIMIT 1""",
            (owner, request_id, name, canonical, digest),
        ).fetchone()
        if prior:
            # A matching SQLite manifest is *not* proof of downloadable bytes.
            # This is especially important when deferred jobs replay after a
            # restart or an object has disappeared from S3/local storage.
            # Never reuse a bearer URL unless the exact prior object can be
            # read back and independently matches its durable size and SHA.
            try:
                previous = self.storage._read(cfg, prior["backend"], prior["object_key"])
            except Exception as exc:
                raise ValueError("Existing generated file readback unavailable") from exc
            if (len(previous) != prior["size"]
                    or hashlib.sha256(previous).hexdigest() != prior["sha256"]):
                raise ValueError("Existing generated file readback integrity mismatch")
            return {
                "id": prior["id"], "token": prior["token"],
                "filename": prior["filename"], "mime_type": prior["mime"],
                "bytes": prior["size"], "sha256": prior["sha256"],
                "backend": prior["backend"], "created_at": prior["created_at"],
                "request_id": request_id, "_created": False,
            }

        file_id = "gen_" + secrets.token_urlsafe(15).replace("-", "").replace("_", "")
        token = secrets.token_urlsafe(24)
        key = f"objects/{file_id}{Path(name).suffix.lower()}"
        # Track before upload; a partially failed local/S3 write may leave
        # an object even though _write raised. Random keys are never shared.
        new_objects.append((cfg, key))
        self.storage._write(cfg, key, data, canonical)
        # A successful provider write ACK alone cannot establish a ready
        # download: validate the object retrieved through the *same* backend
        # path that /api/generated-files ultimately uses. This is bounded
        # by MAX_FILE_BYTES; on mismatch the surrounding store() rollback
        # removes this newly allocated object without touching prior URLs.
        verified = self.storage._read(cfg, cfg["backend"], key)
        if (len(verified) != len(data)
                or hashlib.sha256(verified).hexdigest() != digest):
            raise ValueError("Generated file storage readback integrity mismatch")
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            "INSERT INTO generated_files VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (file_id, token, owner, request_id, name, canonical, len(data),
             digest, cfg["backend"], key, now),
        )
        return {
            "id": file_id, "token": token, "filename": name, "mime_type": canonical,
            "bytes": len(data), "sha256": digest, "backend": cfg["backend"],
            "created_at": now, "request_id": request_id, "_created": True,
        }

    def _rollback_unpublished_objects(self, new_objects: list[tuple[dict, str]]) -> None:
        """Remove only newly allocated random keys after the DB rolls back.

        Existing published bearer URLs and objects are never touched. This
        also handles _write failures before metadata was inserted.
        """
        for cfg, key in reversed(new_objects):
            try:
                if cfg["backend"] == "local":
                    target = (self.storage.root / key).resolve()
                    if not target.is_relative_to(self.storage.root.resolve()):
                        raise ValueError("Invalid generated file rollback key")
                    target.unlink(missing_ok=True)
                    target.with_suffix(".part").unlink(missing_ok=True)
                else:
                    self.storage._s3(cfg).delete_object(
                        Bucket=cfg["s3"]["bucket"], Key=key)
            except Exception:
                logging.getLogger(__name__).exception(
                    "Generated file rollback failed for backend %s", cfg["backend"])

    def store(self, data: bytes, filename: str, mime: str, owner: str, request_id: str):
        name, canonical = self.validate(filename, mime, data)
        cfg = self.storage._config()
        if not cfg["auto_archive"]:
            raise ValueError("Generated file auto-archiving is disabled")
        new_objects: list[tuple[dict, str]] = []
        try:
            with self._db() as conn:
                # SQLite lock serializes independently instantiated server
                # workers/processes, not just threads within one process.
                conn.execute("BEGIN IMMEDIATE")
                return self._store_in_transaction(
                    conn, cfg, data, name, canonical, owner, request_id, new_objects)
        except Exception:
            # The context manager has rolled back before deleting objects.
            self._rollback_unpublished_objects(new_objects)
            raise

    def rewrite_markdown(self, text: str, owner: str, request_id: str, base_url: str):
        source = str(text or "")
        matches = sorted(
            [*FILE_MARKER.finditer(source), *STAGED_MARKER.finditer(source)],
            key=lambda match: match.start(),
        )
        # Even one malformed marker mixed with valid entries must fail before
        # storage. Otherwise an unarchived data: payload could escape in a
        # successful completion alongside otherwise valid file links.
        marker_positions = {m.start() for m in re.finditer(re.escape("![📎 "), source)}
        if marker_positions != {m.start() for m in matches}:
            raise ValueError("Generated file handoff is malformed or unsupported")
        if not matches:
            return source, []
        if len(matches) > MAX_FILES_PER_RESPONSE:
            raise ValueError("Too many generated files in one response")

        # Phase 1: validate every payload and total budget before any writes.
        total = 0
        decoded: list[tuple[re.Match[str], str, str, bytes]] = []
        consumed_stages: list[str] = []
        for match in matches:
            filename = match.group(1)
            if match.re is STAGED_MARKER:
                upload_id = match.group(2).lower()
                if not getattr(self, "staging", None):
                    raise ValueError("Generated staged upload transport unavailable")
                data, mime = self.staging.read(request_id, upload_id, filename, owner_key_id=owner)
                consumed_stages.append(upload_id)
            else:
                mime, encoded = match.group(3), match.group(4)
                if len(encoded) > 4 * ((MAX_INLINE_FILE_BYTES + 2) // 3) + 4:
                    raise ValueError("Generated inline file exceeds transfer limit")
                try:
                    data = base64.b64decode(encoded, validate=True)
                except (binascii.Error, ValueError) as exc:
                    raise ValueError("Generated file handoff has invalid Base64") from exc
            total += len(data)
            if total > MAX_TOTAL_BYTES:
                raise ValueError("Generated files exceed response transfer limit")
            name, canonical = self.validate(filename, mime, data)
            decoded.append((match, name, canonical, data))

        cfg = self.storage._config()
        if not cfg["auto_archive"]:
            raise ValueError("Generated file auto-archiving is disabled")
        origin = (cfg.get("public_base_url") or base_url.rstrip("/"))
        output, offset, records = [], 0, []
        new_objects: list[tuple[dict, str]] = []
        try:
            # One transaction for the WHOLE reply. No client or concurrent
            # retry can observe a half-published multi-file manifest.
            with self._db() as conn:
                conn.execute("BEGIN IMMEDIATE")
                for match, filename, mime, data in decoded:
                    record = self._store_in_transaction(
                        conn, cfg, data, filename, mime, owner, request_id, new_objects)
                    asset = f"{origin}/api/generated-files/{record['id']}/{record['token']}"
                    output.append(source[offset:match.start()])
                    output.append(f"[📎 {record['filename'].replace('[', '').replace(']', '')}]({asset})")
                    records.append(
                        {key: value for key, value in record.items()
                         if key not in {"token", "_created"}} |
                        {"url": asset, "kind": "file", "position": match.start(),
                         "status": "archived"})
                    offset = match.end()
        except Exception:
            self._rollback_unpublished_objects(new_objects)
            raise
        output.append(source[offset:])
        if getattr(self, "staging", None):
            for upload_id in consumed_stages:
                self.staging.drop(request_id, upload_id)
        return "".join(output), records

    def describe(self, file_id: str, owner: str, *, admin: bool = False):
        with self._db() as conn:
            row = conn.execute("SELECT * FROM generated_files WHERE id = ?", (file_id,)).fetchone()
        if not row or (row["owner"] != owner and not admin):
            raise KeyError("Unknown generated file")
        return {k: row[k] for k in ("id", "token", "request_id", "filename", "mime",
                                   "size", "sha256", "backend", "created_at")}

    def read(self, file_id: str, token: str):
        with self._db() as conn:
            row = conn.execute("SELECT * FROM generated_files WHERE id = ?", (file_id,)).fetchone()
        if not row or not secrets.compare_digest(row["token"], token):
            raise KeyError("Unknown generated file")
        data = self.storage._read(self.storage._config(), row["backend"], row["object_key"])
        # The durable manifest is not proof of the bytes fetched later from
        # local disk/S3. Never respond HTTP 200 with a truncated/replaced file.
        if len(data) != row["size"] or hashlib.sha256(data).hexdigest() != row["sha256"]:
            raise ValueError("Generated file integrity verification failed")
        return data, row["mime"], row["filename"]

    def list_owned(self, owners: set[str], after: str = "", limit: int = 50):
        """Keyset pagination over the authenticated account's ownership keys.

        Never return bearer tokens or object storage paths to the library.
        Chunk owner sets to stay within SQLite parameter limits.
        """
        if not 1 <= limit <= 100:
            raise ValueError("invalid generated file page")
        keys = sorted(set(owners))
        candidates = []
        with self._db() as conn:
            conn.execute("BEGIN")
            for start in range(0, len(keys), 200):
                batch = keys[start:start + 200]
                placeholders = ",".join("?" for _ in batch)
                rows = conn.execute(
                    "SELECT id,request_id,filename,mime,size,created_at "
                    "FROM generated_files WHERE owner IN (" + placeholders + ") "
                    "AND id>? ORDER BY id ASC LIMIT ?",
                    (*batch, after, limit + 1),
                ).fetchall()
                candidates.extend(dict(row) for row in rows)
                candidates.sort(key=lambda row: row["id"])
                del candidates[limit + 1:]
        return candidates

    def read_owned(self, file_id: str, owners: set[str]):
        with self._db() as conn:
            row = conn.execute("SELECT owner,token FROM generated_files WHERE id=?", (file_id,)).fetchone()
        if not row or row["owner"] not in owners:
            raise KeyError("Unknown generated file")
        # Keep the archive's existing integrity verification; the bearer
        # capability stays internal to the server.
        return self.read(file_id, row["token"])

    def list_items(self, limit: int = 80):
        with self._db() as conn:
            rows = conn.execute(
                "SELECT id,request_id,filename,mime,size,sha256,backend,created_at "
                "FROM generated_files ORDER BY created_at DESC LIMIT ?",
                (min(200, max(1, limit)),),
            ).fetchall()
        return [dict(row) for row in rows]

    def deletion_identity(self, file_id: str):
        with self._db() as conn:
            row = conn.execute(
                "SELECT owner,request_id FROM generated_files WHERE id=?", (file_id,)
            ).fetchone()
        return (str(row["owner"]), str(row["request_id"])) if row else None

    @staticmethod
    def old_enough(created_at: str, cutoff: datetime) -> bool:
        try:
            created = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
            return created.tzinfo is not None and created <= cutoff
        except (AttributeError, TypeError, ValueError, OverflowError):
            return False

    def aged_candidates(self, cutoff: datetime, after: str = "", limit: int = 100):
        # IDs are immutable; advance even over retained or foreign rows.
        with self._db() as conn:
            rows = conn.execute(
                "SELECT id,owner,request_id,created_at FROM generated_files "
                "WHERE id>? AND created_at<=? ORDER BY id LIMIT ?",
                (after, cutoff.isoformat(), min(500, max(1, limit))),
            ).fetchall()
        return [dict(row) for row in rows]

    def delete(self, file_id: str, *, owner: str | None = None, cutoff: datetime | None = None):
        with self._db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM generated_files WHERE id = ?", (file_id,)).fetchone()
            if not row or (owner is not None and row["owner"] != owner):
                return False
            if cutoff is not None and not self.old_enough(row["created_at"], cutoff):
                raise PermissionError("Generated file is within its retention grace period")
            if row["backend"] == "local":
                target = (self.storage.root / row["object_key"]).resolve()
                if not target.is_relative_to(self.storage.root.resolve()):
                    raise ValueError("Invalid generated file path")
                target.unlink(missing_ok=True)
            else:
                self.storage._s3(self.storage._config()).delete_object(
                    Bucket=self.storage._config()["s3"]["bucket"], Key=row["object_key"])
            conn.execute("DELETE FROM generated_files WHERE id = ?", (file_id,))
        return True
