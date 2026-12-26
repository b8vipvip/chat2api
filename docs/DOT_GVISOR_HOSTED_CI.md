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

Each hosted run reports four runtime-isolation probes as its own step,
followed by an explicit default-runtime expected-negative regression and a
separate mandatory positive dedicated-runtime lifecycle gate. The default
negative is accepted only for the exact snapshot budget error, verified
base/committed DiffID prefix, actual final synthetic layer metadata showing
the hidden 1 GiB filestore, and proof that no current or previous snapshot
was published. A different error, incomplete evidence or unexpected
default-runtime success fails the job. The rejection measurement uses a
bounded streaming tar reader (4 GiB read ceiling/180-second subprocess limit,
no payload extraction/storage). The 1 GiB snapshot quota is unchanged.

gVisor's official filesystem documentation for the pinned release describes
its default root:self overlay as an application-hidden file in the container
root and recommends `--overlay2=none` for changes that must propagate to the
underlying container filesystem. The diagnostic now verifies the last
synthetic task layer in the measured Docker manifest and records only its
nested tar metadata. After the exact default-negative regression is established, a mandatory
positive step registers a **separate** runtime alias using the same verified
gVisor binary and precisely this supported setting on the ephemeral VM.
The live Docker runtime inventory must report the expected alias arguments;
the original default runsc mapping and its four-image isolation proof remain
unchanged. The positive test still uses no host mounts, no network, no
capabilities, exact image identity, two authenticated generations and the
existing 1 GiB quota. Any positive failure fails the workflow. Even a
successful workflow cannot establish production acceptance or silently
authorize an operator's runtime configuration change.

The integrated D-07 lane also executes the actual production runtime guard
(including live Engine API args and verified executable), uses the real
desktop Docker argv builder for all positive containers, commits through
the runner's exact task-bound ID/runtime guard, and runs the immutable
restored image receipt returned by the real lifecycle. Only the application
payload is a synthetic Python file operation; the GUI/desktop IPC/session
controller itself is not exercised in this lane.

The hosted executable is installed only in a newly absent subdirectory beneath
canonical root-owned non-group/world-writable `/usr/libexec`. The lane reports
ancestor permission metadata, verifies the pinned tarball and installed
executable bytes, then executes the production executable identity verifier.
If the ancestry is not trusted the job fails before installation; it does not
repermission existing host directories or weaken the production runtime guard.

## Actual hosted desktop startup/GUI gate

A dedicated hosted step tests the real desktop Docker argv and child IPC,
without any user data. The old private tmpfs argv is recreated by removing
only the explicit uid/gid options; it must demonstrate actual mode-0700,
root-owned mounts inaccessible to the unprivileged desktop UID and a precise
old desktop start permission refusal. Any unexpected old success or
unrelated error fails the baseline probe rather than claiming a fix.

The corrected production argv must keep all mount sizes, mode 0700,
nosuid/nodev/noexec flags, unprivileged UID 65532, dropped capabilities,
networklessness and no host bind mounts, and explicitly assign only the
private tmpfs owner to UID/GID 65532. The actual dedicated runsc desktop
controller starts its Xvfb/Openbox child and returns an 800x450 JPEG over
private IPC; opening the allowlisted calculator must create a visible
changed GUI frame; a stale observed-frame click must be refused; the actual
synthetic task teardown must remove its container. The probe uses only
synthetic state and exact task-scoped cleanup and does not claim real
production, remote user control, or full GUI save/restore acceptance.

If the calculator gate fails, the harness retains the failure and collects
only bounded synthetic-task diagnostics: observed frame hashes and active
window titles, same-UID known process and visible X11 window metadata,
window-manager/bitmap-font/package status, and direct allowlisted xcalc
launch stderr/exit status when the original process has exited. This is
diagnosis, not a retry or replacement acceptance condition.

The deeper diagnostic uses installed libX11 directly (no diagnostic package
installation) to inspect the actual root child tree/map state, focus,
window-manager properties and font path/fixed/Helvetica availability.
It captures bounded same-UID synthetic xcalc and Openbox stderr even if the
original processes remain alive, terminates only those temporary diagnostic
children, and records process wait states and FD types (not contents).
The original calculator assertion is unchanged and remains failed if no
real changed window frame appears.

## Controlled X11 bitmap-font differential

Actual hosted diagnostics showed a live but unmapped Calculator window and
the same-UID xcalc warning `Cannot convert string "8x13" to type FontStruct`.
The desktop image adds only Debian's `xfonts-base` core bitmap font package;
this is a candidate causal correction, not a claim that fonts alone solve
window mapping.

The hosted image builder reconstructs the exact previously failing desktop
Dockerfile by removing only the new package and checks its known Git blob
SHA before building a separate loopback-only digest-pinned old-font image
from the same pinned Python base and source. The actual runner uses corrected
private tmpfs ownership for both font variants. The old-font control must
start real GUI IPC, show 8x13 absent, record the actual mapping/frame outcome
and bounded direct launch warning, then remove its task container. The
corrected image must actually expose the 8x13 X server font and pass
the actual visible calculator/frame gate, additionally verifying X11
map_state=2, stale input refusal and real teardown. An old-font mapping is
valid negative causal evidence; a still-unmapped corrected window is a
failed gate. Both image identities are logged and no production changes or
host mounts occur.

The first combined build of old/new desktop images failed before the GUI
at the unchanged 64 MiB Python runsc probe (tini exec: Cannot allocate
memory), so it yielded no font result. The old-font control is now built
only after the ordinary four isolation probes, restoring their earlier
build order, with bounded hosted memory/disk metadata for diagnosis. The
resource ceilings, no-fallback policy and one required execution of each
probe remain unchanged.

The first old-font control actually changed its frame immediately, despite
confirmed missing 8x13; requiring every hash to stay identical was an invalid
causal assumption. The refined trial measures both old-font immediate and
stabilized startup under the same actual image/runtime/UID/options, and the
new-font immediate and stabilized startup with the same eight-second app
observation. Stable means consecutive identical observed frames and actual
WM registration, never a fixed timing guess. A background-only frame change
is not an app: mapping requires an actual Calculator map_state2, active title
and changed frame. The old control records either mapping outcome and direct
8x13 warning, never asserts the old runtime cannot map. If the old image maps,
font correction is not proven to be the mapping cause. The new-font no-barrier launch records either outcome as a control; only
production-barrier runs can satisfy the mapping gate. Candidate stale input and exact teardown
remain mandatory. No runtime or permission policy is relaxed.

The controlled run exposed another oracle issue: reparenting by Openbox can
place the actual client beyond the bounded 32-node diagnostic tree even
when xdotool reports a visible active Calculator with a changed frame.
The acceptance check now resolves the exact _NET_ACTIVE_WINDOW client ID
and directly checks that window's XGetWindowAttributes map_state=2,
XFetchName, WM_CLASS (when provided), and geometry. The root tree remains
bounded diagnostic metadata only; focus is separately described. The
unchanged real active-title/frame evidence must agree with the direct
client, rather than mistaking a decoration frame or unrelated hash change
for mapping. No criterion or stale-input/teardown requirement is relaxed.

Production desktop startup now checks the live Openbox process and EWMH
support-window self identity, and requires equal root pixel hashes over at
least 500 ms before IPC. Each read-only X11 probe is isolated and bounded;
the whole readiness wait has a five-second deadline with existing owned
cleanup on exit/failure. No X11 mapping or override-redirect shortcut is
used. The hosted differential uses the exact same image/configuration and
substitutes a test-only loader omitting only the new readiness method.
Old-font controls still record actual warning/mapping evidence; the new-font
no-barrier control records either result and cannot make the gate pass. Two
actual production startup/Calculator trials must directly map, one with
mandatory stale-frame refusal and teardown. No test-side stabilization is
used for either production-barrier trial, and no disable switch ships.
