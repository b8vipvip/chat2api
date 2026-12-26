from pathlib import Path
import subprocess


def test_model_task_admin_reads_are_singleflight_and_view_owned():
    root = Path(__file__).resolve().parents[1]
    subprocess.run(
        ["node", "tests/admin_model_task_read_lifecycle.mjs"],
        cwd=root, check=True, timeout=30,
    )
