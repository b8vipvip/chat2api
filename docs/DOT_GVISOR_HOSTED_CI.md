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
