#!/usr/bin/env bash
# Run on the dedicated Docker host that owns the Dot compute runner.
# This is an actual runsc execution probe, not a static configuration check.
set -euo pipefail

: "${DOT_CODE_IMAGE:?Set DOT_CODE_IMAGE to a pinned image digest}"
: "${DOT_BROWSER_IMAGE:?Set DOT_BROWSER_IMAGE to a pinned image digest}"
: "${DOT_BROWSER_SESSION_IMAGE:?Set DOT_BROWSER_SESSION_IMAGE to a pinned image digest}"
: "${DOT_DESKTOP_SESSION_IMAGE:?Set DOT_DESKTOP_SESSION_IMAGE to a pinned image digest}"

# Validate the entire candidate set before contacting Docker or starting any
# probe. These are immutable, locally available images, not mutable tags.
for image in "$DOT_CODE_IMAGE" "$DOT_BROWSER_IMAGE" "$DOT_BROWSER_SESSION_IMAGE" "$DOT_DESKTOP_SESSION_IMAGE"; do
  if [[ ! "$image" =~ ^[a-zA-Z0-9][a-zA-Z0-9./:_-]*@sha256:[0-9a-f]{64}$ ]]; then
    echo "FAIL: Dot image must be pinned by sha256 digest" >&2
    exit 2
  fi
done

# A broken daemon/runtime or a hung in-container resolver must not make this
# acceptance probe wait forever. GNU timeout is required on the Linux host.
probe_seconds="${DOT_GVISOR_PROBE_TIMEOUT_SECONDS:-90}"
if [[ ! "$probe_seconds" =~ ^[1-9][0-9]{0,2}$ ]] || (( probe_seconds > 300 )); then
  echo "FAIL: DOT_GVISOR_PROBE_TIMEOUT_SECONDS must be an integer from 1 to 300" >&2
  exit 2
fi
if ! type -P timeout >/dev/null; then
  echo "FAIL: GNU timeout is required to bound Docker acceptance probes" >&2
  exit 2
fi

probe_label="chat2api.dot.acceptance-probe"
probe_token=""
probe_name=""

cleanup_probe() {
  local rc=$? identity id token
  trap - EXIT
  if [[ -n "$probe_name" ]]; then
    # The Docker CLI may have timed out while the daemon kept the container.
    # Inspect the unique name, then remove only the exact ID with our label;
    # never remove by a name which may now identify another operator task.
    if identity=$(timeout --kill-after=5s 15s docker inspect --type container \
        --format '{{.Id}} {{index .Config.Labels "chat2api.dot.acceptance-probe"}}' "$probe_name" 2>/dev/null); then
      read -r id token <<< "$identity"
      if [[ "$id" =~ ^[0-9a-f]{64}$ && "$token" == "$probe_token" && "$identity" == "$id $token" ]]; then
        if timeout --kill-after=5s 15s docker rm -f "$id" >/dev/null; then
          echo "Cleaned up failed acceptance probe $probe_name" >&2
        else
          echo "WARNING: could not remove failed acceptance probe $probe_name; inspect it on the dedicated host" >&2
        fi
      else
        echo "WARNING: cannot establish ownership of $probe_name; no container removed" >&2
      fi
    else
      echo "WARNING: could not verify cleanup of $probe_name; inspect it on the dedicated host if it remains" >&2
    fi
  fi
  exit "$rc"
}
trap cleanup_probe EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

run_probe() {
  local rc
  probe_token=$(python3 -c 'import uuid; print(uuid.uuid4().hex)')
  probe_name="chat2api-dot-acceptance-$probe_token"
  if timeout --kill-after=5s "${probe_seconds}s" docker run --rm \
      --name "$probe_name" --label "$probe_label=$probe_token" "$@"; then
    probe_name=""
    probe_token=""
  else
    rc=$?
    echo "FAIL: Docker acceptance probe $probe_name exited with status $rc" >&2
    return "$rc"
  fi
}

timeout --kill-after=5s "${probe_seconds}s" docker info --format '{{json .Runtimes}}' | python3 -c '
import json,sys
runtimes=json.load(sys.stdin)
if not isinstance(runtimes,dict) or "runsc" not in runtimes:
    raise SystemExit("FAIL: Docker does not advertise the gVisor runsc runtime")
print("PASS: Docker advertises runsc")
'

# A persistent desktop must use the separately verified runtime. Ordinary
# code/browser probes always retain the default runsc runtime.
desktop_runtime=runsc
if [[ "${DOT_DESKTOP_ROOTFS_ENABLED:-0}" == 1 ]]; then
  script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
  desktop_runtime=$(python3 "$script_dir/dot_rootfs_runtime.py")
  [[ "$desktop_runtime" == runsc-dot-rootfs ]]
fi

readonly_probe='
import os,socket
assert os.getuid()==65532, "sandbox is not running as the unprivileged UID"
with open("/proc/self/status",encoding="ascii") as stream:
    cap_eff=next(line.split()[1] for line in stream if line.startswith("CapEff:"))
assert int(cap_eff,16)==0, "sandbox has effective Linux capabilities"
with open("/proc/mounts",encoding="ascii") as stream:
    root_mount=next(row.split() for row in stream if len(row.split())>=4 and row.split()[1]=="/")
assert "ro" in root_mount[3].split(","), "sandbox root filesystem is writable"
with open("/tmp/chat2api-dot-gvisor-probe","w",encoding="ascii") as stream:
    stream.write("tmpfs-ok")
try:
    socket.getaddrinfo("example.com",443,type=socket.SOCK_STREAM)
except OSError:
    pass
else:
    raise AssertionError("networkless sandbox unexpectedly resolved public DNS")
try:
    socket.create_connection(("1.1.1.1",443),timeout=1)
except OSError:
    pass
else:
    raise AssertionError("networkless sandbox unexpectedly reached the public network")
print("PASS: uid, capabilities, read-only root, bounded tmpfs and network isolation")
'

desktop_probe='
import os,socket
assert os.getuid()==65532, "desktop is not running as the unprivileged UID"
with open("/proc/self/status",encoding="ascii") as stream:
    cap_eff=next(line.split()[1] for line in stream if line.startswith("CapEff:"))
assert int(cap_eff,16)==0, "desktop has effective Linux capabilities"
with open("/proc/mounts",encoding="ascii") as stream:
    root_mount=next(row.split() for row in stream if len(row.split())>=4 and row.split()[1]=="/")
assert "ro" not in root_mount[3].split(","), "desktop rootfs is not writable"
root="/home/dot"
assert os.path.isdir(root) and os.access(root,os.W_OK), "persistent desktop home is not writable"
probe=os.path.join(root,".gvisor-rootfs-probe")
with open(probe,"w",encoding="ascii") as stream:
    stream.write("rootfs-ok")
with open(probe,encoding="ascii") as stream:
    assert stream.read()=="rootfs-ok"
os.unlink(probe)
try:
    socket.getaddrinfo("example.com",443,type=socket.SOCK_STREAM)
except OSError:
    pass
else:
    raise AssertionError("networkless desktop unexpectedly resolved public DNS")
try:
    socket.create_connection(("1.1.1.1",443),timeout=1)
except OSError:
    pass
else:
    raise AssertionError("networkless desktop unexpectedly reached the public network")
print("PASS: writable task rootfs, unprivileged UID, zero capabilities and network isolation")
'

for image in "$DOT_CODE_IMAGE" "$DOT_BROWSER_IMAGE" "$DOT_BROWSER_SESSION_IMAGE"; do
  echo "Checking read-only gVisor isolation for $image"
  run_probe --pull=never --runtime=runsc --network=none --read-only --init \
    --cap-drop=ALL --security-opt=no-new-privileges --user=65532:65532 \
    --pids-limit=32 --memory=64m --memory-swap=64m --cpus=0.25 \
    --tmpfs /tmp:rw,nosuid,nodev,noexec,size=8m,mode=1777 \
    --entrypoint python3 "$image" -I -B -c "$readonly_probe"
done

echo "Checking writable task-scoped rootfs under gVisor for $DOT_DESKTOP_SESSION_IMAGE"
run_probe --pull=never --runtime=runsc --network=none --init \
  --cap-drop=ALL --security-opt=no-new-privileges --user=65532:65532 \
  --pids-limit=128 --memory=512m --memory-swap=512m --cpus=1 \
  --tmpfs /tmp:rw,nosuid,nodev,noexec,size=96m,mode=1777 \
  --entrypoint python3 "$DOT_DESKTOP_SESSION_IMAGE" -I -B -c "$desktop_probe"

echo "PASS: all configured Dot images executed under gVisor with the required isolation boundary"
