from __future__ import annotations

import multiprocessing
import sys
import types
from pathlib import Path

# Load the focused auth module without importing app/__init__.py and the
# unrelated runtime patch graph. This keeps the Windows lock test lightweight
# while exercising the production AdminSessionStore implementation verbatim.
ROOT = Path(__file__).resolve().parents[1]
package = types.ModuleType("app")
package.__path__ = [str(ROOT / "app")]
sys.modules.setdefault("app", package)

from app.admin_auth import AdminSessionStore  # noqa: E402


def _create_session(storage_path: str, output) -> None:
    store = AdminSessionStore("owner", "strong-password", ttl_seconds=3600, storage_path=storage_path)
    output.put(store.create())


def test_windows_admin_session_lock_serializes_four_processes(tmp_path: Path) -> None:
    path = tmp_path / "admin_sessions.json"
    context = multiprocessing.get_context("spawn")
    output = context.Queue()
    processes = [
        context.Process(target=_create_session, args=(str(path), output))
        for _ in range(4)
    ]

    for process in processes:
        process.start()

    tokens = [output.get(timeout=30) for _ in processes]
    for process in processes:
        process.join(timeout=30)
        assert process.exitcode == 0

    verifier = AdminSessionStore("owner", "strong-password", ttl_seconds=3600, storage_path=path)
    assert len(set(tokens)) == 4
    assert all(verifier.authenticate(token) for token in tokens)
