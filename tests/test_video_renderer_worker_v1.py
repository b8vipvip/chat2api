from __future__ import annotations

from pathlib import Path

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
    )
    assert manifest["status"] == "passed"
    assert manifest["total_frames"] == 6
    assert [shot["shot_id"] for shot in manifest["shots"]] == ["shot_01", "shot_02"]
    assert all(shot["frame_count"] == 3 for shot in manifest["shots"])
    assert (tmp_path / "review_contact_sheet.jpg").is_file()
    assert (tmp_path / "render_manifest.json").is_file()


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
