"""Validate release image metadata before any production container mutation."""
import json
import os
import re
import selectors
import signal
import subprocess
import sys
import time

REPOSITORY = "b8vipvip/chat2api"
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
COMMIT = re.compile(r"[0-9a-f]{40}")
PULL_IDLE_SECONDS = 240
PULL_MAX_SECONDS = 900
LAYER_PROGRESS = re.compile(rb"([0-9a-f]{12}): (Download complete|Pull complete)")
LAYER_STAGE = {b"Download complete": 1, b"Pull complete": 2}


def validate_manifest(payload, commit, release):
    if not COMMIT.fullmatch(commit):
        raise ValueError("invalid expected commit")
    if not isinstance(payload, dict):
        raise ValueError("invalid manifest")
    if (payload.get("repository") != REPOSITORY
            or payload.get("source_commit") != commit
            or payload.get("release") != release
            or payload.get("platform") != "linux/amd64"):
        raise ValueError("manifest identity mismatch")
    images = payload.get("images")
    if not isinstance(images, dict) or set(images) != {"chat2api", "video-renderer"}:
        raise ValueError("invalid image set")
    refs = {}
    for service, suffix in (("chat2api", ""), ("video-renderer", "-video-renderer")):
        item = images[service]
        if not isinstance(item, dict):
            raise ValueError("invalid image metadata")
        digest = item.get("digest")
        if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
            raise ValueError("invalid digest")
        expected = f"ghcr.io/{REPOSITORY}{suffix}@{digest}"
        if item.get("reference") != expected:
            raise ValueError("image reference mismatch")
        refs[service] = expected
    return refs

def pull_with_progress(args, *, idle_timeout=PULL_IDLE_SECONDS, max_timeout=PULL_MAX_SECONDS):
    """Bound a Linux Docker CLI pull by inactivity and an absolute deadline.

    The CLI emits completed layer milestones in non-interactive mode. Only a
    new, strictly advancing milestone renews the idle budget; repeated status,
    retry chatter and partial lines cannot keep a stuck pull alive.
    """
    start = time.monotonic()
    hard_deadline = start + max_timeout
    idle_deadline = start + idle_timeout
    stages = {}
    pending = b""
    discard_line = False
    with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          bufsize=0, start_new_session=True) as process:
        def remaining():
            now = time.monotonic()
            deadline = min(hard_deadline, idle_deadline)
            if now >= deadline:
                kind = "absolute" if hard_deadline <= idle_deadline else "idle"
                print(f"Docker pull {kind} deadline reached after {now - start:.1f}s",
                      file=sys.stderr, flush=True)
                raise subprocess.TimeoutExpired(
                    args, max_timeout if kind == "absolute" else idle_timeout)
            return deadline - now

        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                while True:
                    if not selector.select(remaining()):
                        continue
                    chunk = os.read(process.stdout.fileno(), 65536)
                    remaining()
                    if not chunk:
                        break
                    sys.stderr.write(chunk.decode("utf-8", errors="replace"))
                    sys.stderr.flush()
                    # Only complete newline-delimited status records count.
                    # Cap pending record memory and skip oversized records.
                    lines = chunk.split(b"\n")
                    for index, part in enumerate(lines):
                        complete = index < len(lines) - 1
                        if not discard_line:
                            pending += part
                            if len(pending) > 4096:
                                pending = b""
                                discard_line = True
                        if complete:
                            if not discard_line:
                                match = LAYER_PROGRESS.fullmatch(pending.rstrip(b"\r"))
                                if match:
                                    layer, milestone = match.groups()
                                    stage = LAYER_STAGE[milestone]
                                    if stage > stages.get(layer, 0):
                                        remaining()
                                        stages[layer] = stage
                                        idle_deadline = time.monotonic() + idle_timeout
                            pending = b""
                            discard_line = False
            returncode = process.wait(timeout=remaining())
        except BaseException:
            # The Docker CLI may have spawned helpers. Kill the dedicated
            # process group and reap the CLI before allowing fallback.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
            raise
        if returncode:
            raise subprocess.CalledProcessError(returncode, args)


def inspect_verified_image(service, reference, commit, run=subprocess.run):
    """Require identical immutable-digest/OCI/platform proof for every local image."""
    result = run(["docker", "image", "inspect", reference],
                 check=True, timeout=30, capture_output=True, text=True)
    records = json.loads(result.stdout)
    if not isinstance(records, list) or len(records) != 1 or not isinstance(records[0], dict):
        raise ValueError("unexpected Docker inspect result")
    record = records[0]
    config = record.get("Config") or {}
    if not isinstance(config, dict):
        raise ValueError("invalid Docker inspect Config")
    labels = config.get("Labels") or {}
    digests = record.get("RepoDigests") or []
    if (not isinstance(labels, dict) or not isinstance(digests, list)
            or record.get("Os") != "linux" or record.get("Architecture") != "amd64"
            or reference not in digests
            or labels.get("org.opencontainers.image.revision") != commit
            or labels.get("org.opencontainers.image.source") != "https://github.com/" + REPOSITORY):
        raise ValueError(f"local image identity mismatch: {service}")
    image_id = record.get("Id")
    if not isinstance(image_id, str) or not DIGEST.fullmatch(image_id):
        raise ValueError("invalid local image ID")
    return {"reference": reference, "id": image_id}


def pull_verified_images(payload, commit, release, run=subprocess.run, pull=pull_with_progress):
    """Prepare both immutable references without changing Compose or running containers.

    A local image is reusable only if it passes the exact same verification as
    a newly pulled image. This permits retrying an interrupted update when the
    release images have already been downloaded but the registry is unreachable.
    """
    refs = validate_manifest(payload, commit, release)
    verified = {}
    for service, reference in refs.items():
        try:
            verified[service] = inspect_verified_image(service, reference, commit, run=run)
            print(f"verified cached immutable release image: {service}", file=sys.stderr)
            continue
        except (ValueError, subprocess.SubprocessError) as exc:
            # An absent or unverifiable local image is not evidence of the
            # release. Pull only the exact immutable reference and recheck.
            print(f"cached release image unavailable or unverified: {service} "
                  f"({type(exc).__name__}); pulling immutable reference", file=sys.stderr)
        pull(["docker", "pull", "--platform", "linux/amd64", reference])
        verified[service] = inspect_verified_image(service, reference, commit, run=run)
    return verified


def main():
    if len(sys.argv) not in (4, 5) or (len(sys.argv) == 5 and sys.argv[4] != "--pull"):
        raise SystemExit("usage: chat2api_image_manifest.py FILE COMMIT RELEASE [--pull]")
    try:
        with open(sys.argv[1], encoding="utf-8") as stream:
            payload = json.load(stream)
        operation = pull_verified_images if len(sys.argv) == 5 else validate_manifest
        print(json.dumps(operation(payload, sys.argv[2], sys.argv[3])))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise SystemExit(f"image manifest rejected: {exc}") from exc


if __name__ == "__main__":
    main()
