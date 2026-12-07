#!/usr/bin/env python3
"""One-frame smoke render used by CI to validate the isolated Blender image."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path


ROOT = Path("/opt/chat2api-video-renderer")


def run(command):
    subprocess.run(command, check=True, timeout=240)


def main():
    with tempfile.TemporaryDirectory(prefix="chat2api-video-smoke-") as temporary:
        root = Path(temporary)
        frames = root / "frames"
        frames.mkdir()
        scene = {
            "version": 1,
            "title": "Renderer smoke test",
            "summary": "A single cube under a studio light.",
            "environment": {"background": [0.01, 0.02, 0.04], "ground_color": [0.2, 0.2, 0.22], "ground": "plane", "star_count": 0},
            "objects": [{
                "id": "smoke_cube", "type": "cube",
                "position": [0, 0, 0.7], "scale": [1.2, 1.2, 1.2], "rotation": [0, 0, 0],
                "material": {"color": [0.25, 0.55, 0.85], "metallic": 0.2, "roughness": 0.4},
                "motion": [],
            }],
            "shots": [{
                "id": "smoke_shot", "start_frame": 1, "end_frame": 1,
                "camera": {"position": [4, -6, 3.4], "target": [0, 0, 0.7], "focal_length": 50},
            }],
            "lights": [{"type": "area", "position": [2, -4, 6], "color": [1, 1, 1], "energy": 900, "size": 4}],
            "audio": {"enabled": False, "mood": "ambient", "base_frequency": 55},
        }
        parameters = {
            "duration_seconds": 1, "aspect_ratio": "16:9", "resolution": "720p",
            "fps": 1, "style": "cinematic_realistic", "camera_motion": "static",
            "audio": False, "quality": "draft", "seed": 1,
        }
        scene_path = root / "scene.json"
        parameters_path = root / "parameters.json"
        scene_path.write_text(json.dumps(scene), encoding="utf-8")
        parameters_path.write_text(json.dumps(parameters), encoding="utf-8")
        reference_dir = root / "references"
        reference_dir.mkdir()
        run([
            "xvfb-run", "--auto-servernum", "blender", "--background", "--factory-startup",
            "--python-exit-code", "1", "--python", str(ROOT / "render_scene.py"),
            "--", "--scene-json", str(scene_path), "--parameters-json", str(parameters_path),
            "--reference-dir", str(reference_dir), "--output-dir", str(frames),
        ])
        frame = frames / "frame_0001.png"
        if not frame.is_file() or frame.stat().st_size < 1024:
            raise RuntimeError("Blender smoke render did not produce a valid PNG frame")
        output = root / "smoke.mp4"
        run([
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-framerate", "1", "-start_number", "1", "-i", str(frames / "frame_%04d.png"),
            "-frames:v", "1", "-t", "1", "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-movflags", "+faststart", str(output),
        ])
        probe = subprocess.run([
            "ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name,width,height",
            "-of", "json", str(output),
        ], check=True, capture_output=True, text=True, timeout=30)
        metadata = json.loads(probe.stdout)
        video = next((item for item in metadata.get("streams", []) if item.get("codec_type") == "video"), None)
        if not video or video.get("codec_name") != "h264" or (video.get("width"), video.get("height")) != (1280, 720):
            raise RuntimeError("FFmpeg smoke MP4 validation failed")
        print("Video renderer smoke passed: Blender PNG + H.264 MP4")


if __name__ == "__main__":
    main()
