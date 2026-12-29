"""Keep CI browser setup bounded and fail closed without changing shard coverage."""
from pathlib import Path
import os
import shutil
import subprocess
import sys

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
    assert job["timeout-minutes"] == 30
    assert job["strategy"]["matrix"]["shard"] == list(range(8))
    assert workflow["jobs"]["ci-gate"]["needs"] == ["test", "python-test-plan", "python-tests"]
    assert "PYTHON_RESULT" in workflow["jobs"]["ci-gate"]["steps"][0]["env"]


@pytest.mark.skipif(shutil.which("bash") is None or os.name == "nt", reason="Linux CI bash")
@pytest.mark.parametrize("phase, limit, command", [
    ("deps", "5m", "install-deps"),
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
    sudo_calls = tmp_path / "sudo-calls"
    sudo = tmp_path / "sudo"
    sudo.write_text('#!/bin/bash\nset -e\nprintf "%s\\n" "$*" >> "$SUDO_CALLS"\n[[ "$1" == "-n" && "$2" == "--" ]]\nshift 2\nexec "$@"\n', encoding="utf-8")
    sudo.chmod(0o755)
    sleep = tmp_path / "sleep"
    sleep.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    sleep.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ.get('PATH', '')}",
           "CALLS": str(calls), "FAILURES": str(failures), "SUDO_CALLS": str(sudo_calls)}
    result = subprocess.run(["bash", str(SCRIPT), phase], cwd=ROOT, env=env, timeout=10, capture_output=True, text=True)
    assert result.returncode == expected_exit, result.stderr
    if phase == "deps":
        expected = f"--kill-after=15s {limit} {shutil.which('python')} -I {SCRIPT.parent / 'ci_playwright_deps_guard.py'}"
        if os.geteuid() != 0:
            assert sudo_calls.read_text().splitlines() == [f"-n -- {timeout} {expected}"] * attempts
        else:
            assert not sudo_calls.exists()
    else:
        expected = f"--kill-after=15s {limit} python -m playwright {command} chromium firefox webkit"
        assert not sudo_calls.exists()
    assert calls.read_text().splitlines() == [expected] * attempts


def load_deps_guard():
    import importlib.util
    spec = importlib.util.spec_from_file_location("ci_playwright_deps_guard", SCRIPT.parent / "ci_playwright_deps_guard.py")
    guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    return guard


HOLDER = """
import fcntl, sys
with open(sys.argv[1], 'r+') as file:
    fcntl.lockf(file, fcntl.LOCK_EX)
    print('LOCKED', flush=True)
    sys.stdin.read()
"""


@pytest.mark.skipif(os.name != "posix", reason="APT uses Linux POSIX record locks")
def test_real_fcntl_lock_wait_refuses_busy_owner_then_accepts_release(tmp_path):
    guard = load_deps_guard()
    lock = tmp_path / "lock-frontend"
    lock.write_text("untouched")
    missing = tmp_path / "absent-lock"
    owner = subprocess.Popen([sys.executable, "-c", HOLDER, str(lock)],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                             start_new_session=True)
    try:
        assert owner.stdout.readline().strip() == "LOCKED"
        assert guard.wait_for_locks([missing, lock], max_wait=0) is False
        assert owner.poll() is None

        def release(_delay):
            owner.stdin.close()
            owner.wait(timeout=5)

        assert guard.wait_for_locks([lock, missing], max_wait=5, poll=0.1, sleep=release) is True
        assert lock.read_text() == "untouched"
        assert not missing.exists()
    finally:
        if owner.poll() is None:
            owner.stdin.close()
            owner.wait(timeout=5)
        owner.stdout.close()


@pytest.mark.skipif(os.name != "posix" or not shutil.which("timeout"),
                    reason="requires Linux GNU timeout and POSIX record locks")
def test_root_equivalent_timeout_releases_own_child_lock_and_leaves_unrelated_owner(tmp_path):
    guard = load_deps_guard()
    related = tmp_path / "related-lock"
    unrelated = tmp_path / "unrelated-lock"
    related.write_text("one")
    unrelated.write_text("two")
    unrelated_owner = subprocess.Popen([sys.executable, "-c", HOLDER, str(unrelated)],
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      text=True, start_new_session=True)
    try:
        assert unrelated_owner.stdout.readline().strip() == "LOCKED"
        # A normal child of the timed process, like apt launched by already
        # root Playwright, remains in the same GNU timeout process group.
        parent = """
import subprocess, sys
child = subprocess.Popen([sys.executable, '-c', sys.argv[1], sys.argv[2]],
                         stdin=subprocess.PIPE)
child.wait()
"""
        result = subprocess.run(
            ["timeout", "--kill-after=1s", "1s", sys.executable, "-c", parent, HOLDER, str(related)],
            capture_output=True, text=True, timeout=6)
        assert result.returncode == 124, result.stderr
        assert "LOCKED" in result.stdout
        assert guard.wait_for_locks([related], max_wait=2, poll=0.05)
        assert not guard.locks_available([unrelated])
        assert unrelated_owner.poll() is None
        assert related.read_text() == "one" and unrelated.read_text() == "two"
    finally:
        unrelated_owner.stdin.close()
        unrelated_owner.wait(timeout=5)
        unrelated_owner.stdout.close()


@pytest.mark.skipif(os.name != "posix", reason="Linux root dependency guard")
def test_root_guard_never_executes_apt_while_busy_and_execs_exact_engines(monkeypatch):
    guard = load_deps_guard()
    original_apt_environment = guard.ci_apt_environment
    monkeypatch.setattr(guard.os, "geteuid", lambda: 0)
    monkeypatch.setattr(guard, "wait_for_locks", lambda: False)
    monkeypatch.setattr(guard.os, "execve", lambda *_: pytest.fail("must not execute while apt locks are held"))
    monkeypatch.setattr(guard, "ci_apt_environment", lambda: pytest.fail("must not configure apt while locks are held"))
    assert guard.main() == 75
    monkeypatch.setattr(guard, "wait_for_locks", lambda: True)
    monkeypatch.setattr(guard, "ci_apt_environment", original_apt_environment)
    monkeypatch.delenv("APT_CONFIG", raising=False)

    class ExecCalled(Exception):
        pass

    configs = []

    def execve(path, argv, env):
        assert path == sys.executable
        assert argv == [sys.executable, "-I", "-m", "playwright", "install-deps",
                        "chromium", "firefox", "webkit"]
        config = Path(env["APT_CONFIG"])
        assert config.read_text() == 'Acquire::Languages "none";\n'
        assert config.stat().st_mode & 0o777 == 0o600
        configs.append(config)
        raise ExecCalled

    monkeypatch.setattr(guard.os, "execve", execve)
    with pytest.raises(ExecCalled):
        guard.main()
    assert len(configs) == 1 and not configs[0].exists()


@pytest.mark.skipif(shutil.which("bash") is None or os.name == "nt", reason="Linux CI bash")
def test_progressing_four_minute_dependency_install_has_bounded_headroom(tmp_path):
    # Model the observed hosted-runner failure at the timeout boundary,
    # without waiting minutes or running apt on the developer's machine.
    timeout = tmp_path / "timeout"
    timeout.write_text(
        '#!/bin/bash\n[[ "$1" == "--kill-after=15s" ]] || exit 99\n'
        '[[ "$2" =~ ^[0-9]+m$ ]] || exit 99\n'
        'minutes=${2%m}\n'
        '(( minutes >= 4 && minutes <= 5 )) || exit 124\n'
        'exit 0\n', encoding="utf-8")
    timeout.chmod(0o755)
    sudo = tmp_path / "sudo"
    sudo.write_text('#!/bin/bash\n[[ "$1" == "-n" && "$2" == "--" ]] || exit 99\nshift 2\nexec "$@"\n', encoding="utf-8")
    sudo.chmod(0o755)
    sleep = tmp_path / "sleep"
    sleep.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    sleep.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ.get('PATH', '')}"}
    result = subprocess.run(["bash", str(SCRIPT), "deps"], cwd=ROOT, env=env,
                            timeout=10, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "setup attempt 1/2 (limit 5m)" in result.stdout
    assert "setup attempt 2/2" not in result.stdout


@pytest.mark.skipif(os.name != "posix", reason="Linux CI apt config")
def test_ci_apt_environment_preserves_explicit_config(monkeypatch, tmp_path):
    guard = load_deps_guard()
    caller = tmp_path / "caller.conf"
    caller.write_text('Acquire::Languages "en";\n')
    monkeypatch.setenv("APT_CONFIG", str(caller))
    env, generated = guard.ci_apt_environment()
    assert env["APT_CONFIG"] == str(caller)
    assert generated is None
    assert caller.read_text() == 'Acquire::Languages "en";\n'


@pytest.mark.skipif(os.name != "posix" or not shutil.which("apt-config"),
                    reason="APT local configuration inspection")
def test_ci_apt_config_disables_only_translation_metadata(monkeypatch):
    guard = load_deps_guard()
    monkeypatch.delenv("APT_CONFIG", raising=False)
    env, config = guard.ci_apt_environment()
    try:
        assert config.read_text() == 'Acquire::Languages "none";\n'
        assert config.stat().st_mode & 0o777 == 0o600
        output = subprocess.run(["apt-config", "dump"], env=env, text=True,
                                capture_output=True, timeout=5, check=True)
        assert 'Acquire::Languages "none";' in output.stdout or 'Acquire::Languages:: "none";' in output.stdout
        assert "APT_CONFIG" not in os.environ
    finally:
        config.unlink(missing_ok=True)


@pytest.mark.skipif(shutil.which("bash") is None or os.name == "nt", reason="Linux CI bash")
@pytest.mark.parametrize("phase, progress, failures, expected_exit, attempts", [
    ("deps", True, 2, 0, 3),
    ("deps", True, 3, 124, 3),
    ("deps", False, 2, 124, 2),
    ("browsers", True, 2, 124, 2),
])
def test_only_progressing_apt_timeout_gets_one_extra_bounded_attempt(tmp_path, phase, progress, failures, expected_exit, attempts):
    calls = tmp_path / "calls"
    for name, body in {
        "timeout": '#!/bin/bash\nprintf "%s\\n" "$*" >> "$CALLS"\ncount=$(wc -l < "$CALLS")\nif (( count <= FAILURES )); then exit 124; fi\nexit 0\n',
        "sudo": '#!/bin/bash\n[[ "$1" == "-n" && "$2" == "--" ]] || exit 1\nshift 2\nexec "$@"\n',
        "sleep": '#!/bin/bash\nexit 0\n',
        # Emulate the completed .deb cache growing on the same runner, not
        # an unreliable network progress log or an incomplete partial file.
        "find": '#!/bin/bash\n[[ "$1" == /var/cache/apt/archives ]] || exit 1\ncount=0\n[[ ! -f "$CALLS" ]] || count=$(wc -l < "$CALLS")\nif [[ "$PROGRESS" == 1 ]]; then echo $((count*2097152)); else echo 2097152; fi\n',
    }.items():
        path=tmp_path/name;path.write_text(body,encoding="utf-8");path.chmod(0o755)
    env={**os.environ,"PATH":f"{tmp_path}:{os.environ.get('PATH','')}","CALLS":str(calls),"FAILURES":str(failures),"PROGRESS":str(int(progress))}
    result=subprocess.run(["bash",str(SCRIPT),phase],cwd=ROOT,env=env,timeout=10,capture_output=True,text=True)
    assert result.returncode==expected_exit,result.stderr
    assert len(calls.read_text().splitlines())==attempts
    assert all(f"--kill-after=15s {'5m' if phase=='deps' else '4m'}" in call for call in calls.read_text().splitlines())
