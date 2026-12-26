# Dot compute runner deployment

The Dot compute runner is a separate, operator-owned host process. It is not
started inside the Web Chat API container. It launches short-lived, networkless
browser, code and desktop sandboxes through the host Docker daemon and requires
the gVisor runtime named `runsc`.

**Security boundary:** do not mount `/var/run/docker.sock` into the API container.
Only mount the runner's Unix-socket directory read-only. The runner itself has
Docker-daemon access and must run on a dedicated, trusted compute host.

## 1. Host prerequisites

- Linux host with Docker Engine and the `runsc` runtime installed and registered.
- Python 3 with the project dependencies needed by `scripts/dot_compute_runner.py`
  (including `cryptography`).
- The API container and runner on the same host, or on a host with a supported
  local shared socket mount. This implementation does not expose the runner over TCP.
- Immutable, digest-pinned images for each enabled provider.

Verify the runtime before starting the runner:

```sh
docker info --format '{{json .Runtimes}}'
```

The output must include `runsc`. The runner fails closed if it is missing; it
never falls back to `runc`.

## 2. Create private persistent state

Use a durable host filesystem. The directory and 32-byte key files must be
owned by the runner process user, with directory mode `0700` and key mode
`0600`. Do not regenerate existing keys during an upgrade: losing a key makes
its encrypted browser/desktop checkpoints unreadable.

Example when the runner runs as root:

```sh
install -d -m 0700 /var/lib/chat2api-dot/browser-state
install -d -m 0700 /var/lib/chat2api-dot/desktop-state
install -d -m 0700 /opt/chat2api/data/dot-compute

test -e /var/lib/chat2api-dot/browser-state.key || (umask 077; head -c 32 /dev/urandom > /var/lib/chat2api-dot/browser-state.key)
test -e /var/lib/chat2api-dot/desktop-state.key || (umask 077; head -c 32 /dev/urandom > /var/lib/chat2api-dot/desktop-state.key)
chmod 600 /var/lib/chat2api-dot/browser-state.key /var/lib/chat2api-dot/desktop-state.key
chmod 700 /opt/chat2api/data/dot-compute
```

Back up the state directories and their matching keys together, using an
encrypted backup. The API container does not need access to these keys.

## 3. Configure the runner

Copy `scripts/dot_compute_runner.env.example` to
`/etc/chat2api/dot-compute.env`. Replace every image placeholder with a real
64-hex SHA-256 digest from the trusted image build. Do not use mutable tags.

Set `DOT_RUNNER_SOCKET` to the absolute host path
`/opt/chat2api/data/dot-compute/compute.sock`. The socket parent must exist,
be owned by the runner process user, and not be world-writable.

Enable only the providers and capabilities that are actually deployed:

- `DOT_BROWSER_SESSION_ENABLED=1` requires browser state directory/key settings.
- `DOT_DESKTOP_SESSION_ENABLED=1` requires a digest-pinned desktop image.
- `DOT_DESKTOP_PERSISTENCE_ENABLED=1` additionally requires the desktop state
  directory and key file.
- Full-rootfs persistence is disabled by default. `DOT_DESKTOP_ROOTFS_ENABLED=1`
  additionally requires the rebuilt desktop image carrying
  `chat2api.dot.rootfs-ready=1`, `DOT_DESKTOP_ROOTFS_RUNTIME=runsc-dot-rootfs`
  and the dedicated runtime configuration below. The rootfs key is derived
  from the existing desktop state key with a separate domain-separated context.
- `DOT_DESKTOP_AUTOSAVE_ENABLED=1` enables periodic encrypted workspace saves.
- Keep `DOT_DESKTOP_AGENT_INPUT_ENABLED=0` unless the separate visual-input
  authorization flow has been reviewed and explicitly enabled.

### Dedicated runtime for persistent desktop rootfs

The ordinary `runsc` runtime must retain its default overlay policy.
[gVisor's filesystem guide](https://gvisor.dev/docs/user_guide/filesystem/#filesystem-overlay)
explains that its default self-backed rootfs overlay keeps application
modifications in a hidden backing file rather than Docker's container layer.
A real hosted test found that even a tiny file committed a 1 GiB filestore
instead of a portable task filesystem. Do not remove that file from an
archive or increase the snapshot quota to mask the error.

On the **dedicated compute host only**, manually register a separate
runtime alias with the same trusted, previously verified runsc executable
and exactly the supported `--overlay2=none` option. This lets changes reach
Docker's own task-scoped copy-on-write layer, while ordinary code, browser
and nonpersistent desktop sandboxes retain `runsc`. There are still no
host bind mounts, no host network, no effective capabilities and no
privileged sandbox processes. For example, using a canonical root-owned
absolute installation path verified by the operator:

```sh
# Review the daemon configuration and existing workloads before any reload.
# Do not reconfigure the ordinary runtime or install on the public API host.
sudo /usr/local/bin/runsc install --runtime=runsc-dot-rootfs -- --overlay2=none
sudo systemctl reload docker
docker info --format '{{json .Runtimes}}'
```

Both entries must advertise the same literal canonical absolute executable
path (no relative names or symlinks), and the alias must report exactly
`runtimeArgs: ["--overlay2=none"]`. The ordinary runtime must report missing
or empty runtimeArgs (default), or exactly `["--overlay2=root:self"]`.
The executable and parent directories must be owned by root and not writable
by group or others. Unsupported, missing, ambiguous or altered configurations
fail closed; changing the verified binary requires a runner restart.

After this configuration is verified, explicitly opt in:

```dotenv
DOT_DESKTOP_PERSISTENCE_ENABLED=1
DOT_DESKTOP_ROOTFS_ENABLED=1
DOT_DESKTOP_ROOTFS_RUNTIME=runsc-dot-rootfs
```

The read-only preflight can be run from the checkout with that environment:

```sh
DOT_DESKTOP_ROOTFS_RUNTIME=runsc-dot-rootfs python3 scripts/dot_rootfs_runtime.py
```

Startup verifies the live Docker runtime inventory before creating the
runner socket or recovering abandoned containers. Rootfs runs, saves and
restores recheck runtime identity; a live or orphaned container with a
different runtime or owner/task/base-image identity is not committed.
Do not remove such a container merely to silence a failed recovery: preserve
it for operator diagnosis. A host with ordinary runsc alone can still use
non-rootfs features with rootfs persistence explicitly disabled.

The runner's user needs Docker-daemon access. Membership in the Docker group is
effectively root access; isolate this runner from the public API process.

Long-running Dot tasks renew their exact database lease every 30 seconds while
the task remains running. A pause request keeps the current wave alive until its
safe checkpoint commits; a stop request prevents further renewal. A process
restart stops renewal, and uncertain browser/device actions are never replayed.

## 4. Configure the API container

In the API container's `.env`, set:

```dotenv
CHAT2API_DOT_COMPUTE_SOCKET=/run/chat2api-dot/compute.sock
CHAT2API_DOT_COMPUTE_REVISION=dot-compute-v1
CHAT2API_DOT_COMPUTE_PROVIDERS=browser,code,browser_session,desktop_session
CHAT2API_DOT_DESKTOP_VISION_ENABLED=0
```

The repository's Compose file mounts `./data/dot-compute` at
`/run/chat2api-dot:ro`. The runner writes the socket on the host at
`./data/dot-compute/compute.sock`; the API container can connect to it but
cannot create or replace socket files. The API container receives no Docker
socket or desktop state keys.

If using a different host directory, update both the Compose bind mount and
`DOT_RUNNER_SOCKET`/ `CHAT2API_DOT_COMPUTE_SOCKET` consistently.

## 5. Start and verify

Install the sample unit from `scripts/dot_compute_runner.service.example`
as `/etc/systemd/system/chat2api-dot-compute.service`, adjust its paths and
environment file, then:

```sh
systemctl daemon-reload
systemctl enable --now chat2api-dot-compute
docker compose up -d
```

Check the runner service logs and verify that the Unix socket exists. The API
will report the compute provider as unavailable until the socket is a real
Unix socket and the configured provider is enabled. A missing socket does not
fall back to an in-process or unsandboxed executor.

## 6. Session duration and resource ceilings

The runner admits at most two browser/desktop containers concurrently. Each
container is restricted to 512 MiB memory, one CPU, 128 processes, dropped
Linux capabilities and a fully disabled network namespace. Code, browser-tool
and browser-session containers retain read-only root filesystems. The desktop
container uses a writable task-local Docker layer only when
`DOT_DESKTOP_ROOTFS_ENABLED=1` and the pinned image advertises
`chat2api.dot.rootfs-ready=1`; otherwise it remains in legacy read-only mode.
Its persistent HOME is under `/home/dot`; runtime, cache, XDG config, SSH/GPG,
keyrings, KWallet and shell-history paths are bounded tmpfs mounts and are not
included in rootfs commits. Public web egress is not enabled by this runner.

On every runner process start, all containers carrying the dedicated ephemeral label are enumerated and removed before the Unix socket begins accepting work. Unexpected names or unverified removals abort startup rather than leaking an untracked container.\n\nBrowser and desktop sessions have a 15-minute idle deadline and a four-hour
absolute lifetime. The container's `timeout` is derived from the same
`SESSION_LIFETIME` value used by the reaper, so the process cannot silently
outlive the runner's cleanup policy. Idle or absolute expiry triggers
container teardown. Browser profile and desktop workspace checkpoints can be
restored into a fresh bounded container; live processes and unsaved window
state are not replayed. If container removal cannot be verified, the runner
poisons the capacity slot and refuses to start another session rather than
assuming cleanup succeeded.

## 7. Persistence and recovery boundary

With rootfs mode enabled, the encrypted rootfs snapshot persists the desktop HOME/workspace below
`/home/dot/workspace` in the task container's writable layer. Docker commit
captures the complete writable rootfs layer (system and user-space changes)
while excluding mounted tmpfs paths. The runner exports the committed image
with `docker save` and encrypts it in authenticated chunks. The encrypted
rootfs is bound to the exact owner/task/base-image digest, and the runner keeps
the latest and previous authenticated generations. Restore verifies the
complete archive before piping it to `docker load`; corrupt snapshots never
fall back silently to the base image.
The base image must carry `chat2api.dot.rootfs-ready=1`.

SSH/GPG directories, keyrings, KWallet, XDG config, runtime/cache and shell
history remain ephemeral tmpfs mounts and are not committed. The separately
encrypted workspace checkpoint retains the allowlisted Mousepad, PCManFM and
GTK 3 configuration plus app/window layout metadata; restore reapplies that
metadata without overwriting configuration already present in the rootfs.
The desktop remains unprivileged (`65532:65532`), has no Linux capabilities,
no host mounts and no network access. Rootfs persistence does not restore live
process memory, open unsaved buffers or running services; fixed allowlisted
apps are reopened from saved metadata.

The Dot workspace Files tab reads only the authenticated task checkpoint. Its
index exposes relative paths, entry types and sizes, never host paths or file
contents. Downloads require the same authenticated owner and task, accept only
an exact validated workspace path, and return regular files as
`application/octet-stream` with content sniffing disabled. The API enforces
the same 24 MiB workspace budget and does not expose directory or symlink
entries as downloadable files. Saving and closing a desktop is still an
explicit manual action; autosave remains separately governed by its operator
lease and can be revoked.

Each task keeps the latest encrypted checkpoint and one previous
authenticated generation. A new generation is written through an fsynced
temporary file and atomic rename; the prior valid generation is atomically
copied to a task-bound `.prev` file before replacing the current head. If the
current head fails authentication or schema validation, restore falls back to
the previous generation and reports that recovery occurred. Explicit task
deletion removes both generations, including when the encryption key is lost,
while preserving the existing owner/task path and permission checks.

The base desktop image is pinned by digest and declares the rootfs-ready
contract. A rootfs snapshot is task-scoped encrypted data, not a trusted
globally reusable base image: restore checks owner, task and the exact base
digest, and launches it only inside the same gVisor/no-network/no-capabilities
boundary. Host-level changes, mounted tmpfs data and live process memory are
never persisted.

This guide describes configuration only. It does not claim a live deployment
or real Worker/browser acceptance; those must be verified on the operator's
actual host after configuring its images, gVisor runtime, socket and durable
storage.
## 8. Live gVisor isolation acceptance

The runner already fails startup unless Docker advertises the `runsc` runtime;
it never falls back to `runc`. A successful CI build or image smoke test does
not prove that the dedicated production Docker host can actually launch gVisor.

After building and pulling all four digest-pinned images (code, browser tool,
browser session and desktop session), source the same
operator-owned environment file used by the runner and execute this on the
dedicated compute host:

```sh
set -a
. /etc/chat2api/dot-compute.env
set +a
bash scripts/dot_gvisor_acceptance.sh
```

The probe launches the code, browser-tool, browser-session and desktop images independently
with `--runtime=runsc`, `--network=none`, read-only roots for code/browser and a writable task-scoped desktop rootfs,
dropped capabilities, an unprivileged UID, bounded memory/PIDs/CPU and a
private writable `/tmp` tmpfs. Each container must prove that its effective
capability mask is zero, the root mount is read-only, the temporary filesystem
is writable, public DNS resolution fails, and a direct public-network connection
fails. It uses no host
bind mounts or Docker socket inside the test containers.

When full-rootfs persistence is enabled, the desktop probe requires the
verified dedicated alias and leaves the other three probes on ordinary runsc.
A writable-root probe alone does not establish encrypted commit/save/load,
generation recovery or production filesystem lifecycle. The complete
dedicated-host test must exercise actual synthetic or operator-authorized
rootfs commit and restoration with the existing quota and authenticated
generations.

A passing probe is evidence that the configured images execute under the
configured gVisor runtime with these tested boundaries. It is not a general
security certification and does not replace host patching, image provenance,
network-policy review, production resource-leak tests or the real Worker/API
restart acceptance. Do not mark production gVisor acceptance complete until
this probe has passed on the actual runner host and its output is retained with
the deployment record.