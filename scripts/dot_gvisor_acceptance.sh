#!/usr/bin/env bash
# Run on the dedicated Docker host that owns the Dot compute runner.
# This is an actual runsc execution probe, not a static configuration check.
set -euo pipefail

: "${DOT_CODE_IMAGE:?Set DOT_CODE_IMAGE to a pinned image digest}"
: "${DOT_BROWSER_IMAGE:?Set DOT_BROWSER_IMAGE to a pinned image digest}"
: "${DOT_BROWSER_SESSION_IMAGE:?Set DOT_BROWSER_SESSION_IMAGE to a pinned image digest}"
: "${DOT_DESKTOP_SESSION_IMAGE:?Set DOT_DESKTOP_SESSION_IMAGE to a pinned image digest}"

docker info --format '{{json .Runtimes}}' | python3 -c '
import json,sys
runtimes=json.load(sys.stdin)
if not isinstance(runtimes,dict) or "runsc" not in runtimes:
    raise SystemExit("FAIL: Docker does not advertise the gVisor runsc runtime")
print("PASS: Docker advertises runsc")
'

probe='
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
print("PASS: uid, capabilities, read-only root, writable bounded tmpfs, DNS isolation and network isolation")
'

for image in "$DOT_CODE_IMAGE" "$DOT_BROWSER_IMAGE" "$DOT_BROWSER_SESSION_IMAGE" "$DOT_DESKTOP_SESSION_IMAGE"; do
  if [[ ! "$image" =~ ^[a-zA-Z0-9][a-zA-Z0-9./:_-]*@sha256:[0-9a-f]{64}$ ]]; then
    echo "FAIL: Dot image must be pinned by sha256 digest" >&2
    exit 2
  fi
  echo "Checking gVisor isolation for $image"
  docker run --rm --pull=never --runtime=runsc --network=none --read-only --init \
    --cap-drop=ALL --security-opt=no-new-privileges --user=65532:65532 \
    --pids-limit=32 --memory=64m --memory-swap=64m --cpus=0.25 \
    --tmpfs /tmp:rw,nosuid,nodev,noexec,size=8m,mode=1777 \
    --entrypoint python3 "$image" -I -B -c "$probe"
done

echo "PASS: all configured Dot images executed under gVisor with the required isolation boundary"
