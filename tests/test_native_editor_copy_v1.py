from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[1]


def test_native_editor_copy_uses_resolved_same_widget_source() -> None:
    result = subprocess.run(
        ["node", str(ROOT / "tests/native_editor_copy_v1.mjs")],
        cwd=ROOT, capture_output=True, text=True, check=False, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Exact native capture: trusted same-widget Copy" in result.stdout
