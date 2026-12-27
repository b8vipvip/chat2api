"""Validate release image metadata before any production container mutation."""
import json
import os
import re
import selectors
import signal
import subprocess
import sys
import time
from urllib.parse import urlencode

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

def engine_pull_command(reference, run=subprocess.run):
    """Opt-in anonymous pull through the same default local socket as Docker CLI."""
    prefixes = ("ghcr.io/" + REPOSITORY + "@", "ghcr.io/" + REPOSITORY + "-video-renderer@")
    if not any(reference.startswith(prefix) and DIGEST.fullmatch(reference[len(prefix):])
               for prefix in prefixes):
        raise ValueError("Engine progress requires a fixed public release digest")
    # Do not bypass explicit Docker context/host/TLS configuration.
    if any(os.environ.get(name) for name in
           ("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH", "DOCKER_TLS", "DOCKER_API_VERSION")):
        raise ValueError("Engine progress does not support Docker host/context/TLS overrides")
    def query(*args):
        return run(list(args), check=True, timeout=10, capture_output=True, text=True).stdout.strip()
    if query("docker", "context", "show") != "default":
        raise ValueError("Engine progress requires the default Docker context")
    if query("docker", "context", "inspect", "default", "--format",
             "{{.Endpoints.docker.Host}}") != "unix:///var/run/docker.sock":
        raise ValueError("Engine progress requires the explicit local Docker Unix socket")
    version = query("docker", "version", "--format", "{{.Server.APIVersion}}")
    if not re.fullmatch(r"[0-9]{1,2}\.[0-9]{1,2}", version) or tuple(map(int, version.split("."))) < (1, 32):
        raise ValueError("unsupported Docker Engine API version")
    query_string = urlencode({"fromImage": reference, "platform": "linux/amd64"})
    url = f"http://localhost/v{version}/images/create?{query_string}"
    # Ignore curlrc/proxy settings; no redirect or private credential lookup.
    # e30= is the base64url representation of an empty JSON auth object.
    return ["curl", "--disable", "--unix-socket", "/var/run/docker.sock",
            "--noproxy", "*", "--proto", "=http", "--connect-timeout", "10",
            "--silent", "--show-error", "--fail", "--no-buffer", "--request", "POST",
            "--header", "X-Registry-Auth: e30=", "--data", "", url]


class EnginePullProgress:
    """Only authenticated-by-local-daemon, advancing layer byte/milestone events renew idle."""

    def __init__(self, expected_digest):
        if not DIGEST.fullmatch(expected_digest):
            raise ValueError("invalid expected Engine pull digest")
        self.expected_digest = expected_digest
        self.announced = set()
        self.stages = {}
        self.downloads = {}
        self.last_log = {}
        self.seen_digest = False

    def consume(self, line):
        if not line.strip():
            return False

        def unique(entries):
            result = {}
            for key, value in entries:
                if key in result:
                    raise ValueError("duplicate Engine progress field")
                result[key] = value
            return result

        def nonfinite(_value):
            raise ValueError("invalid Engine progress value")

        try:
            event = json.loads(line.decode("utf-8"), object_pairs_hook=unique, parse_constant=nonfinite)
        except (UnicodeError, ValueError):
            raise ValueError("invalid Docker Engine progress record") from None
        if not isinstance(event, dict):
            raise ValueError("invalid Docker Engine progress record")
        if event.get("errorDetail") is not None or event.get("error") not in (None, ""):
            # Never echo registry errors that might contain URLs or credentials.
            raise ValueError("Docker Engine reported a pull error")
        status = event.get("status")
        if isinstance(status, str) and status.startswith("Digest: "):
            if status != "Digest: " + self.expected_digest:
                raise ValueError("Docker Engine returned a different pull digest")
            self.seen_digest = True
            return False
        layer = event.get("id")
        if not isinstance(layer, str) or not re.fullmatch(r"[0-9a-f]{12}", layer):
            return False
        if status == "Pulling fs layer":
            self.announced.add(layer)
            if len(self.announced) > 512:
                raise ValueError("too many Docker Engine layer announcements")
            return False
        if layer not in self.announced:
            return False
        stage = {"Download complete": 1, "Pull complete": 2}.get(status) if isinstance(status, str) else None
        if stage is not None and stage > self.stages.get(layer, 0):
            self.stages[layer] = stage
            print(f"Engine layer {layer}: {status}", file=sys.stderr, flush=True)
            return True
        if status != "Downloading" or self.stages.get(layer, 0):
            return False
        detail = event.get("progressDetail")
        if not isinstance(detail, dict):
            return False
        current, total = detail.get("current"), detail.get("total")
        if type(current) is not int or type(total) is not int or not 0 < current <= total:
            return False
        previous, previous_total = self.downloads.get(layer, (0, total))
        if total != previous_total or current <= previous:
            return False
        self.downloads[layer] = current, total
        now = time.monotonic()
        if layer not in self.last_log or now - self.last_log[layer] >= 10 or current == total:
            print(f"Engine layer {layer}: Downloading {current}/{total} bytes",
                  file=sys.stderr, flush=True)
            self.last_log[layer] = now
        return True

    def finish(self):
        # An empty or prematurely terminated response is not pull evidence.
        if not self.seen_digest:
            raise ValueError("Docker Engine pull ended without exact digest evidence")


def pull_with_progress(args, *, idle_timeout=PULL_IDLE_SECONDS, max_timeout=PULL_MAX_SECONDS,
                       engine_digest=None):
    """Bound a Linux Docker CLI pull by inactivity and an absolute deadline.

    The CLI emits completed layer milestones in non-interactive mode. Only a
    new, strictly advancing milestone renews the idle budget; repeated status,
    retry chatter and partial lines cannot keep a stuck pull alive.
    """
    start = time.monotonic()
    hard_deadline = start + max_timeout
    idle_deadline = start + idle_timeout
    stages = {}
    progress_events = 0
    last_progress_at = None
    last_progress_log = None
    engine = EnginePullProgress(engine_digest) if engine_digest is not None else None
    pending = b""
    discard_line = False
    cli_line_open = False
    with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          bufsize=0, start_new_session=True) as process:
        def remaining():
            now = time.monotonic()
            deadline = min(hard_deadline, idle_deadline)
            if now >= deadline:
                kind = "absolute" if hard_deadline <= idle_deadline else "idle"
                if engine is None and cli_line_open:
                    # Do not attach a deadline diagnostic to an incomplete
                    # Docker CLI line. It is still not progress evidence.
                    sys.stderr.write("\n")
                    sys.stderr.flush()
                last = ("none" if last_progress_at is None
                        else f"{last_progress_at - start:.1f}s")
                print(f"Docker pull {kind} deadline reached after {now - start:.1f}s; "
                      f"accepted_progress_events={progress_events}; last_progress_elapsed={last}",
                      file=sys.stderr, flush=True)
                raise subprocess.TimeoutExpired(
                    args, max_timeout if kind == "absolute" else idle_timeout)
            return deadline - now

        def accepted_progress(kind, milestone=""):
            nonlocal idle_deadline, progress_events, last_progress_at, last_progress_log
            remaining()
            now = time.monotonic()
            idle_deadline = now + idle_timeout
            progress_events += 1
            last_progress_at = now
            # CLI layer milestones are already named in the Docker output.
            # Limit extra diagnostic records even on unusually large images;
            # byte-level Engine progress can be much more frequent.
            if (kind == "cli" and progress_events <= 16) or (
                    last_progress_log is None or now - last_progress_log >= 30):
                detail = f" milestone={milestone}" if milestone else ""
                print(f"Docker pull accepted progress: path={kind} event={progress_events}"
                      f"{detail} elapsed={now - start:.1f}s"
                      f" idle_budget={idle_timeout:.1f}s"
                      f" hard_remaining={max(0.0, hard_deadline - now):.1f}s",
                      file=sys.stderr, flush=True)
                last_progress_log = now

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
                    # Only complete newline-delimited status records count.
                    # Cap pending record memory and skip oversized records.
                    lines = chunk.split(b"\n")
                    for index, part in enumerate(lines):
                        complete = index < len(lines) - 1
                        if engine is None:
                            # Echo each fragment before its parsed diagnostic.
                            # Writing the whole chunk first could append a
                            # diagnostic to the next, incomplete CLI record.
                            sys.stderr.write(part.decode("utf-8", errors="replace") +
                                             ("\n" if complete else ""))
                            sys.stderr.flush()
                            if complete:
                                cli_line_open = False
                            elif part:
                                cli_line_open = True
                        if not discard_line:
                            pending += part
                            if len(pending) > 4096:
                                if engine is not None:
                                    raise ValueError("oversized Docker Engine progress record")
                                pending = b""
                                discard_line = True
                        if complete:
                            if not discard_line and engine is not None:
                                if engine.consume(pending):
                                    accepted_progress("engine")
                            elif not discard_line:
                                match = LAYER_PROGRESS.fullmatch(pending.rstrip(b"\r"))
                                if match:
                                    layer, milestone = match.groups()
                                    stage = LAYER_STAGE[milestone]
                                    if stage > stages.get(layer, 0):
                                        accepted_progress("cli", f"{layer.decode('ascii')}:{milestone.decode('ascii')}")
                                        stages[layer] = stage
                            pending = b""
                            discard_line = False
            if engine is not None and pending:
                raise ValueError("incomplete Docker Engine progress record")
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
        if engine is not None:
            engine.finish()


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
    # Both verified images are mandatory for the release path. The renderer's
    # larger registry transfer has repeatedly stalled in production; fail
    # that prerequisite first instead of downloading an unused API image.
    # Both hit/miss paths retain their existing exact identity checks.
    for service in ("video-renderer", "chat2api"):
        reference = refs[service]
        try:
            verified[service] = inspect_verified_image(service, reference, commit, run=run)
            print(f"verified cached immutable release image: {service}", file=sys.stderr)
            continue
        except (ValueError, subprocess.SubprocessError) as exc:
            # An absent or unverifiable local image is not evidence of the
            # release. Pull only the exact immutable reference and recheck.
            print(f"cached release image unavailable or unverified: {service} "
                  f"({type(exc).__name__}); pulling immutable reference", file=sys.stderr)
        if os.getenv("CHAT2API_UPDATE_ENGINE_PROGRESS") == "1":
            args = engine_pull_command(reference, run=run)
            pull(args, engine_digest=reference.rsplit("@", 1)[1])
        else:
            pull(["docker", "pull", "--platform", "linux/amd64", reference])
        verified[service] = inspect_verified_image(service, reference, commit, run=run)
    # Preserve the manifest's canonical service order for downstream tagging.
    return {service: verified[service] for service in refs}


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
