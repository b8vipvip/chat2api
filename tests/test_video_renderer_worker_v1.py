from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

from video_renderer import worker


def _write_frame(path: Path, blank: bool = False) -> None:
    image = Image.new("RGB", (64, 36), (8, 12, 20))
    if not blank:
        draw = ImageDraw.Draw(image)
        draw.rectangle((8, 5, 30, 28), fill=(220, 190, 120))
        draw.ellipse((36, 6, 58, 28), fill=(90, 140, 210))
    image.save(path, format="PNG")


def test_inspect_shot_frames_checks_every_frame_and_builds_contact_sheet(tmp_path, monkeypatch):
    frames = tmp_path / "frames"
    frames.mkdir()
    monkeypatch.setattr(worker, "render_dimensions", lambda _parameters: (64, 36))
    for number in range(1, 7):
        _write_frame(frames / ("frame_%04d.png" % number))

    manifest = worker.inspect_shot_frames(
        frames,
        [
            {"id": "shot_01", "start_frame": 1, "end_frame": 3},
            {"id": "shot_02", "start_frame": 4, "end_frame": 6},
        ],
        {"fps": 24},
        tmp_path / "review_contact_sheet.jpg",
        tmp_path / "render_manifest.json",
        tmp_path / "shot_previews",
    )
    assert manifest["status"] == "passed"
    assert manifest["total_frames"] == 6
    assert [shot["shot_id"] for shot in manifest["shots"]] == ["shot_01", "shot_02"]
    assert all(shot["frame_count"] == 3 for shot in manifest["shots"])
    assert (tmp_path / "review_contact_sheet.jpg").is_file()
    assert (tmp_path / "render_manifest.json").is_file()
    assert (tmp_path / "shot_previews" / "shot_01.jpg").is_file()
    assert (tmp_path / "shot_previews" / "shot_02.jpg").is_file()
    assert manifest["shots"][0]["preview"] == "shot_01.jpg"


def test_inspect_shot_frames_rejects_blank_visual_sample(tmp_path, monkeypatch):
    frames = tmp_path / "frames"
    frames.mkdir()
    monkeypatch.setattr(worker, "render_dimensions", lambda _parameters: (64, 36))
    for number in range(1, 4):
        _write_frame(frames / ("frame_%04d.png" % number), blank=True)

    with pytest.raises(RuntimeError, match="blank or uniformly rendered"):
        worker.inspect_shot_frames(
            frames,
            [{"id": "shot_01", "start_frame": 1, "end_frame": 3}],
            {"fps": 24},
            tmp_path / "review_contact_sheet.jpg",
            tmp_path / "render_manifest.json",
        )


def test_inspect_shot_frames_rejects_missing_frame(tmp_path, monkeypatch):
    frames = tmp_path / "frames"
    frames.mkdir()
    monkeypatch.setattr(worker, "render_dimensions", lambda _parameters: (64, 36))
    _write_frame(frames / "frame_0001.png")
    _write_frame(frames / "frame_0003.png")

    with pytest.raises(RuntimeError, match="missing rendered frame 2"):
        worker.inspect_shot_frames(
            frames,
            [{"id": "shot_01", "start_frame": 1, "end_frame": 3}],
            {"fps": 24},
            tmp_path / "review_contact_sheet.jpg",
            tmp_path / "render_manifest.json",
        )


def test_shot_checkpoint_reuses_only_verified_identical_frames(tmp_path, monkeypatch):
    frames = tmp_path / "frames"
    frames.mkdir()
    refs = tmp_path / "references"
    refs.mkdir()
    reference = refs / "ref.png"
    reference.write_bytes(b"reference v1")
    monkeypatch.setattr(worker, "render_dimensions", lambda _parameters: (64, 36))
    shot = {"id": "shot_01", "start_frame": 1, "end_frame": 3}
    scene = {"shots": [shot], "objects": []}
    parameters = {"fps": 24}
    for number in range(1, 4):
        _write_frame(frames / ("frame_%04d.png" % number))
    checkpoint = tmp_path / "shot_01.json"
    key = worker.shot_fingerprint(scene, parameters, refs, "renderer-v1")
    assert not worker.load_shot_checkpoint(checkpoint, key, frames, shot)
    worker.save_shot_checkpoint(checkpoint, key, frames, shot, parameters)
    assert worker.load_shot_checkpoint(checkpoint, key, frames, shot)
    assert not worker.load_shot_checkpoint(checkpoint, "different-key", frames, shot)
    assert key != worker.shot_fingerprint(scene, {"fps": 30}, refs, "renderer-v1")
    assert key != worker.shot_fingerprint(scene, parameters, refs, "renderer-v2")
    reference.write_bytes(b"reference v2")
    assert key != worker.shot_fingerprint(scene, parameters, refs, "renderer-v1")
    (frames / "frame_0002.png").write_bytes(b"corrupt")
    assert not worker.load_shot_checkpoint(checkpoint, key, frames, shot)


def test_failed_shot_never_publishes_checkpoint(tmp_path, monkeypatch):
    frames = tmp_path / "frames"
    frames.mkdir()
    monkeypatch.setattr(worker, "render_dimensions", lambda _parameters: (64, 36))
    _write_frame(frames / "frame_0001.png")
    shot = {"id": "shot_01", "start_frame": 1, "end_frame": 2}
    checkpoint = tmp_path / "shot_01.json"
    with pytest.raises(RuntimeError, match="missing rendered frame"):
        worker.save_shot_checkpoint(checkpoint, "key", frames, shot, {"fps": 24})
    assert not checkpoint.exists()


def test_terminal_shot_cache_retention_preserves_recent_and_active_jobs(tmp_path, monkeypatch):
    import datetime
    import sqlite3

    root = tmp_path / "video"
    jobs = root / "jobs"
    jobs.mkdir(parents=True)
    db_path = root / "video_generation.sqlite3"
    now = 2_000_000_000.0
    old = datetime.datetime.fromtimestamp(
        now - worker.SHOT_CACHE_RETENTION_SECONDS - 60, datetime.timezone.utc,
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    recent = datetime.datetime.fromtimestamp(
        now - 60, datetime.timezone.utc,
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE video_tasks (id TEXT PRIMARY KEY, status TEXT, updated_at TEXT)")
        conn.executemany("INSERT INTO video_tasks VALUES(?,?,?)", [
            ("vid_" + "a" * 32, "completed", old),
            ("vid_" + "b" * 32, "failed", recent),
            ("vid_" + "c" * 32, "rendering", old),
        ])
    for suffix in "abc":
        job = jobs / ("vid_" + suffix * 32)
        for name in ("frames", "shot_checkpoints", "shot_specs"):
            (job / name).mkdir(parents=True)
            (job / name / "keep.bin").write_bytes(b"cache")
        (job / ".render.lock").touch()
        (job / "output.mp4").write_bytes(b"mp4")
        (job / "render_manifest.json").write_text('{"status":"passed"}', encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", root)
    monkeypatch.setattr(worker, "DB_PATH", db_path)

    removed = worker.prune_terminal_shot_caches(now=now)
    assert removed == 3
    old_job = jobs / ("vid_" + "a" * 32)
    recent_job = jobs / ("vid_" + "b" * 32)
    active_job = jobs / ("vid_" + "c" * 32)
    assert not (old_job / "frames").exists()
    assert not (old_job / "shot_checkpoints").exists()
    assert (old_job / "output.mp4").read_bytes() == b"mp4"
    assert (old_job / "render_manifest.json").is_file()
    assert (recent_job / "frames").is_dir()
    assert (active_job / "frames").is_dir()


def test_renderer_device_auto_selects_visible_nvidia_gpu(monkeypatch):
    monkeypatch.setenv("VIDEO_RENDER_DEVICE", "auto")
    monkeypatch.setenv("LIBGL_ALWAYS_SOFTWARE", "1")
    monkeypatch.setattr(
        worker.subprocess, "run",
        lambda *_args, **_kwargs: SimpleNamespace(
            stdout="OpenGL vendor string: NVIDIA Corporation\nOpenGL renderer string: NVIDIA GeForce RTX 4090",
            stderr="", returncode=0,
        ),
    )
    result = worker.detect_render_device()
    assert result["device"] == "gpu"
    assert result["vendor"] == "NVIDIA Corporation"
    assert "RTX 4090" in result["renderer"]
    assert "LIBGL_ALWAYS_SOFTWARE" not in os.environ


def test_renderer_device_auto_falls_back_to_llvmpipe(monkeypatch):
    monkeypatch.setenv("VIDEO_RENDER_DEVICE", "auto")
    monkeypatch.delenv("LIBGL_ALWAYS_SOFTWARE", raising=False)
    monkeypatch.setattr(
        worker.subprocess, "run",
        lambda *_args, **_kwargs: SimpleNamespace(
            stdout="OpenGL vendor string: Mesa\nOpenGL renderer string: llvmpipe (LLVM 20.1.0, 256 bits)",
            stderr="", returncode=0,
        ),
    )
    result = worker.detect_render_device()
    assert result["device"] == "cpu"
    assert "llvmpipe" in result["renderer"]
    assert os.environ["LIBGL_ALWAYS_SOFTWARE"] == "1"


def test_renderer_device_gpu_mode_fails_closed_without_hardware(monkeypatch):
    monkeypatch.setenv("VIDEO_RENDER_DEVICE", "gpu")
    monkeypatch.setattr(
        worker.subprocess, "run",
        lambda *_args, **_kwargs: SimpleNamespace(
            stdout="OpenGL renderer string: llvmpipe (LLVM software rasterizer)",
            stderr="", returncode=0,
        ),
    )
    with pytest.raises(RuntimeError, match="GPU rendering was explicitly requested"):
        worker.detect_render_device()


def test_renderer_device_cpu_mode_does_not_probe_display(monkeypatch):
    monkeypatch.setenv("VIDEO_RENDER_DEVICE", "cpu")
    monkeypatch.setattr(
        worker.subprocess, "run",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("display probe should be skipped")),
    )
    result = worker.detect_render_device()
    assert result["device"] == "cpu"
    assert result["renderer"] == "software fallback"
    assert os.environ["LIBGL_ALWAYS_SOFTWARE"] == "1"
