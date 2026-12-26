"""Fresh unregistered slots must not inherit an unknown host profile."""

import json
import stat
import sys
import unittest
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired
from types import SimpleNamespace
from unittest.mock import patch

from scripts import linux_worker_device_controller as controller


ROOT = Path(__file__).resolve().parents[1]
HELPER_SOURCE = (ROOT / "scripts/linux_worker_device_controller_helper.sh").read_text(encoding="utf-8")
PRIMARY = {"worker_id": "wrk_controller", "worker_slot": 1}
SLOT = controller._slot_layout(2)
PROFILE = SLOT["profile"]


def run_locked_guard(mode="new", worker="wrk_test", rows=None, fault=None, slot=2):
    """Exercise the actual helper's locked Python proof without host access."""
    source = HELPER_SOURCE.split("<<'PROVISION_GUARD_PY'\n", 1)[1].split("\nPROVISION_GUARD_PY", 1)[0]
    layout = controller._slot_layout(slot)
    registry = Path("/var/lib/chat2api-worker/controller/workers.json")
    profile = Path(layout["profile"])
    unit = Path("/etc/systemd/system") / layout["chrome_unit"]
    wants = Path("/etc/systemd/system/multi-user.target.wants") / layout["chrome_unit"]
    display = str(layout["display"]).removeprefix(":")
    socket = Path("/tmp/.X11-unix") / ("X" + display)

    def lstat(path):
        if path == registry:
            if fault == "registry_unreadable":
                raise PermissionError()
            if fault == "registry_symlink":
                return SimpleNamespace(st_mode=stat.S_IFLNK)
            if rows is None:
                raise FileNotFoundError()
            return SimpleNamespace(st_mode=stat.S_IFREG)
        if path == profile:
            if fault == "profile_unknown":
                raise PermissionError()
            if fault == "profile":
                return SimpleNamespace(st_mode=stat.S_IFDIR)
        if (fault == "unit" and path == unit) or (fault == "wants" and path == wants) or (
                fault == "display" and path == socket):
            return SimpleNamespace(st_mode=stat.S_IFREG)
        raise FileNotFoundError(str(path))

    def read_text(path, **kwargs):
        assert path == registry
        if fault == "registry_lost":
            raise FileNotFoundError()
        return json.dumps({"workers": rows})

    probes = []

    def probe(args, **kwargs):
        probes.append(args)
        if args[0] == "systemctl":
            return CompletedProcess(args, 1 if fault == "unit_unknown" else 0,
                                    "LoadState=loaded\nActiveState=inactive\n" if fault == "loaded"
                                    else "LoadState=not-found\nActiveState=inactive\n", "")
        if args[0] == "ps":
            return CompletedProcess(args, 0, f"chrome --user-data-dir={layout['profile']}\n"
                                    if fault == "process" else "existing-sibling\n", "")
        if args[0] == "ss":
            if fault == "port_unknown":
                raise TimeoutExpired(args, 5)
            return CompletedProcess(args, 0, "LISTEN\n" if fault == "port" else "", "")
        raise AssertionError("unexpected probe")

    argv = ["-", mode, str(slot), worker, layout["profile"], display,
            str(layout["cdp"]), layout["chrome_unit"], layout["xvfb_unit"]]
    with patch.object(sys, "argv", argv), patch.object(Path, "lstat", lstat), \
            patch.object(Path, "read_text", read_text), patch("subprocess.run", probe):
        try:
            exec(compile(source, "locked-provision-guard", "exec"), {})
        except SystemExit as exc:
            return exc.code, probes
    return 0, probes


class FreshSlotProvisionTest(unittest.TestCase):
    def setUp(self):
        self.rows = [{"worker_id": "wrk_sibling", "worker_slot": 3, "device_name": "same-device"}]
        self.calls = []
        self.registered = []
        self.host_artifacts = []
        self.runtime_ready = False
        self.helper_result = self.receipt()
        self.patches = [
            patch.object(controller, "_registry_rows", lambda: list(self.rows)),
            patch.object(controller, "_removed_slot_artifacts", lambda slot: list(self.host_artifacts)),
            patch.object(controller, "_slot_runtime_ready", lambda slot: {"ready": self.runtime_ready}),
            patch.object(controller, "_run_helper", self.run_helper),
            patch.object(controller, "_register_child", self.register),
            patch.object(controller, "_load_remote_modules", lambda slot: None),
            patch.object(Path, "lstat", self.absent_path),
        ]
        for mock in self.patches:
            mock.start()
            self.addCleanup(mock.stop)

    @staticmethod
    def absent_path(path):
        raise FileNotFoundError(str(path))

    @staticmethod
    def receipt():
        return CompletedProcess([], 0, json.dumps({
            "ok": True, "slot": 2, "profile": PROFILE, "cdp_port": SLOT["cdp"],
        }), "")

    def run_helper(self, action, slot, **kwargs):
        self.calls.append((action, slot, kwargs))
        if isinstance(self.helper_result, Exception):
            raise self.helper_result
        return self.helper_result

    def register(self, worker_id, slot, name):
        self.registered.append((worker_id, slot))
        for row in self.rows:
            if row["worker_slot"] == slot or row["worker_id"] == worker_id:
                assert row["worker_id"] == worker_id and row["worker_slot"] == slot
                return
        self.rows.append({"worker_id": worker_id, "worker_slot": slot, "device_name": name})

    def execute(self, worker="wrk_test", slot=2, source=PRIMARY):
        return controller._execute({"worker_id": "wrk_controller"}, source, "provision_worker",
                                   {"worker_id": worker, "worker_slot": slot})

    def test_unregistered_host_artifacts_and_unknown_probes_fail_before_helper(self):
        for problem in ("profile_present", "chrome_unit_present", "unit_state_unverified",
                        "worker_process_present", "cdp_listener_present", "cdp_port_unverified"):
            with self.subTest(problem=problem):
                self.host_artifacts = [problem]
                result = self.execute()
                self.assertEqual(result["error"], "worker_unregistered_slot_artifacts_present")
                self.assertEqual(result["artifacts"], [problem])
        self.assertEqual(self.calls, [])
        self.assertEqual(self.registered, [])
        self.assertEqual(self.rows[0]["worker_id"], "wrk_sibling")

    def test_fresh_mapped_display_and_wants_artifacts_also_fail_closed(self):
        for path, reason in [
            (Path("/tmp/.X11-unix/X100"), "display_socket_present"),
            (Path("/tmp/.X100-lock"), "display_lock_present"),
            (Path("/etc/systemd/system/multi-user.target.wants") / SLOT["chrome_unit"], "chrome_unit_wants_present"),
        ]:
            with self.subTest(reason=reason), patch.object(Path, "lstat", lambda p:
                    SimpleNamespace(st_mode=stat.S_IFREG) if p == path else self.absent_path(p)):
                result = self.execute()
                self.assertEqual(result["error"], "worker_unregistered_slot_artifacts_present")
                self.assertIn(reason, result["artifacts"])
        self.assertEqual(self.calls, [])

    def test_exact_empty_slot_selects_locked_new_helper_and_preserves_sibling(self):
        result = self.execute()
        self.assertTrue(result["ok"])
        self.assertEqual(self.calls, [("provision-new", 2, {"timeout": 120, "extra_args": ("wrk_test",)})])
        self.assertEqual(self.registered, [("wrk_test", 2)])
        self.assertEqual([(r["worker_id"], r["worker_slot"]) for r in self.rows],
                         [("wrk_sibling", 3), ("wrk_test", 2)])

    def test_concurrent_artifact_after_controller_probe_refuses_locked_helper(self):
        # The controller sees an empty Slot. Simulate an artifact appearing
        # before the helper takes its lifecycle flock.
        code, _ = run_locked_guard(mode="new", rows=self.rows, fault="profile")
        self.assertEqual(code, 9)
        self.helper_result = CompletedProcess([], code, "", "slot_provision_guard:profile_present")
        result = self.execute()
        self.assertFalse(result["ok"])
        self.assertEqual(self.calls[0][0], "provision-new")
        self.assertEqual(self.registered, [])
        self.assertEqual(len(self.rows), 1)

    def test_new_runtime_after_helper_timeout_is_not_ownership_proof(self):
        self.runtime_ready = True
        self.helper_result = TimeoutExpired("fixture", 120)
        result = self.execute()
        self.assertEqual(result["error"], "worker_provision_timeout")
        self.assertEqual(self.registered, [])

    def test_missing_or_wrong_helper_receipt_does_not_register_new_identity(self):
        self.helper_result = CompletedProcess([], 0, '{"ok":true,"slot":3}', "")
        result = self.execute()
        self.assertEqual(result["error"], "worker_provision_receipt_unverified")
        self.assertEqual(self.registered, [])

    def test_registered_exact_identity_recovery_and_ready_reuse(self):
        self.rows.append({"worker_id": "wrk_test", "worker_slot": 2, "device_name": "same-device"})
        self.host_artifacts = ["profile_present"]
        self.assertTrue(self.execute()["ok"])
        self.assertEqual(self.calls[0], ("provision", 2, {"timeout": 120, "extra_args": ("wrk_test",)}))
        self.calls.clear()
        self.runtime_ready = True
        self.assertTrue(self.execute()["already_registered"])
        self.assertEqual(self.calls, [])

    def test_slot_one_and_existing_sibling_never_provisioned(self):
        self.assertEqual(self.execute(slot=1)["error"], "invalid_worker_identity")
        self.assertEqual(self.execute(slot=3)["error"], "worker_slot_already_owned")
        self.assertEqual(self.execute(worker="wrk_sibling")["error"], "worker_identity_slot_conflict")
        self.assertEqual(self.calls, [])

    def test_registry_changes_after_absence_probe_stop_before_helper(self):
        old = list(self.rows)
        conflict = {"worker_id": "wrk_other", "worker_slot": 2, "device_name": "same-device"}
        with patch.object(controller, "_registry_rows", side_effect=[old, old + [conflict]]):
            self.assertEqual(self.execute()["error"], "worker_slot_ownership_changed")
        self.assertEqual(self.calls, [])


class LockedProvisionProofTest(unittest.TestCase):
    def test_guard_is_under_the_same_lock_before_mutating_host(self):
        provision = HELPER_SOURCE.split("provision() {", 1)[1].split("\ninitialize() {", 1)[0]
        self.assertLess(provision.index("slot_lock"), provision.index('slot_provision_guard "$1"'))
        self.assertLess(provision.index('slot_provision_guard "$1"'), provision.index('install -d'))
        self.assertIn("provision-new) provision new ;;", HELPER_SOURCE)
        self.assertIn("provision) provision owned ;;", HELPER_SOURCE)

    def test_new_slot_independent_host_proof_and_unknown_failures(self):
        self.assertEqual(run_locked_guard()[0], 0)
        for fault in ("profile", "profile_unknown", "unit", "wants", "display",
                      "loaded", "unit_unknown", "process", "port", "port_unknown",
                      "registry_unreadable", "registry_symlink", "registry_lost"):
            with self.subTest(fault=fault):
                code, _ = run_locked_guard(rows=[], fault=fault)
                self.assertEqual(code, 9)

    def test_owned_slot_requires_exact_registry_identity_and_slot(self):
        rows = [{"worker_id": "wrk_test", "worker_slot": 2}, {"worker_id": "wrk_sibling", "worker_slot": 3}]
        code, probes = run_locked_guard(mode="owned", rows=rows, fault="profile")
        self.assertEqual(code, 0)
        self.assertEqual(probes, [])
        self.assertEqual(run_locked_guard(mode="owned", rows=rows, worker="wrk_other")[0], 9)
        self.assertEqual(run_locked_guard(mode="owned", rows=rows, slot=3)[0], 9)
        self.assertEqual(run_locked_guard(mode="new", rows=rows)[0], 9)
        self.assertEqual(run_locked_guard(mode="new", rows=[], slot=1)[0], 9)
        self.assertEqual(run_locked_guard(mode="new", rows=rows+[{"worker_id":"wrk_other","worker_slot":2}])[0], 9)
