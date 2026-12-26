#!/usr/bin/env bash
# CI ONLY: never install/reconfigure a production or self-hosted Docker daemon.
set -euo pipefail
# Preserve errexit inside build_candidate command substitutions.
shopt -s inherit_errexit

if [[ "${GITHUB_ACTIONS:-}" != true || "${RUNNER_ENVIRONMENT:-}" != github-hosted ||
      "${RUNNER_OS:-}" != Linux || "${RUNNER_ARCH:-}" != X64 ]]; then
  echo "FAIL: this lane requires an ephemeral GitHub-hosted Linux x64 runner" >&2
  exit 2
fi
# The GitHub-hosted VM's own Unix socket, not a forwarded/remote daemon.
if [[ -n "${DOCKER_HOST:-}" || -n "${DOCKER_CONTEXT:-}" ]] ||
    [[ "$(docker context inspect --format '{{.Endpoints.docker.Host}}')" != unix:///var/run/docker.sock ]]; then
  echo "FAIL: hosted acceptance requires the local Docker daemon" >&2
  exit 2
fi

# Official point-release tarball (includes runsc plus its required sidecars).
# https://github.com/gvisor/gvisor/releases/tag/release-20261226.0
# Digest from GitHub Release asset metadata for gvisor-x86_64.tar.bz2.
readonly runtime_release='release-20261226.0'
readonly runtime_sha='6b8ecf65d857759fb55a8dbf265d902873a4156de016e6c7185813b7985209a2'
# Official Docker image manifests, linux/amd64, from docker-library/repo-info.
readonly python_image='python@sha256:c0f2c86bffc717a7b42cb53ff6022ff5f51f25f355ef496fca4b06b316e78fcd'
readonly registry_image='registry@sha256:95c869e56b878d8b286aaac5ae39772c9ce0bb4fbfff740ab105ed4e3495f78e'

scratch=$(mktemp -d)
registry_id=""
cleanup() {
  local rc=$?
  trap - EXIT
  if [[ "$registry_id" =~ ^[a-f0-9]{64}$ ]]; then
    docker rm -f "$registry_id" >/dev/null || rc=1
  fi
  rm -rf -- "$scratch"
  exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# Fetch only a known upstream asset and verify bytes before extraction or sudo.
archive="$scratch/gvisor.tar.bz2"
curl --fail --show-error --silent --location --proto '=https' --proto-redir '=https' \
  --connect-timeout 15 --max-time 180 --output "$archive" \
  "https://github.com/gvisor/gvisor/releases/download/$runtime_release/gvisor-x86_64.tar.bz2"
printf '%s  %s\n' "$runtime_sha" "$archive" | sha256sum --check --strict
mkdir "$scratch/runtime"
tar -xjf "$archive" --no-same-owner -C "$scratch/runtime"
test -x "$scratch/runtime/runsc"
test -d "$scratch/runtime/gvisor-bin"
# From this point only pinned, verified upstream binaries receive sudo.
# /opt can be runner-owned on hosted Ubuntu. Do not relax the production
# guard or chmod any existing parent: use a fresh directory beneath a
# verified canonical root-owned system ancestry.
readonly runtime_dir=/usr/libexec/chat2api-hosted-gvisor
python3 - "$runtime_dir" <<'PY'
import os
from pathlib import Path
import stat
import sys

target = Path(sys.argv[1])
if os.path.lexists(target):
    raise SystemExit("FAIL: dedicated hosted runtime directory already exists")
for parent in target.parents:
    meta = parent.stat()
    mode = stat.S_IMODE(meta.st_mode)
    print(f"Hosted runtime parent: {parent} uid={meta.st_uid} mode={mode:04o}", flush=True)
    if (parent.resolve(strict=True) != parent or not stat.S_ISDIR(meta.st_mode)
            or meta.st_uid != 0 or mode & 0o022):
        raise SystemExit("FAIL: hosted runtime install ancestry is not trusted")
PY
sudo mkdir --mode=0755 -- "$runtime_dir"
sudo cp -a "$scratch/runtime/." "$runtime_dir/"
# Only our newly created, previously absent directory is modified.
sudo chown -R root:root "$runtime_dir"
sudo chmod -R a+rX,go-w "$runtime_dir"
readonly runsc="$runtime_dir/runsc"
# The tarball was already checked against the pinned release hash. Confirm
# installed binary bytes too, then execute the unmodified production verifier.
source_sha=$(sha256sum "$scratch/runtime/runsc" | cut -d ' ' -f1)
installed_sha=$(sha256sum "$runsc" | cut -d ' ' -f1)
[[ "$source_sha" =~ ^[0-9a-f]{64}$ && "$installed_sha" == "$source_sha" ]]
printf 'Verified installed runsc executable SHA256=%s\n' "$installed_sha"
python3 - "$runsc" <<'PY'
import sys
from scripts.dot_rootfs_runtime import verify_executable
identity = verify_executable(sys.argv[1], check_version=True)
print("PASS: production executable ancestry/identity verifier", identity.path)
PY
"$runsc" --version
sudo "$runsc" install
sudo systemctl reload docker
# Explicitly verify that Docker maps runsc to the installed runtime executable.
docker info --format '{{json .Runtimes}}' | python3 -c '
import json, os, sys
runtime = json.load(sys.stdin).get("runsc")
if not isinstance(runtime, dict) or os.path.realpath(runtime.get("path", "")) != sys.argv[1]:
    raise SystemExit("FAIL: expected Docker runtime points to pinned runsc binary")
print("PASS: Docker registered the verified runsc runtime")
' "$runsc"

# No credentials, external image publication or production artifacts:
# a local registry exists only to materialize exact manifest digests for the
# differently built images. It listens only on 127.0.0.1.
docker pull --platform linux/amd64 "$python_image"
docker pull --platform linux/amd64 "$registry_image"
registry_id=$(docker run --detach --pull=never --runtime=runc \
  --publish '127.0.0.1::5000' "$registry_image")
[[ "$registry_id" =~ ^[a-f0-9]{64}$ ]]
local_registry=$(docker port "$registry_id" 5000/tcp)
[[ "$local_registry" =~ ^127\.0\.0\.1:[0-9]+$ ]]
for attempt in {1..20}; do
  if curl --noproxy '*' --fail --silent --max-time 2 "http://$local_registry/v2/" >/dev/null; then
    break
  fi
  sleep 1
done
curl --noproxy '*' --fail --silent --show-error --max-time 2 "http://$local_registry/v2/" >/dev/null

build_candidate() {
  local kind=$1 dockerfile=$2 tag digest original_id
  tag="$local_registry/chat2api-dot-$kind:hosted"
  # Keep the checkout's Dockerfile logic and context exact, changing ONLY the
  # existing mutable base reference into the upstream amd64 digest.
  [[ "$(head -n 1 "$dockerfile")" == 'FROM python:3.12-slim' ]] || {
    echo "FAIL: unexpected base declaration in $dockerfile" >&2
    return 2
  }
  { printf 'FROM %s\n' "$python_image"; tail -n +2 "$dockerfile"; } \
    | docker build --platform linux/amd64 --pull=false -f - -t "$tag" dot_compute >&2
  original_id=$(docker image inspect --format '{{.Id}}' "$tag")
  [[ "$original_id" =~ ^sha256:[a-f0-9]{64}$ ]]
  # Capture the manifest digest from the successful push to the loopback
  # registry, then pull the exact immutable manifest and verify its image ID.
  docker push "$tag" | tee "$scratch/$kind.push" >&2
  digest=$(sed -nE 's/^hosted: digest: (sha256:[a-f0-9]{64}) size: [0-9]+$/\1/p' "$scratch/$kind.push")
  [[ "$digest" =~ ^sha256:[a-f0-9]{64}$ ]]
  local pinned="${tag%:hosted}@$digest"
  docker pull --platform linux/amd64 "$pinned" >&2
  [[ "$(docker image inspect --format '{{.Id}}' "$pinned")" == "$original_id" ]]
  printf '%s\n' "$pinned"
}
# No project code-image Dockerfile exists; the runner's Python code lane uses
# the exact official Python image as a hosted candidate, not a production image.
export DOT_CODE_IMAGE="$python_image"
DOT_BROWSER_IMAGE=$(build_candidate browser dot_compute/Dockerfile.browser)
export DOT_BROWSER_IMAGE
DOT_BROWSER_SESSION_IMAGE=$(build_candidate session dot_compute/Dockerfile.session)
export DOT_BROWSER_SESSION_IMAGE
DOT_DESKTOP_SESSION_IMAGE=$(build_candidate desktop dot_compute/Dockerfile.desktop)
export DOT_DESKTOP_SESSION_IMAGE


# Preserve exact provenance in job logs. A failing probe cannot print PASS
# or write a successful job summary; never substitute runc for this probe.
git rev-parse HEAD
printf 'runsc release=%s sha256=%s\ncode=%s\nbrowser=%s\nsession=%s\ndesktop=%s\n' \
  "$runtime_release" "$runtime_sha" "$DOT_CODE_IMAGE" "$DOT_BROWSER_IMAGE" \
  "$DOT_BROWSER_SESSION_IMAGE" "$DOT_DESKTOP_SESSION_IMAGE"
# Report hosted resource context without changing the real gate's limits.
echo "Hosted resource context before four isolation probes:"
grep -E '^(MemTotal|MemAvailable|SwapTotal|SwapFree):' /proc/meminfo
if [[ -r /sys/fs/cgroup/memory.current ]]; then
  printf 'hosted cgroup memory.current='; cat /sys/fs/cgroup/memory.current
fi
df -P -B1 "$scratch"
bash scripts/dot_gvisor_acceptance.sh
# The extra control image is deliberately materialized only AFTER the same
# four-image isolation gate and its unchanged resource ceilings.
# Controlled old-font differential: reconstruct the exact earlier Dockerfile
# by removing ONLY the added bitmap-font package. Require its known Git blob
# digest before building either GUI comparison against this baseline.
old_font_dockerfile="$scratch/Dockerfile.desktop.old-font"
[[ "$(grep -Fc ' xfonts-base ' dot_compute/Dockerfile.desktop)" == 1 ]]
sed 's/ xfonts-base / /' dot_compute/Dockerfile.desktop > "$old_font_dockerfile"
[[ "$(git hash-object "$old_font_dockerfile")" == a578ecb9269741ff681ff4eb9b2f5143027109a1 ]]
DOT_HOSTED_OLD_FONT_DESKTOP_IMAGE=$(build_candidate desktop-old-font "$old_font_dockerfile")
export DOT_HOSTED_OLD_FONT_DESKTOP_IMAGE
printf 'Verified old-font Dockerfile blob=%s candidate=%s\n' "$(git hash-object "$old_font_dockerfile")" "$DOT_HOSTED_OLD_FONT_DESKTOP_IMAGE"
echo "Hosted resource context after old-font control image:"
grep -E '^(MemTotal|MemAvailable|SwapTotal|SwapFree):' /proc/meminfo
if [[ -r /sys/fs/cgroup/memory.current ]]; then
  printf 'hosted cgroup memory.current='; cat /sys/fs/cgroup/memory.current
fi
df -P -B1 "$scratch"
# The pinned candidate is already pulled locally. Pass only that immutable
# identity to the separate hosted rootfs gate; the loopback registry is then
# removed and no network registry is required during rootfs restoration.
printf 'DOT_DESKTOP_SESSION_IMAGE=%s\nDOT_HOSTED_OLD_FONT_DESKTOP_IMAGE=%s\n' \
  "$DOT_DESKTOP_SESSION_IMAGE" "$DOT_HOSTED_OLD_FONT_DESKTOP_IMAGE" >> "$GITHUB_ENV"
printf '%s\n' 'Hosted candidate isolation passed; NOT production compute-host acceptance.' \
  >> "$GITHUB_STEP_SUMMARY"
