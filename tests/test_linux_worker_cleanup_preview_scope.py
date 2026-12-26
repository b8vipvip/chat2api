"""Cleanup preview receipt describes policy, not a total deletion budget."""
import ast
import asyncio
import json
from pathlib import Path
import secrets
import subprocess
import tempfile
import time
from types import SimpleNamespace
from typing import Any
import unittest

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "scripts/linux_worker_device_controller_helper.sh"
SERVER = ROOT / "app/linux_worker_device_authority_v124_patch.py"
UI = ROOT / "app/admin_linux_device_authority_v124.js"


def helper_preview():
    # Execute actual helper function, with only path substitution into empty
    # private directories; never invoke systemd, apt or journal maintenance.
    source = HELPER.read_text().split("\ncleanup_device() {", 1)[1].split("\n}", 1)[0]
    with tempfile.TemporaryDirectory() as root:
        base = Path(root)
        for i, path in enumerate(("/var/cache/apt/archives", "/var/tmp", "/tmp")):
            private = base / str(i)
            private.mkdir()
            private.chmod(0o1777)
            source = source.replace(f'"{path}"', json.dumps(str(private)))
        (base / "0" / "example.deb").write_bytes(b"pkg")
        source = source.replace(".st_uid != 0", ".st_uid != os.getuid()")
        source = source.replace("exec systemd-run", "return 99 #").replace("timeout 70 apt-get clean", "exit 99").replace("timeout 45 journalctl --vacuum-time=14d", "exit 99")
        # Stub operations that would modify the host even if the preview
        # unexpectedly fell through: no real system maintenance.
        prefix = """
set -euo pipefail
SLOT=1
ACTION=preview-cleanup
systemd-run() { exit 99; }
apt-get() { exit 99; }
journalctl() { exit 99; }
df() { printf 'header\\nroot 1 1 100 1 /\\n'; }
cleanup_device() {
"""
        result = subprocess.check_output(["bash", "-c", prefix + source + "\n}\ncleanup_device"], text=True, timeout=25)
    return json.loads(result)


class HTTPError(Exception):
    def __init__(self, status_code, detail):
        super().__init__(detail)
        self.status_code = status_code


def route_fixture(receipt):
    """Use actual route body and validator with a fake transport, no host."""
    tree = ast.parse(SERVER.read_text())
    names = {"run_device_cleanup", "_cleanup_preview_scope_v1"}
    nodes = [node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names]
    app = SimpleNamespace(state=SimpleNamespace(worker_sockets={"controller": object()}))
    calls = []
    device = {"device_id": "device", "controller_id": "controller"}
    worker = {"worker_id": "controller", "metadata": {"device_id_v124": "device", "worker_slot": 1}}
    async def send(controller, name, args, **kwargs):
        calls.append(name)
        return {"result": receipt if name == "preview_device_cleanup" else
                {"ok": True, "scope_version": 1, "freed_bytes": 0}}
    app.state.send_linux_worker_command = send
    async def body(request):
        return request
    env = {"Any": Any, "Request": dict, "HTTPException": HTTPError, "app": app,
           "admin": lambda request: None, "device_body": body,
           "device_worker_locks": {}, "cleanup_previews": {},
           "_device_rows": lambda app: [device], "_recent": lambda row: True,
           "workers": SimpleNamespace(list_public=lambda: [worker]),
           "asyncio": asyncio, "secrets": secrets, "time": time,
           "logger": SimpleNamespace(info=lambda *args: None)}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(SERVER), "exec"), env)
    return app, calls, env["run_device_cleanup"]


class CleanupScopeTests(unittest.TestCase):
    def test_actual_helper_reports_partial_categories(self):
        receipt = helper_preview()
        self.assertEqual(receipt["scope_version"], 1)
        self.assertGreater(receipt["apt_cache_estimated_bytes"], 0)
        self.assertEqual(receipt["temp_estimated_bytes"], 0)
        self.assertEqual(receipt["estimated_bytes"], receipt["apt_cache_estimated_bytes"])
        self.assertIs(receipt["apt_cache_estimate_complete"], False)
        self.assertIsNone(receipt["journal_estimated_bytes"])
        self.assertEqual(receipt["journal_retention_days"], 14)

    def test_legacy_or_ambiguous_preview_cannot_issue_confirmation(self):
        cases = [
            {"ok": True, "preview": True, "estimated_bytes": 0},
            dict(helper_preview(), estimated_bytes=0),
            dict(helper_preview(), journal_retention_days=7),
            dict(helper_preview(), apt_cache_estimate_complete=True),
            dict(helper_preview(), scope_version=True),
        ]
        for receipt in cases:
            with self.subTest(receipt=receipt):
                _, calls, route = route_fixture(receipt)
                with self.assertRaises(HTTPError) as err:
                    asyncio.run(route("device", {}, preview=True))
                self.assertEqual(err.exception.status_code, 502)
                self.assertEqual(calls, ["preview_device_cleanup"])

    def test_confirmation_one_time_and_same_controller_connection(self):
        async def verify():
            app, calls, route = route_fixture(helper_preview())
            first = await route("device", {}, preview=True)
            app.state.worker_sockets["controller"] = object()
            with self.assertRaises(HTTPError) as err:
                await route("device", {"confirmation": first["confirmation"]}, preview=False)
            self.assertEqual(err.exception.status_code, 409)
            self.assertEqual(calls, ["preview_device_cleanup"])
            second = await route("device", {}, preview=True)
            result = await route("device", {"confirmation": second["confirmation"]}, preview=False)
            self.assertTrue(result["ok"])
            with self.assertRaises(HTTPError):
                await route("device", {"confirmation": second["confirmation"]}, preview=False)
            self.assertEqual(calls, ["preview_device_cleanup", "preview_device_cleanup", "cleanup_device"])
        asyncio.run(verify())

    def test_ui_discloses_partial_estimate_and_rejects_legacy(self):
        source = UI.read_text().split("const {preview,confirmation}=await api(", 1)[1]
        source = source.split("\n", 1)[1].split("if(!confirm(message))", 1)[0]
        run = "function render(preview,confirmation){const device={device_name:'test'},deviceId='device',active=[];"+source+"return message;}\n"
        run += "try {render({preview:true,estimated_bytes:0},'test'); throw new Error('legacy accepted');} catch(e) {if(e.message==='legacy accepted') throw e;}\n"
        run += "console.log(render("+json.dumps(helper_preview())+",'test'));"
        result = subprocess.check_output(["node", "-e", run], text=True, timeout=10)
        self.assertIn("实际 APT 清理可能包含未扫描的缓存", result)
        self.assertIn("日志空间未知", result)
        self.assertIn("不是总释放空间或删除上限", result)


if __name__ == "__main__":
    unittest.main()
