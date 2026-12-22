from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Keep the lightweight package shim inside child interpreters, never pytest.
_CHILD = """
import sys
import types
from pathlib import Path
package = types.ModuleType("app")
package.__path__ = [str(Path(sys.argv[1]) / "app")]
sys.modules["app"] = package
from app.admin_auth import AdminSessionStore
store = AdminSessionStore("owner", "strong-password", ttl_seconds=3600,
                          storage_path=sys.argv[2])
if sys.argv[3] == "create":
    print(store.create())
else:
    assert all(store.authenticate(token) for token in sys.argv[4:])
"""


def test_windows_admin_session_lock_serializes_four_processes(tmp_path: Path) -> None:
    path = tmp_path / "admin_sessions.json"
    command = [sys.executable, "-c", _CHILD, str(ROOT), str(path)]
    original_app = sys.modules.get("app")
    processes = []
    try:
        for _ in range(4):
            processes.append(subprocess.Popen(
                command + ["create"], stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True,
            ))
        tokens = []
        for process in processes:
            stdout, stderr = process.communicate(timeout=30)
            assert process.returncode == 0, stderr
            tokens.append(stdout.strip())
        assert all(tokens)
        assert len(set(tokens)) == 4
        subprocess.run(command + ["verify", *tokens], check=True, timeout=30)
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
            process.communicate()
    assert sys.modules.get("app") is original_app
