"""CI lane admission, integrity pins and production-isolation contracts."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "dot_gvisor_hosted.sh"
WORKFLOW = ROOT / ".github" / "workflows" / "dot-gvisor-hosted.yml"


@unittest.skipUnless(os.name == "posix", "Bash workflow runs only on Linux")
class DotGvisorHostedTests(unittest.TestCase):
    def run_denied(self, updates, expected, touched=False):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            calls = path / "calls"
            docker = path / "docker"
            docker.write_text(
                '#!/bin/sh\nprintf "%s\\n" "$*" >> "$CALLS"\n'
                'test "$1" = context || exit 3\n'
                'printf "%s\\n" tcp://remote.invalid:2375\n',
                encoding="utf-8",
            )
            docker.chmod(0o700)
            # Any attempt to download or use sudo on denied lane is a failure.
            for tool in ("curl", "sudo"):
                fake = path / tool
                fake.write_text(
                    '#!/bin/sh\nprintf "unexpected\\n" >> "$CALLS"\nexit 3\n',
                    encoding="utf-8",
                )
                fake.chmod(0o700)
            env = os.environ.copy()
            for key in (
                "GITHUB_ACTIONS", "RUNNER_ENVIRONMENT", "RUNNER_OS", "RUNNER_ARCH",
                "DOCKER_HOST", "DOCKER_CONTEXT",
            ):
                env.pop(key, None)
            env.update({
                "PATH": str(path) + os.pathsep + env["PATH"],
                "CALLS": str(calls),
            })
            env.update(updates)
            result = subprocess.run(
                ["bash", str(SCRIPT)], env=env, capture_output=True,
                text=True, timeout=5,
            )
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn(expected, result.stderr)
            if touched:
                self.assertEqual(calls.read_text().splitlines(),
                                 ["context inspect --format {{.Endpoints.docker.Host}}"])
            else:
                self.assertFalse(calls.exists(), "denied lane touched Docker/download/sudo")

    def test_local_and_self_hosted_rejected_before_any_mutation(self):
        for env in ({}, {
            "GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "self-hosted",
            "RUNNER_OS": "Linux", "RUNNER_ARCH": "X64",
        }):
            self.run_denied(env, "GitHub-hosted Linux x64")

    def test_remote_docker_env_rejected_before_any_mutation(self):
        hosted = {
            "GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted",
            "RUNNER_OS": "Linux", "RUNNER_ARCH": "X64",
        }
        self.run_denied({**hosted, "DOCKER_HOST": "tcp://remote.invalid"},
                        "local Docker daemon")
        self.run_denied({**hosted, "DOCKER_CONTEXT": "remote"},
                        "local Docker daemon")
        self.run_denied(hosted, "local Docker daemon", touched=True)

    def test_integrity_and_candidate_runtime_contract(self):
        src = SCRIPT.read_text(encoding="utf-8")
        self.assertRegex(src, r"runtime_sha='[0-9a-f]{64}'")
        self.assertRegex(src, r"python_image='python@sha256:[0-9a-f]{64}'")
        self.assertRegex(src, r"registry_image='registry@sha256:[0-9a-f]{64}'")
        self.assertLess(src.index("sha256sum --check --strict"), src.index("tar -xjf"))
        self.assertLess(src.index("tar -xjf"), src.index("sudo mkdir"))
        self.assertLess(src.index("parent.resolve(strict=True)"), src.index("sudo mkdir"))
        self.assertIn("verify_executable(sys.argv[1], check_version=True)", src)
        self.assertIn("/usr/libexec/chat2api-hosted-gvisor", src)
        self.assertIn("installed_sha", src)
        self.assertIn("shopt -s inherit_errexit", src)
        self.assertIn("os.path.realpath(runtime.get", src)
        self.assertIn('docker pull --platform linux/amd64 "$pinned"', src)
        self.assertIn('== "$original_id"', src)
        self.assertIn('127.0.0.1::5000', src)
        self.assertEqual(src.count("--runtime=runc"), 1)  # local registry infra only
        self.assertIn('bash scripts/dot_gvisor_acceptance.sh', src)
        self.assertLess(src.index("bash scripts/dot_gvisor_acceptance.sh"),
                        src.index("Hosted candidate isolation passed"))
        self.assertIn("NOT production compute-host acceptance", src)

    def test_workflow_is_opt_in_and_has_no_deploy_permissions(self):
        src = WORKFLOW.read_text(encoding="utf-8")
        for expected in ("workflow_dispatch:", "pull_request:", "paths:",
                         "github.event.pull_request.head.repo.full_name == github.repository",
                         "runs-on: ubuntu-24.04", "timeout-minutes: 20",
                         "contents: read", "persist-credentials: false"):
            self.assertIn(expected, src)
        for forbidden in ("pull_request_target:", "schedule:", "  push:",
                          "self-hosted", "${{ secrets.", "packages: write"):
            self.assertNotIn(forbidden, src)
        self.assertRegex(src, r"actions/checkout@[0-9a-f]{40}")

    def test_gui_control_uses_verified_old_font_dockerfile_and_candidate(self):
        src = SCRIPT.read_text(encoding="utf-8")
        self.assertIn("sed 's/ xfonts-base / /'", src)
        self.assertIn("a578ecb9269741ff681ff4eb9b2f5143027109a1", src)
        self.assertIn('git hash-object "$old_font_dockerfile"', src)
        self.assertIn("DOT_HOSTED_OLD_FONT_DESKTOP_IMAGE", src)
        self.assertLess(src.index("bash scripts/dot_gvisor_acceptance.sh"),
                        src.index("DOT_HOSTED_OLD_FONT_DESKTOP_IMAGE=$(build_candidate"))
        dockerfile = (ROOT / "dot_compute" / "Dockerfile.desktop").read_text(encoding="utf-8")
        self.assertEqual(dockerfile.count(" xfonts-base "), 1)
        harness = (ROOT / "scripts" / "dot_gvisor_hosted_gui.py").read_text(encoding="utf-8")
        self.assertIn("Actual controlled trial result:", harness)
        self.assertIn("Unexpected X11 8x13 availability", harness)
        self.assertIn("Candidate lacks required X11 8x13 bitmap font", harness)
        self.assertIn('active["map_state"]==2', harness)
        self.assertIn("active_window", harness)
        self.assertIn("XGetClassHint", harness)
        self.assertIn("XTranslateCoordinates", harness)
        self.assertIn("font_causal_claim", harness)
        self.assertIn("Candidate production readiness trial failed", harness)
        self.assertIn("wait_window_manager_ready=lambda self,wm:None", harness)
        self.assertIn("without_readiness=False", harness)
        self.assertIn("Production start returned without WM identity", harness)


if __name__ == "__main__":
    unittest.main()
