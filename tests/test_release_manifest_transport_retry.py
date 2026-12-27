"""Exercise the host's immutable manifest download with synthetic curl outcomes."""
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
UPDATER = ROOT / "scripts/chat2api_server_update.sh"

FAKE = r'''
set -Eeuo pipefail
APP_DIR=/
TARGET_COMMIT=0123456789abcdef0123456789abcdef01234567
USE_BUILD_CACHE=true
REQUEST_ACTION=update
REQUEST_USE_ENGINE_PROGRESS=true
PREPARED_IMAGE_SOURCE=""
PREPARED_IMAGE_PROOF=""
SECONDS=0
calls=0
read -ra codes <<<"$FAKE_CODES"
read -ra elapsed <<<"$FAKE_ELAPSED"
log() { echo "$*" >&2; }
git() {
    if [[ "$*" == *"tag --points-at"* ]]; then echo v0.22.422; else return 0; fi
}
mktemp() { printf '%s\n' "$FAKE_MANIFEST"; }
sleep() { SECONDS=$((SECONDS + $1)); }
curl() {
    local max="" output="" url="" connect=""
    while (( $# )); do
        case "$1" in
            --max-time) max="$2"; shift ;;
            --connect-timeout) connect="$2"; shift ;;
            -o) output="$2"; shift ;;
            https://*) url="$1" ;;
        esac
        shift
    done
    [[ "$url" == https://github.com/b8vipvip/chat2api/releases/download/v0.22.422/images.json ]] || return 95
    [[ "$connect" == 8 && "$max" =~ ^[0-9]+$ && "$output" == "$FAKE_MANIFEST" ]] || return 96
    [[ ! -s "$output" ]] || { echo "STALE_PARTIAL" >&2; return 97; }
    printf 'CURL_ATTEMPT=%s WINDOW=%s BUDGET_END=%s\n' "$((calls + 1))" "$max" "$((SECONDS + max))" >&2
    [[ -v codes[calls] && -v elapsed[calls] ]] || return 98
    local rc="$((codes[calls]))" delay="$((elapsed[calls]))"
    (( delay <= max )) || delay="$max"
    SECONDS=$((SECONDS + delay))
    calls=$((calls + 1))
    if (( rc == 0 )); then
        printf '%s' complete-manifest > "$output"
    else
        printf '%s' partial-previous-response > "$output"
    fi
    return "$rc"
}
fetch_release_manifest_api() {
    local max="$3"
    [[ "$1" == "$FAKE_MANIFEST" && "$2" == v0.22.422 && "$max" =~ ^[0-9]+$ ]] || return 99
    [[ ! -s "$1" ]] || { echo "STALE_PARTIAL" >&2; return 97; }
    printf 'API_ATTEMPT WINDOW=%s BUDGET_END=%s\n' "$max" "$((SECONDS + max))" >&2
    local delay="$FAKE_API_ELAPSED"; (( delay <= max )) || delay="$max"
    SECONDS=$((SECONDS + delay))
    if [[ "$FAKE_API_RC" == 0 ]]; then printf '%s' complete-manifest > "$1"; fi
    return "$FAKE_API_RC"
}
docker() { echo '{}'; }
image_receipt_tool() { echo '{"receipt":"proof"}'; }
python3() {
    [[ "$1" == *chat2api_image_manifest.py && "$2" == "$FAKE_MANIFEST" &&
       "$3" == "$TARGET_COMMIT" && "$4" == v0.22.422 && "$5" == --pull &&
       "$CHAT2API_UPDATE_ENGINE_PROGRESS" == 1 ]] || return 99
    echo "VALIDATOR_CALLED" >&2
    [[ "$(cat "$2")" == complete-manifest && "$FAKE_VALIDATOR" == success ]] || return 1
    echo '{}'
}
'''


def execute(tmp_path, codes, elapsed, *, validator="success", api_rc=1, api_elapsed=0):
    manifest = tmp_path / "manifest"
    manifest.touch()
    source = UPDATER.read_text()
    function = source[source.index("try_release_images() {"):source.index("capture_local_preparation() {")]
    script = FAKE + "\n" + function + '''
result=0
try_release_images || result=$?
printf 'source=%s\n' "$PREPARED_IMAGE_SOURCE"
exit "$result"
'''
    env = {**os.environ, "FAKE_CODES": " ".join(map(str, codes)),
           "FAKE_ELAPSED": " ".join(map(str, elapsed)), "FAKE_MANIFEST": str(manifest),
           "FAKE_VALIDATOR": validator, "FAKE_API_RC": str(api_rc), "FAKE_API_ELAPSED": str(api_elapsed)}
    proc = subprocess.run(["bash", "-c", script], env=env, text=True, capture_output=True, timeout=10)
    assert not manifest.exists()
    return proc


def assert_calls(result, number):
    attempts = [line for line in result.stderr.splitlines() if line.startswith("CURL_ATTEMPT=")]
    assert len(attempts) == number, result.stderr
    assert "STALE_PARTIAL" not in result.stderr
    assert all(int(line.split("BUDGET_END=")[1]) <= 30 for line in attempts)
    assert all(int(line.split("BUDGET_END=")[1]) <= 28 for line in result.stderr.splitlines() if line.startswith("API_ATTEMPT"))


def test_connection_timeout_then_success_prepares_verified_release(tmp_path):
    result = execute(tmp_path, [28, 0], [8, 1])
    assert result.returncode == 0, result.stderr
    assert_calls(result, 2)
    assert result.stderr.count("VALIDATOR_CALLED") == 1
    assert "source=ghcr-verified" in result.stdout


def test_first_attempt_success_preserves_no_retry(tmp_path):
    result = execute(tmp_path, [0], [1])
    assert result.returncode == 0, result.stderr
    assert_calls(result, 1)
    assert "source=ghcr-verified" in result.stdout


@pytest.mark.parametrize("code", [22, 6, 7, 35, 60])
def test_non_timeout_curl_failure_never_retries_or_validates(tmp_path, code):
    result = execute(tmp_path, [code, 0], [1, 1])
    assert result.returncode != 0
    assert_calls(result, 1)
    assert "VALIDATOR_CALLED" not in result.stderr
    assert "source=ghcr-verified" not in result.stdout


def test_three_timeouts_fail_without_fourth_attempt(tmp_path):
    result = execute(tmp_path, [28, 28, 28, 0], [8, 8, 8, 1])
    assert result.returncode != 0
    assert_calls(result, 3)
    assert "VALIDATOR_CALLED" not in result.stderr


def test_slow_direct_response_leaves_budget_for_verified_api(tmp_path):
    result = execute(tmp_path, [28], [29], api_rc=0, api_elapsed=3)
    assert result.returncode == 0, result.stderr
    assert_calls(result, 1)
    assert result.stderr.count("API_ATTEMPT ") == 1
    assert "CURL_ATTEMPT=1 WINDOW=10" in result.stderr
    assert result.stderr.count("VALIDATOR_CALLED") == 1
    assert "source=ghcr-verified" in result.stdout


def test_shared_budget_stops_after_api_and_second_full_timeout(tmp_path):
    result = execute(tmp_path, [28, 28, 0], [10, 29, 1], api_rc=1, api_elapsed=10)
    assert result.returncode != 0
    assert_calls(result, 2)
    assert result.stderr.count("API_ATTEMPT ") == 1
    assert "VALIDATOR_CALLED" not in result.stderr


def test_invalid_api_evidence_never_reroutes_or_validates(tmp_path):
    result = execute(tmp_path, [28, 0], [8, 1], api_rc=2, api_elapsed=2)
    assert result.returncode != 0
    assert_calls(result, 1)
    assert result.stderr.count("API_ATTEMPT ") == 1
    assert "VALIDATOR_CALLED" not in result.stderr


def test_later_http_failure_stops_immediately(tmp_path):
    result = execute(tmp_path, [28, 22, 0], [8, 1, 1])
    assert result.returncode != 0
    assert_calls(result, 2)
    assert "VALIDATOR_CALLED" not in result.stderr


def test_successful_transport_with_rejected_manifest_never_retries(tmp_path):
    result = execute(tmp_path, [0, 0], [1, 1], validator="failure")
    assert result.returncode != 0
    assert_calls(result, 1)
    assert result.stderr.count("VALIDATOR_CALLED") == 1
    assert "source=ghcr-verified" not in result.stdout
