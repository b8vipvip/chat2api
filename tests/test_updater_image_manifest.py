import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from chat2api_image_manifest import validate_manifest

COMMIT = "a" * 40
TAG = "v1.0.0"


def manifest():
    images = {}
    for service, suffix, char in (("chat2api", "", "b"), ("video-renderer", "-video-renderer", "c")):
        digest = "sha256:" + char * 64
        images[service] = {"digest": digest, "reference": "ghcr.io/b8vipvip/chat2api" + suffix + "@" + digest}
    return {"repository": "b8vipvip/chat2api", "source_commit": COMMIT,
            "release": TAG, "platform": "linux/amd64", "images": images}


def test_valid_manifest():
    data = manifest()
    assert validate_manifest(data, COMMIT, TAG) == {
        key: value["reference"] for key, value in data["images"].items()
    }


@pytest.mark.parametrize("field,value", [
    ("repository", "other/chat2api"), ("source_commit", "b" * 40),
    ("release", "latest"), ("platform", "linux/arm64"), ("images", {}),
])
def test_reject_identity_mismatch(field, value):
    data = manifest()
    data[field] = value
    with pytest.raises(ValueError):
        validate_manifest(data, COMMIT, TAG)


@pytest.mark.parametrize("field,value", [
    ("digest", "sha256:short"), ("digest", None),
    ("reference", "ghcr.io/b8vipvip/chat2api:latest"),
    ("reference", "evil.example/chat2api@sha256:" + "b" * 64),
])
def test_reject_invalid_image(field, value):
    data = manifest()
    data["images"]["chat2api"][field] = value
    with pytest.raises(ValueError):
        validate_manifest(data, COMMIT, TAG)


@pytest.mark.parametrize("bad_field", [None, "Architecture", "RepoDigests", "revision", "source"])
def test_pull_preflight(bad_field):
    import json
    from types import SimpleNamespace
    from chat2api_image_manifest import pull_verified_images

    calls = []
    def pull(args):
        calls.append(args)

    def run(args, **kwargs):
        calls.append(args)
        record = {"Os": "linux", "Architecture": "amd64",
                  "RepoDigests": [args[-1]], "Id": "sha256:" + "d" * 64,
                  "Config": {"Labels": {
                      "org.opencontainers.image.revision": COMMIT,
                      "org.opencontainers.image.source": "https://github.com/b8vipvip/chat2api"}}}
        if bad_field in ("revision", "source"):
            record["Config"]["Labels"]["org.opencontainers.image." + bad_field] = "wrong"
        elif bad_field:
            record[bad_field] = "arm64" if bad_field == "Architecture" else []
        return SimpleNamespace(stdout=json.dumps([record]))

    if bad_field:
        with pytest.raises(ValueError):
            pull_verified_images(manifest(), COMMIT, TAG, run=run, pull=pull)
    else:
        assert len(pull_verified_images(manifest(), COMMIT, TAG, run=run, pull=pull)) == 2
        assert len(calls) == 4
    assert all(args[1] in ("pull", "image") for args in calls)


def test_pull_failure_stops_preflight():
    import subprocess
    from chat2api_image_manifest import pull_verified_images

    def pull(args):
        raise subprocess.CalledProcessError(1, args)

    def run(*args, **kwargs):
        raise AssertionError("image inspection must not run after pull failure")

    with pytest.raises(subprocess.CalledProcessError):
        pull_verified_images(manifest(), COMMIT, TAG, run=run, pull=pull)


def test_reject_renderer_digest_mismatch():
    data = manifest()
    data["images"]["video-renderer"]["reference"] = data["images"]["chat2api"]["reference"]
    with pytest.raises(ValueError):
        validate_manifest(data, COMMIT, TAG)


def test_pull_timeout_is_bounded_before_local_build_fallback():
    import subprocess
    from chat2api_image_manifest import pull_verified_images

    calls = []

    def pull(args):
        calls.append(args)
        raise subprocess.TimeoutExpired(args, 240)

    def run(*args, **kwargs):
        raise AssertionError("image inspection must not run after a pull timeout")

    with pytest.raises(subprocess.TimeoutExpired):
        pull_verified_images(manifest(), COMMIT, TAG, run=run, pull=pull)

    assert len(calls) == 1
    assert calls[0][1] == "pull"


def test_real_pull_progress_extends_idle_deadline(capfd):
    from chat2api_image_manifest import pull_with_progress
    command = [sys.executable, "-u", "-c", """
import time
for status in ('123456abcdef: Download complete', '123456abcdef: Pull complete',
               '123456abcdea: Download complete'):
    time.sleep(0.18)
    print(status)
time.sleep(0.18)
"""]
    pull_with_progress(command, idle_timeout=0.5, max_timeout=2.5)
    assert "123456abcdef: Pull complete" in capfd.readouterr().err


@pytest.mark.parametrize("status", [
    "123456abcdef: Pull complete",
    "123456abcdef: Download complete",
    "123456abcdea: Waiting",
    "unrelated 123456abcdea: Pull complete",
    "123456abcdeg: Pull complete",
])
def test_real_pull_duplicate_regression_and_chatter_do_not_extend_idle(status, capfd):
    import subprocess
    from chat2api_image_manifest import pull_with_progress
    command = [sys.executable, "-u", "-c", """
import time, sys
print('123456abcdef: Pull complete')
for _ in range(100):
    print(sys.argv[1])
    time.sleep(0.04)
""", status]
    with pytest.raises(subprocess.TimeoutExpired) as exc:
        pull_with_progress(command, idle_timeout=0.3, max_timeout=2.5)
    assert exc.value.timeout == 0.3
    assert "idle deadline" in capfd.readouterr().err


def test_real_pull_partial_lines_do_not_extend_idle(capfd):
    import subprocess
    from chat2api_image_manifest import pull_with_progress
    command = [sys.executable, "-u", "-c", """
import time
print('123456abcdef: Pull complete', end='')
time.sleep(5)
"""]
    with pytest.raises(subprocess.TimeoutExpired):
        pull_with_progress(command, idle_timeout=0.3, max_timeout=2.5)
    assert "idle deadline" in capfd.readouterr().err


def test_real_pull_hard_deadline_with_continuous_progress(capfd):
    import subprocess
    from chat2api_image_manifest import pull_with_progress
    command = [sys.executable, "-u", "-c", """
import time
for layer in range(100):
    print(f'{layer:012x}: Download complete')
    time.sleep(0.04)
"""]
    with pytest.raises(subprocess.TimeoutExpired) as exc:
        pull_with_progress(command, idle_timeout=0.4, max_timeout=0.8)
    assert exc.value.timeout == 0.8
    assert "absolute deadline" in capfd.readouterr().err


def test_real_pull_nonzero_exit_is_failure():
    import subprocess
    from chat2api_image_manifest import pull_with_progress
    command = [sys.executable, "-u", "-c", "raise SystemExit(17)"]
    with pytest.raises(subprocess.CalledProcessError) as exc:
        pull_with_progress(command, idle_timeout=1, max_timeout=2)
    assert exc.value.returncode == 17


def test_real_pull_timeout_reaps_process_after_output_pipe_closes(capfd):
    import os
    import subprocess
    from chat2api_image_manifest import pull_with_progress
    command = [sys.executable, "-u", "-c", """
import os, time
print(f'pid={os.getpid()}')
os.close(1)
os.close(2)
time.sleep(5)
"""]
    with pytest.raises(subprocess.TimeoutExpired):
        pull_with_progress(command, idle_timeout=0.3, max_timeout=2)
    pid = int(capfd.readouterr().err.splitlines()[0].removeprefix("pid="))
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
