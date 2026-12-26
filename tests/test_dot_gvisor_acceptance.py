"""Linux acceptance harness: real Bash/GNU timeout, an isolated fake Docker CLI."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/dot_gvisor_acceptance.sh"
IMAGE_KEYS = (
    "DOT_CODE_IMAGE",
    "DOT_BROWSER_IMAGE",
    "DOT_BROWSER_SESSION_IMAGE",
    "DOT_DESKTOP_SESSION_IMAGE",
)
LABEL = "chat2api.dot.acceptance-probe"
CONTAINER_ID = "e" * 64

FAKE_DOCKER = r"""#!/usr/bin/env python3
import json
import os
import sys
import time
from pathlib import Path

args = sys.argv[1:]
with open(os.environ["DOCKER_CALLS"], "a", encoding="utf-8") as stream:
    stream.write(json.dumps(args) + "\n")
mode = os.environ["DOCKER_TEST_MODE"]
state = Path(os.environ["DOCKER_TEST_STATE"])
if args[0] == "info":
    if mode == "info-hangs":
        time.sleep(30)
    print(json.dumps({"runc": {}} if mode == "no-runsc" else {"runsc": {}}))
elif args[0] == "run":
    if mode == "ok":
        sys.exit(0)
    state.write_text(json.dumps({
        "name": args[args.index("--name") + 1],
        "label": args[args.index("--label") + 1].split("=", 1)[1],
    }), encoding="utf-8")
    if mode in {"run-hangs", "foreign-label"}:
        time.sleep(30)
    sys.exit(42)
elif args[0] == "inspect":
    if mode == "inspect-fails":
        sys.exit(1)
    saved = json.loads(state.read_text(encoding="utf-8"))
    assert args[-1] == saved["name"], args
    label = "other-task" if mode == "foreign-label" else saved["label"]
    print(("e" * 64) + " " + label)
elif args[0] == "rm":
    assert args == ["rm", "-f", "e" * 64], args
    if mode == "rm-fails":
        sys.exit(1)
    state.unlink()
else:
    sys.exit(97)
"""


@unittest.skipUnless(shutil.which("bash") and shutil.which("timeout"),
                     "requires Linux Bash and GNU timeout")
class DotGvisorAcceptanceTests(unittest.TestCase):
    def run_harness(self, mode, **updates):
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            docker = directory / "docker"
            docker.write_text(FAKE_DOCKER, encoding="utf-8")
            docker.chmod(0o700)
            calls_path = directory / "calls.jsonl"
            state = directory / "state.json"
            env = os.environ.copy()
            env.update({
                key: "dot-" + str(index) + "@sha256:" + str(index) * 64
                for index, key in enumerate(IMAGE_KEYS, 1)
            })
            env.update({
                "PATH": str(directory) + os.pathsep + env["PATH"],
                "DOT_GVISOR_PROBE_TIMEOUT_SECONDS": "1",
                "DOCKER_TEST_MODE": mode,
                "DOCKER_CALLS": str(calls_path),
                "DOCKER_TEST_STATE": str(state),
            })
            env.update(updates)
            completed = subprocess.run(
                ["bash", str(SCRIPT)],
                env=env, capture_output=True, text=True, timeout=12,
            )
            calls = ([json.loads(line) for line in calls_path.read_text(
                encoding="utf-8").splitlines()] if calls_path.exists() else [])
            return completed, calls, state.exists()

    def test_success_preserves_all_four_isolation_probes_and_unique_labels(self):
        result, calls, exists = self.run_harness("ok")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("PASS: all configured Dot images", result.stdout)
        self.assertEqual([a[0] for a in calls], ["info", "run", "run", "run", "run"])
        names = set()
        for index, args in enumerate(calls[1:], 1):
            name = args[args.index("--name") + 1]
            token = args[args.index("--label") + 1]
            self.assertEqual(token, LABEL + "=" + name.removeprefix(
                "chat2api-dot-acceptance-"))
            self.assertRegex(name, r"^chat2api-dot-acceptance-[0-9a-f]{32}$")
            names.add(name)
            self.assertIn("--rm", args)
            self.assertIn("--pull=never", args)
            self.assertIn("--runtime=runsc", args)
            self.assertIn("--network=none", args)
            self.assertIn("--cap-drop=ALL", args)
            self.assertIn("--security-opt=no-new-privileges", args)
            self.assertIn("--user=65532:65532", args)
            self.assertEqual("--read-only" in args, index <= 3)
            self.assertIn("dot-" + str(index) + "@sha256:" + str(index) * 64, args)
        self.assertEqual(len(names), 4)
        self.assertFalse(exists)

    def test_all_digests_validated_before_any_docker_operation(self):
        result, calls, _ = self.run_harness(
            "ok", DOT_DESKTOP_SESSION_IMAGE="dot-desktop:latest",
        )
        self.assertEqual(result.returncode, 2)
        self.assertEqual(calls, [])
        self.assertNotIn("PASS: all", result.stdout)

    def test_no_runsc_is_failure_and_does_not_run_any_probe(self):
        result, calls, _ = self.run_harness("no-runsc")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual([a[0] for a in calls], ["info"])
        self.assertIn("does not advertise", result.stderr)

    def test_daemon_info_hang_has_real_timeout(self):
        result, calls, _ = self.run_harness("info-hangs")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual([a[0] for a in calls], ["info"])
        self.assertNotIn("PASS: all", result.stdout)

    def test_hung_run_stops_and_removes_only_verified_container_id(self):
        result, calls, exists = self.run_harness("run-hangs")
        self.assertEqual(result.returncode, 124, result.stderr)
        self.assertEqual([a[0] for a in calls], ["info", "run", "inspect", "rm"])
        self.assertEqual(calls[-1], ["rm", "-f", CONTAINER_ID])
        self.assertFalse(exists)
        self.assertIn("Cleaned up failed acceptance probe", result.stderr)
        self.assertNotIn("PASS: all", result.stdout)

    def test_nonzero_run_preserves_failure_even_after_owned_cleanup(self):
        result, calls, exists = self.run_harness("run-fails")
        self.assertEqual(result.returncode, 42)
        self.assertEqual(calls[-1], ["rm", "-f", CONTAINER_ID])
        self.assertFalse(exists)
        self.assertNotIn("PASS: all", result.stdout)

    def test_timeout_never_deletes_foreign_or_unverified_identity(self):
        for mode in ("foreign-label", "inspect-fails"):
            with self.subTest(mode=mode):
                result, calls, exists = self.run_harness(mode)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual([a[0] for a in calls], ["info", "run", "inspect"])
                self.assertTrue(exists)
                self.assertIn("WARNING:", result.stderr)
                self.assertNotIn("PASS: all", result.stdout)

    def test_cleanup_failure_not_reported_as_success(self):
        result, calls, exists = self.run_harness("rm-fails")
        self.assertEqual(result.returncode, 42)
        self.assertEqual(calls[-1], ["rm", "-f", CONTAINER_ID])
        self.assertTrue(exists)
        self.assertIn("could not remove failed acceptance probe", result.stderr)
        self.assertNotIn("PASS: all", result.stdout)

    def test_invalid_timeout_rejected_before_docker(self):
        for invalid in ("0", "01", "301", "1;true"):
            with self.subTest(value=invalid):
                result, calls, _ = self.run_harness(
                    "ok", DOT_GVISOR_PROBE_TIMEOUT_SECONDS=invalid,
                )
                self.assertEqual(result.returncode, 2)
                self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
