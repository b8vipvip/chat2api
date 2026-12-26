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
from scripts import dot_compute_runner as runner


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
    measured = {
        "rootfs_budget_diagnostic": True,
        "configured_snapshot_max_bytes": checkpoint.MAX_ROOTFS_BYTES,
        "base_image_size_bytes": base["Size"],
        "committed_image_size_bytes": candidate["Size"],
        "committed_minus_base_size_bytes": candidate["Size"] - base["Size"],
        "base_diff_id_count": len(base_layers),
        "committed_diff_id_count": len(task_layers),
        "base_diff_id_prefix_match": prefix_match,
    }
    print(json.dumps(measured), flush=True)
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
                entries = large_layer_metadata[layers[-1]]
                print(json.dumps({
                    "verified_added_synthetic_layer": layers[-1],
                    "added_synthetic_layer_tar_metadata": entries,
                }), flush=True)
                return {**measured, "rootfs_archive_bytes": stream.total,
                        "added_synthetic_layer_tar_metadata": entries}
        raise RuntimeError("Diagnostic did not verify the final synthetic layer")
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
    negative = os.environ.get("DOT_HOSTED_EXPECT_DEFAULT_FAILURE", "0")
    if ((negative, runtime) not in {("1", "runsc"), ("0", "runsc-dot-rootfs")}):
        raise RuntimeError("Default mode requires explicit negative test; positive mode requires dedicated alias")
    runtime_config = json.loads(docker("info", "--format", "{{json .Runtimes}}"))
    expected_path = "/usr/libexec/chat2api-hosted-gvisor/runsc"
    default = runtime_config.get("runsc")
    selected = runtime_config.get(runtime)
    if (not isinstance(default, dict) or not isinstance(selected, dict)
            or default.get("path") != expected_path or selected.get("path") != expected_path
            or default.get("runtimeArgs", []) not in ([], ["--overlay2=root:self"])
            or (runtime == "runsc-dot-rootfs" and selected.get("runtimeArgs") != ["--overlay2=none"])):
        raise RuntimeError("Live Docker runtime identity/args do not match expected verified runsc policy")
    print("Hosted rootfs runtime:", runtime, "args:", selected.get("runtimeArgs", []), flush=True)
    owner, task = uuid.uuid4().hex + uuid.uuid4().hex, str(uuid.uuid4())
    tag = checkpoint.image_tag(owner, task)
    key = os.urandom(32)
    labels = {
        lifecycle.DESKTOP_LABEL: "1", lifecycle.OWNER_LABEL: owner,
        lifecycle.TASK_LABEL: task, lifecycle.BASE_LABEL: image,
    }
    assert lifecycle.image_supports_rootfs(image)
    if negative != "1":
        # Exercise the actual production guard, exact runtime file identity and
        # desktop builder. Only the application's payload is synthetic.
        os.environ.update({
            "DOT_DESKTOP_SESSION_ENABLED": "1",
            "DOT_DESKTOP_PERSISTENCE_ENABLED": "1",
            "DOT_DESKTOP_ROOTFS_ENABLED": "1",
            "DOT_DESKTOP_ROOTFS_RUNTIME": runtime,
        })
        runner.DESKTOP_ROOTFS_IMAGE_READY = True
        assert runner.require_desktop_rootfs_runtime(startup=True) == runtime
        print("PASS: production dedicated rootfs runtime verification", flush=True)
    names = []
    other_labels = {}
    marker = "/home/dot/workspace/hosted-proof.txt"
    transient = "/tmp/hosted-proof-excluded.txt"

    def run(image_ref, code, *, detach=False):
        name = "dot-" + uuid.uuid4().hex
        names.append(name)
        if negative == "1":
            # Deliberately exercise the known-bad default on an isolated
            # synthetic container, not via the now fail-closed production builder.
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
        else:
            runner.require_desktop_rootfs_runtime()
            restored = None if image_ref == image else image_ref
            argv = runner.desktop_sandbox_command(name, image, owner, task, image, restored)
            idx = argv.index(image_ref)
            assert argv[idx+1:] == [
                "--signal=KILL", runner.session_timeout_arg(),
                "python3", "-I", "-B", "/opt/dot/desktop.py",
            ]
            options = argv[1:idx]
            assert "--pull=never" in options and "--runtime=" + runtime in options
            assert "--network=none" in options and "--cap-drop=ALL" in options
            assert "--read-only" not in options and "--runtime=runsc" not in options
            assert "--mount" not in options and "-v" not in options
            if detach:
                options.append("--detach")
            # Keep the production Docker options and exact image receipt; use
            # only an inert synthetic workload rather than the GUI process.
            output = docker(*options, image_ref, "--signal=KILL", "900s",
                            "python3", "-I", "-B", "-c", code)
        return name, output

    def remove_container(name):
        result = subprocess.run(["docker", "inspect", "--type", "container", name],
                                capture_output=True, text=True, timeout=20)
        if result.returncode:
            if "No such" in result.stderr:
                return
            raise RuntimeError("Container cleanup inspection failed")
        row, = json.loads(result.stdout)
        expected_labels=other_labels.get(name,labels)
        if row["Name"] != "/" + name or any(row["Config"]["Labels"].get(k) != v for k,v in expected_labels.items()):
            raise RuntimeError("Refusing foreign container cleanup")
        identity = row["Id"]
        assert re.fullmatch(r"[0-9a-f]{64}", identity)
        docker("rm", "-f", identity)

    def remove_image():
        if lifecycle._inspect_image_for_cleanup(tag) is not None:
            lifecycle._verify_image(tag, owner, task, image)
            assert lifecycle.remove_owned_image(owner, task)

    def verify_restored(expected):
        runner.require_desktop_rootfs_runtime()
        restored = lifecycle.restore_image(directory, key, owner, task, image)
        assert re.fullmatch(r"sha256:[0-9a-f]{64}", restored)
        row = inspect_image(tag)
        identity = row["Id"]
        assert restored == identity
        assert lifecycle.verify_restored_image_id(restored, owner, task, image) == restored
        # Run the verified image ID, not a mutable tag. Actual restored runtime
        # isolation remains required independently of transport authentication.
        code = (
            "import os,pathlib,socket;"
            "assert os.getuid()==65532;"
            f"assert pathlib.Path({marker!r}).read_text()=={expected!r};"
            f"assert not pathlib.Path({transient!r}).exists();"
            "assert int(next(l.split()[1] for l in open('/proc/self/status') if l.startswith('CapEff:')),16)==0;"
            "assert 'ro' not in next(l.split()[3] for l in open('/proc/mounts') if l.split()[1]=='/').split(',');"
            "assert any(l.split()[1]=='/home/dot/workspace/.ssh' for l in open('/proc/mounts'));"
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
            current, previous = checkpoint.snapshot_paths(directory, owner, task)
            try:
                if negative == "1":
                    lifecycle.save_container_rootfs(name, directory, key, owner, task, image)
                else:
                    runner.save_verified_desktop_rootfs(name, directory, key, owner, task, image)
            except checkpoint.SnapshotError as exc:
                if negative != "1" or str(exc) != "Rootfs snapshot exceeds byte budget":
                    raise
                # This one pinned-runtime negative result is expected ONLY
                # when actual evidence proves the hidden default filestore;
                # any changed failure, diagnostic failure, or published
                # partial generation stays red.
                measured = diagnose_budget(image, tag)
                entries = measured["added_synthetic_layer_tar_metadata"]
                filestores = [entry for entry in entries
                              if re.fullmatch(r"\.gvisor\.filestore\.[0-9a-f]{64}", entry["name"])
                              and entry["type"] == "0"
                              and entry["logical_bytes"] == checkpoint.MAX_ROOTFS_BYTES]
                assert measured["base_diff_id_prefix_match"]
                assert measured["committed_diff_id_count"] == measured["base_diff_id_count"] + 1
                assert measured["committed_minus_base_size_bytes"] == checkpoint.MAX_ROOTFS_BYTES
                assert measured["rootfs_archive_bytes"] > checkpoint.MAX_ROOTFS_BYTES
                assert len(filestores) == 1
                assert not os.path.lexists(current) and not os.path.lexists(previous)
                print("PASS: expected default root:self negative (hidden 1 GiB filestore, no snapshot published)", flush=True)
                return
            if negative == "1":
                raise AssertionError("Unexpected default-overlay snapshot success; review pinned runtime")
            assert current.is_file() and not previous.exists()
            checkpoint.verify_snapshot(current, key, owner, task, image)
            docker("exec", name, "python3", "-I", "-B", "-c",
                   f"from pathlib import Path; Path({marker!r}).write_text('generation-2')")
            runner.save_verified_desktop_rootfs(name, directory, key, owner, task, image)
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
            # A real retired task must not recreate its task image or encrypted
            # generations. Retain one isolated, exact-labeled synthetic
            # container to exercise the real late-commit admission.
            late_name,_=run(image,"import time; time.sleep(900)",detach=True)
            key_file=directory/"hosted-retirement-key"
            key_file.write_bytes(key)
            key_file.chmod(0o600)
            os.environ["DOT_DESKTOP_STATE_DIR"]=str(directory)
            os.environ["DOT_DESKTOP_STATE_KEY_FILE"]=str(key_file)
            late_id=lifecycle.inspect_desktop_container(late_name)["container_id"]
            # Controlled old behavior on the exact same real container: the
            # prior deletion had no orphan scan, so omit only the newly added
            # removal helper. It must ACK while the actual full ID survives.
            remove_exact=lifecycle.remove_owned_task_containers
            lifecycle.remove_owned_task_containers=lambda candidate_owner,candidate_task:[]
            try:
                old_ack=runner.desktop_command(owner,task,"delete_task_state",{},manual=True)
            finally:
                lifecycle.remove_owned_task_containers=remove_exact
            assert old_ack["ok"] is True and runner.desktop_task_retired(owner,task)
            old_orphan=lifecycle.inspect_owned_task_container_id(late_id,owner,task)
            assert old_orphan["name"]==late_name
            assert docker("inspect","--format","{{.State.Running}}",late_id)=="true"
            print("CONTROL: old omitted orphan cleanup ACKed while real exact task container remained running:",late_id,flush=True)

            # Same owner, distinct task: actual unrelated container must stay
            # alive when the exact retired task cleanup retries.
            other_task=str(uuid.uuid4())
            other_name="dot-"+uuid.uuid4().hex
            names.append(other_name)
            other_labels[other_name]={**labels,lifecycle.TASK_LABEL:other_task}
            other_argv=runner.desktop_sandbox_command(other_name,image,owner,other_task,image)
            idx=other_argv.index(image)
            docker(*other_argv[1:idx],"--detach",image,"--signal=KILL","900s",
                   "python3","-I","-B","-c","import time; time.sleep(900)")
            other_id=lifecycle.inspect_desktop_container(other_name)["container_id"]
            retired=runner.desktop_command(owner,task,"delete_task_state",{},manual=True)
            assert retired["ok"] is True and runner.desktop_task_retired(owner,task)
            assert not current.exists() and not previous.exists()
            assert lifecycle._inspect_image_for_cleanup(tag) is None
            gone=subprocess.run(["docker","inspect","--type","container",late_id],
                                capture_output=True,text=True,timeout=20)
            assert gone.returncode!=0 and "No such" in gone.stderr
            other_info=lifecycle.inspect_owned_task_container_id(other_id,owner,other_task)
            assert other_info["name"]==other_name
            assert docker("inspect","--format","{{.State.Running}}",other_id)=="true"
            assert not lifecycle.list_owned_task_container_ids(owner,task)
            print("PASS: actual exact retired orphan ID absent; unrelated real same-owner different-task ID still running",flush=True)
            try:
                runner.save_verified_desktop_rootfs(late_name,directory,key,owner,task,image)
            except runner.SessionMissing:
                pass
            else:
                raise AssertionError("Retired task accepted actual late rootfs commit")
            assert not current.exists() and not previous.exists()
            assert lifecycle._inspect_image_for_cleanup(tag) is None
            remove_container(late_name)
            try:
                runner.desktop_rootfs_restore_image(owner,task,image)
            except runner.SessionMissing:
                pass
            else:
                raise AssertionError("Retired task accepted actual late rootfs load")
            assert not current.exists() and not previous.exists()
            assert lifecycle._inspect_image_for_cleanup(tag) is None
            print("PASS: actual task retirement cleared both generations; late commit/load refused without recreating snapshot or Docker tag",flush=True)
        finally:
            for name in names:
                remove_container(name)
            remove_image()
            checkpoint.clear_snapshot(directory, owner, task)


if __name__ == "__main__":
    main()
