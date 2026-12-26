"""Exact live image provenance and updater source/rollback regression."""
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import chat2api_image_receipt as receipt

API = "sha256:" + "a" * 64
RENDERER = "sha256:" + "b" * 64
WRONG = "sha256:" + "c" * 64
SHA = "d" * 40
API_CID = "e" * 64
RENDERER_CID = "f" * 64
VERIFIED = {
    "chat2api": {"id": API, "reference": "ghcr.io/b8vipvip/chat2api@" + "sha256:" + "1" * 64},
    "video-renderer": {"id": RENDERER, "reference": "ghcr.io/b8vipvip/chat2api-video-renderer@" + "sha256:" + "2" * 64},
}
CONFIG = {"name": "project", "services": {"chat2api": {}, "video-renderer": {}}}
LIVE = {"chat2api": API, "video-renderer": RENDERER}


def test_release_alias_collision_is_rejected_before_any_tag():
    duplicate = {"name": "project", "services": {
        "chat2api": {"image": "same:latest"}, "video-renderer": {"image": "same:latest"}}}
    def forbidden(*args, **kwargs):
        raise AssertionError("ambiguous target must never be mutated")
    with pytest.raises(ValueError, match="ambiguous"):
        receipt.tag_release_images(VERIFIED, duplicate, run=forbidden)


def test_release_proof_requires_both_exact_live_ids():
    tags = []
    proof = receipt.tag_release_images(VERIFIED, CONFIG, run=lambda args, **kw: tags.append(args))
    assert len(tags) == 2
    good = receipt.verified_receipt("ghcr-verified", proof, LIVE)
    assert good["images"] == VERIFIED
    for wrong in [{"chat2api": WRONG, "video-renderer": RENDERER},
                  {"chat2api": API, "video-renderer": WRONG}, {"chat2api": API}]:
        with pytest.raises(ValueError, match="live container image IDs"):
            receipt.verified_receipt("ghcr-verified", proof, wrong)
    assert receipt.retain_receipt({"commit": SHA, "image_preparation": good}, SHA, LIVE) == good
    assert receipt.retain_receipt({"commit": SHA, "image_preparation": good}, SHA, {"chat2api": API}) is None
    assert receipt.retain_receipt({"commit": "0" * 40, "image_preparation": good}, SHA, LIVE) is None


def test_local_proof_has_no_registry_claim():
    def inspect(args, **kwargs):
        return SimpleNamespace(stdout=API if args[-1] == "project-chat2api" else RENDERER)
    proof = receipt.capture_local_images(CONFIG, run=inspect)
    good = receipt.verified_receipt("local-build-cache", proof, LIVE)
    assert good == {"source": "local-build-cache",
                    "images": {name: {"id": value} for name, value in LIVE.items()}}
    with pytest.raises(ValueError, match="alias changed"):
        receipt.verify_aliases(proof, run=lambda *a, **k: SimpleNamespace(stdout=WRONG))


def test_live_snapshot_rejects_stopped_renderer_and_ambiguous_containers():
    def inspect(args, **kwargs):
        return SimpleNamespace(stdout=f"{API} true" if args[-1] == API_CID else f"{RENDERER} false")
    with pytest.raises(ValueError, match="not running"):
        receipt.capture_live_images(API_CID, RENDERER_CID, run=inspect)
    with pytest.raises(ValueError, match="ambiguous"):
        receipt.capture_live_images(API_CID + "\n" + API_CID, "", run=inspect)


# Execute the actual extracted host updater Bash code with fake Git/curl/Docker
# transport and the actual receipt helper; no writes or real Docker operations.
DRIVER = r'''
import os, subprocess, sys
from types import SimpleNamespace
def fake(args, **kwargs):
    mode = os.environ["TEST_MODE"]
    api, renderer, wrong = os.environ["API_ID"], os.environ["RENDERER_ID"], os.environ["WRONG_ID"]
    if args[:2] == ["docker", "tag"]:
        return SimpleNamespace(stdout="")
    if args[:3] == ["docker", "image", "inspect"]:
        expected = api if args[-1] == "project-chat2api" else renderer
        if mode == "alias-changed" and args[-1] == "project-video-renderer":
            expected = wrong
        return SimpleNamespace(stdout=expected)
    if args[:2] == ["docker", "inspect"]:
        expected = api if args[-1] == os.environ["API_CID"] else renderer
        if mode == "live-changed" and args[-1] == os.environ["RENDERER_CID"]:
            expected = wrong
        return SimpleNamespace(stdout=expected + " true")
    raise AssertionError("unexpected fake Docker command")
subprocess.run = fake
def mode_is_stdin():
    return True
exec(sys.stdin.read() if mode_is_stdin() else os.environ["RECEIPT_HELPER"], {"__name__": "__main__"})
'''


FAKE = r'''
set -Eeuo pipefail
APP_DIR=/
COMPOSE_SERVICE=chat2api
TARGET_COMMIT="$TEST_SHA"
USE_BUILD_CACHE=true
REQUEST_ACTION=update
if [[ "$TEST_MODE" == "direct-update" ]]; then
  FROM_COMMIT="$OLD_SHA"
  unset CHAT2API_BOOTSTRAP_COMMIT
fi
if [[ "$TEST_MODE" == "pinned-restore" ]]; then
  REQUEST_ACTION=restore
  CHAT2API_BOOTSTRAP_COMMIT="$TEST_SHA"
fi
PREPARED_IMAGE_SOURCE=
PREPARED_IMAGE_PROOF=
DEPLOYED_IMAGE_RECEIPT=
DEPLOYMENT_STARTED=false
CURRENT_STAGE=build
CURRENT_PERCENT=55
CURRENT_MESSAGE=build
UPDATE_ERROR_DETAIL=
FAILED_CHECK=
ROLLBACK_SUCCEEDED=false
ROLLBACK_RESULT=not_required
git() {
    if [[ "$*" == *"tag --points-at"* ]]; then echo v1.0.0;
    elif [[ "$*" == *"show $TEST_SHA:scripts/chat2api_image_receipt.py" ]]; then printf "%s" "$RECEIPT_HELPER";
    else return 0; fi
}
curl() { [[ "$TEST_MODE" != "local-fallback" ]]; }
mktemp() { echo /dev/null; }
rm() { :; }
docker() {
    if [[ "$*" == "compose config --format json" ]]; then
        printf '%s\n' "$CONFIG_JSON"
    else return 0; fi
}
python3() {
    if [[ "$1" == *chat2api_image_manifest.py ]]; then
        printf '%s\n' "$VERIFIED_JSON"
    elif [[ "$1" == *chat2api_image_receipt.py || "$1" == "-" ]]; then
        shift
        command python3 -c "$DRIVER_CODE" "$@"
    else
        echo "unexpected receipt write"; return 99
    fi
}
run_compose_build() { echo LOCAL_BUILD; }
log() { printf '%s\n' "$*"; }
service_container_ids() {
    if [[ "$1" == "chat2api" ]]; then echo "$API_CID"; else echo "$RENDERER_CID"; fi
}
replace_chat2api_container() { DEPLOYMENT_STARTED=true; echo CONTAINER_MUTATION; }
wait_health() { :; }
health_port() { echo 8765; }
verify_running_revision() { :; }
rollback() {
    if [[ "$DEPLOYMENT_STARTED" == "true" ]]; then
        echo ROLLBACK_ACTIVE
        ROLLBACK_SUCCEEDED=true
        ROLLBACK_RESULT=succeeded
    else
        echo ROLLBACK_NOT_REQUIRED
    fi
}
cleanup() { :; }
write_status() { :; }
'''


def shell_candidate(mode):
    source = (ROOT / "scripts" / "chat2api_server_update.sh").read_text(encoding="utf-8")
    functions = source.split("image_receipt_tool() {", 1)[1].split("\nservice_container_ids() {", 1)[0]
    functions = "image_receipt_tool() {" + functions
    proof_functions = source.split("capture_live_image_ids() {", 1)[1].split("\nensure_previous_image_available()", 1)[0]
    proof_functions = "capture_live_image_ids() {" + proof_functions
    exit_handler = source.split("on_exit() {", 1)[1].split("\ntrap on_exit EXIT", 1)[0]
    exit_handler = "on_exit() {" + exit_handler + "\ntrap on_exit EXIT"
    tail = source.split("\nbuild_new_image\n", 1)[1].split('\npython3 - "$DEPLOYMENT_FILE" "$TARGET_COMMIT" "$FROM_COMMIT" "$REQUEST_ACTION"', 1)[0]
    script = "\n".join([FAKE, functions, proof_functions, exit_handler, "build_new_image", tail,
                         'printf "RECEIPT=%s\\n" "$DEPLOYED_IMAGE_RECEIPT"'])
    env = {**os.environ, "TEST_MODE": mode, "TEST_SHA": SHA, "OLD_SHA": "0" * 40,
           "CONFIG_JSON": json.dumps(CONFIG), "VERIFIED_JSON": json.dumps(VERIFIED),
           "API_ID": API, "RENDERER_ID": RENDERER, "WRONG_ID": WRONG,
           "API_CID": API_CID, "RENDERER_CID": RENDERER_CID,
           "DRIVER_CODE": DRIVER,
           "RECEIPT_HELPER": (ROOT / "scripts" / "chat2api_image_receipt.py").read_text(encoding="utf-8")}
    return subprocess.run(["bash", "-c", script], env=env, capture_output=True,
                          text=True, timeout=15)


@pytest.mark.parametrize("mode, expected", [("ghcr", "ghcr-verified"),
                                              ("local-fallback", "local-build-cache"),
                                              ("pinned-restore", "local-build-cache"),
                                              ("direct-update", "ghcr-verified")])
def test_actual_updater_source_receipt_is_bound_to_live_ids(mode, expected):
    result = shell_candidate(mode)
    assert result.returncode == 0, result.stdout + result.stderr
    line = next(x for x in result.stdout.splitlines() if x.startswith("RECEIPT="))
    value = json.loads(line.removeprefix("RECEIPT="))
    assert value["source"] == expected
    assert {name: item["id"] for name, item in value["images"].items()} == LIVE
    assert ("reference" in value["images"]["chat2api"]) == (expected == "ghcr-verified")


@pytest.mark.parametrize("mode, marker, code", [
    ("alias-changed", "ROLLBACK_NOT_REQUIRED", 8),
    ("live-changed", "ROLLBACK_ACTIVE", 6),
])
def test_actual_updater_rejects_changed_image_and_never_emits_receipt(mode, marker, code):
    result = shell_candidate(mode)
    assert result.returncode == code, result.stdout + result.stderr
    assert marker in result.stdout
    assert "RECEIPT=" not in result.stdout
    assert ("CONTAINER_MUTATION" in result.stdout) == (mode == "live-changed")


@pytest.mark.parametrize("existing", [True, False])
def test_systemd_installer_does_not_overwrite_existing_deployment_receipt(monkeypatch, existing):
    source = (ROOT / "scripts" / "install_chat2api_server_updater.sh").read_text(encoding="utf-8")
    code = source.split('python3 - "$MARKER_FILE" "$DEPLOYMENT_FILE" "$APP_DIR" "$current_sha" <<\'PY\'\n', 1)[1].split("\nPY\n", 1)[0]
    writes = {}
    marker = "/virtual/admin-updater-installed.json"
    deployment = "/virtual/deployment.json"
    if existing:
        writes[deployment] = {"commit": SHA, "image_preparation": {"source": "ghcr-verified", "images": VERIFIED}}
    old = writes.get(deployment)
    def write(path, value):
        writes[str(path)] = value
    fake_storage = SimpleNamespace(write_json_atomic=write)
    monkeypatch.setitem(sys.modules, "chat2api_update_storage", fake_storage)
    monkeypatch.setattr(sys, "argv", ["-", marker, deployment, "/virtual/app", SHA])
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(Path, "exists", lambda path: str(path) in writes)
    monkeypatch.setattr(Path, "is_symlink", lambda _path: False)
    exec(code, {})
    assert writes[marker]["installed"] is True
    if existing:
        assert writes[deployment] is old
    else:
        assert writes[deployment]["commit"] == SHA
        assert "image_preparation" not in writes[deployment]


@pytest.mark.skipif(not hasattr(os, "memfd_create"), reason="Linux anonymous file for fake installer")
def test_bootstrap_reinstall_uses_exact_main_installer_not_pinned_checkout():
    source = (ROOT / "scripts" / "chat2api_server_update_bootstrap.sh").read_text(encoding="utf-8")
    fragment = source.split("# Reinstall the unit using the same immutable main commit", 1)[1]
    fragment = fragment.split("\nlog \"server update bootstrap completed successfully\"", 1)[0]
    fd = os.memfd_create("installer")
    try:
        script = '''
set -Eeuo pipefail
APP_DIR=/virtual/app
DATA_DIR=/virtual/data
log() { echo "$*"; }
mktemp() { echo "$INSTALLER_FD"; }
git() {
    [[ "$*" == *"$TARGET_COMMIT:scripts/install_chat2api_server_updater.sh" ]] || return 2
    if [[ "$*" == *"cat-file -e"* ]]; then
        return 0
    fi
    if [[ "$*" == *"show "* ]]; then
        echo 'echo EXACT_MAIN_INSTALLER'
        return 0
    fi
    return 3
}
''' + "#" + fragment
        result = subprocess.run(["bash", "-c", script], pass_fds=(fd,),
                                env={**os.environ, "TARGET_COMMIT": SHA, "INSTALLER_FD": f"/dev/fd/{fd}"},
                                text=True, capture_output=True, timeout=10)
    finally:
        os.close(fd)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "EXACT_MAIN_INSTALLER" in result.stdout
