"""Durable multi-request video project workflow.

Each API call performs exactly one bounded GPT task: planning, one stage, or final audit.
Generated outputs are constrained scene-DSL JSON and are never executed as arbitrary Python.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable

from fastapi import HTTPException, Request, Response
from fastapi.responses import JSONResponse

from .models import ChatCompletionRequest
from .video_generation_v1 import _PRIVATE_HEADERS, validate_scene_spec
from .responses_multimodal_input_v183 import validate_image_file

_TERMINAL = {"completed", "failed", "cancelled", "stalled"}
_GITHUB_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$")
logger = logging.getLogger(__name__)


def _atomic_write_text(path: Path, content: str) -> None:
    """Atomically replace a private workflow artifact without following a target symlink."""
    if path.is_symlink():
        raise ValueError("video workflow artifact path is a symlink")
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    descriptor = os.open(str(temporary), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


class VideoProjectWorkflowStore:
    def __init__(self, data_dir: Path):
        self.root = Path(data_dir) / "video_generation" / "projects"
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db_path = self.root / "workflow.sqlite3"
        with sqlite3.connect(self.db_path, timeout=20) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute("""CREATE TABLE IF NOT EXISTS projects (
                task_id TEXT PRIMARY KEY, owner_user_id TEXT NOT NULL, owner_key_id TEXT NOT NULL,
                status TEXT NOT NULL, plan_json TEXT NOT NULL DEFAULT '',
                audit_json TEXT NOT NULL DEFAULT '', lease_token TEXT NOT NULL DEFAULT '',
                lease_expires_at REAL NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0,
                last_error TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, updated_at REAL NOT NULL
            )""")
            conn.execute("""CREATE TABLE IF NOT EXISTS stages (
                task_id TEXT NOT NULL, stage_id TEXT NOT NULL, ordinal INTEGER NOT NULL,
                title TEXT NOT NULL, shot_id TEXT NOT NULL, objective TEXT NOT NULL,
                acceptance_json TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
                output_json TEXT NOT NULL DEFAULT '', attempts INTEGER NOT NULL DEFAULT 0,
                lease_token TEXT NOT NULL DEFAULT '', lease_expires_at REAL NOT NULL DEFAULT 0,
                last_error TEXT NOT NULL DEFAULT '', commit_sha TEXT NOT NULL DEFAULT '',
                updated_at REAL NOT NULL, PRIMARY KEY(task_id, stage_id)
            )""")
            for column, definition in (
                ("github_repository", "TEXT NOT NULL DEFAULT ''"),
                ("github_sync_enabled", "INTEGER NOT NULL DEFAULT 0"),
                ("github_sync_json", "TEXT NOT NULL DEFAULT ''"),
                ("review_json", "TEXT NOT NULL DEFAULT ''"),
                ("review_attempts", "INTEGER NOT NULL DEFAULT 0"),
                ("github_sync_lease_token", "TEXT NOT NULL DEFAULT ''"),
                ("github_sync_lease_expires_at", "REAL NOT NULL DEFAULT 0"),
                ("github_sync_requested", "INTEGER NOT NULL DEFAULT 0"),
            ):
                existing = {row[1] for row in conn.execute("PRAGMA table_info(projects)").fetchall()}
                if column not in existing:
                    conn.execute("ALTER TABLE projects ADD COLUMN " + column + " " + definition)
            conn.execute("CREATE INDEX IF NOT EXISTS video_project_stage_order_idx ON stages(task_id, ordinal)")

    @contextmanager
    def db(self):
        conn = sqlite3.connect(self.db_path, timeout=20)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=20000")
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def ensure(self, task: dict[str, Any], user_id: str, key_id: str, *,
               github_repository: str | None = None,
               github_sync_enabled: bool | None = None) -> None:
        # None means "leave an existing project setting unchanged". The plan
        # endpoint calls ensure() again for recovery; default arguments must
        # never erase the GitHub target chosen when the task was created.
        repository = None if github_repository is None else str(github_repository or "").strip()
        enabled = None if github_sync_enabled is None else bool(github_sync_enabled)
        if enabled is True and (repository is None or not _GITHUB_REPO_RE.fullmatch(repository)):
            raise ValueError("GitHub 同步仓库必须使用 owner/repo 格式")
        if enabled is False:
            repository = ""
        now = time.time()
        project_dir = self.root / task["id"]
        project_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        (project_dir / "parameters.json").write_text(
            json.dumps(task["parameters"], ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (project_dir / "brief.json").write_text(json.dumps({
            "task_id": task["id"], "prompt": task["prompt"],
            "negative_prompt": task.get("negative_prompt", ""),
            "model": task.get("model", ""), "parameters": task["parameters"],
            "reference_file_ids": task.get("reference_file_ids", []),
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        job_references = self.root.parent / "jobs" / task["id"] / "references"
        project_references = project_dir / "references"
        if job_references.is_dir() and not project_references.exists():
            shutil.copytree(job_references, project_references)
        with self.db() as conn:
            conn.execute(
                """INSERT OR IGNORE INTO projects
                   (task_id,owner_user_id,owner_key_id,status,github_repository,github_sync_enabled,created_at,updated_at)
                   VALUES(?,?,?,'created',?,?,?,?)""",
                (task["id"], user_id, key_id, repository or "", int(enabled is True), now, now),
            )
            if repository is not None or enabled is not None:
                row = conn.execute(
                    """SELECT github_repository,github_sync_enabled FROM projects
                       WHERE task_id=? AND owner_user_id=? AND owner_key_id=?""",
                    (task["id"], user_id, key_id),
                ).fetchone()
                if row is None:
                    raise RuntimeError("video project ownership record could not be initialized")
                next_enabled = bool(row["github_sync_enabled"]) if enabled is None else enabled
                next_repository = str(row["github_repository"] or "") if repository is None else repository
                if next_enabled and not _GITHUB_REPO_RE.fullmatch(next_repository):
                    raise ValueError("GitHub 同步仓库必须使用 owner/repo 格式")
                if not next_enabled:
                    next_repository = ""
                conn.execute(
                    """UPDATE projects SET github_repository=?,github_sync_enabled=?,updated_at=?
                       WHERE task_id=? AND owner_user_id=? AND owner_key_id=? AND status='created'""",
                    (next_repository, int(next_enabled), now, task["id"], user_id, key_id),
                )

    def get(self, task_id: str, user_id: str, key_id: str) -> dict[str, Any] | None:
        with self.db() as conn:
            project = conn.execute(
                "SELECT * FROM projects WHERE task_id=? AND owner_user_id=? AND owner_key_id=?",
                (task_id, user_id, key_id),
            ).fetchone()
            if project is None:
                return None
            stages = conn.execute(
                "SELECT * FROM stages WHERE task_id=? ORDER BY ordinal", (task_id,)
            ).fetchall()
        value = dict(project)
        value["plan"] = json.loads(value.pop("plan_json")) if value.get("plan_json") else None
        value["audit"] = json.loads(value.pop("audit_json")) if value.get("audit_json") else None
        value["github_sync"] = json.loads(value.pop("github_sync_json")) if value.get("github_sync_json") else None
        value["review"] = json.loads(value.pop("review_json")) if value.get("review_json") else None
        value["github_sync_enabled"] = bool(value.get("github_sync_enabled"))
        value.pop("lease_token", None)
        value.pop("lease_expires_at", None)
        value.pop("github_sync_lease_token", None)
        value.pop("github_sync_lease_expires_at", None)
        value.pop("github_sync_requested", None)
        value["stages"] = []
        for row in stages:
            item = dict(row)
            item["acceptance"] = json.loads(item.pop("acceptance_json"))
            item["output"] = json.loads(item.pop("output_json")) if item.get("output_json") else None
            item.pop("lease_token", None)
            item.pop("lease_expires_at", None)
            value["stages"].append(item)
        value["completed_stages"] = sum(1 for item in value["stages"] if item["status"] == "completed")
        value["total_stages"] = len(value["stages"])
        return value

    def claim(self, task_id: str, user_id: str, key_id: str, action: str) -> str:
        token = uuid.uuid4().hex
        now = time.time()
        with self.db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM projects WHERE task_id=? AND owner_user_id=? AND owner_key_id=?",
                (task_id, user_id, key_id),
            ).fetchone()
            if row is None:
                raise KeyError("video project not found")
            if row["lease_token"] and float(row["lease_expires_at"]) > now:
                raise RuntimeError("当前视频开发请求仍在执行，请稍后刷新项目")
            if action == "plan" and row["status"] not in {"created", "planning"}:
                raise ValueError("video project has already been planned")
            if action == "audit" and row["status"] not in {"implementing", "auditing"}:
                raise ValueError("all implementation stages must finish before final audit")
            conn.execute(
                "UPDATE projects SET lease_token=?,lease_expires_at=?,status=?,attempts=attempts+1,updated_at=? WHERE task_id=?",
                (token, now + 900, "planning" if action == "plan" else "auditing", now, task_id),
            )
        return token

    def save_plan(self, task_id: str, token: str, plan: dict[str, Any]) -> None:
        now = time.time()
        encoded = json.dumps(plan, ensure_ascii=False, separators=(",", ":"))
        project_dir = self.root / task_id
        project_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = project_dir / "plan.json.tmp"
        temporary.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, project_dir / "plan.json")
        readme = (
            "# " + str(plan.get("title") or "Video project") + "\n\n"
            + str(plan.get("creative_brief") or "") + "\n\n"
            + "This project is generated in bounded stages. Each stage stores a validated "
            + "scene specification and a deterministic renderer entrypoint. Generated model "
            + "output is declarative data; arbitrary model-generated source is never executed.\n"
        )
        (project_dir / "README.md").write_text(readme, encoding="utf-8")
        manifest = {
            "format": "chat2api-video-project-v2",
            "task_id": task_id,
            "version": 1,
            "plan": "plan.json",
            "stages": [
                {"id": item["id"], "shot_id": item["shot_id"],
                 "scene": "stages/" + item["id"] + "/scene_spec.json",
                 "renderer": "stages/" + item["id"] + "/render_shot.py"}
                for item in plan["stages"]
            ],
        }
        (project_dir / "project.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        with self.db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT lease_token FROM projects WHERE task_id=?", (task_id,)).fetchone()
            if row is None or row["lease_token"] != token:
                raise RuntimeError("planning lease expired; reload and retry")
            conn.execute("DELETE FROM stages WHERE task_id=?", (task_id,))
            for index, stage in enumerate(plan["stages"]):
                conn.execute(
                    """INSERT INTO stages(task_id,stage_id,ordinal,title,shot_id,objective,acceptance_json,updated_at)
                       VALUES(?,?,?,?,?,?,?,?)""",
                    (task_id, stage["id"], index, stage["title"], stage["shot_id"],
                     stage["objective"], json.dumps(stage["acceptance"], ensure_ascii=False), now),
                )
            conn.execute(
                """UPDATE projects SET plan_json=?,status='planned',lease_token='',lease_expires_at=0,
                   last_error='',updated_at=? WHERE task_id=? AND lease_token=?""",
                (encoded, now, task_id, token),
            )

    def claim_next_stage(self, task_id: str, user_id: str, key_id: str) -> tuple[str, dict[str, Any]]:
        token = uuid.uuid4().hex
        now = time.time()
        with self.db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            project = conn.execute(
                "SELECT status,lease_token,lease_expires_at,plan_json FROM projects WHERE task_id=? AND owner_user_id=? AND owner_key_id=?",
                (task_id, user_id, key_id),
            ).fetchone()
            if project is None:
                raise KeyError("video project not found")
            if not project["plan_json"]:
                raise ValueError("project plan is not ready")
            if project["lease_token"] and float(project["lease_expires_at"]) > now:
                raise RuntimeError("another video development request is running")
            stage = conn.execute(
                """SELECT * FROM stages WHERE task_id=? AND status!='completed'
                   ORDER BY ordinal LIMIT 1""", (task_id,)
            ).fetchone()
            if stage is None:
                raise ValueError("all implementation stages are complete; final audit is required")
            if stage["status"] == "running" and float(stage["lease_expires_at"]) > now:
                raise RuntimeError("this stage is already running")
            conn.execute(
                "UPDATE stages SET status='running',attempts=attempts+1,lease_token=?,lease_expires_at=?,last_error='',updated_at=? WHERE task_id=? AND stage_id=?",
                (token, now + 900, now, task_id, stage["stage_id"]),
            )
            conn.execute(
                "UPDATE projects SET status='implementing',lease_token=?,lease_expires_at=?,updated_at=? WHERE task_id=?",
                (token, now + 900, now, task_id),
            )
            result = dict(stage)
            result["acceptance"] = json.loads(result.pop("acceptance_json"))
        return token, result

    def complete_stage(self, task_id: str, token: str, stage_id: str, output: dict[str, Any]) -> None:
        now = time.time()
        encoded = json.dumps(output, ensure_ascii=False, separators=(",", ":"))
        project_dir = self.root / task_id / "stages"
        project_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = project_dir / (stage_id + ".json")
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, path)
        stage_dir = project_dir / stage_id
        stage_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        scene_spec = output.get("scene_spec")
        if not isinstance(scene_spec, dict):
            raise ValueError("stage output must contain a validated scene_spec")
        scene_path = stage_dir / "scene_spec.json"
        scene_tmp = stage_dir / "scene_spec.json.tmp"
        scene_tmp.write_text(json.dumps(scene_spec, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(scene_tmp, scene_path)
        # This generated entrypoint is a deterministic, trusted wrapper. It
        # never executes model-produced Python; the validated scene DSL is
        # interpreted by the isolated renderer shipped with Chat2API.
        renderer_source = (
            "#!/usr/bin/env python3\n"
            "\"\"\"Render this validated shot using the Chat2API trusted renderer.\n"
            "The scene specification is data, not executable model output.\n"
            "\"\"\"\n"
            "from pathlib import Path\n"
            "import subprocess\n"
            "\n"
            "PROJECT = Path(__file__).resolve().parents[2]\n"
            "SCENE = Path(__file__).with_name('scene_spec.json')\n"
            "PARAMETERS = PROJECT / 'parameters.json'\n"
            "REFERENCES = PROJECT / 'references'\n"
            "OUTPUT = Path(__file__).with_name('frames')\n"
            "OUTPUT.mkdir(parents=True, exist_ok=True)\n"
            "command = ['blender', '--background', '--factory-startup', '--python-exit-code', '1',\n"
            "           '--python', '/opt/chat2api-video-renderer/render_scene.py', '--',\n"
            "           '--scene-json', str(SCENE), '--parameters-json', str(PARAMETERS),\n"
            "           '--reference-dir', str(REFERENCES), '--output-dir', str(OUTPUT)]\n"
            "raise SystemExit(subprocess.call(command))\n"
        )
        (stage_dir / "render_shot.py").write_text(renderer_source, encoding="utf-8")
        stage_record = {
            "stage_id": stage_id,
            "output": output,
            "renderer_source": renderer_source,
            "renderer": "chat2api-video-dsl-v1",
            "status": "completed",
        }
        stage_record_path = stage_dir / "stage.json"
        stage_record_tmp = stage_dir / "stage.json.tmp"
        stage_record_tmp.write_text(json.dumps(stage_record, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(stage_record_tmp, stage_record_path)
        with self.db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            changed = conn.execute(
                """UPDATE stages SET status='completed',output_json=?,lease_token='',lease_expires_at=0,
                   last_error='',updated_at=? WHERE task_id=? AND stage_id=? AND lease_token=?""",
                (encoded, now, task_id, stage_id, token),
            ).rowcount
            if not changed:
                raise RuntimeError("stage lease expired before output could be committed")
            conn.execute(
                "UPDATE projects SET status='implementing',lease_token='',lease_expires_at=0,last_error='',updated_at=? WHERE task_id=? AND lease_token=?",
                (now, task_id, token),
            )

    def fail(self, task_id: str, token: str, stage_id: str, error: str) -> None:
        now = time.time()
        with self.db() as conn:
            conn.execute(
                "UPDATE stages SET status='failed',last_error=?,lease_token='',lease_expires_at=0,updated_at=? WHERE task_id=? AND stage_id=? AND lease_token=?",
                (str(error)[:1200], now, task_id, stage_id, token),
            )
            project_status = "created" if not stage_id else "implementing"
            conn.execute(
                "UPDATE projects SET status=?,last_error=?,lease_token='',lease_expires_at=0,updated_at=? WHERE task_id=? AND lease_token=?",
                (project_status, str(error)[:1200], now, task_id, token),
            )

    def claim_github_sync(self, task_id: str, user_id: str, key_id: str) -> str:
        token = uuid.uuid4().hex
        now = time.time()
        busy = False
        with self.db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """SELECT github_sync_enabled,github_sync_lease_token,github_sync_lease_expires_at
                   FROM projects WHERE task_id=? AND owner_user_id=? AND owner_key_id=?""",
                (task_id, user_id, key_id),
            ).fetchone()
            if row is None:
                raise KeyError("video project not found")
            if not row["github_sync_enabled"]:
                raise ValueError("GitHub project sync is disabled")
            if row["github_sync_lease_token"] and float(row["github_sync_lease_expires_at"]) > now:
                conn.execute(
                    """UPDATE projects SET github_sync_requested=1,updated_at=?
                       WHERE task_id=? AND owner_user_id=? AND owner_key_id=?""",
                    (now, task_id, user_id, key_id),
                )
                busy = True
            else:
                conn.execute(
                    """UPDATE projects SET github_sync_lease_token=?,github_sync_lease_expires_at=?,
                       github_sync_requested=0,updated_at=?
                       WHERE task_id=? AND owner_user_id=? AND owner_key_id=?""",
                    (token, now + 900, now, task_id, user_id, key_id),
                )
        if busy:
            raise RuntimeError("GitHub 工程同步正在执行")
        return token

    def set_github_sync(self, task_id: str, value: dict[str, Any], *,
                        lease_token: str | None = None, release: bool = False,
                        drain_requested: bool = True) -> bool:
        encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        now = time.time()
        drain_again = False
        with self.db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if lease_token:
                row = conn.execute(
                    """SELECT github_sync_requested FROM projects
                       WHERE task_id=? AND github_sync_lease_token=?""",
                    (task_id, lease_token),
                ).fetchone()
                if row is None:
                    raise RuntimeError("GitHub sync lease expired; reload project before continuing")
                drain_again = bool(release and drain_requested and row["github_sync_requested"])
                if release and drain_again:
                    changed = conn.execute(
                        """UPDATE projects SET github_sync_json=?,github_sync_requested=0,
                           github_sync_lease_expires_at=?,updated_at=?
                           WHERE task_id=? AND github_sync_lease_token=?""",
                        (encoded, now + 900, now, task_id, lease_token),
                    ).rowcount
                elif release:
                    changed = conn.execute(
                        """UPDATE projects SET github_sync_json=?,github_sync_lease_token='',
                           github_sync_lease_expires_at=0,github_sync_requested=0,updated_at=?
                           WHERE task_id=? AND github_sync_lease_token=?""",
                        (encoded, now, task_id, lease_token),
                    ).rowcount
                else:
                    changed = conn.execute(
                        """UPDATE projects SET github_sync_json=?,github_sync_lease_expires_at=?,
                           updated_at=? WHERE task_id=? AND github_sync_lease_token=?""",
                        (encoded, now + 900, now, task_id, lease_token),
                    ).rowcount
                if not changed:
                    raise RuntimeError("GitHub sync lease expired; reload project before continuing")
            else:
                conn.execute(
                    "UPDATE projects SET github_sync_json=?,updated_at=? WHERE task_id=?",
                    (encoded, now, task_id),
                )
            # Keep a direct commit pointer on each stage as well as the
            # project-wide sync manifest, so a user can trace a shot to the
            # exact GitHub commit that persisted its source and scene DSL.
            for item in value.get("files", []) if isinstance(value.get("files"), list) else []:
                if not isinstance(item, dict):
                    continue
                match = re.search(r"(?:^|/)stages/(S[0-9]{2})/", str(item.get("path") or ""))
                commit_sha = str(item.get("commit_sha") or "")
                if match and re.fullmatch(r"[0-9a-fA-F]{40}", commit_sha):
                    conn.execute(
                        "UPDATE stages SET commit_sha=?,updated_at=? WHERE task_id=? AND stage_id=?",
                        (commit_sha, time.time(), task_id, match.group(1)),
                    )
        return drain_again

    def reset_stale_review(self, task_id: str, user_id: str, key_id: str,
                           current_output_sha256: str) -> bool:
        """Invalidate legacy approval records that are not bound to this MP4."""
        with self.db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """SELECT status,review_json,lease_token,lease_expires_at
                   FROM projects WHERE task_id=? AND owner_user_id=? AND owner_key_id=?""",
                (task_id, user_id, key_id),
            ).fetchone()
            if row is None:
                return False
            if row["lease_token"] and float(row["lease_expires_at"]) > time.time():
                raise RuntimeError("视频画面审查正在执行，请稍后刷新")
            if row["status"] != "reviewed" or not row["review_json"]:
                return False
            try:
                review = json.loads(row["review_json"])
            except (TypeError, ValueError, json.JSONDecodeError):
                review = {}
            if (
                isinstance(review, dict)
                and review.get("approved") is True
                and current_output_sha256
                and review.get("output_sha256") == current_output_sha256
            ):
                return False
            conn.execute(
                """UPDATE projects SET status='audited',review_json='',review_attempts=0,
                   lease_token='',lease_expires_at=0,last_error='',updated_at=?
                   WHERE task_id=? AND owner_user_id=? AND owner_key_id=?""",
                (time.time(), task_id, user_id, key_id),
            )
            return True

    def pending_render_reviews(self, limit: int = 8, min_age_seconds: float = 20.0) -> list[dict[str, Any]]:
        """Return owner-bound review candidates; the render DB is checked separately."""
        now = time.time()
        eligible_before = now - max(5.0, min(300.0, float(min_age_seconds)))
        with self.db() as conn:
            rows = conn.execute(
                """SELECT task_id,owner_user_id,owner_key_id,status,review_attempts,
                          lease_expires_at,updated_at
                   FROM projects
                   WHERE audit_json!=''
                     AND (
                       status IN ('audited','repair_queued','review_failed','reviewing')
                       OR (
                         status='reviewed'
                         AND CASE
                           WHEN json_valid(review_json) THEN
                             CASE
                               WHEN typeof(json_extract(review_json,'$.output_sha256'))!='text' THEN 1
                               WHEN length(json_extract(review_json,'$.output_sha256'))!=64 THEN 1
                               WHEN json_extract(review_json,'$.output_sha256') GLOB '*[^0-9a-fA-F]*' THEN 1
                               ELSE 0
                             END
                           ELSE 1
                         END=1
                       )
                     )
                     AND (status='reviewed' OR review_attempts < 3)
                     AND (lease_token='' OR lease_expires_at<=?)
                     AND updated_at<=?
                   ORDER BY updated_at ASC LIMIT ?""",
                (now, eligible_before, max(1, min(int(limit), 25))),
            ).fetchall()
        return [dict(row) for row in rows]

    def claim_review(self, task_id: str, user_id: str, key_id: str) -> tuple[str, int]:
        token = uuid.uuid4().hex
        now = time.time()
        with self.db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """SELECT status,lease_token,lease_expires_at,review_attempts,review_json
                   FROM projects WHERE task_id=? AND owner_user_id=? AND owner_key_id=?""",
                (task_id, user_id, key_id),
            ).fetchone()
            if row is None:
                raise KeyError("video project not found")
            if row["status"] == "reviewed":
                raise ValueError("rendered video has already passed visual review")
            if row["lease_token"] and float(row["lease_expires_at"]) > now:
                raise RuntimeError("视频画面审查正在执行，请稍后刷新")
            attempts = int(row["review_attempts"] or 0) + 1
            if attempts > 3:
                raise ValueError("视频画面自动修复已达到 3 次上限")
            changed = conn.execute(
                """UPDATE projects SET status='reviewing',review_attempts=?,lease_token=?,
                   lease_expires_at=?,updated_at=?
                   WHERE task_id=? AND owner_user_id=? AND owner_key_id=?
                     AND (lease_token='' OR lease_expires_at<=?) AND status!='reviewed'""",
                (attempts, token, now + 900, now, task_id, user_id, key_id, now),
            ).rowcount
            if not changed:
                raise RuntimeError("视频画面审查租约已被其他任务取得")
        return token, attempts

    def save_review(self, task_id: str, token: str, review: dict[str, Any],
                    status: str, render_manifest: dict[str, Any] | None = None,
                    scene_spec: dict[str, Any] | None = None) -> None:
        if status not in {"reviewed", "repair_queued", "review_failed"}:
            raise ValueError("invalid visual review status")
        if status == "reviewed" and (
            review.get("approved") is not True
            or not re.fullmatch(r"[0-9a-fA-F]{64}", str(review.get("output_sha256") or ""))
        ):
            raise ValueError("approved visual review must be bound to a valid MP4 SHA-256")
        if status == "repair_queued" and (
            review.get("repair_queued") is not True or not isinstance(scene_spec, dict)
            or not re.fullmatch(r"[0-9a-fA-F]{64}", str(review.get("source_output_sha256") or ""))
            or not review.get("source_completed_at")
            or not re.fullmatch(r"[0-9a-fA-F]{64}", str(review.get("scene_spec_sha256") or ""))
        ):
            raise ValueError("visual repair must be bound to its source MP4 and corrected scene")
        if status == "review_failed" and review.get("approved") is True:
            raise ValueError("failed visual review cannot be approved")
        project_dir = self.root / task_id
        if (
            project_dir.is_symlink() or not project_dir.is_dir()
            or not project_dir.resolve().is_relative_to(self.root.resolve())
        ):
            raise ValueError("video project artifact directory is missing or unsafe")
        render_dir = project_dir / "render"
        if render_dir.is_symlink():
            raise ValueError("video render artifact directory is a symlink")
        render_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        integration_dir = project_dir / "integration"
        if isinstance(scene_spec, dict):
            if integration_dir.is_symlink():
                raise ValueError("video integration artifact directory is a symlink")
            integration_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not render_dir.resolve().is_relative_to(project_dir.resolve()):
            raise ValueError("video render artifact directory escapes the project")
        if isinstance(scene_spec, dict) and not integration_dir.resolve().is_relative_to(project_dir.resolve()):
            raise ValueError("video integration artifact directory escapes the project")
        encoded_review = json.dumps(review, ensure_ascii=False, separators=(",", ":"))
        with self.db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT status,lease_token,lease_expires_at FROM projects WHERE task_id=?",
                (task_id,),
            ).fetchone()
            now = time.time()
            if (
                row is None or row["status"] != "reviewing"
                or row["lease_token"] != token or float(row["lease_expires_at"]) <= now
            ):
                raise RuntimeError("visual review lease expired before results could be saved")
            _atomic_write_text(
                render_dir / "review.json",
                json.dumps(review, ensure_ascii=False, indent=2),
            )
            if isinstance(render_manifest, dict):
                _atomic_write_text(
                    render_dir / "render_manifest.json",
                    json.dumps(render_manifest, ensure_ascii=False, indent=2),
                )
            if isinstance(scene_spec, dict):
                _atomic_write_text(
                    integration_dir / "scene_spec.json",
                    json.dumps(scene_spec, ensure_ascii=False, indent=2),
                )
            changed = conn.execute(
                """UPDATE projects SET review_json=?,status=?,lease_token='',lease_expires_at=0,
                   last_error='',updated_at=? WHERE task_id=? AND lease_token=?
                     AND lease_expires_at>? AND status='reviewing'""",
                (encoded_review, status, time.time(), task_id, token, time.time()),
            ).rowcount
            if not changed:
                raise RuntimeError("visual review lease expired before results could be saved")

    def fail_review(self, task_id: str, token: str, error: str) -> None:
        now = time.time()
        with self.db() as conn:
            conn.execute(
                """UPDATE projects SET status='review_failed',last_error=?,lease_token='',
                   lease_expires_at=0,updated_at=?
                   WHERE task_id=? AND lease_token=? AND lease_expires_at>? AND status='reviewing'""",
                (str(error)[:1200], now, task_id, token, now),
            )

    def stage_outputs(self, task_id: str) -> list[dict[str, Any]]:
        with self.db() as conn:
            rows = conn.execute(
                "SELECT stage_id,output_json FROM stages WHERE task_id=? ORDER BY ordinal", (task_id,)
            ).fetchall()
        return [{"stage_id": row["stage_id"], "output": json.loads(row["output_json"])}
                for row in rows if row["output_json"]]

    def save_audit(self, task_id: str, token: str, audit: dict[str, Any]) -> None:
        encoded = json.dumps(audit, ensure_ascii=False, separators=(",", ":"))
        project_dir = self.root / task_id
        integration_dir = project_dir / "integration"
        integration_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        scene = audit.get("scene_spec")
        if not isinstance(scene, dict):
            raise ValueError("audit scene_spec is required")
        (integration_dir / "scene_spec.json").write_text(
            json.dumps(scene, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (project_dir / "audit.json").write_text(
            json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        with self.db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT COUNT(*) AS total, SUM(CASE WHEN status='completed' THEN 1 ELSE 0 END) AS done FROM stages WHERE task_id=?",
                (task_id,),
            ).fetchone()
            if not row or not row["total"] or row["total"] != row["done"]:
                raise RuntimeError("final audit is blocked until every stage is complete")
            conn.execute(
                """UPDATE projects SET audit_json=?,status='audited',lease_token='',lease_expires_at=0,
                   last_error='',updated_at=? WHERE task_id=? AND lease_token=?""",
                (encoded, time.time(), task_id, token),
            )


async def _github_tool(app: Any, user: dict[str, Any], tool_name: str,
                       payload: dict[str, Any]) -> dict[str, Any]:
    executor = getattr(app.state, "execute_plugin_provider_tool", None)
    if not callable(executor):
        raise HTTPException(503, "GitHub 插件执行器尚未安装")
    response = await executor(user, "github", tool_name, payload)
    status = int(getattr(response, "status_code", 200))
    body = getattr(response, "body", None)
    try:
        value = json.loads(body.decode("utf-8")) if isinstance(body, bytes) else (
            response if isinstance(response, dict) else {}
        )
    except (UnicodeDecodeError, ValueError, TypeError):
        value = {}
    if status >= 400:
        detail = value.get("detail") if isinstance(value, dict) else None
        raise HTTPException(status, str(detail or "GitHub 项目同步失败")[:1000])
    if not isinstance(value, dict):
        raise HTTPException(502, "GitHub 项目同步返回了无效数据")
    return value


async def sync_project_to_github(app: Any, workflow: VideoProjectWorkflowStore,
                                 user: dict[str, Any], user_id: str, key_id: str,
                                 task_id: str) -> dict[str, Any] | None:
    project = workflow.get(task_id, user_id, key_id)
    if not project or not project.get("github_sync_enabled"):
        return None
    repository = str(project.get("github_repository") or "")
    if not _GITHUB_REPO_RE.fullmatch(repository):
        state = {"status": "failed", "error": "GitHub 仓库名称无效", "repository": repository}
        workflow.set_github_sync(task_id, state)
        return state
    project_dir = workflow.root / task_id
    if (
        project_dir.is_symlink() or not project_dir.is_dir()
        or not project_dir.resolve().is_relative_to(workflow.root.resolve())
    ):
        state = {"status": "failed", "error": "视频工程目录无效", "repository": repository}
        workflow.set_github_sync(task_id, state)
        return state
    allowed = {
        "README.md", "brief.json", "parameters.json", "plan.json", "project.json",
        "audit.json", "integration/scene_spec.json", "render/render_manifest.json",
        "render/review.json",
    }

    def collect_candidates() -> list[tuple[str, Path]]:
        candidates = []
        for path in project_dir.rglob("*"):
            if not path.is_file() or path.is_symlink() or path.name.endswith(".tmp"):
                continue
            relative = path.relative_to(project_dir).as_posix()
            if relative in allowed or (
                relative.startswith("stages/") and path.name in {
                    "stage.json", "scene_spec.json", "render_shot.py",
                }
            ):
                candidates.append((relative, path))
        candidates.sort(key=lambda item: item[0])
        return candidates

    synced_files: list[dict[str, Any]] = []
    last_commit = str((project.get("github_sync") or {}).get("last_commit_sha") or "")
    last_branch = str((project.get("github_sync") or {}).get("branch") or "")
    try:
        sync_token = workflow.claim_github_sync(task_id, user_id, key_id)
    except RuntimeError:
        current = workflow.get(task_id, user_id, key_id) or {}
        return current.get("github_sync") or {
            "status": "syncing", "repository": repository,
            "error": "GitHub 工程同步正在执行，最新改动已排队",
        }

    candidates: list[tuple[str, Path]] = []

    def persist_sync_progress(status: str, error: str = "") -> None:
        workflow.set_github_sync(task_id, {
            "status": status, "repository": repository,
            "last_commit_sha": last_commit, "branch": last_branch,
            "files": list(synced_files), "total_files": len(candidates),
            "completed_files": len(synced_files), "error": error[:1000],
            "updated_at": time.time(),
        }, lease_token=sync_token)

    try:
        while True:
            # A concurrent stage completion or manual sync sets a durable dirty
            # bit. Re-scan the project after each pass so files created during
            # an in-flight GitHub write are not silently omitted.
            candidates = collect_candidates()
            synced_files = []
            persist_sync_progress("syncing")
            for relative, path in candidates:
                content = path.read_text(encoding="utf-8")
                if len(content.encode("utf-8")) > 512 * 1024:
                    raise HTTPException(413, "项目文件超过 GitHub 文本写入限制：" + relative)
                remote_path = "projects/" + task_id + "/" + relative
                content_sha256 = hashlib.sha256(content.encode("utf-8")).hexdigest()
                try:
                    current = await _github_tool(app, user, "get_file_contents", {
                        "repository": repository, "path": remote_path,
                    })
                    rows = current.get("data") if isinstance(current.get("data"), list) else []
                    if not rows or not isinstance(rows[0], dict):
                        raise HTTPException(502, "GitHub 文件回读缺少内容元数据：" + remote_path)
                    remote = rows[0]
                    if not remote.get("truncated") and remote.get("content") == content:
                        synced_files.append({
                            "path": remote_path, "status": "unchanged",
                            "readback_verified": True, "content_sha256": content_sha256,
                        })
                        persist_sync_progress("syncing")
                        continue
                    sha = str(remote.get("sha") or "")
                    if not re.fullmatch(r"[0-9a-fA-F]{40}", sha):
                        raise HTTPException(502, "GitHub 文件回读缺少有效 Blob SHA：" + remote_path)
                    result = await _github_tool(app, user, "update_file", {
                        "repository": repository, "path": remote_path, "content": content,
                        "sha": sha, "message": "video " + task_id + ": update " + relative[:120],
                    })
                except HTTPException as read_error:
                    if read_error.status_code != 404:
                        raise
                    result = await _github_tool(app, user, "create_file", {
                        "repository": repository, "path": remote_path, "content": content,
                        "message": "video " + task_id + ": add " + relative[:120],
                    })
                rows = result.get("data") if isinstance(result.get("data"), list) else []
                item = rows[0] if rows and isinstance(rows[0], dict) else {}
                commit_sha = str(item.get("commit_sha") or "")
                if not re.fullmatch(r"[0-9a-fA-F]{40}", commit_sha):
                    raise HTTPException(502, "GitHub 写入没有返回有效 Commit SHA：" + remote_path)
                if item.get("readback_verified") is not True:
                    raise HTTPException(502, "GitHub 写入尚未通过内容回读验证：" + remote_path)
                last_commit = commit_sha
                if item.get("branch"):
                    last_branch = str(item.get("branch") or "")
                synced_files.append({
                    "path": remote_path, "status": item.get("operation") or "written",
                    "commit_sha": commit_sha, "readback_verified": True,
                    "content_sha256": content_sha256, "branch": last_branch,
                })
                persist_sync_progress("syncing")
            state = {
                "status": "synced", "repository": repository, "branch": last_branch,
                "last_commit_sha": last_commit, "files": synced_files,
                "total_files": len(candidates), "completed_files": len(synced_files),
                "updated_at": time.time(),
            }
            # True means another writer requested a rescan while this lease was
            # active. The lease remains ours; the next pass is still fenced.
            if not workflow.set_github_sync(
                task_id, state, lease_token=sync_token, release=True,
            ):
                return state
    except HTTPException as error:
        state = {
            "status": "uncertain" if error.status_code in {409, 502, 503, 504} else "failed",
            "repository": repository, "last_commit_sha": last_commit, "branch": last_branch,
            "files": synced_files, "error": str(error.detail)[:1000],
            "total_files": len(candidates), "completed_files": len(synced_files),
            "updated_at": time.time(),
        }
    except Exception as error:
        state = {
            "status": "failed", "repository": repository, "last_commit_sha": last_commit,
            "branch": last_branch, "files": synced_files, "error": str(error)[:1000],
            "total_files": len(candidates), "completed_files": len(synced_files),
            "updated_at": time.time(),
        }
    try:
        workflow.set_github_sync(
            task_id, state, lease_token=sync_token, release=True, drain_requested=False,
        )
    except RuntimeError:
        # A newer sync owner has already reclaimed the lease; stale work must
        # not overwrite its state.
        pass
    return state


def _response_json(response: Any) -> dict[str, Any]:
    body = getattr(response, "body", None)
    if isinstance(body, bytes):
        payload = json.loads(body.decode("utf-8"))
    elif isinstance(response, dict):
        payload = response
    else:
        raise RuntimeError("GPT request did not return a JSON response")
    if int(getattr(response, "status_code", 200)) >= 400:
        raise RuntimeError("GPT video-development request failed")
    content = payload.get("choices", [{}])[0].get("message", {}).get("content")
    if isinstance(content, list):
        content = "\n".join(str(part.get("text") or "") for part in content if isinstance(part, dict))
    if not isinstance(content, str):
        raise RuntimeError("GPT response content is missing")
    source = content.strip()
    start, end = source.find("{"), source.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("GPT response is not a JSON object")
    result = json.loads(source[start:end + 1])
    if not isinstance(result, dict):
        raise ValueError("GPT response must be a JSON object")
    return result


async def _call_gpt(request: Request, principal: Any, task: dict[str, Any],
                    system_prompt: str, user_prompt: str, request_id_prefix: str,
                    extra_images: list[tuple[str, bytes]] | None = None) -> dict[str, Any]:
    from .web_chat_identity_v1 import web_chat_model_decision
    decision = web_chat_model_decision(request.app, principal, task["model"])
    if decision.get("allowed") is not True:
        raise HTTPException(status_code=403, detail="当前账户不允许使用视频工程规划模型",
                            headers=_PRIVATE_HEADERS)
    user_content: Any = user_prompt
    if task.get("reference_file_ids") or extra_images:
        parts: list[dict[str, Any]] = [{"type": "text", "text": user_prompt}]
        for file_id in task.get("reference_file_ids") or []:
            stored, payload = validate_image_file(request.app.state.file_store, file_id, principal)
            if stored.size > 10 * 1024 * 1024:
                raise ValueError("reference image exceeds the 10 MiB limit")
            data_url = "data:" + stored.mime_type + ";base64," + base64.b64encode(payload).decode("ascii")
            parts.append({"type": "image_url", "image_url": {"url": data_url}})
        for mime_type, payload in extra_images or []:
            if mime_type not in {"image/jpeg", "image/png", "image/webp"} or not payload or len(payload) > 5 * 1024 * 1024:
                raise ValueError("render review image is invalid or exceeds 5 MiB")
            data_url = "data:" + mime_type + ";base64," + base64.b64encode(payload).decode("ascii")
            parts.append({"type": "image_url", "image_url": {"url": data_url}})
        user_content = parts
    body = ChatCompletionRequest(
        model=task["model"],
        messages=[{"role": "system", "content": system_prompt},
                  {"role": "user", "content": user_content}],
        stream=False, timeout=900, max_completion_tokens=6000,
    )
    request.scope["chat2api_mode1_web_chat"] = True
    request.scope["chat2api_web_chat_user_id"] = str(task["owner_user_id"])
    from .telemetry import request_execution_mode_context
    mode_token = request_execution_mode_context.set("mode1")
    try:
        response = await request.app.state.chat_completions_adapter(
            body, request, None, request_id_prefix + uuid.uuid4().hex, principal,
        )
    finally:
        request_execution_mode_context.reset(mode_token)
    return _response_json(response)


def install_video_project_workflow_v2(app: Any, video_store: Any,
                                      identity: Callable[..., Any],
                                      task_or_404: Callable[..., Any]) -> None:
    if getattr(app.state, "video_project_workflow_v2_installed", False):
        return
    workflow = VideoProjectWorkflowStore(app.state.settings.data_dir)
    app.state.video_project_workflow_store = workflow

    @app.get("/api/user/video/projects/{task_id}")
    async def get_project(task_id: str, request: Request) -> Response:
        user, principal = await identity(request)
        task_or_404(task_id, str(user["user_id"]), principal.key_id)
        value = workflow.get(task_id, str(user["user_id"]), principal.key_id)
        if value is None:
            raise HTTPException(status_code=404, detail="video project not found", headers=_PRIVATE_HEADERS)
        return JSONResponse(value, headers=_PRIVATE_HEADERS)

    @app.post("/api/user/video/projects/{task_id}/github-sync")
    async def sync_project_route(task_id: str, request: Request) -> Response:
        user, principal = await identity(request, mutation=True)
        task_or_404(task_id, str(user["user_id"]), principal.key_id)
        project = workflow.get(task_id, str(user["user_id"]), principal.key_id)
        if project is None:
            raise HTTPException(404, detail="video project not found", headers=_PRIVATE_HEADERS)
        if not project.get("github_sync_enabled"):
            raise HTTPException(409, detail="当前项目未启用 GitHub 同步", headers=_PRIVATE_HEADERS)
        await sync_project_to_github(
            request.app, workflow, user, str(user["user_id"]), principal.key_id, task_id,
        )
        return JSONResponse(workflow.get(task_id, str(user["user_id"]), principal.key_id), headers=_PRIVATE_HEADERS)

    @app.post("/api/user/video/projects/{task_id}/plan")
    async def create_project_plan(task_id: str, request: Request) -> Response:
        user, principal = await identity(request, mutation=True)
        task = task_or_404(task_id, str(user["user_id"]), principal.key_id)
        workflow.ensure(task, str(user["user_id"]), principal.key_id)
        try:
            token = workflow.claim(task_id, str(user["user_id"]), principal.key_id, "plan")
        except RuntimeError as error:
            raise HTTPException(status_code=409, detail=str(error), headers=_PRIVATE_HEADERS) from None
        except ValueError as error:
            raise HTTPException(status_code=409, detail=str(error), headers=_PRIVATE_HEADERS) from None
        parameters = task["parameters"]
        prompt = (
            "Create a production-ready, multi-request code-generation plan for this short video. "
            "Do not write implementation code and do not render anything in this request. "
            "Return JSON only with keys version=1,title,creative_brief,global_style,shots,stages. "
            "Create 2 to 8 shots covering the complete timeline without gaps or overlaps. "
            "Create exactly one bounded implementation stage per shot. "
            "Each shot has id,title,start_frame,end_frame,visual_description,camera,motion,acceptance. "
            "Each stage has id,title,shot_id,objective,acceptance (array of 2 to 6 checks). "
            "Stage IDs must match S01..S08; shot IDs must match shot_01..shot_08. "
            "Each stage must be small enough for one GPT request and must generate only its assigned shot's scene DSL. "
            "No shell commands, arbitrary Python, external model training, or unbounded tasks. "
            "Total frames: " + str(parameters["duration_seconds"] * parameters["fps"]) +
            "; FPS: " + str(parameters["fps"]) + "; resolution: " + parameters["resolution"] +
            "; aspect: " + parameters["aspect_ratio"] + "; style: " + parameters["style"] +
            "; camera: " + parameters["camera_motion"] + "."
        )
        try:
            plan = await _call_gpt(
                request, principal, task,
                "You are a senior film director and software project planner. Output strict JSON only.",
                "Video brief:\n" + task["prompt"] + "\nNegative prompt:\n" +
                (task["negative_prompt"] or "none") + "\n" + prompt,
                "req_vidplan_",
            )
            if plan.get("version") != 1 or not isinstance(plan.get("shots"), list) or not isinstance(plan.get("stages"), list):
                raise ValueError("invalid video project plan schema")
            shots, stages = plan["shots"], plan["stages"]
            if not 2 <= len(shots) <= 8 or len(stages) != len(shots):
                raise ValueError("plan must contain 2-8 shots and one stage per shot")
            total_frames = parameters["duration_seconds"] * parameters["fps"]
            expected_start = 1
            shot_ids = set()
            for index, shot in enumerate(shots):
                if not isinstance(shot, dict):
                    raise ValueError("invalid shot record")
                shot_id = "shot_%02d" % (index + 1)
                if shot.get("id") != shot_id or shot.get("start_frame") != expected_start:
                    raise ValueError("shot timeline must be continuous and ordered")
                end = shot.get("end_frame")
                if type(end) is not int or end < expected_start or end > total_frames:
                    raise ValueError("shot frame range is invalid")
                if not isinstance(shot.get("title"), str) or not isinstance(shot.get("visual_description"), str):
                    raise ValueError("shot description is incomplete")
                shot_ids.add(shot_id)
                expected_start = end + 1
            if expected_start != total_frames + 1:
                raise ValueError("shots do not cover the full video timeline")
            for index, stage in enumerate(stages):
                if not isinstance(stage, dict):
                    raise ValueError("invalid implementation stage")
                stage_id = "S%02d" % (index + 1)
                if stage.get("id") != stage_id or stage.get("shot_id") not in shot_ids:
                    raise ValueError("stage IDs or shot references are invalid")
                acceptance = stage.get("acceptance")
                if not isinstance(acceptance, list) or not 2 <= len(acceptance) <= 6:
                    raise ValueError("each stage requires 2-6 acceptance checks")
                if not isinstance(stage.get("objective"), str) or len(stage["objective"]) > 1600:
                    raise ValueError("stage objective is invalid")
            plan["shots"] = shots
            plan["stages"] = stages
            workflow.save_plan(task_id, token, plan)
            await sync_project_to_github(
                request.app, workflow, user, str(user["user_id"]), principal.key_id, task_id,
            )
            return JSONResponse(workflow.get(task_id, str(user["user_id"]), principal.key_id), headers=_PRIVATE_HEADERS)
        except HTTPException:
            workflow.fail(task_id, token, "", "model request rejected")
            raise
        except Exception as error:
            workflow.fail(task_id, token, "", str(error))
            raise HTTPException(status_code=502, detail=str(error)[:600], headers=_PRIVATE_HEADERS) from None

    @app.post("/api/user/video/projects/{task_id}/stages/next")
    async def implement_next_stage(task_id: str, request: Request) -> Response:
        user, principal = await identity(request, mutation=True)
        task = task_or_404(task_id, str(user["user_id"]), principal.key_id)
        try:
            token, stage = workflow.claim_next_stage(task_id, str(user["user_id"]), principal.key_id)
        except (RuntimeError, ValueError) as error:
            raise HTTPException(status_code=409, detail=str(error), headers=_PRIVATE_HEADERS) from None
        project = workflow.get(task_id, str(user["user_id"]), principal.key_id)
        shot = next(item for item in project["plan"]["shots"] if item["id"] == stage["shot_id"])
        system = (
            "You are implementing one bounded shot in a code-generated video project. "
            "Return strict JSON only: {scene_spec:{version,title,summary,environment,objects,shots,lights,audio}}. "
            "This is a constrained declarative scene program, not arbitrary Python. "
            "Never emit shell commands, imports, file paths, network calls or executable source. "
            "The scene_spec must contain exactly one shot matching the assigned shot id and frame range. "
            "Use only supported DSL object types: sphere,cube,cylinder,cone,torus,plane,rock,astronaut,habitat,planet,tree,robot,vehicle,solar_panel,text. "
            "Each object requires id,type,position,scale,rotation,material; material may contain color,metallic,roughness,emission. "
            "Motion keyframes may contain frame,position,rotation,scale. "
            "Keep object IDs unique and prefix them with the stage ID. Respect all numeric bounds."
        )
        user_prompt = (
            "Original brief: " + task["prompt"] +
            "\nGlobal style: " + str(project["plan"].get("global_style", "")) +
            "\nShot: " + json.dumps(shot, ensure_ascii=False) +
            "\nImplementation stage: " + json.dumps(stage, ensure_ascii=False) +
            "\nParameters: " + json.dumps(task["parameters"], ensure_ascii=False) +
            "\nReference images are visual guidance only; do not invent file paths. "
            "Create a visually complete shot with all required scene objects and camera."
        )
        try:
            result = await _call_gpt(
                request, principal, task, system, user_prompt,
                "req_vidstage_" + stage["stage_id"] + "_",
            )
            scene = result.get("scene_spec")
            if not isinstance(scene, dict):
                raise ValueError("stage output is missing scene_spec")
            shot_specs = scene.get("shots")
            if not isinstance(shot_specs, list) or len(shot_specs) != 1:
                raise ValueError("each stage must generate exactly one shot")
            if shot_specs[0].get("id") != shot["id"] or shot_specs[0].get("start_frame") != shot["start_frame"] or shot_specs[0].get("end_frame") != shot["end_frame"]:
                raise ValueError("generated shot does not match the planned timeline")
            validated = validate_scene_spec(scene, task["parameters"], len(task["reference_file_ids"]))
            workflow.complete_stage(task_id, token, stage["stage_id"], {"scene_spec": validated})
            await sync_project_to_github(
                request.app, workflow, user, str(user["user_id"]), principal.key_id, task_id,
            )
            return JSONResponse(workflow.get(task_id, str(user["user_id"]), principal.key_id), headers=_PRIVATE_HEADERS)
        except Exception as error:
            workflow.fail(task_id, token, stage["stage_id"], str(error))
            if isinstance(error, HTTPException):
                raise
            raise HTTPException(status_code=502, detail=str(error)[:600], headers=_PRIVATE_HEADERS) from None

    @app.post("/api/user/video/projects/{task_id}/audit")
    async def audit_project(task_id: str, request: Request) -> Response:
        user, principal = await identity(request, mutation=True)
        task = task_or_404(task_id, str(user["user_id"]), principal.key_id)
        project = workflow.get(task_id, str(user["user_id"]), principal.key_id)
        if project is None or not project["stages"] or any(x["status"] != "completed" for x in project["stages"]):
            raise HTTPException(status_code=409, detail="所有分镜开发阶段完成后才能执行最终审查", headers=_PRIVATE_HEADERS)
        try:
            token = workflow.claim(task_id, str(user["user_id"]), principal.key_id, "audit")
        except (RuntimeError, ValueError) as error:
            raise HTTPException(status_code=409, detail=str(error), headers=_PRIVATE_HEADERS) from None
        outputs = workflow.stage_outputs(task_id)
        system = (
            "You are the final video project reviewer and integration engineer. "
            "Merge the supplied per-shot scene DSL outputs into one complete valid scene_spec. "
            "Check visual continuity, unique object IDs, shot coverage, camera consistency, materials and lighting. "
            "Repair only concrete integration defects. Return strict JSON only with keys approved,review_notes,scene_spec. "
            "scene_spec must use the validated DSL and cover the full frame timeline. Do not emit executable code."
        )
        user_prompt = (
            "Original brief: " + task["prompt"] +
            "\nPlan: " + json.dumps(project["plan"], ensure_ascii=False) +
            "\nStage outputs: " + json.dumps(outputs, ensure_ascii=False) +
            "\nParameters: " + json.dumps(task["parameters"], ensure_ascii=False)
        )
        try:
            result = await _call_gpt(request, principal, task, system, user_prompt, "req_vidaudit_")
            if result.get("approved") is not True or not isinstance(result.get("scene_spec"), dict):
                raise ValueError("final audit did not approve a complete scene")
            scene = validate_scene_spec(result["scene_spec"], task["parameters"], len(task["reference_file_ids"]))
            updated = video_store.set_scene_spec(task_id, str(user["user_id"]), principal.key_id, scene)
            if updated is None:
                raise HTTPException(status_code=404, detail="video task not found", headers=_PRIVATE_HEADERS)
            workflow.save_audit(task_id, token, {
                "approved": True, "review_notes": str(result.get("review_notes", ""))[:4000],
                "scene_spec": scene,
            })
            await sync_project_to_github(
                request.app, workflow, user, str(user["user_id"]), principal.key_id, task_id,
            )
            return JSONResponse({
                "project": workflow.get(task_id, str(user["user_id"]), principal.key_id),
                "task": updated,
            }, headers=_PRIVATE_HEADERS)
        except Exception as error:
            workflow.fail(task_id, token, "__audit__", str(error))
            if isinstance(error, HTTPException):
                raise
            raise HTTPException(status_code=502, detail=str(error)[:600], headers=_PRIVATE_HEADERS) from None

    async def process_render_review(task_id: str, request: Request,
                                    user: dict[str, Any], principal: Any) -> Response:
        task = task_or_404(task_id, str(user["user_id"]), principal.key_id)
        project = workflow.get(task_id, str(user["user_id"]), principal.key_id)
        if project is None:
            raise HTTPException(404, detail="video project not found", headers=_PRIVATE_HEADERS)
        if not project.get("audit"):
            raise HTTPException(409, detail="最终工程审查尚未完成", headers=_PRIVATE_HEADERS)
        if task.get("status") != "completed" or video_store.output_for_task(task) is None:
            raise HTTPException(409, detail="MP4 尚未完成或未通过文件完整性校验", headers=_PRIVATE_HEADERS)
        if project.get("status") == "reviewed":
            if task.get("delivery_status") == "approved":
                return JSONResponse({
                    "project": project, "task": task, "review_status": "approved",
                }, headers=_PRIVATE_HEADERS)
            try:
                reset = workflow.reset_stale_review(
                    task_id, str(user["user_id"]), principal.key_id,
                    str(task.get("output_sha256") or ""),
                )
            except RuntimeError as error:
                raise HTTPException(409, detail=str(error), headers=_PRIVATE_HEADERS) from None
            if not reset:
                raise HTTPException(409, detail="审查记录与当前视频不一致", headers=_PRIVATE_HEADERS)
            project = workflow.get(task_id, str(user["user_id"]), principal.key_id) or project
        job_dir = video_store.jobs_dir / task_id
        contact_sheet = job_dir / "review_contact_sheet.jpg"
        manifest_path = job_dir / "render_manifest.json"
        if (
            job_dir.is_symlink() or contact_sheet.is_symlink() or manifest_path.is_symlink()
            or not contact_sheet.is_file() or not manifest_path.is_file()
            or contact_sheet.stat().st_size <= 0 or contact_sheet.stat().st_size > 5 * 1024 * 1024
        ):
            raise HTTPException(409, detail="逐镜头渲染检查证据缺失或无效，不能进行视觉审查", headers=_PRIVATE_HEADERS)
        try:
            render_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if not isinstance(render_manifest, dict) or render_manifest.get("status") != "passed":
                raise ValueError("render manifest did not pass system checks")
            token, attempt = workflow.claim_review(
                task_id, str(user["user_id"]), principal.key_id,
            )
        except (KeyError, RuntimeError, ValueError) as error:
            raise HTTPException(409, detail=str(error), headers=_PRIVATE_HEADERS) from None

        review_system = (
            "You are a senior film editor and visual quality reviewer. Inspect the attached contact sheet "
            "of independently rendered shots. Evaluate story clarity, composition, object visibility, "
            "continuity, lighting, camera framing, visual defects and whether the result matches the brief. "
            "Do not approve a shot merely because it rendered successfully. Return strict JSON only with "
            "keys approved (boolean), review_notes (string), issues (array of objects with shot_id,severity,problem), "
            "scene_spec (complete corrected DSL object). If approved is false, scene_spec must contain concrete "
            "minimal repairs that address the visual issues while preserving shot IDs and frame ranges. "
            "Never return executable Python, shell commands, paths or external URLs."
        )
        review_prompt = (
            "Original brief:\n" + task["prompt"] +
            "\nNegative prompt:\n" + (task.get("negative_prompt") or "none") +
            "\nDevelopment plan:\n" + json.dumps(project.get("plan") or {}, ensure_ascii=False) +
            "\nCurrent integrated scene:\n" + json.dumps(task.get("scene_spec") or {}, ensure_ascii=False) +
            "\nRenderer system checks:\n" + json.dumps(render_manifest, ensure_ascii=False) +
            "\nThis is visual evidence sampled from the beginning, middle and end of each shot. "
            "Return approved=true only when all important visual acceptance criteria are met. "
            "If repair is needed, correct the scene_spec and list each concrete defect."
        )
        try:
            result = await _call_gpt(
                request, principal, task, review_system, review_prompt, "req_vidreview_",
                extra_images=[("image/jpeg", contact_sheet.read_bytes())],
            )
            approved = result.get("approved")
            notes = str(result.get("review_notes") or "")[:4000]
            raw_issues = result.get("issues")
            if type(approved) is not bool or not isinstance(raw_issues, list) or len(raw_issues) > 24:
                raise ValueError("GPT visual review response has an invalid schema")
            issues = []
            for item in raw_issues:
                if not isinstance(item, dict):
                    raise ValueError("visual review issue record is invalid")
                issues.append({
                    "shot_id": str(item.get("shot_id") or "")[:48],
                    "severity": str(item.get("severity") or "medium")[:24],
                    "problem": str(item.get("problem") or "")[:600],
                })
            if approved:
                review = {
                    "approved": True, "attempt": attempt, "review_notes": notes,
                    "issues": issues, "reviewed_at": time.time(),
                    "output_sha256": task.get("output_sha256"),
                }
                workflow.save_review(
                    task_id, token, review, "reviewed", render_manifest=render_manifest,
                )
                await sync_project_to_github(
                    request.app, workflow, user, str(user["user_id"]), principal.key_id, task_id,
                )
                return JSONResponse({
                    "project": workflow.get(task_id, str(user["user_id"]), principal.key_id),
                    "task": task_or_404(task_id, str(user["user_id"]), principal.key_id),
                    "review_status": "approved",
                }, headers=_PRIVATE_HEADERS)

            if attempt >= 3 or not isinstance(result.get("scene_spec"), dict):
                review = {
                    "approved": False, "attempt": attempt, "review_notes": notes,
                    "issues": issues, "reviewed_at": time.time(),
                    "error": "自动视觉修复次数已用尽或模型未提供有效修复场景",
                }
                workflow.save_review(
                    task_id, token, review, "review_failed", render_manifest=render_manifest,
                )
                failed_task = video_store.fail_visual_review(
                    task_id, str(user["user_id"]), principal.key_id,
                    review["error"] + "：" + notes,
                )
                return JSONResponse({
                    "project": workflow.get(task_id, str(user["user_id"]), principal.key_id),
                    "task": failed_task, "review_status": "failed",
                }, headers=_PRIVATE_HEADERS)

            repaired_scene = validate_scene_spec(
                result["scene_spec"], task["parameters"], len(task["reference_file_ids"]),
            )
            review = {
                "approved": False, "attempt": attempt, "review_notes": notes,
                "issues": issues, "repair_queued": True, "reviewed_at": time.time(),
                "source_output_sha256": task.get("output_sha256"),
                "source_completed_at": task.get("completed_at"),
                "scene_spec_sha256": hashlib.sha256(
                    json.dumps(repaired_scene, ensure_ascii=False, sort_keys=True).encode("utf-8")
                ).hexdigest(),
            }
            workflow.save_review(
                task_id, token, review, "repair_queued",
                render_manifest=render_manifest, scene_spec=repaired_scene,
            )
            updated_task = video_store.requeue_after_visual_review(
                task_id, str(user["user_id"]), principal.key_id, repaired_scene,
            )
            if updated_task is None:
                raise HTTPException(404, detail="video task not found", headers=_PRIVATE_HEADERS)
            await sync_project_to_github(
                request.app, workflow, user, str(user["user_id"]), principal.key_id, task_id,
            )
            return JSONResponse({
                "project": workflow.get(task_id, str(user["user_id"]), principal.key_id),
                "task": updated_task, "review_status": "repair_queued",
            }, headers=_PRIVATE_HEADERS)
        except HTTPException:
            workflow.fail_review(task_id, token, "视觉审查请求失败")
            current = workflow.get(task_id, str(user["user_id"]), principal.key_id)
            if attempt >= 3 and not (
                current and isinstance(current.get("review"), dict)
                and current["review"].get("approved") is True
            ):
                video_store.fail_visual_review(
                    task_id, str(user["user_id"]), principal.key_id,
                    "视觉审查连续失败，自动审查次数已用尽",
                )
            raise
        except Exception as error:
            workflow.fail_review(task_id, token, str(error))
            current = workflow.get(task_id, str(user["user_id"]), principal.key_id)
            if attempt >= 3 and not (
                current and isinstance(current.get("review"), dict)
                and current["review"].get("approved") is True
            ):
                video_store.fail_visual_review(
                    task_id, str(user["user_id"]), principal.key_id,
                    "视觉审查连续失败，自动审查次数已用尽：" + str(error)[:600],
                )
            raise HTTPException(status_code=502, detail=str(error)[:600], headers=_PRIVATE_HEADERS) from None

    @app.post("/api/user/video/projects/{task_id}/render-review")
    async def review_rendered_project(task_id: str, request: Request) -> Response:
        user, principal = await identity(request, mutation=True)
        return await process_render_review(task_id, request, user, principal)

    async def run_video_review_scheduler() -> None:
        while True:
            await asyncio.sleep(10)
            try:
                candidates = await asyncio.to_thread(workflow.pending_render_reviews, 8, 20.0)
                for candidate in candidates:
                    task_id = str(candidate.get("task_id") or "")
                    user_id = str(candidate.get("owner_user_id") or "")
                    key_id = str(candidate.get("owner_key_id") or "")
                    task = await asyncio.to_thread(video_store.get_task, task_id, user_id, key_id)
                    if not task or task.get("status") != "completed":
                        continue
                    project = await asyncio.to_thread(workflow.get, task_id, user_id, key_id)
                    if project is None:
                        continue
                    review = project.get("review") if isinstance(project.get("review"), dict) else {}
                    if (
                        project.get("status") == "reviewed"
                        and review.get("approved") is True
                        and task.get("output_sha256")
                        and review.get("output_sha256") == task.get("output_sha256")
                    ):
                        continue
                    output = await asyncio.to_thread(video_store.output_for_task, task)
                    if output is None:
                        video_store.fail_visual_review(
                            task_id, user_id, key_id,
                            "MP4 文件完整性校验失败，无法进行最终画面审查",
                        )
                        continue
                    job_dir = video_store.jobs_dir / task_id
                    contact_sheet = job_dir / "review_contact_sheet.jpg"
                    manifest_path = job_dir / "render_manifest.json"
                    try:
                        if (
                            job_dir.is_symlink() or contact_sheet.is_symlink() or manifest_path.is_symlink()
                            or not contact_sheet.is_file() or not manifest_path.is_file()
                            or contact_sheet.stat().st_size <= 0
                            or contact_sheet.stat().st_size > 5 * 1024 * 1024
                        ):
                            raise ValueError("render review evidence is missing or unsafe")
                        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                        if not isinstance(manifest, dict) or manifest.get("status") != "passed":
                            raise ValueError("render manifest did not pass system checks")
                    except (OSError, ValueError, TypeError, json.JSONDecodeError) as error:
                        video_store.fail_visual_review(
                            task_id, user_id, key_id,
                            "逐镜头渲染检查证据无效：" + str(error)[:500],
                        )
                        continue
                    pending_repair = (
                        project.get("status") == "repair_queued"
                        and review.get("repair_queued") is True
                        and review.get("source_output_sha256") == task.get("output_sha256")
                        and review.get("source_completed_at") == task.get("completed_at")
                    )
                    accounts = getattr(app.state, "user_accounts", None)
                    if accounts is None:
                        continue
                    with accounts.lock:
                        row = accounts.users.get(user_id)
                        user = accounts.public(row) if row else None
                    if not user or not user.get("enabled") or user.get("is_guest"):
                        continue
                    try:
                        from .web_chat_identity_v1 import resolve_owned_web_chat_principal
                        user, principal = await resolve_owned_web_chat_principal(app, user, key_id)
                    except HTTPException as error:
                        if error.status_code not in {401, 403, 404}:
                            logger.warning(
                                "Video review owner resolution deferred task_id=%s status=%s",
                                task_id, error.status_code,
                            )
                        continue
                    if pending_repair:
                        project_dir = workflow.root / task_id
                        scene_path = project_dir / "integration" / "scene_spec.json"
                        try:
                            if (
                                project_dir.is_symlink() or scene_path.is_symlink()
                                or not scene_path.is_file() or scene_path.stat().st_size > 512 * 1024
                                or not scene_path.resolve().is_relative_to(project_dir.resolve())
                            ):
                                raise ValueError("persisted visual-repair scene is missing or unsafe")
                            repaired_scene = validate_scene_spec(
                                json.loads(scene_path.read_text(encoding="utf-8")),
                                task["parameters"], len(task["reference_file_ids"]),
                            )
                            scene_digest = hashlib.sha256(
                                json.dumps(repaired_scene, ensure_ascii=False, sort_keys=True).encode("utf-8")
                            ).hexdigest()
                            if scene_digest != review.get("scene_spec_sha256"):
                                raise ValueError("persisted visual-repair scene hash mismatch")
                            recovered_task = await asyncio.to_thread(
                                video_store.requeue_after_visual_review,
                                task_id, user_id, key_id, repaired_scene,
                            )
                            if recovered_task is None:
                                raise ValueError("video task disappeared during visual-repair recovery")
                            await sync_project_to_github(app, workflow, user, user_id, key_id, task_id)
                            logger.info("Recovered interrupted video visual-repair handoff task_id=%s", task_id)
                        except (OSError, ValueError, TypeError, json.JSONDecodeError) as error:
                            video_store.fail_visual_review(
                                task_id, user_id, key_id,
                                "无法恢复已保存的视觉修复：" + str(error)[:600],
                            )
                            logger.error("Video visual-repair recovery failed task_id=%s", task_id)
                        continue
                    path = "/api/user/video/projects/" + task_id + "/render-review"
                    request = Request({
                        "type": "http",
                        "asgi": {"version": "3.0", "spec_version": "2.3"},
                        "http_version": "1.1",
                        "method": "POST",
                        "scheme": "http",
                        "path": path,
                        "raw_path": path.encode("ascii"),
                        "query_string": b"",
                        "root_path": "",
                        "headers": [
                            (b"host", b"localhost"),
                            (b"x-chat2api-user-id", user_id.encode("utf-8")),
                            (b"x-chat2api-user-key-id", key_id.encode("utf-8")),
                        ],
                        "server": ("localhost", 80),
                        "client": ("127.0.0.1", 0),
                        "state": {},
                        "app": app,
                    })
                    try:
                        response = await process_render_review(task_id, request, user, principal)
                        logger.info(
                            "Video auto-review completed task_id=%s status=%s",
                            task_id, getattr(response, "status_code", 200),
                        )
                    except HTTPException as error:
                        if error.status_code not in {404, 409}:
                            logger.warning(
                                "Video auto-review deferred task_id=%s status=%s detail=%s",
                                task_id, error.status_code, str(error.detail)[:240],
                            )
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        logger.exception("Video auto-review failed task_id=%s", task_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Video auto-review scheduler iteration failed")

    async def start_video_review_scheduler() -> None:
        task = getattr(app.state, "video_review_scheduler_task", None)
        if task is None or task.done():
            app.state.video_review_scheduler_task = asyncio.create_task(
                run_video_review_scheduler(), name="chat2api-video-auto-review",
            )

    async def stop_video_review_scheduler() -> None:
        task = getattr(app.state, "video_review_scheduler_task", None)
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            app.state.video_review_scheduler_task = None

    app.state.start_video_review_scheduler = start_video_review_scheduler
    app.state.stop_video_review_scheduler = stop_video_review_scheduler
    router = getattr(app, "router", None)
    startup_handlers = getattr(router, "on_startup", None)
    shutdown_handlers = getattr(router, "on_shutdown", None)
    if isinstance(startup_handlers, list):
        startup_handlers.append(start_video_review_scheduler)
    if isinstance(shutdown_handlers, list):
        shutdown_handlers.append(stop_video_review_scheduler)

    app.state.video_project_workflow_v2_installed = True
