"""Bounded window-manager readiness before real desktop IPC."""
import importlib.util
from pathlib import Path
import subprocess
import unittest
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location(
    "desktop_ready", Path(__file__).resolve().parents[1] / "dot_compute" / "desktop.py")
desktop = importlib.util.module_from_spec(spec)
spec.loader.exec_module(desktop)


class ReadyTests(unittest.TestCase):
    def setUp(self):
        self.clock = 0.0
        self.xserver = Mock()
        self.xserver.poll.return_value = None
        self.wm = Mock()
        self.wm.poll.return_value = None
        self.gui = desktop.Desktop.__new__(desktop.Desktop)
        self.gui.children = [self.xserver, self.wm]

    def test_consecutive_stable_pixels_with_live_manager(self):
        a = b"a" * 64 + b"\n"
        b = b"b" * 64 + b"\n"
        calls = []
        def sample(argv, **kwargs):
            calls.append(self.clock)
            self.assertEqual(argv[-1], "--wm-ready-frame")
            self.assertLessEqual(kwargs["timeout"], 1.5)
            self.assertGreater(kwargs["timeout"], 0)
            return a if len(calls) == 1 else b
        with patch.object(desktop.time, "monotonic", side_effect=lambda: self.clock), \
                patch.object(desktop.time, "sleep", side_effect=self.advance), \
                patch.object(desktop.subprocess, "check_output", side_effect=sample):
            self.gui.wait_window_manager_ready(self.wm)
        self.assertGreaterEqual(calls[-1] - calls[1], .5)

    def advance(self, delay):
        self.clock += delay

    def test_invalid_or_timeout_samples_reset_and_fail_closed(self):
        a = b"a" * 64 + b"\n"
        calls = []
        def sample(argv, **kwargs):
            calls.append((self.clock, kwargs["timeout"]))
            self.assertLessEqual(kwargs["timeout"], 5 - self.clock)
            if len(calls) % 3 == 0:
                raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
            return a if len(calls) % 3 == 1 else b"invalid"
        with patch.object(desktop.time, "monotonic", side_effect=lambda: self.clock), \
                patch.object(desktop.time, "sleep", side_effect=self.advance), \
                patch.object(desktop.subprocess, "check_output", side_effect=sample):
            with self.assertRaisesRegex(RuntimeError, "not ready"):
                self.gui.wait_window_manager_ready(self.wm)
        self.assertEqual(self.clock, 5.0)
        self.assertGreater(len(calls), 3)

    def test_exit_between_sample_and_success_is_refused(self):
        self.wm.poll.side_effect = [None, 1]
        with patch.object(desktop.time, "monotonic", side_effect=lambda: self.clock), \
                patch.object(desktop.subprocess, "check_output", return_value=b"a"*64+b"\n"):
            with self.assertRaisesRegex(RuntimeError, "exited"):
                self.gui.wait_window_manager_ready(self.wm)

    def test_deadline_expired_during_successful_sample_is_refused(self):
        def sample(argv, **kwargs):
            self.clock = 5.0
            return b"a"*64+b"\n"
        with patch.object(desktop.time, "monotonic", side_effect=lambda: self.clock), \
                patch.object(desktop.subprocess, "check_output", side_effect=sample):
            with self.assertRaisesRegex(RuntimeError, "not ready"):
                self.gui.wait_window_manager_ready(self.wm)

    def test_startup_failure_invokes_owned_cleanup(self):
        with patch.object(desktop.Path, "mkdir"), patch.object(desktop.os, "open", return_value=123), \
                patch.object(desktop.os, "close"), patch.dict(desktop.os.environ, {"DOT_DESKTOP_ROOTFS_REQUIRED":"0"}), \
                patch.object(desktop.Desktop, "spawn", side_effect=[self.xserver, self.wm]), \
                patch.object(desktop, "run", return_value=b"800 450"), \
                patch.object(desktop.Desktop, "wait_window_manager_ready", side_effect=RuntimeError("not ready")), \
                patch.object(desktop.Desktop, "close") as cleanup:
            with self.assertRaisesRegex(RuntimeError, "not ready"):
                desktop.Desktop()
            cleanup.assert_called_once()


if __name__ == "__main__":
    unittest.main()
