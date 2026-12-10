#!/usr/bin/env python3
"""Five-second renderer/worker/MP4 smoke, including incremental shot recovery."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import time
from pathlib import Path

from worker import process_task, sha256_file, validate_mp4
import worker


def main():
    with tempfile.TemporaryDirectory(prefix="chat2api-video-smoke-") as temporary:
        root = Path(temporary)
        worker.ROOT = root
        worker.DB_PATH = root / "video_generation.sqlite3"
        jobs = root / "jobs"
        jobs.mkdir()
        task_id = "vid_" + "a" * 32
        job = jobs / task_id
        (job / "references").mkdir(parents=True)

        parameters = {
            "duration_seconds": 5, "aspect_ratio": "16:9", "resolution": "720p",
            "fps": 24, "style": "cinematic_realistic", "camera_motion": "slow_push_in",
            "audio": False, "quality": "draft", "seed": 1,
        }
        shots = [
            {
                "id": "shot_01", "start_frame": 1, "end_frame": 60,
                "camera": {"position": [4, -6, 3.4], "target": [0, 0, 0.7], "focal_length": 50},
            },
            {
                "id": "shot_02", "start_frame": 61, "end_frame": 120,
                "camera": {"position": [3, -4, 2.8], "target": [0, 0, 0.7], "focal_length": 58},
            },
        ]
        scene = {
            "version": 1, "title": "Five-second renderer smoke",
            "summary": "Two shots of a moving object under studio lighting.",
            "environment": {
                "background": [0.01, 0.02, 0.04],
                "ground_color": [0.2, 0.2, 0.22],
                "ground": "plane", "star_count": 0,
            },
            "objects": [{
                "id": "smoke_cube", "type": "cube",
                "position": [0, 0, 0.7], "scale": [1.2, 1.2, 1.2],
                "rotation": [0, 0, 0],
                "material": {"color": [0.25, 0.55, 0.85], "metallic": 0.2, "roughness": 0.4},
                "motion": [
                    {"frame": 1, "position": [0, 0, 0.7]},
                    {"frame": 120, "position": [0.8, 0.2, 0.7]},
                ],
            }],
            "shots": shots,
            "lights": [{
                "type": "area", "position": [2, -4, 6],
                "color": [1, 1, 1], "energy": 900, "size": 4,
            }],
            "audio": {"enabled": False, "mood": "ambient", "base_frequency": 55},
        }
        parameters_json = json.dumps(parameters, ensure_ascii=False, separators=(",", ":"))
        scene_json = json.dumps(scene, ensure_ascii=False, separators=(",", ":"))
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        with sqlite3.connect(worker.DB_PATH) as conn:
            conn.execute("""CREATE TABLE video_tasks (
                id TEXT PRIMARY KEY, status TEXT NOT NULL, stage TEXT NOT NULL,
                progress INTEGER NOT NULL, error TEXT NOT NULL DEFAULT '',
                output_relpath TEXT NOT NULL DEFAULT '', output_sha256 TEXT NOT NULL DEFAULT '',
                output_bytes INTEGER NOT NULL DEFAULT 0, completed_at TEXT NOT NULL DEFAULT '',
                renderer_lease TEXT NOT NULL, lease_expires_at REAL NOT NULL,
                cancel_requested INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL,
                started_at TEXT NOT NULL DEFAULT '', scene_spec_json TEXT NOT NULL,
                parameters_json TEXT NOT NULL
            )""")
            conn.execute(
                """INSERT INTO video_tasks
                   (id,status,stage,progress,renderer_lease,lease_expires_at,updated_at,
                    scene_spec_json,parameters_json)
                   VALUES(?,?,?,?,?,?,?,?,?)""",
                (task_id, "rendering", "smoke render", 1, "smoke-lease-1",
                 time.time() + worker.LEASE_SECONDS, now, scene_json, parameters_json),
            )

        def run_attempt(lease: str, scene_value: dict) -> dict:
            encoded_scene = json.dumps(scene_value, ensure_ascii=False, separators=(",", ":"))
            with sqlite3.connect(worker.DB_PATH) as conn:
                conn.execute(
                    """UPDATE video_tasks SET status='rendering',stage='smoke render',
                       progress=1,error='',output_relpath='',output_sha256='',output_bytes=0,
                       completed_at='',renderer_lease=?,lease_expires_at=?,cancel_requested=0,
                       updated_at=?,scene_spec_json=? WHERE id=?""",
                    (lease, time.time() + worker.LEASE_SECONDS, now, encoded_scene, task_id),
                )
            process_task({
                "id": task_id, "renderer_lease": lease,
                "scene_spec_json": encoded_scene, "parameters_json": parameters_json,
            })
            with sqlite3.connect(worker.DB_PATH) as conn:
                conn.row_factory = sqlite3.Row
                row = conn.execute("SELECT * FROM video_tasks WHERE id=?", (task_id,)).fetchone()
            result = dict(row)
            if result["status"] != "completed":
                raise RuntimeError("renderer worker smoke failed: " + str(result["error"]))
            output = root / result["output_relpath"]
            validate_mp4(output, parameters)
            return result

        first = run_attempt("smoke-lease-1", scene)
        manifest = json.loads((job / "render_manifest.json").read_text(encoding="utf-8"))
        renderer = manifest.get("renderer")
        if not isinstance(renderer, dict) or renderer.get("device") not in {"cpu", "gpu"}:
            raise RuntimeError("renderer did not record its selected CPU/GPU device")
        if not renderer.get("renderer"):
            raise RuntimeError("renderer did not record its OpenGL renderer identity")
        frames = job / "frames"
        checkpoints = job / "shot_checkpoints"
        previews = job / "shot_previews"
        if not frames.is_dir() or not checkpoints.is_dir():
            raise RuntimeError("validated shot cache was not retained after MP4 completion")
        if not all((previews / ("shot_%02d.jpg" % n)).is_file() for n in (1, 2)):
            raise RuntimeError("per-shot preview images were not generated")
        first_frame_hash = sha256_file(frames / "frame_0001.png")
        second_frame_hash = sha256_file(frames / "frame_0061.png")
        first_checkpoint = json.loads((checkpoints / "shot_01.json").read_text(encoding="utf-8"))
        second_checkpoint = json.loads((checkpoints / "shot_02.json").read_text(encoding="utf-8"))

        # Simulate a visual repair that changes only shot 2. The worker must
        # reuse shot 1's validated frames and render shot 2 again.
        repaired_scene = json.loads(scene_json)
        repaired_scene["shots"][1]["camera"]["position"] = [-4, 6, 4]
        second = run_attempt("smoke-lease-2", repaired_scene)
        if sha256_file(frames / "frame_0001.png") != first_frame_hash:
            raise RuntimeError("unchanged shot 1 was not reused from its checkpoint")
        if sha256_file(frames / "frame_0061.png") == second_frame_hash:
            raise RuntimeError("repaired shot 2 was not re-rendered")
        refreshed_first = json.loads((checkpoints / "shot_01.json").read_text(encoding="utf-8"))
        refreshed_second = json.loads((checkpoints / "shot_02.json").read_text(encoding="utf-8"))
        if refreshed_first.get("fingerprint") != first_checkpoint.get("fingerprint"):
            raise RuntimeError("unchanged shot 1 checkpoint was unexpectedly invalidated")
        if refreshed_second.get("fingerprint") == second_checkpoint.get("fingerprint"):
            raise RuntimeError("repaired shot 2 checkpoint fingerprint was not refreshed")
        if int(second["output_bytes"]) <= 0 or len(str(second["output_sha256"])) != 64:
            raise RuntimeError("worker did not persist final MP4 integrity metadata")
        print(
            "Video renderer E2E smoke passed: 5s/120-frame MP4, two shots, "
            "visual inspection, preview generation and selective shot recovery"
        )


if __name__ == "__main__":
    main()
