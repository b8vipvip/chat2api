from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_window_observer_does_not_infer_removal_from_failed_inventory() -> None:
    result = subprocess.run(
        ["node", str(ROOT / "tests/window_observer_inventory_v90.mjs")],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Window observer inventory VM contract passed" in result.stdout
