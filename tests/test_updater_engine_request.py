"""Host updater Engine opt-in is strict, request-scoped, and never rollback."""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
UPDATER = ROOT / "scripts" / "chat2api_server_update.sh"


@pytest.mark.parametrize("payload,expected", [
    ({}, "false"),
    ({"action": "update", "use_engine_progress": False}, "false"),
    ({"action": "update", "use_engine_progress": True}, "true"),
    ({"action": "restore", "use_engine_progress": True}, "false"),
    ({"action": "pin", "use_engine_progress": True}, "false"),
    ({"action": "remove-pin", "use_engine_progress": True}, "false"),
    ({"action": "update", "use_engine_progress": None}, None),
    ({"action": "update", "use_engine_progress": "true"}, None),
    ({"action": "update", "use_engine_progress": 1}, None),
    ({"action": "update", "use_engine_progress": True, "use_build_cache": False}, None),
])
def test_host_strict_engine_flag_reads_existing_private_storage_helper(tmp_path, payload, expected):
    # Installed storage helper can be the previous version: no new command
    # dependency before the bootstrapped target updater checks out source.
    app = tmp_path / "app"
    data = app / "data"
    scripts = app / "scripts"
    data.mkdir(parents=True)
    scripts.mkdir()
    shutil.copy(ROOT / "scripts" / "chat2api_update_storage.py", scripts)
    path = data / "admin-update-request.json"
    path.write_text(json.dumps(payload))
    path.chmod(0o600)
    source = UPDATER.read_text()
    function = source[source.index("read_use_engine_progress() {"):source.index("read_request_field() {")]
    result = subprocess.run(["bash", "-c", "set -Eeuo pipefail\n" + function +
                             '\nAPP_DIR="$1"; REQUEST_FILE="$2"; read_use_engine_progress',
                             "-", str(app), str(path)], capture_output=True, text=True, timeout=10)
    if expected is None:
        assert result.returncode != 0
    else:
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == expected
    assert json.loads(path.read_text()) == payload


FAKE = r'''
set -Eeuo pipefail
APP_DIR=/
TARGET_COMMIT=0123456789abcdef0123456789abcdef01234567
USE_BUILD_CACHE="$CACHE_MODE"
REQUEST_ACTION="$ACTION_MODE"
if [[ "$REQUEST_FLAG" == "omitted" ]]; then
    unset REQUEST_USE_ENGINE_PROGRESS
else
    REQUEST_USE_ENGINE_PROGRESS="$REQUEST_FLAG"
fi
log() { echo "$*" >&2; }
git() {
    if [[ "$*" == *"tag --points-at"* ]]; then echo v0.22.418; else return 0; fi
}
curl() { :; }
mktemp() { echo /dev/null; }
rm() { :; }
docker() { echo '{}'; }
image_receipt_tool() { echo '{}'; }
python3() {
    if [[ "$1" == *chat2api_image_manifest.py ]]; then
        echo "MANIFEST_ENGINE=${CHAT2API_UPDATE_ENGINE_PROGRESS:-unset}" >&2
        [[ "$MANIFEST_FAIL" == "no" ]] || return 1
        echo '{}'
    else
        echo "unexpected Python command" >&2; return 91
    fi
}
'''


@pytest.mark.parametrize("flag,inherit,action,cache,fail,expected,rc", [
    ("omitted", "1", "update", "true", "no", "0", 0),
    ("false", "1", "update", "true", "no", "0", 0),
    ("true", "0", "update", "true", "no", "1", 0),
    ("true", "1", "update", "true", "yes", "1", 1),
    ("true", "1", "restore", "true", "no", None, 1),
    ("true", "1", "update", "false", "no", None, 1),
])
def test_manifest_subprocess_engine_opt_in_is_explicit_and_restore_cannot_pull(flag, inherit, action, cache, fail, expected, rc):
    source = UPDATER.read_text()
    function = source[source.index("try_release_images() {"):source.index("capture_local_preparation() {")]
    script = FAKE + "\n" + function + """
result=0
try_release_images || result=$?
printf 'parent_engine=%s\\n' "$CHAT2API_UPDATE_ENGINE_PROGRESS"
exit "$result"
"""
    env = {**os.environ, "REQUEST_FLAG": flag, "CHAT2API_UPDATE_ENGINE_PROGRESS": inherit,
           "ACTION_MODE": action, "CACHE_MODE": cache, "MANIFEST_FAIL": fail}
    result = subprocess.run(["bash", "-c", script], env=env,
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == rc, result.stdout + result.stderr
    assert f"parent_engine={inherit}" in result.stdout
    if expected is None:
        assert "MANIFEST_ENGINE=" not in result.stderr
    else:
        assert f"MANIFEST_ENGINE={expected}" in result.stderr


def test_rollback_path_never_invokes_release_pull():
    source = UPDATER.read_text()
    rollback = source[source.index("rollback() {"):source.index("\nrestore_local_compose_backup() {")]
    assert "try_release_images" not in rollback
    assert "engine_progress" not in rollback
    assert "restore_previous_image_tags" in rollback
