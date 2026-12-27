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
    import subprocess
    from types import SimpleNamespace
    from chat2api_image_manifest import pull_verified_images

    calls = []
    pulled = set()

    def pull(args):
        calls.append(args)
        pulled.add(args[-1])

    def run(args, **kwargs):
        calls.append(args)
        if args[-1] not in pulled:
            raise subprocess.CalledProcessError(1, args)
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
        assert [args[1] for args in calls] == ["image", "pull", "image"] * 2
    assert all(args[1] in ("pull", "image") for args in calls)


def test_pull_failure_stops_preflight():
    import subprocess
    from chat2api_image_manifest import pull_verified_images

    def pull(args):
        raise subprocess.CalledProcessError(1, args)

    calls = []

    def run(args, **kwargs):
        calls.append(args)
        raise subprocess.CalledProcessError(1, args)

    with pytest.raises(subprocess.CalledProcessError):
        pull_verified_images(manifest(), COMMIT, TAG, run=run, pull=pull)
    assert len(calls) == 1  # Local cache probe only; not a post-pull inspect.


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

    def run(args, **kwargs):
        calls.append(args)
        raise subprocess.CalledProcessError(1, args)

    with pytest.raises(subprocess.TimeoutExpired):
        pull_verified_images(manifest(), COMMIT, TAG, run=run, pull=pull)

    assert [args[1] for args in calls] == ["image", "pull"]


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


def verified_inspect_record(reference):
    return {"Os": "linux", "Architecture": "amd64",
            "RepoDigests": [reference], "Id": "sha256:" + "d" * 64,
            "Config": {"Labels": {
                "org.opencontainers.image.revision": COMMIT,
                "org.opencontainers.image.source": "https://github.com/b8vipvip/chat2api"}}}


def test_verified_local_images_skip_unavailable_registry():
    import json
    from types import SimpleNamespace
    from chat2api_image_manifest import pull_verified_images

    calls = []
    def run(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(stdout=json.dumps([verified_inspect_record(args[-1])]))

    def pull(args):
        raise AssertionError("verified local digest must not require network")

    result = pull_verified_images(manifest(), COMMIT, TAG, run=run, pull=pull)
    assert result == {
        service: {"reference": item["reference"], "id": "sha256:" + "d" * 64}
        for service, item in manifest()["images"].items()
    }
    assert list(result) == ["chat2api", "video-renderer"]
    assert calls == [["docker", "image", "inspect", manifest()["images"][service]["reference"]]
                     for service in ("video-renderer", "chat2api")]


def test_cache_hit_api_only_pulls_missing_renderer():
    import json
    import subprocess
    from types import SimpleNamespace
    from chat2api_image_manifest import pull_verified_images

    api, renderer = [item["reference"] for item in manifest()["images"].values()]
    available = {api}
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        if args[-1] not in available:
            raise subprocess.CalledProcessError(1, args)
        return SimpleNamespace(stdout=json.dumps([verified_inspect_record(args[-1])]))

    def pull(args):
        calls.append(args)
        assert args[-1] == renderer
        available.add(args[-1])

    result = pull_verified_images(manifest(), COMMIT, TAG, run=run, pull=pull)
    assert set(result) == {"chat2api", "video-renderer"}
    assert calls == [["docker", "image", "inspect", renderer],
                     ["docker", "pull", "--platform", "linux/amd64", renderer],
                     ["docker", "image", "inspect", renderer],
                     ["docker", "image", "inspect", api]]


@pytest.mark.parametrize("bad_field", [
    "RepoDigests", "RepoDigestsString", "Architecture", "Os", "revision", "source",
    "Id", "Config", "Labels", "record",
])
def test_unverified_cached_image_must_pull_then_reverify(bad_field):
    import json
    from types import SimpleNamespace
    from chat2api_image_manifest import pull_verified_images

    api, renderer = [item["reference"] for item in manifest()["images"].values()]
    pulled = []
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        reference = args[-1]
        record = verified_inspect_record(reference)
        if reference == api and reference not in pulled:
            if bad_field in ("revision", "source"):
                record["Config"]["Labels"]["org.opencontainers.image." + bad_field] = "wrong"
            elif bad_field == "RepoDigests":
                record["RepoDigests"] = [renderer]
            elif bad_field == "RepoDigestsString":
                # Substring membership is not an immutable digest proof.
                record["RepoDigests"] = reference
            elif bad_field == "Labels":
                record["Config"]["Labels"] = ["malformed"]
            elif bad_field == "record":
                record = "malformed"
            else:
                record[bad_field] = "malformed"
        return SimpleNamespace(stdout=json.dumps([record]))

    def pull(args):
        calls.append(args)
        assert args[-1] == api
        pulled.append(api)

    result = pull_verified_images(manifest(), COMMIT, TAG, run=run, pull=pull)
    assert result["chat2api"]["reference"] == api
    assert pulled == [api]
    assert calls == [["docker", "image", "inspect", renderer],
                     ["docker", "image", "inspect", api],
                     ["docker", "pull", "--platform", "linux/amd64", api],
                     ["docker", "image", "inspect", api]]


def test_missing_renderer_pull_failure_rejects_whole_preflight():
    import json
    import subprocess
    from types import SimpleNamespace
    from chat2api_image_manifest import pull_verified_images

    api, renderer = [item["reference"] for item in manifest()["images"].values()]
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        if args[-1] != api:
            raise subprocess.CalledProcessError(1, args)
        return SimpleNamespace(stdout=json.dumps([verified_inspect_record(api)]))

    def pull(args):
        calls.append(args)
        raise subprocess.CalledProcessError(1, args)

    with pytest.raises(subprocess.CalledProcessError):
        pull_verified_images(manifest(), COMMIT, TAG, run=run, pull=pull)
    assert calls == [["docker", "image", "inspect", renderer],
                     ["docker", "pull", "--platform", "linux/amd64", renderer]]


def test_invalid_release_manifest_never_checks_cache_or_pulls():
    from chat2api_image_manifest import pull_verified_images

    data = manifest()
    data["images"]["chat2api"]["reference"] = "ghcr.io/b8vipvip/chat2api:latest"

    def forbidden(*args, **kwargs):
        raise AssertionError("invalid release manifest must not invoke Docker")

    with pytest.raises(ValueError):
        pull_verified_images(data, COMMIT, TAG, run=forbidden, pull=forbidden)


def test_renderer_timeout_never_downloads_missing_api_image():
    import subprocess
    from chat2api_image_manifest import pull_verified_images

    data = manifest()
    renderer = data["images"]["video-renderer"]["reference"]
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        raise subprocess.CalledProcessError(1, args)

    def pull(args):
        calls.append(args)
        raise subprocess.TimeoutExpired(args, 240)

    with pytest.raises(subprocess.TimeoutExpired):
        pull_verified_images(data, COMMIT, TAG, run=run, pull=pull)

    assert calls == [["docker", "image", "inspect", renderer],
                     ["docker", "pull", "--platform", "linux/amd64", renderer]]


def test_cached_renderer_only_pulls_and_reverifies_missing_api():
    import json
    import subprocess
    from types import SimpleNamespace
    from chat2api_image_manifest import pull_verified_images

    data = manifest()
    api, renderer = [item["reference"] for item in data["images"].values()]
    available = {renderer}
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        if args[-1] not in available:
            raise subprocess.CalledProcessError(1, args)
        return SimpleNamespace(stdout=json.dumps([verified_inspect_record(args[-1])]))

    def pull(args):
        calls.append(args)
        assert args[-1] == api
        available.add(args[-1])

    result = pull_verified_images(data, COMMIT, TAG, run=run, pull=pull)
    assert list(result) == ["chat2api", "video-renderer"]
    assert calls == [["docker", "image", "inspect", renderer],
                     ["docker", "image", "inspect", api],
                     ["docker", "pull", "--platform", "linux/amd64", api],
                     ["docker", "image", "inspect", api]]


def test_renderer_identity_failure_after_pull_never_touches_api():
    import json
    import subprocess
    from types import SimpleNamespace
    from chat2api_image_manifest import pull_verified_images

    data = manifest()
    renderer = data["images"]["video-renderer"]["reference"]
    downloaded = False
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        if not downloaded:
            raise subprocess.CalledProcessError(1, args)
        record = verified_inspect_record(args[-1])
        record["Architecture"] = "arm64"
        return SimpleNamespace(stdout=json.dumps([record]))

    def pull(args):
        nonlocal downloaded
        calls.append(args)
        downloaded = True

    with pytest.raises(ValueError, match="local image identity mismatch: video-renderer"):
        pull_verified_images(data, COMMIT, TAG, run=run, pull=pull)

    assert calls == [["docker", "image", "inspect", renderer],
                     ["docker", "pull", "--platform", "linux/amd64", renderer],
                     ["docker", "image", "inspect", renderer]]

def test_pull_milestone_diagnostics_explain_idle_renewal(capfd):
    from chat2api_image_manifest import pull_with_progress
    command = [sys.executable, "-u", "-c", """
for status in ('123456abcdef: Download complete', '123456abcdef: Download complete',
               '123456abcdef: Pull complete', '123456abcdef: Download complete',
               '123456abcdea: Waiting'):
    print(status)
"""]
    pull_with_progress(command, idle_timeout=0.5, max_timeout=2.5)
    lines = [line for line in capfd.readouterr().err.splitlines()
             if line.startswith("Docker pull accepted progress:")]
    assert len(lines) == 2
    assert "path=cli event=1 milestone=123456abcdef:Download complete" in lines[0]
    assert "path=cli event=2 milestone=123456abcdef:Pull complete" in lines[1]
    assert all("elapsed=" in line and "idle_budget=0.5s" in line and
               "hard_remaining=" in line for line in lines)


def test_pull_idle_deadline_diagnostic_counts_only_accepted_progress(capfd):
    import subprocess
    from chat2api_image_manifest import pull_with_progress
    command = [sys.executable, "-u", "-c", """
import time
print('123456abcdef: Pull complete')
for _ in range(100):
    print('123456abcdef: Pull complete')
    time.sleep(0.02)
"""]
    with pytest.raises(subprocess.TimeoutExpired) as exc:
        pull_with_progress(command, idle_timeout=0.3, max_timeout=2.5)
    assert exc.value.timeout == 0.3
    log = capfd.readouterr().err
    assert log.count("Docker pull accepted progress:") == 1
    assert "idle deadline" in log and "accepted_progress_events=1" in log
    assert "last_progress_elapsed=" in log


def test_pull_progress_diagnostics_are_bounded(capfd):
    from chat2api_image_manifest import pull_with_progress
    command = [sys.executable, "-u", "-c", """
for layer in range(40):
    print(f'{layer:012x}: Download complete')
"""]
    pull_with_progress(command, idle_timeout=1, max_timeout=3)
    lines = [line for line in capfd.readouterr().err.splitlines()
             if line.startswith("Docker pull accepted progress:")]
    assert len(lines) == 16
    assert "event=16" in lines[-1]


def test_engine_progress_diagnostics_are_throttled(capfd):
    from chat2api_image_manifest import pull_with_progress
    digest = "sha256:" + "a" * 64
    command = [sys.executable, "-u", "-c", """
import json, sys
layer = '123456abcdef'
print(json.dumps({'id':layer,'status':'Pulling fs layer'}))
for current in range(1,21):
    print(json.dumps({'id':layer,'status':'Downloading',
                      'progressDetail':{'current':current,'total':20}}))
print(json.dumps({'id':layer,'status':'Download complete'}))
print(json.dumps({'status':'Digest: '+sys.argv[1]}))
""", digest]
    pull_with_progress(command, idle_timeout=1, max_timeout=3, engine_digest=digest)
    lines = [line for line in capfd.readouterr().err.splitlines()
             if line.startswith("Docker pull accepted progress:")]
    assert len(lines) == 1
    assert "path=engine event=1" in lines[0]
    assert "idle_budget=1.0s" in lines[0] and "hard_remaining=" in lines[0]

def test_pull_diagnostic_does_not_join_next_partial_cli_record(capfd):
    from chat2api_image_manifest import pull_with_progress
    command = [sys.executable, "-u", "-c", """
import os, time
os.write(1,b'123456abcdef: Download complete\\n123456abcdea: Down')
time.sleep(0.10)
os.write(1,b'load complete\\n')
"""]
    pull_with_progress(command, idle_timeout=1, max_timeout=3)
    lines = capfd.readouterr().err.splitlines()
    assert "123456abcdef: Download complete" in lines
    assert "123456abcdea: Download complete" in lines
    reports = [line for line in lines if line.startswith("Docker pull accepted progress:")]
    assert len(reports) == 2
    assert "event=1" in reports[0] and "event=2" in reports[1]


def test_pull_timeout_diagnostic_is_separate_from_partial_cli_record(capfd):
    import subprocess
    from chat2api_image_manifest import pull_with_progress
    command = [sys.executable, "-u", "-c", """
import os, time
os.write(1,b'123456abcdef: Pull complete')
time.sleep(5)
"""]
    with pytest.raises(subprocess.TimeoutExpired):
        pull_with_progress(command, idle_timeout=0.3, max_timeout=2)
    lines = capfd.readouterr().err.splitlines()
    assert "123456abcdef: Pull complete" in lines
    deadlines = [line for line in lines if line.startswith("Docker pull idle deadline")]
    assert len(deadlines) == 1 and "accepted_progress_events=0" in deadlines[0]
