#!/usr/bin/env python3
"""Private, network-isolated Blender/FFmpeg worker for Chat2API video jobs."""
from __future__ import annotations

import argparse
import datetime
import hashlib
from contextlib import contextmanager
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageStat

ROOT = Path(os.environ.get("VIDEO_JOBS_DIR", "/var/lib/chat2api/video-generation")).resolve()
DB_PATH = ROOT / "video_generation.sqlite3"
POLL_SECONDS = max(1.0, float(os.environ.get("VIDEO_POLL_SECONDS", "2")))
LEASE_SECONDS = 120
MAX_JOB_SECONDS = max(60, int(os.environ.get("VIDEO_MAX_JOB_SECONDS", "1800")))
MAX_OUTPUT_BYTES = 300 * 1024 * 1024
SHOT_CACHE_RETENTION_SECONDS = max(
    3600, int(os.environ.get("VIDEO_SHOT_CACHE_RETENTION_SECONDS", str(7 * 86400)))
)
SHOT_PREVIEW_RETENTION_SECONDS = max(
    SHOT_CACHE_RETENTION_SECONDS,
    int(os.environ.get("VIDEO_SHOT_PREVIEW_RETENTION_SECONDS", str(30 * 86400))),
)
SHUTDOWN = threading.Event()


def detect_render_device() -> dict[str, str]:
    """Select hardware OpenGL when visible; otherwise use an explicit software fallback."""
    requested = str(os.environ.get("VIDEO_RENDER_DEVICE", "auto") or "auto").strip().lower()
    if requested not in {"auto", "gpu", "cpu"}:
        raise RuntimeError("VIDEO_RENDER_DEVICE must be auto, gpu, or cpu")
    renderer = ""
    vendor = ""
    if requested != "cpu":
        try:
            probe = subprocess.run(
                ["xvfb-run", "--auto-servernum", "glxinfo", "-B"],
                capture_output=True, text=True, timeout=15, check=False,
            )
            report = (probe.stdout or "") + "\n" + (probe.stderr or "")
            for line in report.splitlines():
                if "OpenGL renderer string:" in line:
                    renderer = line.split(":", 1)[1].strip()
                elif "OpenGL vendor string:" in line:
                    vendor = line.split(":", 1)[1].strip()
        except (OSError, subprocess.SubprocessError):
            renderer = ""
            vendor = ""
    software_renderer = any(
        marker in renderer.lower()
        for marker in ("llvmpipe", "softpipe", "swrast", "lavapipe", "software rasterizer")
    )
    hardware_available = bool(renderer) and not software_renderer
    if requested == "gpu" and not hardware_available:
        raise RuntimeError(
            "GPU rendering was explicitly requested but no hardware OpenGL renderer is visible; "
            "install NVIDIA Container Toolkit and start with docker-compose.gpu.yml"
        )
    if requested == "cpu" or not hardware_available:
        os.environ["LIBGL_ALWAYS_SOFTWARE"] = "1"
        device = "cpu"
    else:
        os.environ.pop("LIBGL_ALWAYS_SOFTWARE", None)
        device = "gpu"
    return {
        "requested": requested,
        "device": device,
        "engine": "BLENDER_EEVEE_NEXT",
        "vendor": vendor[:160],
        "renderer": renderer[:240] or ("software fallback" if device == "cpu" else "unknown"),
    }


class JobCancelled(Exception):
    pass


class WorkerShutdown(Exception):
    pass


@contextmanager
def connect():
    conn = sqlite3.connect(DB_PATH, timeout=20)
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


def write_json(path: Path, value: Any) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.replace(temporary, path)


def recover_expired_leases() -> None:
    if not DB_PATH.is_file():
        return
    now = time.time()
    try:
        with connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """UPDATE video_tasks
                   SET status=CASE WHEN cancel_requested=1 THEN 'cancelled' ELSE 'queued' END,
                       stage=CASE WHEN cancel_requested=1 THEN '已取消' ELSE '渲染器重启，任务已恢复' END,
                       progress=CASE WHEN cancel_requested=1 THEN progress ELSE 12 END,
                       renderer_lease='',lease_expires_at=0,
                       updated_at=?
                   WHERE status IN ('rendering','encoding','validating')
                     AND lease_expires_at < ?""",
                (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), now),
            )
    except sqlite3.Error:
        return


def claim_next_task():
    if not DB_PATH.is_file():
        return None
    lease = uuid.uuid4().hex
    now = time.time()
    timestamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    try:
        with connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """SELECT id,scene_spec_json,parameters_json,reference_file_ids_json
                   FROM video_tasks
                   WHERE status='queued' AND cancel_requested=0 AND scene_spec_json<>''
                   ORDER BY created_at ASC LIMIT 1"""
            ).fetchone()
            if row is None:
                return None
            changed = conn.execute(
                """UPDATE video_tasks
                   SET status='rendering',stage='准备构建 3D 场景',progress=16,
                       renderer_lease=?,lease_expires_at=?,started_at=CASE WHEN started_at='' THEN ? ELSE started_at END,
                       updated_at=?,error=''
                   WHERE id=? AND status='queued' AND cancel_requested=0""",
                (lease, now + LEASE_SECONDS, timestamp, timestamp, row["id"]),
            ).rowcount
            if not changed:
                return None
            result = dict(row)
            result["renderer_lease"] = lease
            return result
    except sqlite3.Error:
        return None


def update_task(task_id: str, lease: str, *, status: str, stage: str, progress: int,
                error: str = "", output_path: Path | None = None,
                output_sha256: str = "", output_bytes: int = 0) -> None:
    now_epoch = time.time()
    now_text = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    allowed = {"rendering", "encoding", "validating", "completed", "failed", "cancelled", "queued", "stalled"}
    if status not in allowed:
        raise ValueError("invalid task status")
    relpath = ""
    if output_path is not None:
        resolved = output_path.resolve()
        if not resolved.is_relative_to((ROOT / "jobs").resolve()):
            raise ValueError("video output escaped the task directory")
        relpath = str(resolved.relative_to(ROOT))
    with connect() as conn:
        if status == "completed":
            conn.execute(
                """UPDATE video_tasks SET status=?,stage=?,progress=100,error='',
                   output_relpath=?,output_sha256=?,output_bytes=?,completed_at=?,
                   renderer_lease='',lease_expires_at=0,cancel_requested=0,updated_at=?
                   WHERE id=? AND renderer_lease=?""",
                (status, stage[:160], relpath, output_sha256, int(output_bytes), now_text,
                 now_text, task_id, lease),
            )
        else:
            conn.execute(
                """UPDATE video_tasks SET status=?,stage=?,progress=?,error=?,
                   renderer_lease=CASE WHEN ? IN ('queued','failed','cancelled','stalled') THEN '' ELSE renderer_lease END,
                   lease_expires_at=CASE WHEN ? IN ('queued','failed','cancelled','stalled') THEN 0 ELSE ? END,
                   updated_at=? WHERE id=? AND renderer_lease=?""",
                (status, stage[:160], max(0, min(99, int(progress))), error[:1200],
                 status, status, now_epoch + LEASE_SECONDS, now_text, task_id, lease),
            )


def task_cancel_requested(task_id: str, lease: str) -> bool:
    try:
        with connect() as conn:
            row = conn.execute(
                "SELECT cancel_requested,renderer_lease FROM video_tasks WHERE id=?",
                (task_id,),
            ).fetchone()
        return row is None or row["renderer_lease"] != lease or bool(row["cancel_requested"])
    except sqlite3.Error:
        return False


def heartbeat(task_id: str, lease: str, stop: threading.Event, cancelled: threading.Event) -> None:
    while not stop.wait(8):
        if SHUTDOWN.is_set():
            return
        try:
            with connect() as conn:
                row = conn.execute(
                    "SELECT cancel_requested,renderer_lease FROM video_tasks WHERE id=?",
                    (task_id,),
                ).fetchone()
                if row is None or row["renderer_lease"] != lease:
                    cancelled.set()
                    return
                if row["cancel_requested"]:
                    cancelled.set()
                    return
                conn.execute(
                    "UPDATE video_tasks SET lease_expires_at=?,updated_at=? WHERE id=? AND renderer_lease=?",
                    (time.time() + LEASE_SECONDS,
                     time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                     task_id, lease),
                )
        except sqlite3.Error:
            continue


def terminate_process(process: subprocess.Popen, grace: float = 8.0) -> None:
    if process.poll() is not None:
        return
    try:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGTERM)
        else:
            process.terminate()
    except (ProcessLookupError, OSError):
        pass
    try:
        process.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        try:
            if os.name == "posix":
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
        except (ProcessLookupError, OSError):
            pass
        process.wait(timeout=5)


def run_process(command: list[str], *, cwd: Path, log_path: Path,
                cancelled: threading.Event, started: float, label: str) -> None:
    env = os.environ.copy()
    env.update({
        "HOME": "/tmp",
        "TMPDIR": "/tmp",
        "BLENDER_USER_CONFIG": "/tmp/blender-config",
        "BLENDER_USER_SCRIPTS": "/tmp/blender-scripts",
        "LIBGL_ALWAYS_SOFTWARE": "1",
        "PYTHONUNBUFFERED": "1",
    })
    with log_path.open("ab") as log:
        process = subprocess.Popen(
            command, cwd=str(cwd), env=env, stdout=log, stderr=subprocess.STDOUT,
            start_new_session=(os.name == "posix"),
        )
        while process.poll() is None:
            if cancelled.is_set() or task_cancel_requested(cwd.name, _current_lease[0]):
                terminate_process(process)
                raise JobCancelled(label + " cancelled")
            if SHUTDOWN.is_set():
                terminate_process(process)
                raise WorkerShutdown(label + " interrupted for renderer shutdown")
            if time.monotonic() - started > MAX_JOB_SECONDS:
                terminate_process(process)
                raise TimeoutError("视频渲染超过任务时间上限")
            time.sleep(0.6)
        if process.returncode != 0:
            raise RuntimeError(label + " exited with code " + str(process.returncode) + "; inspect private render.log")


_current_lease = [""]


def expected_dimensions(parameters: dict[str, Any]) -> tuple[int, int]:
    long_edge = 1280 if parameters["resolution"] == "720p" else 1920
    ratio = parameters["aspect_ratio"]
    if ratio == "16:9":
        return long_edge, int(long_edge * 9 / 16)
    if ratio == "9:16":
        return int(long_edge * 9 / 16), long_edge
    return long_edge, long_edge


def validate_mp4(path: Path, parameters: dict[str, Any]) -> dict[str, Any]:
    if not path.is_file():
        raise RuntimeError("FFmpeg did not create an MP4 output")
    size = path.stat().st_size
    if size <= 0 or size > MAX_OUTPUT_BYTES:
        raise RuntimeError("MP4 output size is outside the permitted limit")
    command = [
        "ffprobe", "-v", "error", "-count_frames",
        "-show_entries", "stream=codec_type,codec_name,width,height,r_frame_rate,nb_read_frames",
        "-show_entries", "format=duration",
        "-of", "json", str(path),
    ]
    result = subprocess.run(command, capture_output=True, text=True, timeout=30, check=True)
    metadata = json.loads(result.stdout)
    streams = metadata.get("streams", [])
    video = next((stream for stream in streams if stream.get("codec_type") == "video"), None)
    audio = next((stream for stream in streams if stream.get("codec_type") == "audio"), None)
    if video is None or video.get("codec_name") != "h264":
        raise RuntimeError("MP4 is missing the expected H.264 video stream")
    width, height = expected_dimensions(parameters)
    if (video.get("width"), video.get("height")) != (width, height):
        raise RuntimeError("MP4 dimensions do not match the requested output")
    fps = int(parameters["fps"])
    if video.get("r_frame_rate") != str(fps) + "/1":
        raise RuntimeError("MP4 frame rate does not match the requested output")
    frames = int(parameters["duration_seconds"]) * fps
    if int(video.get("nb_read_frames") or 0) != frames:
        raise RuntimeError("MP4 frame count does not match the requested duration")
    if parameters.get("audio") and (audio is None or audio.get("codec_name") != "aac"):
        raise RuntimeError("MP4 is missing the expected AAC audio stream")
    duration = float(metadata.get("format", {}).get("duration") or 0)
    expected_duration = float(parameters["duration_seconds"])
    if not expected_duration - 0.15 <= duration <= expected_duration + 0.25:
        raise RuntimeError("MP4 duration does not match the requested duration")
    return metadata


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def render_dimensions(parameters: dict[str, Any]) -> tuple[int, int]:
    long_edge = 1280 if parameters["resolution"] == "720p" else 1920
    ratio = parameters["aspect_ratio"]
    if ratio == "16:9":
        return long_edge, int(long_edge * 9 / 16)
    if ratio == "9:16":
        return int(long_edge * 9 / 16), long_edge
    return long_edge, long_edge


def inspect_shot_frames(
    frames_dir: Path, shots: list[dict[str, Any]], parameters: dict[str, Any],
    contact_sheet_path: Path, manifest_path: Path,
    preview_dir: Path | None = None,
) -> dict[str, Any]:
    expected_size = render_dimensions(parameters)
    tiles: list[Image.Image] = []
    shot_reports: list[dict[str, Any]] = []
    for shot in shots:
        start, end = int(shot["start_frame"]), int(shot["end_frame"])
        frame_numbers = list(range(start, end + 1))
        for number in frame_numbers:
            frame_path = frames_dir / ("frame_%04d.png" % number)
            if not frame_path.is_file() or frame_path.stat().st_size <= 0:
                raise RuntimeError("shot %s is missing rendered frame %d" % (shot["id"], number))
            try:
                with Image.open(frame_path) as image:
                    if image.size != expected_size:
                        raise RuntimeError(
                            "frame %d has dimensions %s; expected %s"
                            % (number, image.size, expected_size)
                        )
                    image.verify()
            except (OSError, ValueError) as error:
                raise RuntimeError("rendered frame %d is corrupt: %s" % (number, error)) from error
        sample_numbers = sorted({start, (start + end) // 2, end})
        sample_report = []
        shot_tiles: list[Image.Image] = []
        for number in sample_numbers:
            frame_path = frames_dir / ("frame_%04d.png" % number)
            with Image.open(frame_path) as image:
                sample = image.convert("RGB")
                deviation = max(ImageStat.Stat(sample).stddev)
                if deviation < 1.25:
                    raise RuntimeError(
                        "shot %s sample frame %d appears blank or uniformly rendered"
                        % (shot["id"], number)
                    )
                sample.thumbnail((320, 180))
                tile = Image.new("RGB", (320, 218), (12, 16, 24))
                tile.paste(sample, ((320 - sample.width) // 2, 0))
                draw = ImageDraw.Draw(tile)
                draw.text((8, 190), "%s | frame %d" % (shot["id"], number), fill=(235, 240, 248))
                tiles.append(tile)
                shot_tiles.append(tile.copy())
                sample_report.append({
                    "frame": number, "stddev": round(deviation, 3),
                    "bytes": frame_path.stat().st_size,
                })
        preview_name = "shot_%02d.jpg" % (len(shot_reports) + 1)
        if preview_dir is not None:
            preview_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            preview = Image.new("RGB", (320, 218 * len(shot_tiles)), (8, 10, 16))
            for preview_index, tile in enumerate(shot_tiles):
                preview.paste(tile, (0, preview_index * 218))
            preview.save(preview_dir / preview_name, format="JPEG", quality=80, optimize=True)
        shot_reports.append({
            "shot_id": shot["id"], "start_frame": start, "end_frame": end,
            "frame_count": len(frame_numbers), "sample_frames": sample_report,
            "preview": preview_name if preview_dir is not None else "",
            "system_checks": ["all frames exist", "all frames decode", "dimensions match", "sample frames are non-uniform"],
        })
    columns = 3
    rows = max(1, (len(tiles) + columns - 1) // columns)
    sheet = Image.new("RGB", (columns * 320, rows * 218), (8, 10, 16))
    for index, tile in enumerate(tiles):
        sheet.paste(tile, ((index % columns) * 320, (index // columns) * 218))
    contact_sheet_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(contact_sheet_path, format="JPEG", quality=82, optimize=True)
    manifest = {
        "version": 1, "status": "passed", "width": expected_size[0], "height": expected_size[1],
        "fps": int(parameters["fps"]),
        "total_frames": sum(item["frame_count"] for item in shot_reports),
        "shots": shot_reports,
        "contact_sheet": contact_sheet_path.name,
    }
    write_json(manifest_path, manifest)
    return manifest


def shot_fingerprint(scene: dict[str, Any], parameters: dict[str, Any],
                     reference_dir: Path, renderer_version: str) -> str:
    references = []
    for path in sorted(reference_dir.iterdir()):
        if path.is_symlink() or not path.is_file():
            raise RuntimeError("unexpected reference asset")
        references.append([path.name, sha256_file(path)])
    return hashlib.sha256(json.dumps(
        [renderer_version, scene, parameters, references],
        sort_keys=True, ensure_ascii=False, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()


def shot_frame_paths(frames_dir: Path, shot: dict[str, Any]) -> list[Path]:
    return [frames_dir / ("frame_%04d.png" % n)
            for n in range(int(shot["start_frame"]), int(shot["end_frame"]) + 1)]


def load_shot_checkpoint(checkpoint: Path, fingerprint: str,
                         frames_dir: Path, shot: dict[str, Any]) -> bool:
    try:
        if checkpoint.is_symlink() or not checkpoint.is_file():
            return False
        data = json.loads(checkpoint.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("fingerprint") != fingerprint:
            return False
        paths = shot_frame_paths(frames_dir, shot)
        hashes = data.get("frames")
        if not isinstance(hashes, dict) or set(hashes) != {p.name for p in paths}:
            return False
        return all(not p.is_symlink() and p.is_file() and p.stat().st_size > 0
                   and sha256_file(p) == hashes[p.name] for p in paths)
    except (OSError, ValueError, TypeError):
        return False


def save_shot_checkpoint(checkpoint: Path, fingerprint: str,
                         frames_dir: Path, shot: dict[str, Any],
                         parameters: dict[str, Any]) -> None:
    inspect_shot_frames(frames_dir, [shot], parameters,
                        checkpoint.with_suffix(".jpg"), checkpoint.with_suffix(".report.json"))
    write_json(checkpoint, {
        "fingerprint": fingerprint,
        "frames": {p.name: sha256_file(p) for p in shot_frame_paths(frames_dir, shot)},
    })


def process_task(task: dict[str, Any]) -> None:
    # The renderer runs in Linux. Fence a prior worker whose DB lease expired.
    import fcntl
    task_id, lease = task["id"], task["renderer_lease"]
    job_dir = ROOT / "jobs" / task_id
    try:
        if job_dir.is_symlink() or not job_dir.resolve().is_relative_to((ROOT / "jobs").resolve()):
            raise RuntimeError("unsafe video task directory")
        job_dir.mkdir(parents=True, exist_ok=True)
        with (job_dir / ".render.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                update_task(task_id, lease, status="queued", stage="等待上一渲染进程退出", progress=12)
                SHUTDOWN.wait(POLL_SECONDS)
                return
            if task_cancel_requested(task_id, lease):
                update_task(task_id, lease, status="cancelled", stage="任务已取消", progress=0)
                return
            _process_task_locked(task)
    except Exception as error:
        update_task(task_id, lease, status="failed", stage="渲染初始化失败", progress=0, error=str(error))
    finally:
        _current_lease[0] = ""


def _process_task_locked(task: dict[str, Any]) -> None:
    task_id = task["id"]
    lease = task["renderer_lease"]
    _current_lease[0] = lease
    job_dir = (ROOT / "jobs" / task_id).resolve()
    if not job_dir.is_relative_to((ROOT / "jobs").resolve()) or job_dir.is_symlink():
        update_task(task_id, lease, status="failed", stage="任务目录校验失败", progress=0, error="任务目录不安全")
        return
    job_dir.mkdir(parents=True, exist_ok=True)
    scene_spec = json.loads(task["scene_spec_json"])
    parameters = json.loads(task["parameters_json"])
    renderer_device = detect_render_device()
    scene_path = job_dir / "scene_spec.json"
    parameters_path = job_dir / "parameters.json"
    write_json(scene_path, scene_spec)
    write_json(parameters_path, parameters)
    reference_dir = job_dir / "references"
    reference_dir.mkdir(parents=True, exist_ok=True)
    frames_dir = job_dir / "frames"
    checkpoints = job_dir / "shot_checkpoints"
    for directory in (frames_dir, checkpoints):
        if directory.is_symlink():
            raise RuntimeError("unsafe shot cache directory")
        directory.mkdir(parents=True, exist_ok=True)
    renderer_version = sha256_file(Path(__file__)) + ":" + sha256_file(
        Path(__file__).with_name("render_scene.py")
    )
    blender_binary = Path(shutil.which("blender") or "/usr/bin/blender").stat()
    renderer_version += ":%s:%s" % (blender_binary.st_size, blender_binary.st_mtime_ns)
    for name in ("review_contact_sheet.jpg", "render_manifest.json"):
        (job_dir / name).unlink(missing_ok=True)
    preview_dir = job_dir / "shot_previews"
    if preview_dir.is_symlink():
        raise RuntimeError("unsafe shot preview directory")
    shutil.rmtree(preview_dir, ignore_errors=True)
    output_path = job_dir / "output.mp4"
    if output_path.exists():
        output_path.unlink()
    log_path = job_dir / "render.log"

    cancel_event = threading.Event()
    heartbeat_stop = threading.Event()
    heartbeat_thread = threading.Thread(
        target=heartbeat, args=(task_id, lease, heartbeat_stop, cancel_event), daemon=True,
    )
    heartbeat_thread.start()
    started = time.monotonic()
    try:
        if task_cancel_requested(task_id, lease):
            raise JobCancelled("task cancelled before rendering")
        shots = scene_spec.get("shots")
        if not isinstance(shots, list) or not shots:
            raise RuntimeError("scene specification contains no shots to render")
        shot_specs_dir = job_dir / "shot_specs"
        shot_specs_dir.mkdir(parents=True, exist_ok=True)
        for index, shot in enumerate(shots):
            if task_cancel_requested(task_id, lease):
                raise JobCancelled("task cancelled between independent shot renders")
            shot_scene = dict(scene_spec)
            shot_scene["shots"] = [shot]
            shot_scene_path = shot_specs_dir / ("shot_%02d.json" % (index + 1))
            write_json(shot_scene_path, shot_scene)
            start_frame, end_frame = int(shot["start_frame"]), int(shot["end_frame"])
            progress = 20 + int(45 * index / max(1, len(shots)))
            checkpoint = checkpoints / ("shot_%02d.json" % (index + 1))
            fingerprint = shot_fingerprint(shot_scene, parameters, reference_dir, renderer_version)
            if load_shot_checkpoint(checkpoint, fingerprint, frames_dir, shot):
                update_task(task_id, lease, status="rendering",
                            stage="复用已校验分镜 %d/%d（%s）" % (index + 1, len(shots), shot.get("id", "")),
                            progress=progress)
                continue
            checkpoint.unlink(missing_ok=True)
            for frame in shot_frame_paths(frames_dir, shot):
                frame.unlink(missing_ok=True)
            update_task(
                task_id, lease, status="rendering",
                stage="Blender 独立渲染分镜 %d/%d（%s）" % (index + 1, len(shots), shot.get("id", "")),
                progress=progress,
            )
            blender = [
                "xvfb-run", "--auto-servernum", "blender", "--background", "--factory-startup",
                "--python-exit-code", "1", "--python", "/opt/chat2api-video-renderer/render_scene.py",
                "--", "--scene-json", str(shot_scene_path), "--parameters-json", str(parameters_path),
                "--reference-dir", str(reference_dir), "--output-dir", str(frames_dir),
                "--frame-start", str(start_frame), "--frame-end", str(end_frame),
            ]
            run_process(
                blender, cwd=job_dir, log_path=log_path, cancelled=cancel_event,
                started=started, label="Blender shot %d/%d" % (index + 1, len(shots)),
            )
            expected_shot_frames = [
                frames_dir / ("frame_%04d.png" % number)
                for number in range(start_frame, end_frame + 1)
            ]
            missing = [str(path.name) for path in expected_shot_frames if not path.is_file()]
            if missing:
                raise RuntimeError(
                    "Blender shot %s omitted %d frames: %s"
                    % (shot.get("id", ""), len(missing), ", ".join(missing[:8]))
                )
            if task_cancel_requested(task_id, lease):
                raise JobCancelled("task cancelled before shot checkpoint")
            save_shot_checkpoint(checkpoint, fingerprint, frames_dir, shot, parameters)
        total_frames = int(parameters["duration_seconds"]) * int(parameters["fps"])
        expected_names = {"frame_%04d.png" % n for n in range(1, total_frames + 1)}
        for stale in frames_dir.glob("frame_*.png"):
            if stale.name not in expected_names:
                stale.unlink()
        frames = sorted(frames_dir.glob("frame_*.png"))
        if len(frames) != total_frames:
            raise RuntimeError("Blender produced %d frames; expected %d" % (len(frames), total_frames))
        if task_cancel_requested(task_id, lease):
            raise JobCancelled("task cancelled after rendering")

        update_task(task_id, lease, status="validating", stage="逐镜头帧完整性和画面抽样检查", progress=70)
        render_manifest = inspect_shot_frames(
            frames_dir, shots, parameters,
            job_dir / "review_contact_sheet.jpg",
            job_dir / "render_manifest.json",
            preview_dir,
        )
        render_manifest["renderer"] = renderer_device
        write_json(job_dir / "render_manifest.json", render_manifest)

        audio_path = job_dir / "ambience.wav"
        audio_enabled = bool(parameters.get("audio"))
        if audio_enabled:
            update_task(task_id, lease, status="encoding", stage="正在生成原创环境音", progress=75)
            audio_spec = scene_spec.get("audio", {})
            audio_command = [
                "python3", "/opt/chat2api-video-renderer/generate_audio.py",
                "--output", str(audio_path),
                "--duration", str(parameters["duration_seconds"]),
                "--base-frequency", str(audio_spec.get("base_frequency", 55)),
                "--mood", str(audio_spec.get("mood", "ambient")),
                "--seed", str(parameters.get("seed", 0)),
            ]
            run_process(audio_command, cwd=job_dir, log_path=log_path, cancelled=cancel_event, started=started, label="Audio synthesis")

        update_task(task_id, lease, status="encoding", stage="FFmpeg 正在合成 H.264 MP4", progress=84)
        fps = str(parameters["fps"])
        ffmpeg = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-framerate", fps, "-start_number", "1", "-i", str(frames_dir / "frame_%04d.png"),
        ]
        if audio_enabled:
            ffmpeg.extend(["-i", str(audio_path)])
        ffmpeg.extend([
            "-frames:v", str(total_frames), "-t", str(parameters["duration_seconds"]),
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-pix_fmt", "yuv420p",
        ])
        if audio_enabled:
            ffmpeg.extend(["-c:a", "aac", "-b:a", "160k", "-shortest"])
        else:
            ffmpeg.append("-an")
        ffmpeg.extend(["-movflags", "+faststart", str(output_path)])
        run_process(ffmpeg, cwd=job_dir, log_path=log_path, cancelled=cancel_event, started=started, label="FFmpeg encode")
        if task_cancel_requested(task_id, lease):
            raise JobCancelled("task cancelled before validation")

        update_task(task_id, lease, status="validating", stage="正在校验 MP4 视频和音频轨道", progress=94)
        validate_mp4(output_path, parameters)
        digest = sha256_file(output_path)
        size = output_path.stat().st_size
        update_task(
            task_id, lease, status="completed", stage="视频已完成",
            progress=100, output_path=output_path, output_sha256=digest, output_bytes=size,
        )
        # Keep validated frames/checkpoints for a possible GPT visual-repair
        # pass. The bounded retention sweep removes them after seven days.
        shutil.rmtree(shot_specs_dir, ignore_errors=True)
        if audio_path.exists():
            audio_path.unlink()
    except JobCancelled as error:
        update_task(task_id, lease, status="cancelled", stage="任务已取消", progress=0, error=str(error))
    except WorkerShutdown:
        update_task(task_id, lease, status="queued", stage="渲染器重启后继续", progress=12, error="")
    except TimeoutError as error:
        update_task(task_id, lease, status="failed", stage="渲染超时", progress=0, error=str(error))
    except Exception as error:
        update_task(task_id, lease, status="failed", stage="渲染失败", progress=0, error=str(error))
    finally:
        heartbeat_stop.set()
        heartbeat_thread.join(timeout=2)
        _current_lease[0] = ""


def prune_terminal_shot_caches(now: float | None = None) -> int:
    """Remove only old terminal-task frame caches, never MP4 or review evidence."""
    if not DB_PATH.is_file():
        return 0
    import fcntl
    current_time = time.time() if now is None else float(now)
    cutoff = current_time - SHOT_CACHE_RETENTION_SECONDS
    jobs_root = ROOT / "jobs"
    if jobs_root.is_symlink() or not jobs_root.is_dir():
        return 0
    with connect() as conn:
        rows = conn.execute(
            """SELECT id,updated_at FROM video_tasks
               WHERE status IN ('completed','failed','cancelled','stalled')"""
        ).fetchall()
    removed = 0
    for row in rows:
        task_id = str(row["id"] or "")
        if len(task_id) != 36 or not task_id.startswith("vid_") or any(
            char not in "0123456789abcdef" for char in task_id[4:]
        ):
            continue
        try:
            stamp = str(row["updated_at"] or "")
            parsed = datetime.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=datetime.timezone.utc)
            if parsed.timestamp() >= cutoff:
                continue
            job = jobs_root / task_id
            if job.is_symlink() or not job.resolve().is_relative_to(jobs_root.resolve()):
                continue
            if not job.is_dir():
                continue
            lock_path = job / ".render.lock"
            if lock_path.is_symlink():
                continue
            with lock_path.open("a") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    continue
                with connect() as conn:
                    latest = conn.execute(
                        "SELECT status,updated_at FROM video_tasks WHERE id=?", (task_id,)
                    ).fetchone()
                if latest is None or latest["status"] not in {
                    "completed", "failed", "cancelled", "stalled",
                }:
                    continue
                latest_stamp = datetime.datetime.fromisoformat(
                    str(latest["updated_at"] or "").replace("Z", "+00:00")
                )
                if latest_stamp.tzinfo is None:
                    latest_stamp = latest_stamp.replace(tzinfo=datetime.timezone.utc)
                if latest_stamp.timestamp() >= cutoff:
                    continue
                for name in ("frames", "shot_checkpoints", "shot_specs"):
                    target = job / name
                    if target.is_symlink():
                        continue
                    if target.is_dir():
                        shutil.rmtree(target, ignore_errors=True)
                        removed += 1
                if latest_stamp.timestamp() < current_time - SHOT_PREVIEW_RETENTION_SECONDS:
                    previews = job / "shot_previews"
                    if not previews.is_symlink() and previews.is_dir():
                        shutil.rmtree(previews, ignore_errors=True)
                        removed += 1
        except (OSError, ValueError, TypeError, sqlite3.Error):
            continue
    return removed


def signal_shutdown(_signum, _frame):
    SHUTDOWN.set()


def healthcheck() -> int:
    required = ["blender", "ffmpeg", "ffprobe", "xvfb-run", "python3"]
    missing = [name for name in required if shutil.which(name) is None]
    if missing:
        print("Missing renderer executables: " + ", ".join(missing), file=sys.stderr)
        return 1
    ROOT.mkdir(parents=True, exist_ok=True)
    probe = subprocess.run(["blender", "--version"], capture_output=True, text=True, timeout=20)
    if probe.returncode != 0:
        print("Blender health probe failed", file=sys.stderr)
        return 1
    print("Video renderer ready: " + probe.stdout.splitlines()[0])
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--healthcheck", action="store_true")
    args = parser.parse_args()
    if args.healthcheck:
        return healthcheck()
    ROOT.mkdir(parents=True, exist_ok=True)
    signal.signal(signal.SIGTERM, signal_shutdown)
    signal.signal(signal.SIGINT, signal_shutdown)
    print("Chat2API video renderer started; jobs directory: " + str(ROOT), flush=True)
    next_cache_sweep = 0.0
    while not SHUTDOWN.is_set():
        recover_expired_leases()
        if time.monotonic() >= next_cache_sweep:
            try:
                pruned = prune_terminal_shot_caches()
                if pruned:
                    print("Pruned %d expired video shot-cache directories" % pruned, flush=True)
            except sqlite3.Error:
                pass
            next_cache_sweep = time.monotonic() + 300
        task = claim_next_task()
        if task is None:
            SHUTDOWN.wait(POLL_SECONDS)
            continue
        print("Claimed video task " + task["id"], flush=True)
        process_task(task)
    print("Chat2API video renderer stopped", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
