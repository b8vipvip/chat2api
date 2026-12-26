#!/usr/bin/env python3
"""Hosted-only actual gVisor + encrypted Docker rootfs lifecycle proof."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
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
        args = ["run", "--name", name, "--runtime=runsc", "--pull=never",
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
            "print('PASS: authenticated rootfs content + excluded tmpfs + UID/caps')"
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
            lifecycle.save_container_rootfs(name, directory, key, owner, task, image)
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
