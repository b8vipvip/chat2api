"""Keep CI browser setup bounded and fail closed without changing shard coverage."""
from pathlib import Path
import os
import shutil
import subprocess

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/install_ci_playwright.sh"


def test_ci_exact_browser_cache_and_unconditional_engine_setup():
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    job = workflow["jobs"]["python-tests"]
    steps = job["steps"]
    names = {step["name"]: step for step in steps if "name" in step}
    restore = names["Restore exact Playwright browser archives"]
    save = names["Save exact verified Playwright browser archives"]
    deps = names["Install Chromium, Firefox and WebKit OS dependencies"]
    browsers = names["Install Chromium, Firefox and WebKit for browser E2E"]
    smoke = names["Verify all three installed browser engines launch"]
    version = names["Identify exact installed Playwright version"]
    assert 'version("playwright")' in version["run"]
    assert "GITHUB_OUTPUT" in version["run"]
    assert restore["with"]["key"] == save["with"]["key"]
    for dimension in ("ubuntu-24.04", "runner.os", "runner.arch", "steps.playwright-version.outputs.version"):
        assert dimension in restore["with"]["key"]
    assert restore["with"]["path"] == save["with"]["path"] == "~/.cache/ms-playwright"
    assert "restore-keys" not in restore["with"]
    assert "refs/heads/main" in save["if"] and "matrix.shard == 0" in save["if"]
    assert "steps.playwright-smoke.outcome == 'success'" in save["if"]
    assert smoke["id"] == "playwright-smoke"
    # The two optional cache actions alone can fail; every following setup
    # step is still mandatory and unconditional on cache outcome.
    assert restore["continue-on-error"] is True
    assert save["continue-on-error"] is True
    assert [step["name"] for step in steps if step.get("continue-on-error")] == [
        restore["name"], save["name"]]
    assert not job.get("continue-on-error")
    assert not workflow["jobs"]["ci-gate"].get("continue-on-error")
    assert all(not step.get("continue-on-error") for step in workflow["jobs"]["ci-gate"]["steps"])
    assert deps["run"] == "bash scripts/install_ci_playwright.sh deps"
    assert browsers["run"] == "bash scripts/install_ci_playwright.sh browsers"
    assert '("chromium", "firefox", "webkit")' in smoke["run"]
    assert "launch(headless=True" in smoke["run"]
    assert "page.title()" in smoke["run"]
    for step in (deps, browsers, smoke, names["Run assigned complete Python test shard"]):
        assert "if" not in step and not step.get("continue-on-error")
    assert steps.index(version) < steps.index(restore) < steps.index(deps) < steps.index(browsers) < steps.index(smoke) < steps.index(save)
    assert job["strategy"]["matrix"]["shard"] == list(range(8))
    assert workflow["jobs"]["ci-gate"]["needs"] == ["test", "python-test-plan", "python-tests"]
    assert "PYTHON_RESULT" in workflow["jobs"]["ci-gate"]["steps"][0]["env"]


@pytest.mark.skipif(shutil.which("bash") is None or os.name == "nt", reason="Linux CI bash")
@pytest.mark.parametrize("phase, limit, command", [
    ("deps", "3m", "install-deps"),
    ("browsers", "4m", "install"),
])
@pytest.mark.parametrize("failures, expected_exit, attempts", [(0, 0, 1), (1, 0, 2), (2, 124, 2)])
def test_browser_setup_retries_exact_command_and_exhaustion_fails(tmp_path, phase, limit, command, failures, expected_exit, attempts):
    # Stub only the timeout process boundary: no real apt/CDN requests.
    calls = tmp_path / "calls"
    timeout = tmp_path / "timeout"
    timeout.write_text(
        '#!/bin/bash\nprintf "%s\\n" "$*" >> "$CALLS"\n'
        'count=$(wc -l < "$CALLS")\n'
        'if (( count <= FAILURES )); then exit 124; fi\nexit 0\n',
        encoding="utf-8",
    )
    timeout.chmod(0o755)
    sleep = tmp_path / "sleep"
    sleep.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    sleep.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ.get('PATH', '')}",
           "CALLS": str(calls), "FAILURES": str(failures)}
    result = subprocess.run(["bash", str(SCRIPT), phase], cwd=ROOT, env=env, timeout=10, capture_output=True, text=True)
    assert result.returncode == expected_exit, result.stderr
    expected = f"--kill-after=15s {limit} python -m playwright {command} chromium firefox webkit"
    assert calls.read_text().splitlines() == [expected] * attempts
