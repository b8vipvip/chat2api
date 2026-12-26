from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_pool_runtime_promotions_refresh_independent_observer() -> None:
    result = subprocess.run(
        ["node", str(ROOT / "tests/pool_observer_runtime_reconciliation_v224.mjs")],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Pool observer runtime reconciliation VM contract passed" in result.stdout
