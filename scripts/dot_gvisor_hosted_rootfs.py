#!/usr/bin/env python3
"""Hosted-only actual gVisor + encrypted Docker rootfs lifecycle proof."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
import uuid

if not (os.environ.get("GITHUB_ACTIONS") == "true"
        and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
        and os.environ.get("RUNNER_OS") == "Linux"
        and os.environ.get("RUNNER_ARCH") == "X64"
        and not os.environ.get("DOCKER_HOST")
        and not os.environ.get("DOCKER_CONTEXT")):
    raise SystemExit("FAIL: hosted rootfs proof requires an ephemeral GitHub VM")

from scripts import dot_rootfs_checkpoint as checkpoint
from scripts import dot_rootfs_lifecycle as lifecycle


def docker(*args):
    return subprocess.check_output(
        ["docker", *args], text=True, timeout=60,
    ).strip()


def inspect_image(tag):
    row, = json.loads(docker("image", "inspect", tag))
    return row


class BoundedArchiveReader:
    """Count raw Docker save bytes only; never extract or retain layers."""
    def __init__(self, stream, budget=4 * 1024**3):
        self.stream = stream
        self.budget = budget
        self.total = 0

    def read(self, size):
        if not isinstance(size, int) or size < 0:
            raise RuntimeError("Unbounded archive diagnostic read")
        data = self.stream.read(min(size, 1024 * 1024))
        self.total += len(data)
        if self.total > self.budget:
            raise RuntimeError("Archive diagnostic exceeded 4 GiB read ceiling")
        return data


def diagnose_budget(base_image, tag):
    """On real budget failure measure the actual full save, without persisting it."""
    base, candidate = inspect_image(base_image), inspect_image(tag)
    base_layers = base["RootFS"]["Layers"]
    task_layers = candidate["RootFS"]["Layers"]
    prefix_match = task_layers[:len(base_layers)] == base_layers
    print(json.dumps({
        "rootfs_budget_diagnostic": True,
        "configured_snapshot_max_bytes": checkpoint.MAX_ROOTFS_BYTES,
        "base_image_size_bytes": base["Size"],
        "committed_image_size_bytes": candidate["Size"],
        "committed_minus_base_size_bytes": candidate["Size"] - base["Size"],
        "base_diff_id_count": len(base_layers),
        "committed_diff_id_count": len(task_layers),
        "base_diff_id_prefix_match": prefix_match,
    }), flush=True)
    process = subprocess.Popen(
        ["timeout", "--kill-after=5s", "180s", "docker", "save", tag],
        stdout=subprocess.PIPE,
    )
    try:
        stream = BoundedArchiveReader(process.stdout)
        sizes = []
        large_layer_metadata = {}
        manifest = None
        with tarfile.open(fileobj=stream, mode="r|") as archive:
            for member in archive:
                if member.isfile():
                    sizes.append((member.size, member.name))
                    if len(sizes) > 1000:
                        raise RuntimeError("Archive diagnostic exceeded member-count ceiling")
                    if member.name == "manifest.json":
                        if not 0 < member.size <= 64 * 1024:
                            raise RuntimeError("Unexpected diagnostic manifest size")
                        manifest = json.load(archive.extractfile(member))
                    elif (member.size > checkpoint.MAX_ROOTFS_BYTES
                          and re.fullmatch(r"blobs/sha256/[0-9a-f]{64}", member.name)):
                        # Synthetic container only: inspect nested tar metadata,
                        # never read/print/extract file content to disk.
                        entries = []
                        with tarfile.open(fileobj=archive.extractfile(member), mode="r|*") as layer:
                            for entry in layer:
                                if len(entries) >= 100:
                                    raise RuntimeError("Diagnostic layer metadata count exceeded")
                                entries.append({
                                    "name": entry.name, "logical_bytes": entry.size,
                                    "type": entry.type.decode("ascii", errors="replace"),
                                    "sparse": bool(entry.sparse),
                                })
                        large_layer_metadata[member.name] = entries
        while stream.read(1024 * 1024):
            pass
        if process.wait(timeout=5):
            raise RuntimeError("Archive diagnostic Docker save failed")
        print(json.dumps({
            "rootfs_archive_bytes": stream.total,
            "regular_members": len(sizes),
            "largest_members": [
                {"bytes": size, "name": name} for size, name in sorted(sizes, reverse=True)[:15]
            ],
        }), flush=True)
        if isinstance(manifest, list) and len(manifest) == 1:
            layers = manifest[0].get("Layers")
            if isinstance(layers, list) and layers and layers[-1] in large_layer_metadata:
                print(json.dumps({
                    "verified_added_synthetic_layer": layers[-1],
                    "added_synthetic_layer_tar_metadata": large_layer_metadata[layers[-1]],
                }), flush=True)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        process.stdout.close()


def tamper(path):
    with path.open("r+b") as stream:
        stream.seek(-16, os.SEEK_END)
        byte = stream.read(1)
        stream.seek(-1, os.SEEK_CUR)
        stream.write(bytes((byte[0] ^ 1,)))
        stream.flush()
        os.fsync(stream.fileno())


def main():
    if docker("context", "inspect", "--format", "{{.Endpoints.docker.Host}}") != "unix:///var/run/docker.sock":
        raise RuntimeError("FAIL: refusing remote Docker daemon")
    image = os.environ["DOT_DESKTOP_SESSION_IMAGE"]
    runtime = os.environ.get("DOT_HOSTED_ROOTFS_RUNTIME", "runsc")
    if runtime not in {"runsc", "runsc-dot-rootfs"}:
        raise RuntimeError("Unexpected hosted rootfs runtime")
    runtime_config = json.loads(docker("info", "--format", "{{json .Runtimes}}"))
    if os.path.realpath(runtime_config[runtime].get("path", "")) != "/opt/chat2api-hosted-gvisor/runsc":
        raise RuntimeError("Runtime is not the verified hosted runsc executable")
    print("Hosted rootfs runtime:", runtime, flush=True)
    owner, task = uuid.uuid4().hex + uuid.uuid4().hex, str(uuid.uuid4())
    tag = checkpoint.image_tag(owner, task)
    key = os.urandom(32)
    labels = {
        lifecycle.DESKTOP_LABEL: "1", lifecycle.OWNER_LABEL: owner,
        lifecycle.TASK_LABEL: task, lifecycle.BASE_LABEL: image,
    }
    assert lifecycle.image_supports_rootfs(image)
    names = []
    marker = "/home/dot/workspace/hosted-proof.txt"
    transient = "/tmp/hosted-proof-excluded.txt"

    def run(image_ref, code, *, detach=False):
        name = "dot-" + uuid.uuid4().hex
        names.append(name)
        args = ["run", "--name", name, "--runtime=" + runtime, "--pull=never",
                "--network=none", "--init", "--cap-drop=ALL",
                "--security-opt=no-new-privileges", "--user=65532:65532",
                "--pids-limit=128", "--memory=512m", "--memory-swap=512m",
                "--cpus=1", "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=96m,mode=1777"]
        for k, v in labels.items():
            args.extend(("--label", k + "=" + v))
        if detach:
            args.append("--detach")
        output = docker(*args, "--entrypoint", "python3", image_ref, "-I", "-B", "-c", code)
        return name, output

    def remove_container(name):
        result = subprocess.run(["docker", "inspect", "--type", "container", name],
                                capture_output=True, text=True, timeout=20)
        if result.returncode:
            if "No such" in result.stderr:
                return
            raise RuntimeError("Container cleanup inspection failed")
        row, = json.loads(result.stdout)
        if row["Name"] != "/" + name or any(row["Config"]["Labels"].get(k) != v for k,v in labels.items()):
            raise RuntimeError("Refusing foreign container cleanup")
        identity = row["Id"]
        assert re.fullmatch(r"[0-9a-f]{64}", identity)
        docker("rm", "-f", identity)

    def remove_image():
        if lifecycle._inspect_image_for_cleanup(tag) is not None:
            lifecycle._verify_image(tag, owner, task, image)
            assert lifecycle.remove_owned_image(owner, task)

    def verify_restored(expected):
        restored = lifecycle.restore_image(directory, key, owner, task, image)
        assert restored == tag
        row = inspect_image(tag)
        identity = row["Id"]
        assert re.fullmatch(r"sha256:[0-9a-f]{64}", identity)
        lifecycle._verify_image(tag, owner, task, image)
        # Run the verified image ID, not a mutable tag. Actual restored runtime
        # isolation remains required independently of transport authentication.
        code = (
            "import os,pathlib,socket;"
            "assert os.getuid()==65532;"
            f"assert pathlib.Path({marker!r}).read_text()=={expected!r};"
            f"assert not pathlib.Path({transient!r}).exists();"
            "assert int(next(l.split()[1] for l in open('/proc/self/status') if l.startswith('CapEff:')),16)==0;"
            "assert 'ro' not in next(l.split()[3] for l in open('/proc/mounts') if l.split()[1]=='/').split(',');"
            "exec(\"try:\\n socket.getaddrinfo('example.com',443,type=socket.SOCK_STREAM)\\nexcept OSError:\\n pass\\nelse:\\n raise AssertionError('DNS unexpectedly available')\");"
            "exec(\"try:\\n socket.create_connection(('1.1.1.1',443),timeout=1)\\nexcept OSError:\\n pass\\nelse:\\n raise AssertionError('Network unexpectedly available')\");"
            "print('PASS: authenticated rootfs content + excluded tmpfs + UID/caps + network isolation')"
        )
        name, output = run(identity, code)
        print(output, flush=True)
        remove_container(name)
        remove_image()

    with tempfile.TemporaryDirectory(prefix="dot-hosted-rootfs-") as directory:
        directory = Path(directory)
        try:
            name, _ = run(image, "import time; time.sleep(900)", detach=True)
            docker("exec", name, "python3", "-I", "-B", "-c",
                   f"from pathlib import Path; Path({marker!r}).write_text('generation-1'); Path({transient!r}).write_text('excluded')")
            try:
                lifecycle.save_container_rootfs(name, directory, key, owner, task, image)
            except checkpoint.SnapshotError as exc:
                if "exceeds byte budget" in str(exc):
                    # Measure the exact rejected committed image while it still
                    # exists. Never replace the genuine failure with a pass.
                    try:
                        diagnose_budget(image, tag)
                    except Exception as diagnostic_error:
                        print("Archive diagnostic incomplete:", diagnostic_error, flush=True)
                raise
            current, previous = checkpoint.snapshot_paths(directory, owner, task)
            assert current.is_file() and not previous.exists()
            checkpoint.verify_snapshot(current, key, owner, task, image)
            docker("exec", name, "python3", "-I", "-B", "-c",
                   f"from pathlib import Path; Path({marker!r}).write_text('generation-2')")
            lifecycle.save_container_rootfs(name, directory, key, owner, task, image)
            checkpoint.verify_snapshot(current, key, owner, task, image)
            checkpoint.verify_snapshot(previous, key, owner, task, image)
            remove_container(name)
            remove_image()
            verify_restored("generation-2")
            print("PASS: current generation actual Docker commit/save/load", flush=True)
            tamper(current)
            verify_restored("generation-1")
            print("PASS: corrupt current generation recovered authenticated previous generation", flush=True)
            tamper(previous)
            try:
                lifecycle.restore_image(directory, key, owner, task, image)
            except checkpoint.SnapshotCorrupt:
                assert lifecycle._inspect_image_for_cleanup(tag) is None
                print("PASS: both corrupt generations refused, no Docker image loaded", flush=True)
            else:
                raise AssertionError("Corrupt generations were accepted")
        finally:
            for name in names:
                remove_container(name)
            remove_image()
            checkpoint.clear_snapshot(directory, owner, task)


if __name__ == "__main__":
    main()
