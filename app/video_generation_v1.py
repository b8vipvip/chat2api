"""Owner-bound durable Web Chat video-generation tasks and reference images.

The planner stores a constrained scene specification. This module never executes
model-generated source code; a separate trusted renderer consumes the validated DSL.
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from pydantic import ValidationError

from .models import ChatCompletionRequest, FileUploadRequest
from .responses_multimodal_input_v183 import validate_image_file

_PRIVATE_HEADERS = {"Cache-Control": "private, no-store", "Vary": "Cookie"}
_TASK_ID_RE = re.compile(r"^vid_[a-f0-9]{32}$")
_REFERENCE_MIME_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}
_MAX_REFERENCE_BYTES = 10 * 1024 * 1024
_MAX_PROMPT_CHARS = 8000
_MAX_NEGATIVE_PROMPT_CHARS = 4000
_MAX_SCENE_SPEC_BYTES = 512 * 1024

DEFAULT_VIDEO_PARAMETERS = {
    "duration_seconds": 5,
    "aspect_ratio": "16:9",
    "resolution": "720p",
    "fps": 24,
    "style": "cinematic_realistic",
    "camera_motion": "auto",
    "audio": True,
    "quality": "standard",
    "seed": 0,
}

_ALLOWED_PARAMETERS = {
    "duration_seconds": {5, 10, 15},
    "aspect_ratio": {"16:9", "9:16", "1:1"},
    "resolution": {"720p", "1080p"},
    "fps": {24, 30},
    "style": {
        "cinematic_realistic", "3d_animation", "anime",
        "documentary", "claymation", "illustration",
    },
    "camera_motion": {"auto", "slow_push_in", "orbit", "tracking", "static"},
    "audio": {True, False},
    "quality": {"draft", "standard", "high"},
}
_ALLOWED_OBJECT_TYPES = {
    "sphere", "cube", "cylinder", "cone", "torus", "plane",
    "rock", "astronaut", "habitat", "planet", "tree", "robot",
    "vehicle", "solar_panel", "text",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_object(value: Any, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(name + " must be an object")
    return value


def _finite_number(value: Any, name: str, minimum: float, maximum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(name + " must be a finite number")
    number = float(value)
    if not math.isfinite(number) or number < minimum or number > maximum:
        raise ValueError(name + " is outside the supported range")
    return number


def _vector(value: Any, name: str, minimum: float = -1000.0,
            maximum: float = 1000.0) -> list[float]:
    if not isinstance(value, list) or len(value) != 3:
        raise ValueError(name + " must contain exactly three coordinates")
    return [_finite_number(item, name, minimum, maximum) for item in value]


def validate_video_parameters(value: Any) -> dict[str, Any]:
    supplied = _json_object(value or {}, "parameters")
    unknown = set(supplied) - set(_ALLOWED_PARAMETERS) - {"seed"}
    if unknown:
        raise ValueError("unsupported video parameter: " + sorted(unknown)[0])
    result = dict(DEFAULT_VIDEO_PARAMETERS)
    for key, choices in _ALLOWED_PARAMETERS.items():
        if key not in supplied:
            continue
        candidate = supplied[key]
        if type(candidate) not in {type(next(iter(choices)))} or candidate not in choices:
            raise ValueError("unsupported value for video parameter: " + key)
        result[key] = candidate
    seed = supplied.get("seed", result["seed"])
    if type(seed) is not int or not 0 <= seed <= 2_147_483_647:
        raise ValueError("seed must be an integer between 0 and 2147483647")
    result["seed"] = seed
    total_frames = result["duration_seconds"] * result["fps"]
    if total_frames > 450:
        raise ValueError("requested frame count exceeds the current limit")
    return result


def validate_scene_spec(value: Any, parameters: dict[str, Any], reference_count: int = 0) -> dict[str, Any]:
    """Validate the model's declarative scene DSL; reject executable source fields."""
    root = _json_object(value, "scene_spec")
    allowed_root = {"version", "title", "summary", "environment", "objects", "shots", "lights", "audio"}
    if set(root) - allowed_root:
        raise ValueError("scene_spec contains unsupported fields")
    if type(root.get("version")) is not int or root.get("version") != 1:
        raise ValueError("scene_spec version must be 1")
    title = root.get("title")
    summary = root.get("summary", "")
    if not isinstance(title, str) or not title.strip() or len(title) > 120:
        raise ValueError("scene_spec title is invalid")
    if not isinstance(summary, str) or len(summary) > 1200:
        raise ValueError("scene_spec summary is invalid")

    objects = root.get("objects")
    shots = root.get("shots")
    lights = root.get("lights", [])
    if not isinstance(objects, list) or not 1 <= len(objects) <= 80:
        raise ValueError("scene_spec must contain between 1 and 80 objects")
    if not isinstance(shots, list) or not 1 <= len(shots) <= 8:
        raise ValueError("scene_spec must contain between 1 and 8 shots")
    if not isinstance(lights, list) or len(lights) > 12:
        raise ValueError("scene_spec supports at most 12 lights")

    normalized_objects: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for index, raw in enumerate(objects):
        obj = _json_object(raw, "scene object")
        allowed = {"id", "type", "position", "scale", "rotation", "material", "motion", "text"}
        if set(obj) - allowed:
            raise ValueError("scene object contains unsupported fields")
        object_id = obj.get("id")
        object_type = obj.get("type")
        if not isinstance(object_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", object_id):
            raise ValueError("scene object id is invalid")
        if object_id in seen_ids:
            raise ValueError("scene object ids must be unique")
        seen_ids.add(object_id)
        if not isinstance(object_type, str) or object_type not in _ALLOWED_OBJECT_TYPES:
            raise ValueError("unsupported scene object type")
        position = _vector(obj.get("position", [0, 0, 0]), "object position")
        scale = _vector(obj.get("scale", [1, 1, 1]), "object scale", 0.01, 100.0)
        rotation = _vector(obj.get("rotation", [0, 0, 0]), "object rotation", -3600.0, 3600.0)
        material = _json_object(obj.get("material", {}), "object material")
        if set(material) - {"color", "metallic", "roughness", "emission", "image_reference"}:
            raise ValueError("object material contains unsupported fields")
        color = material.get("color", [0.6, 0.6, 0.6])
        if not isinstance(color, list) or len(color) != 3:
            raise ValueError("material color must contain three channels")
        color = [_finite_number(channel, "material color", 0.0, 1.0) for channel in color]
        metallic = _finite_number(material.get("metallic", 0.0), "material metallic", 0.0, 1.0)
        roughness = _finite_number(material.get("roughness", 0.65), "material roughness", 0.0, 1.0)
        emission = _finite_number(material.get("emission", 0.0), "material emission", 0.0, 20.0)
        image_reference = material.get("image_reference")
        if image_reference is not None and (type(image_reference) is not int or not 0 <= image_reference < reference_count):
            raise ValueError("material image_reference does not match an uploaded reference image")
        motion = obj.get("motion", [])
        if not isinstance(motion, list) or len(motion) > 120:
            raise ValueError("object motion supports at most 120 keyframes")
        normalized_motion = []
        for keyframe in motion:
            frame = _json_object(keyframe, "object keyframe")
            if set(frame) - {"frame", "position", "rotation", "scale"}:
                raise ValueError("object keyframe contains unsupported fields")
            frame_number = frame.get("frame")
            if type(frame_number) is not int or not 1 <= frame_number <= parameters["duration_seconds"] * parameters["fps"]:
                raise ValueError("object keyframe frame is outside the video timeline")
            normalized_motion.append({
                "frame": frame_number,
                **({"position": _vector(frame["position"], "keyframe position")} if "position" in frame else {}),
                **({"rotation": _vector(frame["rotation"], "keyframe rotation", -3600.0, 3600.0)} if "rotation" in frame else {}),
                **({"scale": _vector(frame["scale"], "keyframe scale", 0.01, 100.0)} if "scale" in frame else {}),
            })
        text_value = obj.get("text", "")
        if object_type == "text" and (not isinstance(text_value, str) or len(text_value) > 160):
            raise ValueError("scene text is invalid")
        normalized_objects.append({
            "id": object_id, "type": object_type, "position": position,
            "scale": scale, "rotation": rotation,
            "material": {"color": color, "metallic": metallic, "roughness": roughness, "emission": emission, **({"image_reference": image_reference} if image_reference is not None else {})},
            "motion": normalized_motion,
            **({"text": text_value} if object_type == "text" else {}),
        })

    total_frames = parameters["duration_seconds"] * parameters["fps"]
    normalized_shots = []
    for raw in shots:
        shot = _json_object(raw, "scene shot")
        if set(shot) - {"id", "start_frame", "end_frame", "camera"}:
            raise ValueError("scene shot contains unsupported fields")
        start = shot.get("start_frame")
        end = shot.get("end_frame")
        if type(start) is not int or type(end) is not int or not 1 <= start <= end <= total_frames:
            raise ValueError("scene shot range is outside the video timeline")
        camera = _json_object(shot.get("camera"), "shot camera")
        if set(camera) - {"position", "target", "focal_length"}:
            raise ValueError("shot camera contains unsupported fields")
        focal = _finite_number(camera.get("focal_length", 50), "camera focal length", 18.0, 120.0)
        normalized_shots.append({
            "id": str(shot.get("id") or "shot")[:48],
            "start_frame": start, "end_frame": end,
            "camera": {
                "position": _vector(camera.get("position", [10, -18, 10]), "camera position"),
                "target": _vector(camera.get("target", [0, 0, 1]), "camera target"),
                "focal_length": focal,
            },
        })

    normalized_lights = []
    for raw in lights:
        light = _json_object(raw, "scene light")
        if set(light) - {"type", "position", "color", "energy", "size"}:
            raise ValueError("scene light contains unsupported fields")
        kind = light.get("type", "area")
        if not isinstance(kind, str) or kind not in {"area", "point", "sun"}:
            raise ValueError("unsupported scene light type")
        color = light.get("color", [1, 1, 1])
        if not isinstance(color, list) or len(color) != 3:
            raise ValueError("light color must contain three channels")
        normalized_lights.append({
            "type": kind,
            "position": _vector(light.get("position", [0, 0, 10]), "light position"),
            "color": [_finite_number(channel, "light color", 0.0, 1.0) for channel in color],
            "energy": _finite_number(light.get("energy", 800), "light energy", 0.0, 50000.0),
            "size": _finite_number(light.get("size", 4), "light size", 0.01, 100.0),
        })

    environment = _json_object(root.get("environment", {}), "scene environment")
    if set(environment) - {"background", "ground_color", "ground", "star_count"}:
        raise ValueError("scene environment contains unsupported fields")
    def color3(raw, name, default):
        raw = default if raw is None else raw
        if not isinstance(raw, list) or len(raw) != 3:
            raise ValueError(name + " must contain three channels")
        return [_finite_number(channel, name, 0.0, 1.0) for channel in raw]
    normalized_environment = {
        "background": color3(environment.get("background"), "background", [0.005, 0.008, 0.02]),
        "ground_color": color3(environment.get("ground_color"), "ground color", [0.18, 0.18, 0.2]),
        "ground": str(environment.get("ground") or "plane")[:32],
        "star_count": int(_finite_number(environment.get("star_count", 120), "star count", 0, 1200)),
    }
    audio = _json_object(root.get("audio", {}), "scene audio")
    if set(audio) - {"enabled", "mood", "base_frequency"}:
        raise ValueError("scene audio contains unsupported fields")
    if "enabled" in audio and type(audio["enabled"]) is not bool:
        raise ValueError("scene audio enabled must be boolean")
    normalized_audio = {
        "enabled": bool(audio.get("enabled", parameters["audio"])) and parameters["audio"],
        "mood": str(audio.get("mood") or "ambient")[:64],
        "base_frequency": _finite_number(audio.get("base_frequency", 55), "audio base frequency", 20.0, 400.0),
    }
    normalized = {
        "version": 1, "title": title.strip(), "summary": summary,
        "environment": normalized_environment,
        "objects": normalized_objects, "shots": normalized_shots,
        "lights": normalized_lights, "audio": normalized_audio,
    }
    if len(json.dumps(normalized, ensure_ascii=False).encode("utf-8")) > _MAX_SCENE_SPEC_BYTES:
        raise ValueError("scene_spec exceeds the 512 KiB limit")
    return normalized


class VideoGenerationStore:
    def __init__(self, data_dir: Path):
        self.root = Path(data_dir) / "video_generation"
        if self.root.is_symlink():
            raise RuntimeError("Video-generation data directory cannot be a symbolic link")
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.root.is_symlink() or not self.root.is_dir():
            raise RuntimeError("Video-generation data directory is invalid")
        if os.name != "nt":
            os.chmod(self.root, 0o700)
        self.jobs_dir = self.root / "jobs"
        self.jobs_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.jobs_dir.is_symlink():
            raise RuntimeError("Video-generation jobs directory cannot be a symbolic link")
        self.db_path = self.root / "video_generation.sqlite3"
        if self.db_path.is_symlink():
            raise RuntimeError("Video-generation database cannot be a symbolic link")
        with sqlite3.connect(self.db_path, timeout=20) as setup_conn:
            setup_conn.execute("PRAGMA journal_mode=WAL")
            setup_conn.execute("PRAGMA synchronous=FULL")
        with self._db() as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS video_tasks (
                id TEXT PRIMARY KEY,
                owner_user_id TEXT NOT NULL,
                owner_key_id TEXT NOT NULL,
                prompt TEXT NOT NULL,
                negative_prompt TEXT NOT NULL,
                model TEXT NOT NULL,
                parameters_json TEXT NOT NULL,
                reference_file_ids_json TEXT NOT NULL,
                scene_spec_json TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL,
                stage TEXT NOT NULL,
                progress INTEGER NOT NULL DEFAULT 0,
                error TEXT NOT NULL DEFAULT '',
                output_relpath TEXT NOT NULL DEFAULT '',
                output_sha256 TEXT NOT NULL DEFAULT '',
                output_bytes INTEGER NOT NULL DEFAULT 0,
                cancel_requested INTEGER NOT NULL DEFAULT 0,
                renderer_lease TEXT NOT NULL DEFAULT '',
                lease_expires_at REAL NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                started_at TEXT NOT NULL DEFAULT '',
                completed_at TEXT NOT NULL DEFAULT ''
            )""")
            conn.execute("CREATE INDEX IF NOT EXISTS video_tasks_owner_created_idx ON video_tasks(owner_user_id, created_at DESC)")
            conn.execute("""CREATE TABLE IF NOT EXISTS video_references (
                file_id TEXT PRIMARY KEY,
                owner_user_id TEXT NOT NULL,
                owner_key_id TEXT NOT NULL,
                filename TEXT NOT NULL,
                mime_type TEXT NOT NULL,
                size_bytes INTEGER NOT NULL,
                sha256 TEXT NOT NULL,
                created_at TEXT NOT NULL
            )""")
            conn.execute("CREATE INDEX IF NOT EXISTS video_references_owner_created_idx ON video_references(owner_user_id, created_at DESC)")

    @contextmanager
    def _db(self):
        conn = sqlite3.connect(self.db_path, timeout=20)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=20000")
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def _task(row: sqlite3.Row | None, *, include_scene: bool = True) -> dict[str, Any] | None:
        if row is None:
            return None
        value = dict(row)
        try:
            value["parameters"] = json.loads(value.pop("parameters_json"))
            value["reference_file_ids"] = json.loads(value.pop("reference_file_ids_json"))
            scene = value.pop("scene_spec_json")
            value["scene_spec"] = json.loads(scene) if scene else None
        except (TypeError, ValueError, json.JSONDecodeError):
            raise RuntimeError("Video-generation task record is corrupt")
        value["cancel_requested"] = bool(value.get("cancel_requested"))
        value.pop("renderer_lease", None)
        value.pop("lease_expires_at", None)
        value.pop("output_relpath", None)
        if not include_scene:
            value.pop("scene_spec", None)
        if value.get("status") == "completed":
            value["download_url"] = "/api/user/video/tasks/" + value["id"] + "/download"
        else:
            value["download_url"] = None
        return value

    def create_reference(self, user_id: str, owner_key_id: str, item: Any) -> dict[str, Any]:
        created = _now()
        with self._db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """INSERT INTO video_references
                   (file_id,owner_user_id,owner_key_id,filename,mime_type,size_bytes,sha256,created_at)
                   VALUES (?,?,?,?,?,?,?,?)
                   ON CONFLICT(file_id) DO UPDATE SET
                     owner_user_id=excluded.owner_user_id, owner_key_id=excluded.owner_key_id,
                     filename=excluded.filename, mime_type=excluded.mime_type,
                     size_bytes=excluded.size_bytes, sha256=excluded.sha256""",
                (item.file_id, user_id, owner_key_id, item.filename, item.mime_type,
                 int(item.size), str(item.sha256 or ""), created),
            )
        return {
            "id": item.file_id, "filename": item.filename, "mime_type": item.mime_type,
            "bytes": int(item.size), "created_at": created,
            "preview_url": "/api/user/chat/files/" + item.file_id + "/download",
        }

    def get_reference(self, file_id: str, user_id: str, owner_key_id: str) -> dict[str, Any] | None:
        with self._db() as conn:
            row = conn.execute(
                "SELECT * FROM video_references WHERE file_id=? AND owner_user_id=? AND owner_key_id=?",
                (file_id, user_id, owner_key_id),
            ).fetchone()
        return dict(row) if row else None

    def list_references(self, user_id: str, owner_key_id: str, limit: int = 40) -> list[dict[str, Any]]:
        with self._db() as conn:
            rows = conn.execute(
                """SELECT file_id,filename,mime_type,size_bytes,created_at
                   FROM video_references
                   WHERE owner_user_id=? AND owner_key_id=?
                   ORDER BY created_at DESC LIMIT ?""",
                (user_id, owner_key_id, max(1, min(int(limit), 80))),
            ).fetchall()
        return [{
            "id": row["file_id"], "filename": row["filename"],
            "mime_type": row["mime_type"], "bytes": row["size_bytes"],
            "created_at": row["created_at"],
            "preview_url": "/api/user/chat/files/" + row["file_id"] + "/download",
        } for row in rows]

    def referenced_file_ids(self) -> set[str]:
        with self._db() as conn:
            rows = conn.execute("SELECT file_id FROM video_references").fetchall()
        return {str(row["file_id"]) for row in rows}

    def create_task(self, *, user_id: str, owner_key_id: str, prompt: str,
                    negative_prompt: str, model: str, parameters: dict[str, Any],
                    reference_file_ids: list[str]) -> dict[str, Any]:
        task_id = "vid_" + uuid.uuid4().hex
        now = _now()
        job_dir = self.jobs_dir / task_id
        job_dir.mkdir(parents=True, exist_ok=False, mode=0o700)
        try:
            with self._db() as conn:
                conn.execute("BEGIN IMMEDIATE")
                active = conn.execute(
                    """SELECT COUNT(*) AS count FROM video_tasks
                       WHERE owner_user_id=? AND owner_key_id=?
                         AND status IN ('planning','queued','rendering','encoding','validating')""",
                    (user_id, owner_key_id),
                ).fetchone()
                if active and int(active["count"]) >= 1:
                    raise RuntimeError("当前账户已有正在处理的视频任务，请完成或取消后再创建")
                for file_id in reference_file_ids:
                    row = conn.execute(
                        "SELECT 1 FROM video_references WHERE file_id=? AND owner_user_id=? AND owner_key_id=?",
                        (file_id, user_id, owner_key_id),
                    ).fetchone()
                    if row is None:
                        raise KeyError("reference image not found")
                conn.execute(
                    """INSERT INTO video_tasks
                       (id,owner_user_id,owner_key_id,prompt,negative_prompt,model,
                        parameters_json,reference_file_ids_json,status,stage,progress,
                        created_at,updated_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (task_id, user_id, owner_key_id, prompt, negative_prompt, model,
                     json.dumps(parameters, ensure_ascii=False, separators=(",", ":")),
                     json.dumps(reference_file_ids, separators=(",", ":")),
                     "planning", "等待 AI 规划场景", 2, now, now),
                )
                row = conn.execute("SELECT * FROM video_tasks WHERE id=?", (task_id,)).fetchone()
        except BaseException:
            shutil.rmtree(job_dir, ignore_errors=True)
            raise
        return self._task(row) or {}

    def prepare_reference_assets(self, task_id: str, assets: list[tuple[str, bytes]]) -> None:
        if not _TASK_ID_RE.fullmatch(task_id):
            raise ValueError("invalid video task id")
        job_dir = (self.jobs_dir / task_id).resolve()
        if not job_dir.is_relative_to(self.jobs_dir.resolve()) or job_dir.is_symlink() or not job_dir.is_dir():
            raise ValueError("video task directory is invalid")
        reference_dir = job_dir / "references"
        reference_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        extensions = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif"}
        manifest = []
        for index, (mime_type, payload) in enumerate(assets):
            extension = extensions.get(mime_type)
            if not extension or not isinstance(payload, bytes) or not payload or len(payload) > _MAX_REFERENCE_BYTES:
                raise ValueError("reference image asset is invalid")
            filename = "ref_%02d%s" % (index, extension)
            target = reference_dir / filename
            temporary = reference_dir / (filename + ".tmp")
            temporary.write_bytes(payload)
            os.replace(temporary, target)
            manifest.append({"index": index, "filename": filename, "mime_type": mime_type, "size_bytes": len(payload)})
        manifest_path = reference_dir / "manifest.json"
        temporary_manifest = reference_dir / "manifest.json.tmp"
        temporary_manifest.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        os.replace(temporary_manifest, manifest_path)

    def claim_planning(self, task_id: str, user_id: str, owner_key_id: str) -> str:
        token = uuid.uuid4().hex
        now = time.time()
        with self._db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """SELECT status,renderer_lease,lease_expires_at FROM video_tasks
                   WHERE id=? AND owner_user_id=? AND owner_key_id=?""",
                (task_id, user_id, owner_key_id),
            ).fetchone()
            if row is None:
                raise KeyError("video task not found")
            if row["status"] != "planning":
                raise ValueError("video task is not waiting for scene planning")
            if row["renderer_lease"] and float(row["lease_expires_at"] or 0) > now:
                raise RuntimeError("AI 场景规划正在执行，请稍后查看任务状态")
            conn.execute(
                """UPDATE video_tasks SET renderer_lease=?,lease_expires_at=?,stage='AI 正在规划分镜',
                   progress=5,updated_at=? WHERE id=?""",
                (token, now + 900, _now(), task_id),
            )
        return token

    def fail_planning(self, task_id: str, lease_token: str, error: str) -> None:
        with self._db() as conn:
            conn.execute(
                """UPDATE video_tasks SET status='failed',stage='AI 场景规划失败',
                   error=?,renderer_lease='',lease_expires_at=0,updated_at=?
                   WHERE id=? AND status='planning' AND renderer_lease=?""",
                (str(error)[:1200], _now(), task_id, lease_token),
            )

    def get_task(self, task_id: str, user_id: str, owner_key_id: str) -> dict[str, Any] | None:
        with self._db() as conn:
            row = conn.execute(
                "SELECT * FROM video_tasks WHERE id=? AND owner_user_id=? AND owner_key_id=?",
                (task_id, user_id, owner_key_id),
            ).fetchone()
        return self._task(row)

    def list_tasks(self, user_id: str, owner_key_id: str, limit: int = 30) -> list[dict[str, Any]]:
        with self._db() as conn:
            rows = conn.execute(
                """SELECT * FROM video_tasks WHERE owner_user_id=? AND owner_key_id=?
                   ORDER BY created_at DESC LIMIT ?""",
                (user_id, owner_key_id, max(1, min(int(limit), 60))),
            ).fetchall()
        return [self._task(row, include_scene=False) or {} for row in rows]

    def set_scene_spec(self, task_id: str, user_id: str, owner_key_id: str,
                       scene_spec: dict[str, Any], lease_token: str = "") -> dict[str, Any] | None:
        now = _now()
        encoded = json.dumps(scene_spec, ensure_ascii=False, separators=(",", ":"))
        job_dir = self.jobs_dir / task_id
        if job_dir.is_symlink() or not job_dir.is_dir():
            raise ValueError("video task directory is invalid")
        temporary = job_dir / "scene_spec.json.tmp"
        scene_path = job_dir / "scene_spec.json"
        temporary.write_text(encoded, encoding="utf-8")
        os.replace(temporary, scene_path)
        with self._db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """SELECT status,renderer_lease,lease_expires_at FROM video_tasks
                   WHERE id=? AND owner_user_id=? AND owner_key_id=?""",
                (task_id, user_id, owner_key_id),
            ).fetchone()
            if row is None:
                return None
            if row["status"] != "planning":
                raise ValueError("task is no longer in the planning state")
            if lease_token:
                if row["renderer_lease"] != lease_token:
                    raise ValueError("AI planning lease expired; retry the planning step")
            elif row["renderer_lease"] and float(row["lease_expires_at"] or 0) > time.time():
                raise RuntimeError("AI 场景规划正在执行，请稍后查看任务状态")
            conn.execute(
                """UPDATE video_tasks SET scene_spec_json=?,status='queued',
                   stage='场景规划完成，等待渲染器',progress=12,renderer_lease='',
                   lease_expires_at=0,updated_at=?
                   WHERE id=? AND owner_user_id=? AND owner_key_id=?""",
                (encoded, now, task_id, user_id, owner_key_id),
            )
            updated = conn.execute("SELECT * FROM video_tasks WHERE id=?", (task_id,)).fetchone()
        return self._task(updated)

    def requeue_after_visual_review(
        self, task_id: str, user_id: str, owner_key_id: str, scene_spec: dict[str, Any],
    ) -> dict[str, Any] | None:
        if not _TASK_ID_RE.fullmatch(task_id):
            raise ValueError("video task directory is invalid")
        encoded = json.dumps(scene_spec, ensure_ascii=False, separators=(",", ":"))
        job_dir = self.jobs_dir / task_id
        if (
            job_dir.is_symlink() or not job_dir.is_dir()
            or not job_dir.resolve().is_relative_to(self.jobs_dir.resolve())
        ):
            raise ValueError("video task directory is invalid")
        scene_path = job_dir / "scene_spec.json"
        if scene_path.is_symlink():
            raise ValueError("video scene specification path is a symlink")
        now = _now()
        with self._db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """SELECT status,cancel_requested FROM video_tasks
                   WHERE id=? AND owner_user_id=? AND owner_key_id=?""",
                (task_id, user_id, owner_key_id),
            ).fetchone()
            if row is None:
                return None
            if row["status"] != "completed" or bool(row["cancel_requested"]):
                raise ValueError("only a completed, non-cancelled render can be requeued for visual repair")
            temporary = job_dir / ("scene_spec." + uuid.uuid4().hex + ".tmp")
            try:
                with temporary.open("x", encoding="utf-8") as handle:
                    handle.write(encoded)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, scene_path)
            finally:
                try:
                    temporary.unlink()
                except FileNotFoundError:
                    pass
            changed = conn.execute(
                """UPDATE video_tasks SET scene_spec_json=?,status='queued',
                   stage='GPT 画面审查已修复场景，等待逐镜头重新渲染',
                   progress=12,error='',output_relpath='',output_sha256='',output_bytes=0,
                   cancel_requested=0,renderer_lease='',lease_expires_at=0,
                   completed_at='',updated_at=? WHERE id=? AND owner_user_id=? AND owner_key_id=?
                     AND status='completed' AND cancel_requested=0""",
                (encoded, _now(), task_id, user_id, owner_key_id),
            ).rowcount
            if not changed:
                raise RuntimeError("video task changed before visual repair could be queued")
            updated = conn.execute("SELECT * FROM video_tasks WHERE id=?", (task_id,)).fetchone()
        return self._task(updated)

    def fail_visual_review(
        self, task_id: str, user_id: str, owner_key_id: str, error: str,
    ) -> dict[str, Any] | None:
        with self._db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """SELECT status FROM video_tasks
                   WHERE id=? AND owner_user_id=? AND owner_key_id=?""",
                (task_id, user_id, owner_key_id),
            ).fetchone()
            if row is None:
                return None
            if row["status"] == "completed":
                conn.execute(
                    """UPDATE video_tasks SET status='failed',stage='最终画面检查未通过',
                       error=?,output_relpath='',output_sha256='',output_bytes=0,updated_at=?
                       WHERE id=? AND owner_user_id=? AND owner_key_id=?""",
                    (str(error)[:1200], _now(), task_id, user_id, owner_key_id),
                )
            updated = conn.execute("SELECT * FROM video_tasks WHERE id=?", (task_id,)).fetchone()
        return self._task(updated)

    def retry_render(self, task_id: str, user_id: str, owner_key_id: str) -> dict[str, Any] | None:
        with self._db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM video_tasks WHERE id=? AND owner_user_id=? AND owner_key_id=?",
                (task_id, user_id, owner_key_id),
            ).fetchone()
            if row is None:
                return None
            if (row["status"] not in {"failed", "stalled"} or not row["scene_spec_json"]
                    or row["cancel_requested"] or row["renderer_lease"]
                    or row["stage"] == "最终画面检查未通过"):
                raise ValueError("当前任务没有可重试的渲染阶段")
            conn.execute(
                """UPDATE video_tasks SET status='queued',stage='等待恢复未完成分镜',
                   progress=12,error='',output_relpath='',output_sha256='',output_bytes=0,
                   completed_at='',lease_expires_at=0,updated_at=? WHERE id=?""",
                (_now(), task_id),
            )
            updated = conn.execute("SELECT * FROM video_tasks WHERE id=?", (task_id,)).fetchone()
        return self._task(updated)

    def cancel_task(self, task_id: str, user_id: str, owner_key_id: str) -> dict[str, Any] | None:
        now = _now()
        with self._db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT status FROM video_tasks WHERE id=? AND owner_user_id=? AND owner_key_id=?",
                (task_id, user_id, owner_key_id),
            ).fetchone()
            if row is None:
                return None
            status = str(row["status"])
            if status in {"completed", "failed", "cancelled", "stalled"}:
                updated = conn.execute("SELECT * FROM video_tasks WHERE id=?", (task_id,)).fetchone()
                return self._task(updated)
            if status in {"planning", "queued"}:
                conn.execute(
                    """UPDATE video_tasks SET status='cancelled',stage='已取消',
                       cancel_requested=1,updated_at=? WHERE id=?""",
                    (now, task_id),
                )
            else:
                conn.execute(
                    """UPDATE video_tasks SET cancel_requested=1,stage='正在请求取消',
                       updated_at=? WHERE id=?""",
                    (now, task_id),
                )
            updated = conn.execute("SELECT * FROM video_tasks WHERE id=?", (task_id,)).fetchone()
        return self._task(updated)

    def set_renderer_progress(self, task_id: str, *, status: str, stage: str,
                              progress: int, error: str = "") -> None:
        if status not in {"rendering", "encoding", "validating", "failed", "stalled", "cancelled"}:
            raise ValueError("invalid renderer task state")
        with self._db() as conn:
            conn.execute(
                """UPDATE video_tasks SET status=?,stage=?,progress=?,error=?,updated_at=?
                   WHERE id=?""",
                (status, str(stage)[:160], max(0, min(99, int(progress))),
                 str(error)[:1200], _now(), task_id),
            )

    def set_completed(self, task_id: str, output_path: Path, sha256: str, size_bytes: int) -> None:
        resolved = output_path.resolve()
        if not resolved.is_relative_to(self.jobs_dir.resolve()) or not resolved.is_file():
            raise ValueError("renderer output path is outside the video jobs directory")
        with self._db() as conn:
            conn.execute(
                """UPDATE video_tasks SET status='completed',stage='视频已完成',
                   progress=100,error='',output_relpath=?,output_sha256=?,
                   output_bytes=?,completed_at=?,updated_at=? WHERE id=?""",
                (str(resolved.relative_to(self.root.resolve())), sha256, int(size_bytes),
                 _now(), _now(), task_id),
            )

    def output_for_task(self, task: dict[str, Any]) -> tuple[Path, str, int] | None:
        with self._db() as conn:
            row = conn.execute(
                "SELECT output_relpath,output_sha256,output_bytes FROM video_tasks WHERE id=?",
                (task["id"],),
            ).fetchone()
        if not row or not row["output_relpath"]:
            return None
        path = (self.root / str(row["output_relpath"])).resolve()
        if not path.is_relative_to(self.jobs_dir.resolve()) or not path.is_file():
            return None
        size = path.stat().st_size
        if size <= 0 or size != int(row["output_bytes"]):
            return None
        digest_builder = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest_builder.update(chunk)
        digest = digest_builder.hexdigest()
        if digest != row["output_sha256"]:
            return None
        return path, digest, size


def install_video_generation_v1(
    app: FastAPI,
    resolve_chat_identity: Callable[..., Any],
    same_origin_check: Callable[[Request], bool],
) -> FastAPI:
    if getattr(app.state, "video_generation_v1_installed", False):
        return app
    store = VideoGenerationStore(app.state.settings.data_dir)
    app.state.video_generation_store = store

    async def identity(request: Request, *, mutation: bool = False):
        if mutation and not same_origin_check(request):
            raise HTTPException(status_code=403, detail="Same-origin request required", headers=_PRIVATE_HEADERS)
        user, principal = await resolve_chat_identity(request)
        if user.get("is_guest"):
            raise HTTPException(status_code=403, detail="生成视频仅支持已登录账户", headers=_PRIVATE_HEADERS)
        if "chat" not in principal.scopes or "models" not in principal.scopes:
            raise HTTPException(status_code=403, detail="Web Chat 服务密钥缺少视频生成所需的 chat/models 权限", headers=_PRIVATE_HEADERS)
        return user, principal

    def delivery_view(task: dict[str, Any], user_id: str, owner_key_id: str) -> dict[str, Any]:
        # Keep renderer completion separate from delivery approval. The legacy
        # direct-scene endpoint has no multi-stage plan and retains its contract.
        if task.get("status") != "completed":
            return task
        workflow = getattr(app.state, "video_project_workflow_store", None)
        project = workflow.get(task["id"], user_id, owner_key_id) if workflow else None
        if project and (project.get("plan") or project.get("audit")):
            review = project.get("review") or {}
            approved = (
                bool(project.get("audit"))
                and review.get("approved") is True
                and bool(task.get("output_sha256"))
                and review.get("output_sha256") == task.get("output_sha256")
            )
            if not approved:
                task = {**task, "download_url": None, "delivery_status": "review_pending"}
            else:
                task = {**task, "delivery_status": "approved"}
        return task

    def task_or_404(task_id: str, user_id: str, owner_key_id: str):
        if not _TASK_ID_RE.fullmatch(task_id):
            raise HTTPException(status_code=404, detail="video task not found", headers=_PRIVATE_HEADERS)
        task = store.get_task(task_id, user_id, owner_key_id)
        if task is None:
            raise HTTPException(status_code=404, detail="video task not found", headers=_PRIVATE_HEADERS)
        return delivery_view(task, user_id, owner_key_id)

    @app.get("/api/user/video/tasks")
    async def user_video_tasks(request: Request, limit: int = 30) -> Response:
        user, principal = await identity(request)
        user_id = str(user["user_id"])
        tasks = store.list_tasks(user_id, principal.key_id, limit)
        return JSONResponse({"data": [delivery_view(task, user_id, principal.key_id) for task in tasks]},
                            headers=_PRIVATE_HEADERS)

    @app.post("/api/user/video/tasks")
    async def user_video_create_task(request: Request) -> Response:
        user, principal = await identity(request, mutation=True)
        try:
            body = await request.json()
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="invalid video task body", headers=_PRIVATE_HEADERS)
        if not isinstance(body, dict) or set(body) - {
            "prompt", "negative_prompt", "model", "parameters",
            "reference_file_ids", "reuse_last_reference",
            "github_repository", "github_sync_enabled",
        }:
            raise HTTPException(status_code=422, detail="invalid video task fields", headers=_PRIVATE_HEADERS)
        github_sync_enabled = body.get("github_sync_enabled", False)
        github_repository = body.get("github_repository", "")
        if type(github_sync_enabled) is not bool:
            raise HTTPException(status_code=422, detail="github_sync_enabled must be boolean", headers=_PRIVATE_HEADERS)
        if github_sync_enabled:
            if not isinstance(github_repository, str) or not re.fullmatch(
                r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}", github_repository.strip(),
            ):
                raise HTTPException(status_code=422, detail="GitHub 仓库必须使用 owner/repo 格式", headers=_PRIVATE_HEADERS)
            oauth_store = getattr(request.app.state, "plugin_oauth_store", None)
            connection = oauth_store.connection(str(user["user_id"]), "github") if oauth_store else None
            if not connection:
                raise HTTPException(
                    status_code=409,
                    detail="请先连接 GitHub，并授权视频项目写入。点击「授权 GitHub 写入」后继续。",
                    headers=_PRIVATE_HEADERS,
                )
            if not ({"public_repo", "repo"} & set(connection.get("scopes") or [])):
                raise HTTPException(
                    status_code=409,
                    detail="当前 GitHub 连接只有读取权限。请点击「授权 GitHub 写入」并授予 public_repo 权限后继续。",
                    headers=_PRIVATE_HEADERS,
                )
        prompt = body.get("prompt")
        negative = body.get("negative_prompt", "")
        model = body.get("model", "default")
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > _MAX_PROMPT_CHARS:
            raise HTTPException(status_code=422, detail="提示词不能为空且不能超过 8000 个字符", headers=_PRIVATE_HEADERS)
        if not isinstance(negative, str) or len(negative) > _MAX_NEGATIVE_PROMPT_CHARS:
            raise HTTPException(status_code=422, detail="负面提示词不能超过 4000 个字符", headers=_PRIVATE_HEADERS)
        if not isinstance(model, str) or not model.strip() or len(model) > 120:
            raise HTTPException(status_code=422, detail="invalid planning model", headers=_PRIVATE_HEADERS)
        try:
            parameters = validate_video_parameters(body.get("parameters", {}))
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error), headers=_PRIVATE_HEADERS) from None
        raw_refs = body.get("reference_file_ids", [])
        if body.get("reuse_last_reference", False) not in (True, False) or type(body.get("reuse_last_reference", False)) is not bool:
            raise HTTPException(status_code=422, detail="reuse_last_reference must be boolean", headers=_PRIVATE_HEADERS)
        if not isinstance(raw_refs, list) or len(raw_refs) > 4 or any(not isinstance(x, str) or not re.fullmatch(r"file_[A-Za-z0-9]{8,64}", x) for x in raw_refs):
            raise HTTPException(status_code=422, detail="最多支持 4 张参考图片", headers=_PRIVATE_HEADERS)
        reference_ids = list(dict.fromkeys(raw_refs))
        if body.get("reuse_last_reference") is True:
            latest = store.list_references(str(user["user_id"]), principal.key_id, 1)
            if latest:
                latest_id = str(latest[0]["id"])
                reference_ids = [latest_id, *[x for x in reference_ids if x != latest_id]][:4]
        if len(reference_ids) > 4:
            raise HTTPException(status_code=422, detail="最多支持 4 张参考图片", headers=_PRIVATE_HEADERS)
        try:
            task = store.create_task(
                user_id=str(user["user_id"]), owner_key_id=principal.key_id,
                prompt=prompt.strip(), negative_prompt=negative.strip(),
                model=model.strip(), parameters=parameters,
                reference_file_ids=reference_ids,
            )
            reference_assets = []
            for file_id in reference_ids:
                stored, payload = validate_image_file(request.app.state.file_store, file_id, principal)
                if stored.size > _MAX_REFERENCE_BYTES:
                    raise ValueError("参考图片不能超过 10 MiB")
                reference_assets.append((stored.mime_type, payload))
            store.prepare_reference_assets(task["id"], reference_assets)
            from .video_project_workflow_v2 import VideoProjectWorkflowStore
            workflow_store = getattr(request.app.state, "video_project_workflow_store", None)
            if workflow_store is None:
                workflow_store = VideoProjectWorkflowStore(request.app.state.settings.data_dir)
                request.app.state.video_project_workflow_store = workflow_store
            workflow_store.ensure(
                task, str(user["user_id"]), principal.key_id,
                github_repository=github_repository.strip() if github_sync_enabled else "",
                github_sync_enabled=github_sync_enabled,
            )
        except KeyError:
            raise HTTPException(status_code=404, detail="reference image not found", headers=_PRIVATE_HEADERS) from None
        except RuntimeError as error:
            raise HTTPException(status_code=409, detail=str(error), headers=_PRIVATE_HEADERS) from None
        except HTTPException:
            if "task" in locals() and task.get("id"):
                store.cancel_task(task["id"], str(user["user_id"]), principal.key_id)
            raise
        except (ValueError, OSError) as error:
            if "task" in locals() and task.get("id"):
                store.cancel_task(task["id"], str(user["user_id"]), principal.key_id)
            raise HTTPException(status_code=422, detail=str(error), headers=_PRIVATE_HEADERS) from None
        return JSONResponse(task, status_code=201, headers=_PRIVATE_HEADERS)

    @app.get("/api/user/video/tasks/{task_id}")
    async def user_video_get_task(task_id: str, request: Request) -> Response:
        user, principal = await identity(request)
        return JSONResponse(task_or_404(task_id, str(user["user_id"]), principal.key_id),
                            headers=_PRIVATE_HEADERS)

    @app.post("/api/user/video/tasks/{task_id}/plan")
    async def user_video_plan_scene(task_id: str, request: Request) -> Response:
        user, principal = await identity(request, mutation=True)
        task = task_or_404(task_id, str(user["user_id"]), principal.key_id)
        try:
            lease_token = store.claim_planning(task_id, str(user["user_id"]), principal.key_id)
        except RuntimeError as error:
            raise HTTPException(status_code=409, detail=str(error), headers=_PRIVATE_HEADERS) from None
        except ValueError as error:
            raise HTTPException(status_code=409, detail=str(error), headers=_PRIVATE_HEADERS) from None

        parameters = task["parameters"]
        frames = parameters["duration_seconds"] * parameters["fps"]
        system_prompt = "\n".join([
            "你是专业程序化 3D 动画导演。把用户需求转换成安全、受限、可验证的 Blender 场景 DSL JSON。",
            "只返回 JSON 对象，不要 Markdown、解释、Python、JavaScript、shell 命令或任何可执行代码。",
            "顶层结构：version=1,title,summary,environment,objects,shots,lights,audio。",
            "environment 可包含 background RGB、ground_color RGB、ground 字符串、star_count 整数。",
            "objects 为 1 到 80 项，每项含唯一 id、type、position、scale、rotation、material，可选 motion。允许 type：sphere,cube,cylinder,cone,torus,plane,rock,astronaut,habitat,planet,tree,robot,vehicle,solar_panel,text。",
            "material 只能含 color RGB(0..1)、metallic(0..1)、roughness(0..1)、emission(0..20)，可选 image_reference 整数索引（仅当用户上传了参考图时，索引从 0 开始）。motion 为最多 120 个关键帧，每项只含 frame、position、rotation、scale。",
            "shots 为 1 到 8 项，每项含 id、start_frame、end_frame、camera；camera 含 position、target、focal_length(18..120)。镜头必须在时间线上连贯合理。",
            "lights 最多 12 项，type 只能 area、point、sun；含 position、color、energy、size。audio 只含 enabled、mood、base_frequency。",
            "总帧数必须严格为 " + str(frames) + "，帧率 " + str(parameters["fps"]) + "，时长 " + str(parameters["duration_seconds"]) + " 秒，分辨率 " + parameters["resolution"] + "，比例 " + parameters["aspect_ratio"] + "，风格 " + parameters["style"] + "，镜头运动 " + parameters["camera_motion"] + "。",
            "如果用户要求把参考图实际显示在画面中，可将 image_reference 放在对应物体的 material 中，并创建 plane 物体；否则只把参考图作为视觉风格参考。",
            "不要输出 schema 以外字段，不要把提示词、图片 URL、文件名或用户隐私写入 scene_spec。",
        ])
        user_content = [
            "用户视频需求：\n" + task["prompt"] +
            "\n负面提示词：\n" + (task["negative_prompt"] or "无") +
            "\n请结合用户上传的参考图生成完整场景 JSON，总帧数为 " + str(frames) + "。"
        ]
        content_parts = [{"type": "text", "text": user_content[0]}]
        try:
            for file_id in task["reference_file_ids"]:
                stored, payload = validate_image_file(request.app.state.file_store, file_id, principal)
                data_url = "data:" + stored.mime_type + ";base64," + base64.b64encode(payload).decode("ascii")
                content_parts.append({"type": "image_url", "image_url": {"url": data_url}})
            from .web_chat_identity_v1 import web_chat_model_decision
            decision = web_chat_model_decision(request.app, principal, task["model"])
            if decision.get("allowed") is not True:
                raise HTTPException(status_code=403, detail={
                    "code": "model_not_entitled",
                    "message": "当前账户不允许使用该视频规划模型",
                    "reason": decision.get("reason"),
                    "model": decision.get("model"),
                }, headers=_PRIVATE_HEADERS)
            body = ChatCompletionRequest(
                model=task["model"],
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": content_parts},
                ],
                stream=False,
                timeout=900,
                max_completion_tokens=6000,
            )
            request.scope["chat2api_mode1_web_chat"] = True
            request.scope["chat2api_web_chat_user_id"] = str(user["user_id"])
            from .telemetry import request_execution_mode_context
            mode_token = request_execution_mode_context.set("mode1")
            try:
                adapter = request.app.state.chat_completions_adapter
                response = await adapter(body, request, None, "req_vidplan_" + uuid.uuid4().hex, principal)
            finally:
                request_execution_mode_context.reset(mode_token)
            status_code = int(getattr(response, "status_code", 200))
            response_body = getattr(response, "body", None)
            if status_code >= 400:
                detail = "AI 场景规划请求失败"
                if response_body:
                    try:
                        error_payload = json.loads(response_body.decode("utf-8"))
                        detail = str(error_payload.get("error", {}).get("message") or error_payload.get("detail") or detail)
                    except Exception:
                        pass
                raise RuntimeError(detail[:600])
            if isinstance(response_body, bytes):
                payload = json.loads(response_body.decode("utf-8"))
            elif isinstance(response, dict):
                payload = response
            else:
                raise RuntimeError("AI 场景规划没有返回 JSON 响应")
            message_content = payload.get("choices", [{}])[0].get("message", {}).get("content")
            if isinstance(message_content, list):
                message_content = "\n".join(str(part.get("text") or "") for part in message_content if isinstance(part, dict))
            if not isinstance(message_content, str):
                raise RuntimeError("AI 没有返回有效的场景 JSON")
            source = message_content.strip()
            start = source.find("{")
            end = source.rfind("}")
            if start < 0 or end <= start:
                raise ValueError("AI 返回内容不是有效 JSON 场景方案")
            scene_spec = json.loads(source[start:end + 1])
            scene_spec = validate_scene_spec(scene_spec, parameters, len(task["reference_file_ids"]))
            updated = store.set_scene_spec(task_id, str(user["user_id"]), principal.key_id, scene_spec, lease_token)
            if updated is None:
                raise HTTPException(status_code=404, detail="video task not found", headers=_PRIVATE_HEADERS)
            return JSONResponse(updated, headers=_PRIVATE_HEADERS)
        except HTTPException:
            store.fail_planning(task_id, lease_token, "AI 场景规划请求被拒绝")
            raise
        except Exception as error:
            store.fail_planning(task_id, lease_token, str(error))
            raise HTTPException(status_code=502, detail=str(error)[:600], headers=_PRIVATE_HEADERS) from None

    @app.post("/api/user/video/tasks/{task_id}/scene")
    async def user_video_submit_scene(task_id: str, request: Request) -> Response:
        user, principal = await identity(request, mutation=True)
        task_or_404(task_id, str(user["user_id"]), principal.key_id)
        try:
            if int(request.headers.get("content-length") or 0) > 1024 * 1024:
                raise HTTPException(status_code=413, detail="scene specification exceeds the 1 MiB request limit", headers=_PRIVATE_HEADERS)
            body = await request.json()
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="invalid scene body", headers=_PRIVATE_HEADERS)
        if not isinstance(body, dict) or set(body) != {"scene_spec"}:
            raise HTTPException(status_code=422, detail="scene body must contain scene_spec only", headers=_PRIVATE_HEADERS)
        task = store.get_task(task_id, str(user["user_id"]), principal.key_id)
        try:
            scene_spec = validate_scene_spec(body["scene_spec"], task["parameters"], len(task["reference_file_ids"]))
            updated = store.set_scene_spec(task_id, str(user["user_id"]), principal.key_id, scene_spec)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error), headers=_PRIVATE_HEADERS) from None
        if updated is None:
            raise HTTPException(status_code=404, detail="video task not found", headers=_PRIVATE_HEADERS)
        return JSONResponse(updated, headers=_PRIVATE_HEADERS)

    @app.post("/api/user/video/tasks/{task_id}/retry-render")
    async def user_video_retry_render(task_id: str, request: Request) -> Response:
        user, principal = await identity(request, mutation=True)
        task_or_404(task_id, str(user["user_id"]), principal.key_id)
        try:
            task = store.retry_render(task_id, str(user["user_id"]), principal.key_id)
        except ValueError as error:
            raise HTTPException(409, detail=str(error), headers=_PRIVATE_HEADERS) from None
        if task is None:
            raise HTTPException(404, detail="video task not found", headers=_PRIVATE_HEADERS)
        return JSONResponse(task, headers=_PRIVATE_HEADERS)

    @app.post("/api/user/video/tasks/{task_id}/cancel")
    async def user_video_cancel_task(task_id: str, request: Request) -> Response:
        user, principal = await identity(request, mutation=True)
        task_or_404(task_id, str(user["user_id"]), principal.key_id)
        task = store.cancel_task(task_id, str(user["user_id"]), principal.key_id)
        return JSONResponse(task or {}, headers=_PRIVATE_HEADERS)

    @app.post("/api/user/video/references")
    async def user_video_upload_reference(request: Request) -> Response:
        user, principal = await identity(request, mutation=True)
        if "files" not in principal.scopes:
            raise HTTPException(status_code=403, detail="Web Chat shared API Key lacks files permission", headers=_PRIVATE_HEADERS)
        try:
            if int(request.headers.get("content-length") or 0) > 14 * 1024 * 1024:
                raise HTTPException(status_code=413, detail="reference image upload exceeds the 14 MiB request limit", headers=_PRIVATE_HEADERS)
            body = FileUploadRequest.model_validate(await request.json())
        except (ValueError, TypeError, ValidationError) as error:
            raise HTTPException(status_code=422, detail="invalid reference image upload", headers=_PRIVATE_HEADERS) from error
        if body.purpose != "vision":
            raise HTTPException(status_code=400, detail="reference image purpose must be vision", headers=_PRIVATE_HEADERS)
        try:
            item = await request.app.state.file_store.create(
                filename=body.filename, data_base64=body.data_base64,
                mime_type=body.mime_type, owner_key_id=principal.key_id,
                purpose="vision", source="web_chat",
            )
            stored, payload = validate_image_file(request.app.state.file_store, item.file_id, principal)
            if stored.size > _MAX_REFERENCE_BYTES:
                raise ValueError("参考图片不能超过 10 MiB")
            reference = store.create_reference(str(user["user_id"]), principal.key_id, stored)
        except HTTPException:
            if "item" in locals():
                try:
                    await request.app.state.file_store.delete(item.file_id, principal.key_id)
                except Exception:
                    pass
            raise
        except ValueError as error:
            if "item" in locals():
                try:
                    await request.app.state.file_store.delete(item.file_id, principal.key_id)
                except Exception:
                    pass
            raise HTTPException(status_code=400, detail=str(error), headers=_PRIVATE_HEADERS) from None
        except (OSError, RuntimeError) as error:
            if "item" in locals():
                try:
                    await request.app.state.file_store.delete(item.file_id, principal.key_id)
                except Exception:
                    pass
            raise HTTPException(status_code=503, detail="reference image storage unavailable", headers=_PRIVATE_HEADERS) from error
        return JSONResponse(reference, status_code=201, headers=_PRIVATE_HEADERS)

    @app.get("/api/user/video/references")
    async def user_video_list_references(request: Request, limit: int = 40) -> Response:
        user, principal = await identity(request)
        rows = store.list_references(str(user["user_id"]), principal.key_id, limit)
        files = request.app.state.file_store
        available = []
        for row in rows:
            item = files.get(row["id"])
            if item is None or item.owner_key_id != principal.key_id or item.purpose != "vision":
                continue
            available.append(row)
        return JSONResponse({"data": available}, headers=_PRIVATE_HEADERS)

    @app.get("/api/user/video/tasks/{task_id}/shots")
    async def user_video_shots(task_id: str, request: Request) -> Response:
        user, principal = await identity(request)
        task = task_or_404(task_id, str(user["user_id"]), principal.key_id)
        if task.get("status") != "completed" or store.output_for_task(task) is None:
            raise HTTPException(status_code=409, detail="分镜预览尚未生成", headers=_PRIVATE_HEADERS)
        job_dir = store.jobs_dir / task_id
        manifest_path = job_dir / "render_manifest.json"
        preview_dir = job_dir / "shot_previews"
        if (
            job_dir.is_symlink() or manifest_path.is_symlink() or preview_dir.is_symlink()
            or not manifest_path.is_file() or not preview_dir.is_dir()
        ):
            raise HTTPException(status_code=404, detail="分镜预览暂不可用", headers=_PRIVATE_HEADERS)
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if not isinstance(manifest, dict) or manifest.get("status") != "passed":
                raise ValueError("invalid shot preview manifest")
            shots = manifest.get("shots")
            if not isinstance(shots, list) or len(shots) > 8:
                raise ValueError("invalid shot preview manifest")
            data = []
            for index, shot in enumerate(shots, start=1):
                if not isinstance(shot, dict):
                    continue
                filename = "shot_%02d.jpg" % index
                preview = preview_dir / filename
                if (
                    preview.is_symlink() or not preview.is_file()
                    or preview.stat().st_size <= 0 or preview.stat().st_size > 5 * 1024 * 1024
                    or not preview.resolve().is_relative_to(preview_dir.resolve())
                ):
                    continue
                data.append({
                    "index": index, "shot_id": str(shot.get("shot_id") or "shot_%02d" % index),
                    "start_frame": int(shot.get("start_frame") or 0),
                    "end_frame": int(shot.get("end_frame") or 0),
                    "frame_count": int(shot.get("frame_count") or 0),
                    "preview_url": "/api/user/video/tasks/" + task_id + "/shots/" + str(index) + "/preview",
                })
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            raise HTTPException(status_code=409, detail="分镜预览清单损坏", headers=_PRIVATE_HEADERS) from None
        renderer = manifest.get("renderer") if isinstance(manifest.get("renderer"), dict) else {}
        renderer_info = {
            "device": renderer.get("device") if renderer.get("device") in {"cpu", "gpu"} else "unknown",
            "engine": str(renderer.get("engine") or "")[:80],
            "vendor": str(renderer.get("vendor") or "")[:160],
            "renderer": str(renderer.get("renderer") or "")[:240],
        }
        return JSONResponse({
            "task_id": task_id, "output_sha256": task.get("output_sha256"),
            "delivery_status": task.get("delivery_status", "completed"),
            "renderer": renderer_info, "data": data,
        }, headers=_PRIVATE_HEADERS)

    @app.get("/api/user/video/tasks/{task_id}/shots/{shot_index}/preview")
    async def user_video_shot_preview(task_id: str, shot_index: int, request: Request) -> Response:
        user, principal = await identity(request)
        task = task_or_404(task_id, str(user["user_id"]), principal.key_id)
        if task.get("status") != "completed":
            raise HTTPException(status_code=409, detail="分镜预览尚未生成", headers=_PRIVATE_HEADERS)
        if shot_index < 1 or shot_index > 8:
            raise HTTPException(status_code=404, detail="分镜预览不存在", headers=_PRIVATE_HEADERS)
        job_dir = store.jobs_dir / task_id
        preview_dir = job_dir / "shot_previews"
        path = preview_dir / ("shot_%02d.jpg" % shot_index)
        if (
            job_dir.is_symlink() or preview_dir.is_symlink() or path.is_symlink()
            or not path.is_file() or path.stat().st_size <= 0
            or path.stat().st_size > 5 * 1024 * 1024
            or not path.resolve().is_relative_to(preview_dir.resolve())
        ):
            raise HTTPException(status_code=404, detail="分镜预览不存在", headers=_PRIVATE_HEADERS)
        return FileResponse(
            path, media_type="image/jpeg",
            headers={**_PRIVATE_HEADERS, "X-Content-Type-Options": "nosniff"},
        )

    @app.get("/api/user/video/tasks/{task_id}/download")
    async def user_video_download(task_id: str, request: Request) -> Response:
        user, principal = await identity(request)
        task = task_or_404(task_id, str(user["user_id"]), principal.key_id)
        if task["status"] != "completed":
            raise HTTPException(status_code=409, detail="video is not ready", headers=_PRIVATE_HEADERS)
        if task.get("delivery_status") == "review_pending":
            raise HTTPException(status_code=409, detail="视频尚未通过最终画面审查", headers=_PRIVATE_HEADERS)
        output = store.output_for_task(task)
        if output is None:
            raise HTTPException(status_code=404, detail="video output unavailable", headers=_PRIVATE_HEADERS)
        path, digest, size = output
        return FileResponse(
            path, media_type="video/mp4",
            filename=task["id"] + ".mp4",
            headers={
                **_PRIVATE_HEADERS, "X-Content-Type-Options": "nosniff",
                "X-Content-SHA256": digest, "Content-Length": str(size),
                "Content-Disposition": 'inline; filename="' + task["id"] + '.mp4"',
            },
        )

    @app.get("/api/user/video/tasks/{task_id}/source")
    async def user_video_source(task_id: str, request: Request) -> Response:
        user, principal = await identity(request)
        task = task_or_404(task_id, str(user["user_id"]), principal.key_id)
        return JSONResponse({
            "task_id": task["id"], "scene_spec": task.get("scene_spec"),
            "renderer": "chat2api-video-dsl-v1",
        }, headers=_PRIVATE_HEADERS)

    from .video_project_workflow_v2 import install_video_project_workflow_v2
    install_video_project_workflow_v2(app, store, identity, task_or_404)

    app.state.video_generation_v1_installed = True
    return app
