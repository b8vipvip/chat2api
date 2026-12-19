"""Run the Worker Markdown serializer regression in the repository CI."""
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def test_worker_markup_preserves_multiline_code_indentation():
    result = subprocess.run(
        ["node", "--test", "tests/rich_code_math_v201.mjs", "tests/rich_response_code_editor_v296.mjs"],
        cwd=ROOT, capture_output=True, text=True, timeout=25,
    )
    assert result.returncode == 0, result.stdout + "\n" + result.stderr
