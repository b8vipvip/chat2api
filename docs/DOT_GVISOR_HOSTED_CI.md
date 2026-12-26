# Hosted Dot gVisor acceptance (not production)

Use the **Dot hosted gVisor acceptance** workflow manually, or by opening a
same-repository PR which changes the workflow, its script or its guard tests.
It runs only on an ephemeral GitHub-hosted Ubuntu 24.04 x64 VM and has no
production deploy, secret, external-registry write or scheduled trigger.
Do not run the hosted script on an operator-managed host. The production
procedure remains [the dedicated runner acceptance guide](DOT_COMPUTE_RUNNER.md#8-live-gvisor-isolation-acceptance).

The hosted job installs an integrity-checked official gVisor point release
(including its required sidecar binaries) only on the ephemeral VM, reloads
that VM's Docker daemon and verifies the exact runtime executable mapping.
The current runtime pin comes from the
[official release asset metadata](https://api.github.com/repos/gvisor/gvisor/releases/tags/release-20261226.0);
the amd64 base and registry manifest pins are from Docker Official Images'
[Python](https://github.com/docker-library/repo-info/blob/master/repos/python/remote/3.12-slim.md)
and [Registry](https://github.com/docker-library/repo-info/blob/master/repos/registry/remote/3.md)
metadata. Review both release and checksums before updating any pin.

The three browser/session/desktop candidate images are built from the exact
checkout's Dockerfiles, changing only their Python FROM tag to the pinned
amd64 manifest. The code candidate is the same official Python digest; there
is no repository code-image Dockerfile. Builds access normal public package
repositories (Debian and PyPI) and are not reproducible production-image
attestations. A loopback-only disposable registry publishes these candidates
only inside the CI VM, materializes their immutable manifest digests and
pulls each by digest, verifying the resulting Docker image ID against the
local build. The workflow logs the exact Git SHA, runtime pin and all four
candidate image digests before the real probe starts.

The original `scripts/dot_gvisor_acceptance.sh` then runs all four images under
`--runtime=runsc`, with no network, unprivileged UID, zero effective
capabilities and resource limits. No runc alternative is attempted for a
failed probe. The local temporary registry itself uses runc solely for build
infrastructure. Runtime installation, image materialization or probe errors
fail the job; the summary reports hosted success only after all four probes
return successfully.

A passing hosted workflow proves only the tested gVisor isolation properties
for those hosted candidate images, on that hosted kernel/runtime. It does not
establish production image identity, Worker/API/desktop lifecycle, Chromium
startup, persistent rootfs restore, host-specific runtime performance or
production acceptance. Preserve the exact run and logs when recording evidence;
the same immutable image set must still pass the dedicated compute-host
acceptance before calling production complete. No ordinary release or
deployment workflow is invoked by this lane.

## Encrypted rootfs lifecycle lane

After the four isolation probes, the hosted lane exercises the real
`dot_rootfs_lifecycle` and `dot_rootfs_checkpoint` functions against the same
runsc desktop image. Synthetic owner/task IDs and a random in-memory key
are created per run. Two committed generations contain only synthetic file
content; the test removes each task-owned image before real Docker import,
launches the verified image ID under runsc, and observes expected content
and excluded tmpfs state. It corrupts the current generation to verify
previous-generation recovery and then corrupts both generations to verify
fail-closed import without a loaded image. It removes only confirmed owned
container IDs and task-bound image tags. No existing account or user data
is accessed. This tests lifecycle functions, not the full desktop controller,
GUI, workspace API or production compute host.

Each hosted run reports four runtime-isolation probes as its own step;
the subsequent rootfs gate remains a separate mandatory step and its failure
fails the job. If a genuine snapshot-byte-budget failure occurs, the harness
logs actual base/committed image sizes, layer count and base prefix match,
and measures the rejected Docker archive through a bounded streaming tar
reader (4 GiB diagnostic ceiling and 180-second subprocess limit, no
payload extraction/storage). The original failure is propagated. The
1 GiB production snapshot budget is unchanged.

gVisor's official filesystem documentation for the pinned release describes
its default root:self overlay as an application-hidden file in the container
root and recommends `--overlay2=none` for changes that must propagate to the
underlying container filesystem. The diagnostic now verifies the last
synthetic task layer in the measured Docker manifest and records only its
nested tar metadata. If the default rootfs gate fails, a distinct experimental
step registers a **separate** runtime alias using the same verified gVisor
binary and precisely this supported setting on the ephemeral VM; the
original default runsc mapping and its four-image isolation proof remain
unchanged. The experiment still uses no host mounts, no network, no
capabilities, exact image identity, two authenticated generations and the
existing 1 GiB quota. The default failure still fails the workflow; even a
successful experiment cannot establish production acceptance or silently
authorize an operator's runtime configuration change.
