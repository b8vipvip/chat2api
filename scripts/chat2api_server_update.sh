#!/usr/bin/env bash
set -Eeuo pipefail

APP_DIR="${APP_DIR:-/opt/chat2api}"
BRANCH="${BRANCH:-main}"
EXPECTED_REPO="${EXPECTED_REPO:-https://github.com/b8vipvip/chat2api.git}"
GITHUB_HTTPS_URL="https://github.com/b8vipvip/chat2api.git"
GITHUB_SSH_URL="git@github.com:b8vipvip/chat2api.git"
DATA_DIR="${APP_DIR}/data"
REQUEST_FILE="${DATA_DIR}/admin-update-request.json"
STATUS_FILE="${DATA_DIR}/admin-update-status.json"
LOG_FILE="${DATA_DIR}/admin-update.log"
DEPLOYMENT_FILE="${DATA_DIR}/deployment.json"
LOCK_FILE="${DATA_DIR}/.admin-update.lock"
GITHUB_KNOWN_HOSTS_FILE=""
CURRENT_STAGE="starting"
CURRENT_PERCENT="2"
CURRENT_MESSAGE="正在启动更新任务"
REQUEST_ID=""
REQUEST_ACTION="update"
REQUEST_PIN_ID=""
REQUEST_PIN_NAME=""
REQUEST_RUNTIME_SHA=""
REQUEST_VERSION="unknown"
ROLLBACK_SOURCE_COMMIT=""
USE_BUILD_CACHE="true"
REQUEST_USE_ENGINE_PROGRESS="false"
SMART_UPDATE_MODE="verified-image"
SMART_HOTFIX_ATTEMPTED="false"
PREPARED_IMAGE_SOURCE=""
PREPARED_IMAGE_PROOF=""
DEPLOYED_IMAGE_RECEIPT=""
DEPLOYED_IMAGE_SOURCE=""
FROM_COMMIT=""
PREVIOUS_RUNTIME_VERSION=""
TARGET_COMMIT=""
ROLLBACK_COMMIT=""
ROLLBACK_SUCCEEDED="false"
ROLLBACK_RESULT="not_required"
PREVIOUS_API_CONTAINER_ID=""
PREVIOUS_RENDERER_CONTAINER_ID=""
PREVIOUS_API_IMAGE_ID=""
PREVIOUS_API_IMAGE_REF=""
PREVIOUS_API_ROLLBACK_IMAGE_ID=""
PREVIOUS_RENDERER_IMAGE_ID=""
PREVIOUS_RENDERER_IMAGE_REF=""
PREVIOUS_RENDERER_ROLLBACK_IMAGE_ID=""
PREVIOUS_IMAGES_SNAPSHOTTED="false"
UPDATE_ERROR_DETAIL=""
FAILED_CHECK=""
CI_STATUS=""
CODE_SWITCHED="false"
DEPLOYMENT_STARTED="false"
UPDATE_SUCCEEDED="false"
CI_RESULT_FILE=""
HOTFIX_RESULT_FILE=""
FALLBACK_CI_FILE=""
SMART_PLAN_JSON=""
LOCAL_COMPOSE_OVERRIDE="false"
LOCAL_COMPOSE_BACKUP_CREATED="false"
LOCAL_COMPOSE_BACKUP_RESTORED="false"
ENV_BACKUP_RESTORED="false"
LOCAL_COMPOSE_BACKUP_FILE="${DATA_DIR}/.admin-update-docker-compose.backup"
LOCAL_COMPOSE_MERGED_FILE=""
LOCAL_COMPOSE_BASE_FILE=""
LOCAL_COMPOSE_REMOTE_FILE=""
ENV_BACKUP=""
ENV_BACKUP_DIR=""
FETCH_TRANSPORT=""
FETCH_ELAPSED_MS=""
FETCH_ATTEMPTS="0"
COMPOSE_SERVICE="chat2api"
GITHUB_SSH_CONNECT_SECONDS="${CHAT2API_UPDATE_GITHUB_SSH_CONNECT_SECONDS:-8}"
GITHUB_SSH_FETCH_SECONDS="${CHAT2API_UPDATE_GITHUB_SSH_FETCH_SECONDS:-25}"
GITHUB_HTTPS_FETCH_SECONDS="${CHAT2API_UPDATE_GITHUB_HTTPS_FETCH_SECONDS:-35}"
GITHUB_HTTPS_LOW_SPEED_SECONDS="${CHAT2API_UPDATE_GITHUB_HTTPS_LOW_SPEED_SECONDS:-12}"
CONTAINER_STOP_SECONDS="${CHAT2API_UPDATE_CONTAINER_STOP_SECONDS:-20}"
CONTAINER_STOP_COMMAND_SECONDS="${CHAT2API_UPDATE_CONTAINER_STOP_COMMAND_SECONDS:-35}"
CONTAINER_REMOVE_COMMAND_SECONDS="${CHAT2API_UPDATE_CONTAINER_REMOVE_COMMAND_SECONDS:-25}"
COMPOSE_UP_COMMAND_SECONDS="${CHAT2API_UPDATE_COMPOSE_UP_COMMAND_SECONDS:-75}"

if [[ "${EUID}" -ne 0 ]]; then
  echo "chat2api server updater must run as root" >&2
  exit 1
fi

python3 "$APP_DIR/scripts/chat2api_update_storage.py" ensure-dir "$DATA_DIR"
python3 "$APP_DIR/scripts/chat2api_update_storage.py" prepare-lock "$LOCK_FILE"
# Acquire the cross-process lock before truncating or opening the shared log.
# A duplicate systemd start must not erase the active updater's log or status.
exec 9<>"$LOCK_FILE"
if ! flock -n 9; then
  echo "another host updater already holds the deployment lock; leaving its request and status untouched" >&2
  exit 75
fi
python3 "$APP_DIR/scripts/chat2api_update_storage.py" truncate-log "$LOG_FILE"
# The log sink validates the opened descriptor (regular file, one hard link,
# no symlink following) before appending and mirrors output to the journal.
exec > >(python3 "$APP_DIR/scripts/chat2api_update_storage.py" tee-log "$LOG_FILE") 2>&1

log() {
  printf '%s [chat2api-update] %s\n' "$(date -Is)" "$*"
}

read_request_id() {
  python3 "$APP_DIR/scripts/chat2api_update_storage.py" read-request-id "$REQUEST_FILE"
}

read_use_build_cache() {
  python3 "$APP_DIR/scripts/chat2api_update_storage.py" read-build-cache "$REQUEST_FILE"
}

read_use_engine_progress() {
  # The bootstrap updater may run from a newer commit before checkout while
  # the installed storage helper is older. Reuse its private read_json API.
  python3 - "$APP_DIR" "$REQUEST_FILE" <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]) / "scripts"))
from chat2api_update_storage import read_json
request = read_json(Path(sys.argv[2]))
value = request.get("use_engine_progress", False)
if type(value) is not bool:
    raise ValueError("use_engine_progress must be a JSON boolean")
if request.get("action", "update") != "update":
    value = False
if value and request.get("use_build_cache") is False:
    raise ValueError("Engine progress requires release-image preference")
print("true" if value else "false")
PY
}

read_request_field() {
  python3 "$APP_DIR/scripts/chat2api_update_storage.py" read-request-field "$REQUEST_FILE" "$1"
}

write_status() {
  local status="$1" stage="$2" percent="$3" message="$4"
  CURRENT_STAGE="$stage"
  CURRENT_PERCENT="$percent"
  CURRENT_MESSAGE="$message"
  REQUEST_ACTION="$REQUEST_ACTION" REQUEST_PIN_ID="$REQUEST_PIN_ID" python3 - "$STATUS_FILE" "$status" "$stage" "$percent" "$message" "$REQUEST_ID" "$FROM_COMMIT" "$TARGET_COMMIT" "$ROLLBACK_COMMIT" "$ROLLBACK_SUCCEEDED" "$FETCH_TRANSPORT" "$FETCH_ELAPSED_MS" "$FETCH_ATTEMPTS" "$UPDATE_ERROR_DETAIL" "$FAILED_CHECK" "$CI_STATUS" "$ROLLBACK_RESULT" "${PREPARED_IMAGE_SOURCE:-}" "${DEPLOYED_IMAGE_SOURCE:-}" "${REQUEST_USE_ENGINE_PROGRESS:-false}" <<'PY'
from __future__ import annotations
import json, os, sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(os.environ.get("APP_DIR", "/opt/chat2api")) / "scripts"))
from chat2api_update_storage import read_json, write_json_atomic

path = Path(sys.argv[1])
status, stage, percent, message = sys.argv[2:6]
request_id, from_commit, target_commit, rollback_commit, rollback_succeeded = sys.argv[6:11]
fetch_transport, fetch_elapsed_ms, fetch_attempts = sys.argv[11:14]
error_detail, failed_check, ci_status, rollback_result = sys.argv[14:18]
prepared_image_source, deployed_image_source, use_engine_progress = sys.argv[18:21]
now = datetime.now(timezone.utc).isoformat()
old = read_json(path)
if old.get("request_id") != request_id:
    old = {}
started = str(old.get("started_at") or now)
if status == "running" and stage == "starting":
    started = now
payload = {
    "status": status,
    "stage": stage,
    "percent": max(0, min(int(percent), 100)),
    "message": message,
    "request_id": request_id or str(old.get("request_id") or ""),
    "operation": os.environ["REQUEST_ACTION"],
    "pin_id": os.environ["REQUEST_PIN_ID"],
    "started_at": started,
    "updated_at": now,
    "completed_at": now if status in {"succeeded", "failed"} else "",
    "from_commit": from_commit,
    "target_commit": target_commit,
    "deployed_commit": target_commit if status == "succeeded" else "",
    "rollback_commit": rollback_commit,
    "rollback_succeeded": rollback_succeeded.lower() == "true",
    "rollback_result": rollback_result or "not_required",
    "error_detail": error_detail[:1200],
    "failed_check": failed_check[:240],
    "ci_status": ci_status[:40],
    "use_engine_progress": use_engine_progress == "true",
    "prepared_image_source": prepared_image_source,
    "deployed_image_source": deployed_image_source if status == "succeeded" else "",
    "fetch_transport": fetch_transport or str(old.get("fetch_transport") or ""),
    "fetch_elapsed_ms": int(fetch_elapsed_ms) if fetch_elapsed_ms.isdigit() else int(old.get("fetch_elapsed_ms") or 0),
    "fetch_attempts": int(fetch_attempts) if fetch_attempts.isdigit() else int(old.get("fetch_attempts") or 0),
}
write_json_atomic(path, payload)
PY
  log "status=${status} stage=${stage} percent=${percent} message=${message}"
}

restore_env() {
  [[ -n "$ENV_BACKUP" ]] || return 0
  ENV_BACKUP_RESTORED="false"
  if [[ ! -f "$ENV_BACKUP" && ! -L "$ENV_BACKUP" ]]; then
    log "preserved .env backup is missing; refusing to claim restoration"
    return 1
  fi
  python3 "$APP_DIR/scripts/chat2api_update_storage.py" copy-file \
    "$ENV_BACKUP" "$APP_DIR/.env" --mode 0600
  ENV_BACKUP_RESTORED="true"
}

health_port() {
  local port=""
  if [[ -f "$APP_DIR/.env" ]]; then
    port="$(grep -E '^CHAT2API_PORT=' "$APP_DIR/.env" 2>/dev/null | tail -n1 | cut -d= -f2- | tr -d '\r' | tr -d '"' | tr -d "'" || true)"
  fi
  if ! [[ "$port" =~ ^[0-9]+$ ]] || (( port < 1 || port > 65535 )); then
    port="8765"
  fi
  printf '%s' "$port"
}

wait_health() {
  local port="$1"
  local attempts="${2:-60}"
  local response_file status
  response_file="$(mktemp /tmp/chat2api-update-version.XXXXXX)"
  for ((i=1; i<=attempts; i++)); do
    if status="$(curl --noproxy '*' -fsS --connect-timeout 2 --max-time 5 --max-filesize 1048576 \
      -o "$response_file" -w '%{http_code}' "http://127.0.0.1:${port}/version" 2>/dev/null)" &&
      [[ "$status" == 200 ]] && python3 - "$response_file" <<'PY'
import json,sys
try:
    value = json.load(open(sys.argv[1],encoding="utf8"))
    server = value["server"]
    valid = (value["object"] == "chat2api.version" and server["runtime_aligned"] is True
             and server["runtime_version"] and server["runtime_version"] == server["expected_runtime_version"])
except (OSError, ValueError, KeyError, TypeError):
    valid = False
sys.exit(0 if valid else 1)
PY
    then
      rm -f -- "$response_file"
      return 0
    fi
    sleep 1
  done
  rm -f -- "$response_file"
  return 1
}

runtime_sha_for_container() {
  local cid="$1" sha=""
  # Match app.runtime_code_identity: only an absent hotfix stamp permits
  # fallback to the baked commit. A corrupt stamp cannot prove identity.
  sha="$(timeout --signal=TERM --kill-after=3s 8s docker exec "$cid" python -c '
import os
from pathlib import Path
stamp = Path("/app/.gptauto-runtime-sha")
try:
    value = stamp.read_text(encoding="ascii").strip()
except FileNotFoundError:
    value = "" if stamp.is_symlink() else os.environ.get("CHAT2API_BUILD_COMMIT", "")
print(value)
' 2>/dev/null)" || sha=""
  if [[ ! "$sha" =~ ^[a-f0-9]{40}$ ]]; then
    # Imported rollback images preserve the exact pre-update Dockerfile labels.
    # A container export/import may not retain an environment-only build stamp,
    # so use the immutable OCI revision label as the final identity source.
    sha="$(timeout --signal=TERM --kill-after=3s 8s docker inspect \
      --format '{{ index .Config.Labels "org.opencontainers.image.revision" }}' "$cid" 2>/dev/null)" || sha=""
  fi
  [[ "$sha" =~ ^[a-f0-9]{40}$ ]] || sha=""
  printf '%s' "$sha"
}

verify_running_revision() {
  local expected="$1" cid
  cid="$(timeout --kill-after=3s 12s docker compose -f "$APP_DIR/docker-compose.yml" ps -q chat2api)" || return 1
  [[ -n "$cid" && "$cid" != *$'\n'* && "$expected" =~ ^[a-f0-9]{40}$ ]] || return 1
  [[ "$(runtime_sha_for_container "$cid")" == "$expected" ]]
}

only_docker_compose_dirty() {
  local paths=() path="" untracked=()
  mapfile -t paths < <({
    git -C "$APP_DIR" diff --name-only
    git -C "$APP_DIR" diff --cached --name-only
  } | sort -u)
  for path in "${paths[@]}"; do
    [[ -z "$path" ]] && continue
    [[ "$path" == "docker-compose.yml" ]] || return 1
  done
  # Untracked files in the Docker build context are not represented by the Git bundle.
  mapfile -t untracked < <(git -C "$APP_DIR" ls-files --others --exclude-standard -- app chrome_extension scripts Dockerfile requirements.txt .dockerignore)
  (( ${#untracked[@]} == 0 ))
}

prepare_github_known_hosts() {
  # Pin GitHub's published Ed25519 host key instead of accepting an unknown
  # host interactively. mktemp creates an exclusive owner-private file so a
  # stale /run path cannot redirect this privileged write.
  GITHUB_KNOWN_HOSTS_FILE="$(mktemp /run/chat2api-github-known-hosts.XXXXXX)"
  cat >"$GITHUB_KNOWN_HOSTS_FILE" <<'EOF'
github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl
ssh.github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl
EOF
}

fetch_refspec() {
  printf '+refs/heads/%s:refs/remotes/origin/%s' "$BRANCH" "$BRANCH"
}

run_fetch_transport() {
  local transport="$1"
  local start_ms end_ms elapsed_ms rc=0
  local refspec
  refspec="$(fetch_refspec)"
  FETCH_ATTEMPTS="$((FETCH_ATTEMPTS + 1))"
  start_ms="$(date +%s%3N)"
  log "git fetch attempt ${FETCH_ATTEMPTS} transport=${transport}"

  case "$transport" in
    ssh-443)
      GIT_TERMINAL_PROMPT=0 \
      GIT_SSH_COMMAND="ssh -o BatchMode=yes -o ConnectTimeout=${GITHUB_SSH_CONNECT_SECONDS} -o ConnectionAttempts=1 -o ServerAliveInterval=5 -o ServerAliveCountMax=1 -o HostName=ssh.github.com -o Port=443 -o HostKeyAlias=ssh.github.com -o UserKnownHostsFile=${GITHUB_KNOWN_HOSTS_FILE} -o GlobalKnownHostsFile=/dev/null -o StrictHostKeyChecking=yes -o HostKeyAlgorithms=ssh-ed25519" \
      timeout --signal=TERM --kill-after=5s "${GITHUB_SSH_FETCH_SECONDS}s" \
        git -C "$APP_DIR" fetch --prune "$GITHUB_SSH_URL" "$refspec" || rc=$?
      ;;
    ssh-22)
      GIT_TERMINAL_PROMPT=0 \
      GIT_SSH_COMMAND="ssh -o BatchMode=yes -o ConnectTimeout=${GITHUB_SSH_CONNECT_SECONDS} -o ConnectionAttempts=1 -o ServerAliveInterval=5 -o ServerAliveCountMax=1 -o HostKeyAlias=github.com -o UserKnownHostsFile=${GITHUB_KNOWN_HOSTS_FILE} -o GlobalKnownHostsFile=/dev/null -o StrictHostKeyChecking=yes -o HostKeyAlgorithms=ssh-ed25519" \
      timeout --signal=TERM --kill-after=5s "${GITHUB_SSH_FETCH_SECONDS}s" \
        git -C "$APP_DIR" fetch --prune "$GITHUB_SSH_URL" "$refspec" || rc=$?
      ;;
    https)
      GIT_TERMINAL_PROMPT=0 \
      timeout --signal=TERM --kill-after=5s "${GITHUB_HTTPS_FETCH_SECONDS}s" \
        git -c http.version=HTTP/1.1 \
            -c http.lowSpeedLimit=1024 \
            -c "http.lowSpeedTime=${GITHUB_HTTPS_LOW_SPEED_SECONDS}" \
            -C "$APP_DIR" fetch --prune "$GITHUB_HTTPS_URL" "$refspec" || rc=$?
      ;;
    *)
      log "unknown GitHub fetch transport: ${transport}"
      return 2
      ;;
  esac

  end_ms="$(date +%s%3N)"
  elapsed_ms="$((end_ms - start_ms))"
  if (( rc == 0 )); then
    FETCH_TRANSPORT="$transport"
    FETCH_ELAPSED_MS="$elapsed_ms"
    log "git fetch success transport=${transport} elapsed_ms=${elapsed_ms} attempt=${FETCH_ATTEMPTS}"
    return 0
  fi
  log "git fetch failed transport=${transport} elapsed_ms=${elapsed_ms} rc=${rc}; trying next transport"
  return "$rc"
}

fetch_main() {
  local cycle
  prepare_github_known_hosts
  for cycle in 1 2; do
    log "GitHub fetch transport cycle ${cycle}/2: SSH-443 -> SSH-22 -> HTTPS"
    if command -v ssh >/dev/null 2>&1; then
      if run_fetch_transport "ssh-443"; then return 0; fi
      if run_fetch_transport "ssh-22"; then return 0; fi
    else
      log "ssh client unavailable; skipping SSH transports"
    fi
    if run_fetch_transport "https"; then return 0; fi
    if (( cycle < 2 )); then sleep $((cycle * 2)); fi
  done
  return 1
}

normalize_legacy_updater_mode() {
  # v0.22.23's updater installer chmodded this tracked 100644 script to 0755.
  # That mode-only change made the updater reject its own worktree. Normalize
  # only when the file bytes are still exactly the committed bytes; genuine
  # local content edits remain protected by the dirty-worktree preflight.
  local rel="scripts/chat2api_server_update.sh"
  local current="${APP_DIR}/${rel}"
  [[ -f "$current" ]] || return 0
  if git -C "$APP_DIR" diff --quiet --ignore-submodules=all -- "$rel"; then
    return 0
  fi
  local expected
  expected="$(mktemp /tmp/chat2api-updater-head.XXXXXX)"
  if git -C "$APP_DIR" show "HEAD:${rel}" >"$expected" 2>/dev/null && cmp -s "$current" "$expected"; then
    chmod 0644 "$current"
    log "normalized legacy mode-only change on ${rel} back to 0644"
  fi
  rm -f "$expected"
}

run_compose_build() {
  local service="${1:-}"
  local renderer_base="${2:-}"
  local release_version
  local -a args=()
  if [[ "$USE_BUILD_CACHE" == "false" ]]; then
    args+=(--no-cache)
  fi
  args+=(--build-arg "CHAT2API_BUILD_COMMIT=$TARGET_COMMIT")
  # OCI metadata follows the checked-out runtime contract; never publish a stale fallback.
  release_version="$(python3 - "$APP_DIR/app/runtime_contract.py" <<'PY'
import re
import sys
from pathlib import Path
source = Path(sys.argv[1]).read_text(encoding="utf-8")
match = re.search(r'^SERVER_RUNTIME_VERSION\s*=\s*"([^"]+)"\s*  if [[ -n "$renderer_base" ]]; then
    args+=(--build-arg "VIDEO_RENDERER_BASE_IMAGE=$renderer_base")
  fi
  if [[ -n "$service" ]]; then
    args+=("$service")
  fi
  DOCKER_BUILDKIT=1 docker compose build "${args[@]}"
}

image_receipt_tool() {
  # Bootstrap executes the new main updater while a pinned restore can switch
  # the worktree back to an older commit without this helper. Use the same
  # immutable updater source for provenance throughout the transaction.
  local helper_sha="${CHAT2API_BOOTSTRAP_COMMIT:-}"
  if [[ -z "$helper_sha" ]]; then
    # A direct update (without bootstrap) can execute a freshly copied updater
    # against an older worktree; its exact target commit owns the helper.
    if [[ "${REQUEST_ACTION:-update}" == "update" ]]; then
      helper_sha="${TARGET_COMMIT:-${FROM_COMMIT:-}}"
    else
      helper_sha="${FROM_COMMIT:-}"
    fi
  fi
  if [[ "$helper_sha" =~ ^[a-f0-9]{40}$ ]]; then
    git -C "$APP_DIR" show "${helper_sha}:scripts/chat2api_image_receipt.py" | python3 - "$@"
  else
    python3 "$APP_DIR/scripts/chat2api_image_receipt.py" "$@"
  fi
}

fetch_release_manifest_api() {
  # User-independent public GitHub release asset. The helper authenticates
  # the exact release metadata/digest, not an alternate arbitrary URL.
  local manifest="$1" tag="$2" budget="$3"
  timeout --kill-after=1s "${budget}s" python3 "$APP_DIR/scripts/chat2api_release_manifest_transport.py" \
    "$tag" "$TARGET_COMMIT" "$manifest"
}

try_release_images() {
  local tag manifest verified config prepared engine_progress="0"
  [[ "$USE_BUILD_CACHE" != "false" && "${REQUEST_ACTION:-update}" == "update" ]] || return 1
  if [[ "${REQUEST_USE_ENGINE_PROGRESS:-false}" == "true" ]]; then
    engine_progress="1"
    log "per-request Engine byte progress requested for immutable release image preparation"
  fi
  tag="$(git -C "$APP_DIR" tag --points-at "$TARGET_COMMIT" --list 'v*' | head -n 1)" || return 1
  [[ "$tag" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || return 1
  manifest="$(mktemp)" || return 1
  # A short transient connection timeout should not skip the immutable
  # release path altogether. All attempts share the former 30s total
  # transport budget, including retry delay. Do not retry HTTP errors or
  # invalid metadata; only curl timeout (28) is eligible.
  local manifest_deadline=$((SECONDS + 30)) manifest_remaining manifest_window manifest_attempt=1 manifest_rc api_rc
  while true; do
    # SECONDS has integer resolution; reserve one second so its rounding
    # cannot extend the original transport budget.
    manifest_remaining=$((manifest_deadline - SECONDS - 1))
    if (( manifest_remaining <= 0 )) || ! : > "$manifest"; then
      rm -f "$manifest"
      return 1
    fi
    manifest_window="$manifest_remaining"
    # Leave time for the validated public-API path even when the first
    # connection succeeds but the response body/redirect stalls.
    if (( manifest_attempt == 1 && manifest_window > 10 )); then manifest_window=10; fi
    if curl -fsSL --connect-timeout 8 --max-time "$manifest_window" \
        "https://github.com/b8vipvip/chat2api/releases/download/$tag/images.json" -o "$manifest"; then
      break
    else
      manifest_rc=$?
    fi
    if (( manifest_rc == 28 && manifest_attempt == 1 )); then
      # Reserve two seconds for SECONDS rounding and timeout kill-after.
      manifest_remaining=$((manifest_deadline - SECONDS - 2))
      (( manifest_remaining <= 10 )) || manifest_remaining=10
      if (( manifest_remaining > 2 )); then
        : > "$manifest" || { rm -f "$manifest"; return 1; }
        log "release image manifest direct transport timed out; trying validated public API asset within original 30s budget"
        if fetch_release_manifest_api "$manifest" "$tag" "$manifest_remaining"; then
          break
        else
          api_rc=$?
          if (( api_rc == 2 )); then
            log "release image manifest API evidence invalid; refusing immutable release path"
            rm -f "$manifest"
            return 1
          fi
        fi
      fi
    fi
    if (( manifest_rc != 28 || manifest_attempt >= 3 || manifest_deadline - SECONDS <= 2 )); then
      rm -f "$manifest"
      return 1
    fi
    manifest_attempt=$((manifest_attempt + 1))
    log "release image manifest transport timed out; retrying within original 30s budget (attempt $manifest_attempt/3)"
    sleep 1 || { rm -f "$manifest"; return 1; }
  done
  # Set only on this child, including explicit default zero: inherited host
  # environment must never opt another queued request or rollback into Engine.
  if ! verified="$(CHAT2API_UPDATE_ENGINE_PROGRESS="$engine_progress" python3 "$APP_DIR/scripts/chat2api_image_manifest.py" "$manifest" "$TARGET_COMMIT" "$tag" --pull)"; then
    rm -f "$manifest"
    return 1
  fi
  rm -f "$manifest"
  config="$(docker compose config --format json)" || return 1
  # The published images are bound to the exact target Git SHA and verified by
  # digest + OCI revision/source labels. Local Compose overrides may customize
  # ports, volumes, environment, resource limits, and restart policy; preserve
  # those settings while reusing the already-built release images. Only Dockerfile
  # changes invalidate this image proof and force the local build fallback.
  git -C "$APP_DIR" diff --quiet "$TARGET_COMMIT" -- Dockerfile Dockerfile.video-renderer || return 1
  prepared="$(image_receipt_tool tag-release "$verified" "$config")" || return 1
  PREPARED_IMAGE_PROOF="$prepared"
  PREPARED_IMAGE_SOURCE="ghcr-verified"
}

capture_local_preparation() {
  local source="$1" config proof
  config="$(docker compose config --format json)" || return 1
  proof="$(image_receipt_tool capture-local "$config")" || return 1
  PREPARED_IMAGE_PROOF="$proof"
  PREPARED_IMAGE_SOURCE="$source"
}

build_new_image() {
  cd "$APP_DIR"
  PREPARED_IMAGE_SOURCE=""
  PREPARED_IMAGE_PROOF=""
  docker compose config -q
  if try_release_images; then
    log "verified GHCR images prepared under local Compose tags"
    return 0
  fi
  log "release images unavailable; using existing local build path"
  local build_log rc cache_label="cache"
  build_log="$(mktemp /tmp/chat2api-update-build.XXXXXX)"
  if [[ "$USE_BUILD_CACHE" == "false" ]]; then
    cache_label="no-cache"
    log "building Docker image without cache by administrator request"
  else
    log "building Docker image with existing BuildKit/layer cache"
  fi
  if run_compose_build "" "" 2>&1 | tee "$build_log"; then
    rm -f -- "$build_log"
    capture_local_preparation "local-build-${cache_label}" || return 1
    return 0
  else
    rc=$?
  fi

  # Some hosts have a Docker Hub mirror which incorrectly answers 404 for the
  # official Ubuntu 24.04 tag. Retry only this known resolver failure, using
  # Canonical's Amazon ECR Public mirror for the isolated renderer base image. Rebuild
  # the full Compose project so failures in any additional local service remain
  # fatal; the extra build arg is consumed only by Dockerfile.video-renderer.
  if grep -Eq 'failed to resolve source metadata for docker.io/library/ubuntu:24\.04|docker.io/library/ubuntu:24\.04: not found' "$build_log"; then
    log "Docker Hub mirror did not resolve ubuntu:24.04; retrying the full Compose build with Amazon ECR Public for the renderer"
    if run_compose_build "" "public.ecr.aws/docker/library/ubuntu:24.04"; then
      rm -f -- "$build_log"
      log "Full Compose image build succeeded after the isolated video-renderer base-image mirror fallback"
      capture_local_preparation "local-build-renderer-mirror-${cache_label}" || return 1
      return 0
    else
      rc=$?
    fi
  fi
  rm -f -- "$build_log"
  return "$rc"
}

service_container_ids() {
  local service="${1:-$COMPOSE_SERVICE}" ids=""
  # Empty output is authoritative only after a successful query. Include
  # stopped containers: multiple candidates cannot be backed up by one image.
  if ! ids="$(timeout --signal=TERM --kill-after=5s 15s \
    docker ps -aq --no-trunc \
      --filter "label=com.docker.compose.project.working_dir=${APP_DIR}" \
      --filter "label=com.docker.compose.service=${service}")"; then
    log "unable to enumerate $service containers; refusing to assume a fresh installation" >&2
    return 1
  fi
  printf '%s\n' "$ids"
}

capture_live_image_ids() {
  local api renderer
  api="$(service_container_ids "$COMPOSE_SERVICE")" || return 1
  renderer="$(service_container_ids video-renderer)" || return 1
  image_receipt_tool live "$api" "$renderer"
}

verify_prepared_image_aliases() {
  [[ -n "$PREPARED_IMAGE_SOURCE" && -n "$PREPARED_IMAGE_PROOF" ]] || return 1
  image_receipt_tool verify-aliases "$PREPARED_IMAGE_PROOF" >/dev/null
}

verify_live_image_receipt() {
  local live receipt
  live="$(capture_live_image_ids)" || return 1
  receipt="$(image_receipt_tool receipt "$PREPARED_IMAGE_SOURCE" "$PREPARED_IMAGE_PROOF" "$live")" || return 1
  DEPLOYED_IMAGE_RECEIPT="$receipt"
}

ensure_previous_image_available() {
  local image_id="$1" service="$2" container_id="$3" backup_ref="$4"
  local result="" backup_id="" tagged_id=""
  if [[ -z "$PREVIOUS_RUNTIME_VERSION" ]]; then
    log "previous $service image is missing and the old runtime release version cannot be determined" >&2
    return 1
  fi
  log "pinning previous $service image; if its image object is missing, reconstruct from the live container rootfs" >&2
  if ! result="$(python3 "$APP_DIR/scripts/chat2api_previous_image.py" \
    --image-id "$image_id" --service "$service" \
    --release-version "$PREVIOUS_RUNTIME_VERSION" --from-commit "$FROM_COMMIT" \
    --container-id "$container_id" --backup-ref "$backup_ref" \
    --repo-dir "$APP_DIR" --data-dir "$DATA_DIR" --export-timeout 180)"; then
    log "previous $service image could not be pinned or reconstructed; refusing build and container mutation" >&2
    return 1
  fi
  backup_id="$(python3 -c 'import json,sys; print(json.load(sys.stdin).get("backup_image_id", ""))' <<< "$result")" || return 1
  [[ "$backup_id" == sha256:* ]] || {
    log "previous $service rollback image ID is invalid" >&2
    return 1
  }
  tagged_id="$(docker image inspect --format '{{.Id}}' "$backup_ref")" || return 1
  [[ "$tagged_id" == "$backup_id" ]] || {
    log "previous $service rollback tag does not match the verified backup image ID" >&2
    return 1
  }
  log "pinned previous $service rollback image source=$(python3 -c 'import json,sys; print(json.load(sys.stdin).get("source", "unknown"))' <<< "$result")" >&2
  printf '%s' "$backup_id"
}

snapshot_previous_images() {
  local api_id="" renderer_id=""
  api_id="$(service_container_ids "$COMPOSE_SERVICE")" || return 1
  renderer_id="$(service_container_ids video-renderer)" || return 1
  # Never choose an arbitrary first container: a single retained image cannot
  # recover a service with ambiguous existing generations.
  if [[ -n "$api_id" && ! "$api_id" =~ ^[0-9a-f]{64}$ ]] ||
     [[ -n "$renderer_id" && ! "$renderer_id" =~ ^[0-9a-f]{64}$ ]]; then
    log "previous service container identity is ambiguous or invalid; refusing image snapshot"
    return 1
  fi
  if [[ -z "$api_id" ]]; then
    if [[ -n "$renderer_id" ]]; then
      log "renderer exists without previous API container; refusing a rollback-less deployment"
      return 1
    fi
    PREVIOUS_IMAGES_SNAPSHOTTED="true"
    log "no previous API or renderer container exists (fresh installation); no rollback image is available"
    return 0
  fi
  PREVIOUS_API_IMAGE_ID="$(docker inspect --format '{{.Image}}' "$api_id")" || return 1
  PREVIOUS_API_IMAGE_REF="$(docker inspect --format '{{.Config.Image}}' "$api_id")" || return 1
  [[ "$PREVIOUS_API_IMAGE_ID" == sha256:* && -n "$PREVIOUS_API_IMAGE_REF" ]] || {
    log "previous API image snapshot is incomplete"
    return 1
  }

  if [[ -n "$renderer_id" ]]; then
    PREVIOUS_RENDERER_IMAGE_ID="$(docker inspect --format '{{.Image}}' "$renderer_id")" || return 1
    PREVIOUS_RENDERER_IMAGE_REF="$(docker inspect --format '{{.Config.Image}}' "$renderer_id")" || return 1
    [[ "$PREVIOUS_RENDERER_IMAGE_ID" == sha256:* && -n "$PREVIOUS_RENDERER_IMAGE_REF" ]] || {
      log "previous video-renderer image snapshot is incomplete"
      return 1
    }
  fi
  PREVIOUS_API_ROLLBACK_IMAGE_ID="$(ensure_previous_image_available "$PREVIOUS_API_IMAGE_ID" chat2api "$api_id" chat2api-rollback-api:previous)" || return 1
  if [[ -n "$PREVIOUS_RENDERER_IMAGE_ID" ]]; then
    PREVIOUS_RENDERER_ROLLBACK_IMAGE_ID="$(ensure_previous_image_available "$PREVIOUS_RENDERER_IMAGE_ID" video-renderer "$renderer_id" chat2api-rollback-renderer:previous)" || return 1
  fi
  PREVIOUS_API_CONTAINER_ID="$api_id"
  PREVIOUS_RENDERER_CONTAINER_ID="$renderer_id"
  PREVIOUS_IMAGES_SNAPSHOTTED="true"
  log "captured rollback images before image build/replacement: api=$PREVIOUS_API_IMAGE_ID backup=$PREVIOUS_API_ROLLBACK_IMAGE_ID renderer=${PREVIOUS_RENDERER_IMAGE_ID:-none} renderer_backup=${PREVIOUS_RENDERER_ROLLBACK_IMAGE_ID:-none}"
}

restore_previous_image_tags() {
  local api_backup_ref="chat2api-rollback-api:previous"
  local renderer_backup_ref="chat2api-rollback-renderer:previous"
  local retained_id=""

  [[ "$PREVIOUS_API_ROLLBACK_IMAGE_ID" == sha256:* && -n "$PREVIOUS_API_IMAGE_REF" ]] || {
    log "previous API rollback image snapshot is incomplete; refusing unsafe rollback"
    return 1
  }

  # BuildKit/Compose may replace the original service tag during the forward
  # build. The dedicated rollback tag is the durable local reference captured
  # before that build; never address the old image by its now-stale ID alone.
  if ! docker image inspect "$api_backup_ref" >/dev/null 2>&1; then
    log "retained API rollback tag is missing: $api_backup_ref"
    return 1
  fi
  retained_id="$(docker image inspect --format '{{.Id}}' "$api_backup_ref")" || return 1
  if [[ "$retained_id" != "$PREVIOUS_API_ROLLBACK_IMAGE_ID" ]]; then
    log "retained API rollback tag ID mismatch: expected=$PREVIOUS_API_ROLLBACK_IMAGE_ID actual=$retained_id"
    return 1
  fi
  docker tag "$api_backup_ref" "$PREVIOUS_API_IMAGE_REF" || return 1
  retained_id="$(docker image inspect --format '{{.Id}}' "$PREVIOUS_API_IMAGE_REF")" || return 1
  [[ "$retained_id" == "$PREVIOUS_API_ROLLBACK_IMAGE_ID" ]] || {
    log "restored API image reference does not match the captured image ID"
    return 1
  }

  if [[ -n "$PREVIOUS_RENDERER_IMAGE_ID" ]]; then
    if ! docker image inspect "$renderer_backup_ref" >/dev/null 2>&1; then
      log "retained video-renderer rollback tag is missing: $renderer_backup_ref"
      return 1
    fi
    retained_id="$(docker image inspect --format '{{.Id}}' "$renderer_backup_ref")" || return 1
    if [[ "$retained_id" != "$PREVIOUS_RENDERER_ROLLBACK_IMAGE_ID" ]]; then
      log "retained video-renderer rollback tag ID mismatch: expected=$PREVIOUS_RENDERER_ROLLBACK_IMAGE_ID actual=$retained_id"
      return 1
    fi
    docker tag "$renderer_backup_ref" "$PREVIOUS_RENDERER_IMAGE_REF" || return 1
    retained_id="$(docker image inspect --format '{{.Id}}' "$PREVIOUS_RENDERER_IMAGE_REF")" || return 1
    [[ "$retained_id" == "$PREVIOUS_RENDERER_ROLLBACK_IMAGE_ID" ]] || {
      log "restored video-renderer image reference does not match the captured image ID"
      return 1
    }
  fi
  log "restored previous API and video-renderer tags from verified retained rollback references"
}

wait_renderer_healthy() {
  local container_id="$1"
  local timeout_seconds="${2:-240}"
  local elapsed=0 status=""
  local has_healthcheck=""
  has_healthcheck="$(docker inspect --format '{{if .Config.Healthcheck}}yes{{end}}' "$container_id" 2>/dev/null || true)"
  if [[ "$has_healthcheck" != "yes" ]]; then
    log "video-renderer has no Docker healthcheck; relying on running state"
    return 0
  fi
  while (( elapsed < timeout_seconds )); do
    status="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}missing{{end}}' "$container_id" 2>/dev/null || true)"
    case "$status" in
      healthy)
        log "video-renderer Docker healthcheck passed"
        return 0
        ;;
      unhealthy)
        log "video-renderer Docker healthcheck reported unhealthy"
        docker logs --tail=120 "$container_id" || true
        return 1
        ;;
      missing)
        log "video-renderer healthcheck metadata disappeared"
        return 1
        ;;
    esac
    sleep 2
    elapsed=$((elapsed + 2))
  done
  log "video-renderer did not become healthy within ${timeout_seconds}s (last status=${status:-unknown})"
  docker logs --tail=120 "$container_id" || true
  return 1
}

replace_chat2api_container() {
  local phase="$1"
  local ids=""
  local renderer_ids=""
  local renderer_id=""
  local renderer_running=""
  local compose_services=""
  if [[ -z "$phase" ]]; then phase="deploy"; fi
  cd "$APP_DIR"

  if [[ "$phase" == "deploy" ]]; then
    # Capture immutable local image IDs and their Compose tags before stopping
    # anything. Rollback must never need to contact Docker Hub or rebuild.
    # Do not mark deployment as started until this preflight succeeds: a
    # snapshot failure leaves the currently running containers untouched.
    if [[ "$PREVIOUS_IMAGES_SNAPSHOTTED" != "true" ]]; then
      snapshot_previous_images || return 1
    fi
  fi

  # Re-check before any stop/removal. A long pull/build may outlive the
  # original container generation. Also never treat discovery/config errors
  # as absence of a service, including during rollback.
  ids="$(service_container_ids)" || return 1
  renderer_ids="$(service_container_ids video-renderer)" || return 1
  compose_services="$(docker compose config --services)" || return 1
  if ! grep -Fxq "$COMPOSE_SERVICE" <<<"$compose_services"; then
    log "Compose API service is missing; refusing container mutation"
    return 1
  fi
  if [[ "$phase" == "deploy" ]]; then
    if [[ "$ids" != "$PREVIOUS_API_CONTAINER_ID" ||
          "$renderer_ids" != "$PREVIOUS_RENDERER_CONTAINER_ID" ]]; then
      log "previous service containers changed after rollback snapshot; refusing deployment mutation"
      return 1
    fi
    DEPLOYMENT_STARTED="true"
  fi

  if [[ -n "$ids" ]]; then
    log "$phase: stopping existing $COMPOSE_SERVICE container(s): $(tr '\n' ' ' <<<"$ids")"
    if ! timeout --signal=TERM --kill-after=5s "$CONTAINER_STOP_COMMAND_SECONDS"s \
      docker stop --timeout "$CONTAINER_STOP_SECONDS" $ids; then
      log "$phase: graceful stop timed out/failed; forcing old $COMPOSE_SERVICE container(s) down"
      timeout --signal=KILL 15s docker kill $ids >/dev/null 2>&1 || true
    fi

    # Never pass -v: /app/data is a host bind mount and update recovery must not
    # remove any persistent data. Remove only the old API service container.
    if ! timeout --signal=TERM --kill-after=5s "$CONTAINER_REMOVE_COMMAND_SECONDS"s \
      docker rm -f $ids; then
      log "$phase: failed to remove old $COMPOSE_SERVICE container(s) within bounded timeout"
      return 1
    fi
  fi

  log "$phase: creating $COMPOSE_SERVICE from the already-built image"
  if ! timeout --signal=TERM --kill-after=10s "$COMPOSE_UP_COMMAND_SECONDS"s \
    docker compose up -d --no-deps --no-build --pull never "$COMPOSE_SERVICE"; then
    # A Compose CLI can time out after the engine has already started the new
    # container. Accept that case only if the actual HTTP service is healthy.
    log "$phase: docker compose up did not finish in time; checking service health before failing"
    if ! wait_health "$(health_port)" 12; then
      return 1
    fi
    log "$phase: service is healthy despite Compose CLI timeout; continuing"
  fi

  # Reconcile the isolated renderer at the same exact source SHA as the API.
  if grep -qx "video-renderer" <<<"$compose_services"; then
    log "$phase: stopping the previous isolated video-renderer before replacement"
    if [[ -n "$renderer_ids" ]]; then
      timeout --signal=TERM --kill-after=5s "$CONTAINER_STOP_COMMAND_SECONDS"s \
        docker stop --timeout "$CONTAINER_STOP_SECONDS" $renderer_ids >/dev/null 2>&1 || true
      if ! timeout --signal=TERM --kill-after=5s "$CONTAINER_REMOVE_COMMAND_SECONDS"s \
        docker rm -f $renderer_ids >/dev/null; then
        log "$phase: failed to remove previous video-renderer container"
        return 1
      fi
    fi
    log "$phase: starting isolated video-renderer from the already-built exact-SHA image"
    if ! timeout --signal=TERM --kill-after=10s "$COMPOSE_UP_COMMAND_SECONDS"s \
      docker compose up -d --no-deps --no-build --pull never video-renderer; then
      log "$phase: video-renderer compose up failed or timed out"
      return 1
    fi
    renderer_id="$(docker compose ps -q video-renderer 2>/dev/null | head -n 1)"
    if [[ -z "$renderer_id" ]]; then
      log "$phase: video-renderer container id is unavailable after compose up"
      return 1
    fi
    renderer_running="$(docker inspect --format '{{.State.Running}}' "$renderer_id" 2>/dev/null || true)"
    if [[ "$renderer_running" != "true" ]]; then
      log "$phase: video-renderer container is not running after compose up"
      return 1
    fi
    log "$phase: isolated video-renderer is running"
    if ! wait_renderer_healthy "$renderer_id" 240; then
      log "$phase: isolated video-renderer failed its Docker healthcheck"
      return 1
    fi
  else
    if [[ -n "$renderer_ids" ]]; then
      log "$phase: removing video-renderer orphan from a release without video-generation support"
      timeout --signal=TERM --kill-after=5s "$CONTAINER_REMOVE_COMMAND_SECONDS"s \
        docker rm -f $renderer_ids >/dev/null || return 1
    fi
  fi
  return 0
}

rollback() {
  [[ "$CODE_SWITCHED" == "true" ]] || return 0
  ROLLBACK_COMMIT="${ROLLBACK_SOURCE_COMMIT:-$FROM_COMMIT}"

  # If CI/build failed before any production container mutation, restore only
  # the checked-out source/config. Rebuilding the untouched old container is
  # unnecessary and can itself create a second outage.
  if [[ "$DEPLOYMENT_STARTED" != "true" ]]; then
    set +e
    git -C "$APP_DIR" reset --hard "$ROLLBACK_COMMIT"
    local git_rc=$?
    local env_rc=0 compose_rc=0
    restore_env || env_rc=$?
    restore_local_compose_backup || compose_rc=$?
    if (( git_rc == 0 && env_rc == 0 && compose_rc == 0 )); then
      ROLLBACK_RESULT="not_required"
      log "production deployment never started; restored source/config and left the running container untouched"
    else
      ROLLBACK_RESULT="failed"
      log "pre-deployment source/config restoration failed (git=${git_rc}, env=${env_rc}, compose=${compose_rc})"
    fi
    set -e
    return 0
  fi

  if [[ "$SMART_HOTFIX_ATTEMPTED" == "true" ]]; then
    # The hotfix helper owns container file restoration and its health check.
    set +e
    git -C "$APP_DIR" reset --hard "$ROLLBACK_COMMIT"
    local git_rc=$?
    local env_rc=0 compose_rc=0
    restore_env || env_rc=$?
    restore_local_compose_backup || compose_rc=$?
    set -e
    if (( git_rc != 0 || env_rc != 0 || compose_rc != 0 )); then
      ROLLBACK_RESULT="failed"
      ROLLBACK_SUCCEEDED="false"
      log "hotfix rollback source/config restoration failed (git=${git_rc}, env=${env_rc}, compose=${compose_rc})"
    elif [[ "$ROLLBACK_RESULT" == "succeeded" && "$ROLLBACK_SUCCEEDED" == "true" ]]; then
      log "hotfix helper confirmed container rollback and old-version health"
    elif [[ "$ROLLBACK_RESULT" == "not_required" ]]; then
      log "hotfix helper rejected the update before mutating the production container"
    else
      ROLLBACK_RESULT="failed"
      log "hotfix helper could not verify container rollback; manual recovery evidence is required"
    fi
    return 0
  fi

  ROLLBACK_RESULT="failed"
  write_status "running" "rollback" "92" "新版本未通过验证，正在自动回滚到 ${ROLLBACK_COMMIT:0:12}"
  log "rolling back source to $ROLLBACK_COMMIT"
  set +e
  git -C "$APP_DIR" reset --hard "$ROLLBACK_COMMIT"
  local git_rc=$?
  local env_rc=0 compose_rc=0
  restore_env || env_rc=$?
  restore_local_compose_backup || compose_rc=$?
  if (( git_rc == 0 && env_rc == 0 && compose_rc == 0 )); then
    # The old container has already been replaced, but its image layers remain
    # addressable by the captured image ID. Reapply the original Compose tag and
    # recreate from that exact local image; do not invoke build or pull here.
    if restore_previous_image_tags; then
      replace_chat2api_container "rollback"
      local up_rc=$?
      if (( up_rc == 0 )) && wait_health "$(health_port)" 45 && verify_running_revision "$ROLLBACK_COMMIT"; then
        ROLLBACK_SUCCEEDED="true"
        ROLLBACK_RESULT="succeeded"
        log "automatic rollback succeeded from retained image IDs; previous service passed health check"
      fi
    else
      log "automatic rollback could not restore retained image IDs; no registry/build fallback will risk a second outage"
    fi
  else
    log "rollback source/config restoration failed (git=${git_rc}, env=${env_rc}, compose=${compose_rc}); recovery backups are preserved"
  fi
  set -e
}

restore_local_compose_backup() {
  [[ "$LOCAL_COMPOSE_BACKUP_CREATED" == "true" ]] || return 0
  LOCAL_COMPOSE_BACKUP_RESTORED="false"
  if [[ ! -f "$LOCAL_COMPOSE_BACKUP_FILE" && ! -L "$LOCAL_COMPOSE_BACKUP_FILE" ]]; then
    log "preserved docker-compose backup is missing; refusing to claim restoration"
    return 1
  fi
  python3 "$APP_DIR/scripts/chat2api_update_storage.py" copy-file \
    "$LOCAL_COMPOSE_BACKUP_FILE" "$APP_DIR/docker-compose.yml" --mode 0644
  LOCAL_COMPOSE_BACKUP_RESTORED="true"
  log "restored preserved local docker-compose.yml"
}

prepare_local_compose_override() {
  local paths=()
  mapfile -t paths < <({
    git -C "$APP_DIR" diff --name-only
    git -C "$APP_DIR" diff --cached --name-only
  } | sort -u)
  local path=""
  for path in "${paths[@]}"; do
    [[ -z "$path" ]] && continue
    if [[ "$path" != "docker-compose.yml" ]]; then
      return 1
    fi
  done
  [[ -f "$APP_DIR/docker-compose.yml" && ! -L "$APP_DIR/docker-compose.yml" ]] || return 1
  if [[ -e "$LOCAL_COMPOSE_BACKUP_FILE" || -L "$LOCAL_COMPOSE_BACKUP_FILE" ]]; then
    log "stale local compose backup exists; refusing to overwrite recovery evidence"
    return 1
  fi
  python3 "$APP_DIR/scripts/chat2api_update_storage.py" copy-file \
    "$APP_DIR/docker-compose.yml" "$LOCAL_COMPOSE_BACKUP_FILE" --mode 0600
  LOCAL_COMPOSE_BACKUP_CREATED="true"
  LOCAL_COMPOSE_OVERRIDE="true"
  log "detected local docker-compose.yml override; it will be three-way merged into the target release"
  return 0
}

merge_local_compose_override() {
  [[ "$LOCAL_COMPOSE_OVERRIDE" == "true" ]] || return 0
  LOCAL_COMPOSE_BASE_FILE="$(mktemp "${DATA_DIR}/.admin-update-compose-base.XXXXXX")"
  LOCAL_COMPOSE_REMOTE_FILE="$(mktemp "${DATA_DIR}/.admin-update-compose-remote.XXXXXX")"
  LOCAL_COMPOSE_MERGED_FILE="$(mktemp "${DATA_DIR}/.admin-update-compose-merged.XXXXXX")"
  git -C "$APP_DIR" show "${FROM_COMMIT}:docker-compose.yml" >"$LOCAL_COMPOSE_BASE_FILE"
  git -C "$APP_DIR" show "${TARGET_COMMIT}:docker-compose.yml" >"$LOCAL_COMPOSE_REMOTE_FILE"
  local merge_rc=0
  set +e
  git -C "$APP_DIR" merge-file -p -q \
    -L "local docker-compose.yml" \
    -L "base ${FROM_COMMIT:0:12}" \
    -L "remote ${TARGET_COMMIT:0:12}" \
    "$LOCAL_COMPOSE_BACKUP_FILE" "$LOCAL_COMPOSE_BASE_FILE" "$LOCAL_COMPOSE_REMOTE_FILE" \
    >"$LOCAL_COMPOSE_MERGED_FILE"
  merge_rc=$?
  set -e
  rm -f -- "$LOCAL_COMPOSE_BASE_FILE" "$LOCAL_COMPOSE_REMOTE_FILE"
  LOCAL_COMPOSE_BASE_FILE=""
  LOCAL_COMPOSE_REMOTE_FILE=""
  if (( merge_rc != 0 )); then
    log "local docker-compose.yml cannot be merged cleanly with target ${TARGET_COMMIT:0:12}; update remains non-destructive"
    return 1
  fi
  return 0
}

cleanup() {
  if [[ -n "$ENV_BACKUP_DIR" ]]; then
    if [[ "$CODE_SWITCHED" != "true" || "$ENV_BACKUP_RESTORED" == "true" || "$UPDATE_SUCCEEDED" == "true" ]]; then
      rm -rf -- "$ENV_BACKUP_DIR" || true
    else
      log "preserving .env backup for recovery: $ENV_BACKUP_DIR"
    fi
  fi
  [[ -n "$GITHUB_KNOWN_HOSTS_FILE" ]] && rm -f -- "$GITHUB_KNOWN_HOSTS_FILE" || true
  [[ -n "$LOCAL_COMPOSE_MERGED_FILE" ]] && rm -f -- "$LOCAL_COMPOSE_MERGED_FILE" || true
  [[ -n "$LOCAL_COMPOSE_BASE_FILE" ]] && rm -f -- "$LOCAL_COMPOSE_BASE_FILE" || true
  [[ -n "$LOCAL_COMPOSE_REMOTE_FILE" ]] && rm -f -- "$LOCAL_COMPOSE_REMOTE_FILE" || true
  [[ -n "$CI_RESULT_FILE" ]] && rm -f -- "$CI_RESULT_FILE" || true
  [[ -n "$HOTFIX_RESULT_FILE" ]] && rm -f -- "$HOTFIX_RESULT_FILE" || true
  [[ -n "$FALLBACK_CI_FILE" ]] && rm -f -- "$FALLBACK_CI_FILE" || true
  if [[ "$LOCAL_COMPOSE_BACKUP_CREATED" == "true" ]]; then
    if [[ "$CODE_SWITCHED" != "true" || "$LOCAL_COMPOSE_BACKUP_RESTORED" == "true" || "$UPDATE_SUCCEEDED" == "true" ]]; then
      rm -f -- "$LOCAL_COMPOSE_BACKUP_FILE" || true
    else
      log "preserving docker-compose backup because restoration was not confirmed: $LOCAL_COMPOSE_BACKUP_FILE"
    fi
  fi
}

on_exit() {
  local rc=$?
  trap - EXIT
  if (( rc != 0 )); then
    if [[ -z "$UPDATE_ERROR_DETAIL" ]]; then
      UPDATE_ERROR_DETAIL="${CURRENT_MESSAGE}失败（退出码 ${rc}）"
    fi
    rollback || true
    write_status "failed" "$CURRENT_STAGE" "$CURRENT_PERCENT" "${CURRENT_MESSAGE}失败（退出码 ${rc}）"
    if [[ "$ROLLBACK_SUCCEEDED" == "true" ]]; then
      write_status "failed" "rollback" "100" "更新失败，但已自动回滚并恢复旧版本服务"
    elif [[ "$ROLLBACK_RESULT" == "not_required" ]]; then
      log "rollback not required: production runtime was not changed"
    fi
  fi
  cleanup
  exit "$rc"
}
trap on_exit EXIT

if ! REQUEST_ID="$(read_request_id)" || ! USE_BUILD_CACHE="$(read_use_build_cache)" ||
   ! REQUEST_ACTION="$(read_request_field action)" ||
   ! REQUEST_USE_ENGINE_PROGRESS="$(read_use_engine_progress)" ||
   ! REQUEST_PIN_ID="$(read_request_field pin_id)" ||
   ! REQUEST_PIN_NAME="$(read_request_field name)" ||
   ! REQUEST_RUNTIME_SHA="$(read_request_field runtime_sha)" ||
   ! REQUEST_VERSION="$(read_request_field version)"; then
  log "updater request file failed private-storage validation; discarding only the request path"
  rm -f -- "$REQUEST_FILE"
  exit 74
fi
if [[ -n "${CHAT2API_BOOTSTRAP_REQUEST:-}" && "$REQUEST_ID" != "$CHAT2API_BOOTSTRAP_REQUEST" ]]; then
  log "request changed after bootstrap; leaving the pending request untouched"
  trap - EXIT
  exit 75
fi
rm -f -- "$REQUEST_FILE"
[[ -n "$REQUEST_VERSION" ]] || REQUEST_VERSION="unknown"
if [[ -e "$LOCAL_COMPOSE_BACKUP_FILE" || -L "$LOCAL_COMPOSE_BACKUP_FILE" ]]; then
  log "unreconciled local compose backup exists; refusing to start a second update"
  exit 73
fi
case "$REQUEST_ACTION" in
  update) write_status "running" "starting" "2" "主机更新助手已接管更新任务" ;;
  pin) CI_STATUS="not_required"; write_status "running" "starting" "2" "主机更新助手已接管定版任务" ;;
  restore) write_status "running" "starting" "2" "主机更新助手已接管定版恢复任务" ;;
  remove-pin) CI_STATUS="not_required"; write_status "running" "starting" "2" "主机更新助手已接管定版移除任务" ;;
  *) log "unsupported updater action: $REQUEST_ACTION"; exit 74 ;;
esac

python3 "$APP_DIR/scripts/chat2api_server_pins.py" recover-removals --data-dir "$DATA_DIR"

if [[ "$REQUEST_ACTION" == "remove-pin" ]]; then
  [[ "$REQUEST_PIN_ID" =~ ^pin_[0-9a-f]{18}$ ]] || exit 74
  python3 "$APP_DIR/scripts/chat2api_server_pins.py" remove --data-dir "$DATA_DIR" --pin-id "$REQUEST_PIN_ID"
  write_status "succeeded" "completed" "100" "定版已移除，当前运行服务未变更"
  UPDATE_SUCCEEDED="true"
  trap - EXIT
  cleanup
  exit 0
fi

write_status "running" "preflight" "8" "正在检查 Git、Docker Compose 与工作区"
[[ -d "$APP_DIR/.git" ]] || { log "missing git repository at $APP_DIR"; exit 2; }
command -v git >/dev/null
command -v docker >/dev/null
command -v curl >/dev/null
command -v timeout >/dev/null
docker compose version >/dev/null

remote_url="$(git -C "$APP_DIR" remote get-url origin 2>/dev/null || true)"
case "$remote_url" in
  "$EXPECTED_REPO"|"$GITHUB_HTTPS_URL"|"$GITHUB_SSH_URL"|"ssh://git@ssh.github.com:443/b8vipvip/chat2api.git") ;;
  *) log "unexpected origin remote: $remote_url"; exit 3 ;;
esac

FROM_COMMIT="$(git -C "$APP_DIR" rev-parse HEAD)"
PREVIOUS_RUNTIME_VERSION="$(python3 - "$APP_DIR/app/runtime_contract.py" <<'PY'
import re, sys
try:
    source = open(sys.argv[1], encoding="utf-8").read()
except OSError:
    source = ""
match = re.search(r'^SERVER_RUNTIME_VERSION\s*=\s*"([0-9]+\.[0-9]+\.[0-9]+)"', source, re.M)
print(match.group(1) if match else "")
PY
)"
normalize_legacy_updater_mode
tracked_dirty="$(git -C "$APP_DIR" status --porcelain --untracked-files=no)"
if [[ "$REQUEST_ACTION" == "pin" ]]; then
  if ! only_docker_compose_dirty; then
    log "定版前发现非 compose 本地修改或 Docker 构建上下文中的未跟踪文件，拒绝创建不完整代码快照"
    printf '%s\n' "$tracked_dirty"
    exit 4
  fi
elif [[ -n "$tracked_dirty" ]]; then
  if ! prepare_local_compose_override; then
    log "tracked working tree is dirty outside the supported docker-compose.yml local override; refusing destructive update"
    printf '%s\n' "$tracked_dirty"
    exit 4
  fi
fi
write_status "running" "backup" "14" "正在确认当前运行代码版本 ${FROM_COMMIT:0:12}"
if [[ "$REQUEST_ACTION" == "pin" ]]; then
  if [[ ! "$REQUEST_PIN_ID" =~ ^pin_[0-9a-f]{18}$ || ! "$REQUEST_RUNTIME_SHA" =~ ^[a-f0-9]{40}$ ]]; then
    log "pin request is missing a valid pin ID or runtime SHA"
    exit 74
  fi
  RUNTIME_CONTAINER="$(docker compose -f "$APP_DIR/docker-compose.yml" ps -q chat2api || true)"
  [[ -n "$RUNTIME_CONTAINER" ]] || { log "cannot create a pin without a running chat2api container"; exit 10; }
  RUNTIME_SHA="$(runtime_sha_for_container "$RUNTIME_CONTAINER")"
  if [[ -z "$RUNTIME_SHA" || "$RUNTIME_SHA" != "$REQUEST_RUNTIME_SHA" ]]; then
    log "runtime SHA changed or cannot be verified; refusing to pin a different checkout"
    exit 10
  fi
  git -C "$APP_DIR" cat-file -e "${RUNTIME_SHA}^{commit}"
  if ! wait_health "$(health_port)" 3; then
    log "running service did not pass the pre-pin health check"
    exit 10
  fi
  TARGET_COMMIT="$RUNTIME_SHA"
  write_status "running" "pin" "60" "正在为当前运行版本 ${TARGET_COMMIT:0:12} 创建 Git Bundle 并计算 SHA-256"
  python3 "$APP_DIR/scripts/chat2api_server_pins.py" create \
    --worktree "$APP_DIR" --data-dir "$DATA_DIR" --pin-id "$REQUEST_PIN_ID" \
    --commit "$TARGET_COMMIT" --version "$REQUEST_VERSION" --name "$REQUEST_PIN_NAME" --kind manual
  write_status "succeeded" "completed" "100" "定版成功：v${REQUEST_VERSION} · ${TARGET_COMMIT:0:12}，备份已校验并持久保存"
  UPDATE_SUCCEEDED="true"
  trap - EXIT
  cleanup
  exit 0
fi
if [[ -f "$APP_DIR/.env" || -L "$APP_DIR/.env" ]]; then
  ENV_BACKUP_DIR="$(mktemp -d /tmp/chat2api-env.XXXXXX)"
  ENV_BACKUP="${ENV_BACKUP_DIR}/.env"
  python3 "$APP_DIR/scripts/chat2api_update_storage.py" copy-file \
    "$APP_DIR/.env" "$ENV_BACKUP" --mode 0600
fi

# Keep HTTPS fallback on HTTP/1.1 because some Ubuntu/GnuTLS paths
# intermittently terminate GitHub HTTP/2 sessions early.
git -C "$APP_DIR" config http.version HTTP/1.1

if [[ "$REQUEST_ACTION" == "restore" ]]; then
  if [[ ! "$REQUEST_PIN_ID" =~ ^pin_[0-9a-f]{18}$ ]]; then
    log "restore request is missing a valid pin ID"
    exit 74
  fi
  RUNTIME_CONTAINER="$(docker compose -f "$APP_DIR/docker-compose.yml" ps -q chat2api || true)"
  [[ -n "$RUNTIME_CONTAINER" ]] || { log "cannot restore without a running chat2api container to protect"; exit 10; }
  RUNTIME_SHA="$(runtime_sha_for_container "$RUNTIME_CONTAINER")"
  [[ "$RUNTIME_SHA" =~ ^[a-f0-9]{40}$ ]] || { log "current running code SHA is unverified; refusing restore"; exit 10; }
  git -C "$APP_DIR" cat-file -e "${RUNTIME_SHA}^{commit}"
  ROLLBACK_SOURCE_COMMIT="$RUNTIME_SHA"
  AUTO_PIN_ID="pin_$(python3 -c 'import secrets; print(secrets.token_hex(9))')"
  python3 "$APP_DIR/scripts/chat2api_server_pins.py" create \
    --worktree "$APP_DIR" --data-dir "$DATA_DIR" --pin-id "$AUTO_PIN_ID" \
    --commit "$RUNTIME_SHA" --version "$REQUEST_VERSION" \
    --name "自动保护备份 · 恢复前" --kind automatic-rollback
  PIN_RECORD_JSON="$(python3 "$APP_DIR/scripts/chat2api_server_pins.py" verify \
    --worktree "$APP_DIR" --data-dir "$DATA_DIR" --pin-id "$REQUEST_PIN_ID")"
  TARGET_COMMIT="$(python3 -c 'import json,sys; print(json.load(sys.stdin)["commit"])' <<<"$PIN_RECORD_JSON")"
  [[ "$TARGET_COMMIT" =~ ^[a-f0-9]{40}$ ]] || { log "selected pin did not resolve to a valid commit"; exit 74; }
  write_status "running" "restore" "32" "定版备份 SHA-256 校验通过；已创建当前运行版本的自动保护点，目标 ${TARGET_COMMIT:0:12}"
else
  write_status "running" "fetch" "24" "正在从 GitHub 拉取 main：SSH-443 → SSH-22 → HTTPS 自动容灾"
  if [[ -n "${CHAT2API_BOOTSTRAP_COMMIT:-}" ]]; then
    TARGET_COMMIT="$CHAT2API_BOOTSTRAP_COMMIT"
    if [[ ! "$TARGET_COMMIT" =~ ^[a-f0-9]{40}$ || "$(git -C "$APP_DIR" rev-parse "origin/${BRANCH}")" != "$TARGET_COMMIT" ]]; then
      log "bootstrap target and remote tracking branch differ; refusing a moving deployment"
      exit 5
    fi
    FETCH_TRANSPORT="${CHAT2API_BOOTSTRAP_TRANSPORT:-bootstrap}"
    FETCH_ELAPSED_MS="${CHAT2API_BOOTSTRAP_MS:-0}"
    FETCH_ATTEMPTS="${CHAT2API_BOOTSTRAP_ATTEMPTS:-1}"
  else
    # Compatibility with a previously installed bootstrap launcher.
    if ! fetch_main; then
      log "git fetch failed on all bounded transports"
      exit 5
    fi
    TARGET_COMMIT="$(git -C "$APP_DIR" rev-parse "origin/${BRANCH}")"
  fi
  write_status "running" "fetch" "32" "GitHub main=${TARGET_COMMIT:0:12}；通道=${FETCH_TRANSPORT}；耗时=${FETCH_ELAPSED_MS}ms；尝试=${FETCH_ATTEMPTS}"
fi
if [[ "$LOCAL_COMPOSE_OVERRIDE" == "true" ]]; then
  write_status "running" "fetch" "34" "检测到本地 docker-compose.yml 修改，正在与目标提交做安全三方合并"
  if ! merge_local_compose_override; then
    exit 4
  fi
fi

# Git checkout != Docker runtime. Verify the actual running source SHA first.
RUNTIME_SHA=""
RUNTIME_CONTAINER="$(docker compose -f "$APP_DIR/docker-compose.yml" ps -q chat2api || true)"
if [[ -n "$RUNTIME_CONTAINER" ]]; then
  RUNTIME_SHA="$(runtime_sha_for_container "$RUNTIME_CONTAINER")"
fi
if [[ "$TARGET_COMMIT" == "$FROM_COMMIT" && "$RUNTIME_SHA" != "$TARGET_COMMIT" ]]; then
  log "Git already current but running container is unverified/old: ${RUNTIME_SHA:-unknown}; rebuilding"
fi
if [[ "$TARGET_COMMIT" == "$FROM_COMMIT" && "$RUNTIME_SHA" == "$TARGET_COMMIT" ]]; then
  if ! wait_health "$(health_port)" 3 || ! verify_running_revision "$TARGET_COMMIT"; then
    UPDATE_ERROR_DETAIL="Current revision failed health or identity verification"
    exit 6
  fi
  live_image_ids="$(capture_live_image_ids)" || live_image_ids="{}"
  retained_receipt="$(image_receipt_tool retain "$DEPLOYMENT_FILE" "$TARGET_COMMIT" "$live_image_ids")" || retained_receipt="null"
  DEPLOYED_IMAGE_SOURCE="$(python3 - "$DEPLOYMENT_FILE" "$TARGET_COMMIT" "$REQUEST_ACTION" "$REQUEST_PIN_ID" "$retained_receipt" <<'PY'
import json, os, sys
from datetime import datetime, timezone
from pathlib import Path
sys.path.insert(0, str(Path(os.environ.get("APP_DIR", "/opt/chat2api")) / "scripts"))
from chat2api_update_storage import write_json_atomic
path = Path(sys.argv[1]); sha = sys.argv[2]; action = sys.argv[3]; pin_id = sys.argv[4]
payload = {"commit": sha, "branch": "main", "repository": "b8vipvip/chat2api", "updated_at": datetime.now(timezone.utc).isoformat()}
receipt = json.loads(sys.argv[5])
if receipt is not None:
    payload["image_preparation"] = receipt
if action == "restore":
    payload["update_mode"] = "pinned-restore"
    payload["restored_from_pin"] = pin_id
write_json_atomic(path, payload)
print(receipt["source"] if receipt is not None else "")
PY
)"
  write_status "succeeded" "completed" "100" "当前已经是 GitHub main 最新提交 ${TARGET_COMMIT:0:12}"
  UPDATE_SUCCEEDED="true"
  trap - EXIT
  cleanup
  exit 0
fi

write_status "running" "checkout" "40" "正在切换到 GitHub main ${TARGET_COMMIT:0:12}"
# Mark the transition before the first mutating Git command so a partial
# checkout/reset failure still enters the rollback path.
CODE_SWITCHED="true"
git -C "$APP_DIR" checkout "$BRANCH"
git -C "$APP_DIR" reset --hard "$TARGET_COMMIT"
if [[ "$LOCAL_COMPOSE_OVERRIDE" == "true" ]]; then
  python3 "$APP_DIR/scripts/chat2api_update_storage.py" copy-file \
    "$LOCAL_COMPOSE_MERGED_FILE" "$APP_DIR/docker-compose.yml" --mode 0644
  log "reapplied merged local docker-compose.yml after source checkout"
fi
restore_env

# GPTAuto is the only change classifier. The existing host updater retains
# exclusive Docker deployment ownership and its systemd flock.
SMART_PLAN_TOOL="$APP_DIR/.github/gptauto/smart_update.py"
SMART_APPLY_TOOL="$APP_DIR/.github/gptauto/runtime_hotfix.py"
if [[ "$REQUEST_ACTION" == "restore" ]]; then
  SMART_UPDATE_MODE="verified-image"
  SMART_PLAN_JSON='{"required_checks":["CI","Production image smoke"]}'
  log "pinned restore always requires a full verified image build and exact-SHA CI"
elif [[ -f "$SMART_PLAN_TOOL" ]]; then
  if smart_plan="$(python3 "$SMART_PLAN_TOOL" --repo chat2api       --worktree "$APP_DIR" --from-sha "$FROM_COMMIT" --target-sha "$TARGET_COMMIT")"; then
    SMART_PLAN_JSON="$smart_plan"
    SMART_UPDATE_MODE="$(python3 -c 'import json,sys; print(json.load(sys.stdin)["mode"])' <<<"$smart_plan")"
    log "GPTAuto exact-SHA smart update: $SMART_UPDATE_MODE; $smart_plan"
  else
    log "GPTAuto smart plan invalid; full image verification is required"
    SMART_UPDATE_MODE="verified-image"
  fi
fi


# A live container can be hotpatched only when its *effective* source revision
# is proven. Unknown legacy images upgrade automatically via the existing
# verified Docker build, rather than failing an ordinary admin update.
if [[ "$SMART_UPDATE_MODE" == "runtime-hotfix" && -f "$SMART_APPLY_TOOL" ]]; then
  baseline_cid="$(docker compose -f "$APP_DIR/docker-compose.yml" ps -q chat2api || true)"
  if [[ -n "$baseline_cid" ]]; then
    baseline_json="$(python3 "$SMART_APPLY_TOOL" --baseline-only \
      --repo chat2api --worktree "$APP_DIR" \
      --from-sha "$FROM_COMMIT" --target-sha "$TARGET_COMMIT" \
      --container "$baseline_cid" \
      --state-file "$DATA_DIR/smart-update-runtime.json" \
      --health-url "http://127.0.0.1:$(health_port)/version")"
    SMART_UPDATE_MODE="$(python3 -c 'import json,sys;print(json.load(sys.stdin)["mode"])' <<<"$baseline_json")"
    log "GPTAuto running-container baseline selection: $SMART_UPDATE_MODE"
  else
    SMART_UPDATE_MODE="verified-image"
    log "No existing container to patch; use verified Docker image build"
  fi
fi


if [[ "$SMART_UPDATE_MODE" == "checks-only" ]] && {
  ! verify_running_revision "$FROM_COMMIT" || ! wait_health "$(health_port)" 3;
}; then
  log "checks-only baseline is not healthy or the live revision is different; requiring verified image"
  SMART_UPDATE_MODE="verified-image"
fi
case "$SMART_UPDATE_MODE" in
  runtime-hotfix|checks-only|verified-image) ;;
  no-op|client-build) SMART_UPDATE_MODE="verified-image" ;;
  *) UPDATE_ERROR_DETAIL="Invalid or blocked smart update plan"; exit 8 ;;
esac

# Every deployment mode is gated on the exact target SHA. Completed failures
# and cancellations fail immediately; only missing/in-progress runs are polled.
CI_REQUIRED_CHECKS=()
mapfile -t CI_REQUIRED_CHECKS < <(python3 - "$SMART_PLAN_JSON" "$SMART_UPDATE_MODE" <<'PY'
import json, sys
try:
    plan = json.loads(sys.argv[1]) if sys.argv[1] else {}
except (TypeError, ValueError):
    plan = {}
checks = plan.get("required_checks", [])
if not isinstance(checks, list):
    checks = []
checks = [item for item in checks if isinstance(item, str) and item]
mode = sys.argv[2]
if "CI" not in checks:
    checks.append("CI")
if mode == "verified-image" and "Production image smoke" not in checks:
    checks.append("Production image smoke")
for check in dict.fromkeys(checks):
    print(check)
PY
)
if [[ ! -f "$SMART_APPLY_TOOL" ]]; then
  UPDATE_ERROR_DETAIL="GPTAuto exact-SHA CI verifier is missing; refusing unverified deployment"
  CI_STATUS="unavailable"
  CURRENT_STAGE="verify"
  CURRENT_PERCENT="44"
  CURRENT_MESSAGE="缺少精确 SHA CI 校验器"
  log "$UPDATE_ERROR_DETAIL"
  exit 8
fi
(( ${#CI_REQUIRED_CHECKS[@]} > 0 )) || { log "required check selection failed"; exit 8; }
CI_CHECK_ARGS=()
for check in "${CI_REQUIRED_CHECKS[@]}"; do
  CI_CHECK_ARGS+=(--required-check "$check")
done
ci_rc=0
CI_RESULT_FILE="$(mktemp "${DATA_DIR}/.admin-update-ci-result.XXXXXX")"
write_status "running" "verify" "44" "正在校验目标提交 ${TARGET_COMMIT:0:12} 的必需 GitHub Actions：${CI_REQUIRED_CHECKS[*]}"
if python3 "$SMART_APPLY_TOOL" --check-ci-only --repo chat2api \
  --target-sha "$TARGET_COMMIT" "${CI_CHECK_ARGS[@]}" >"$CI_RESULT_FILE"; then
  :
else
  ci_rc=$?
  CI_STATUS="failure"
  UPDATE_ERROR_DETAIL="Exact-SHA GitHub Actions verification failed (exit ${ci_rc})"
fi
if [[ -f "$CI_RESULT_FILE" ]]; then
  ci_fields="$(python3 - "$CI_RESULT_FILE" <<'PY'
import json, sys
try:
    with open(sys.argv[1], encoding="utf-8") as handle:
        payload = json.load(handle)
except (OSError, ValueError):
    payload = None
# An empty/malformed result must not compare missing fields as None == None.
# Only the verifier's explicit matching terminal statuses are meaningful.
valid_terminal = (
    isinstance(payload, dict)
    and payload.get("ci_status") in ("success", "failure", "timeout", "unavailable")
    and payload.get("ci_status") == payload.get("status")
)
if not valid_terminal:
    payload = {}
values = [
    payload.get("ci_status") if valid_terminal else "unavailable",
    payload.get("error") or payload.get("detail") or (
        "" if valid_terminal else "Exact-SHA CI verifier returned no valid terminal result"),
    payload.get("failed_check") or "",
    payload.get("rollback_result") or "not_required",
    "true" if payload.get("rollback_succeeded") is True else "false",
]
print("\x1f".join(str(value).replace("\x1f", " ").replace("\t", " ").replace("\r", " ").replace("\n", " ") for value in values))
PY
)"
  IFS=$'\x1f' read -r RESULT_STATUS RESULT_DETAIL RESULT_FAILED_CHECK RESULT_ROLLBACK_RESULT RESULT_ROLLBACK_SUCCEEDED <<<"$ci_fields"
  [[ -n "$RESULT_STATUS" ]] && CI_STATUS="$RESULT_STATUS"
  [[ -n "$RESULT_DETAIL" ]] && UPDATE_ERROR_DETAIL="$RESULT_DETAIL"
  FAILED_CHECK="$RESULT_FAILED_CHECK"
  ROLLBACK_RESULT="$RESULT_ROLLBACK_RESULT"
  ROLLBACK_SUCCEEDED="$RESULT_ROLLBACK_SUCCEEDED"
fi
rm -f -- "$CI_RESULT_FILE"
CI_RESULT_FILE=""
if (( ci_rc != 0 )) && [[ "$CI_STATUS" == "success" ]]; then CI_STATUS="failure"; fi
if [[ "$CI_STATUS" != "success" || -n "$FAILED_CHECK" ]]; then
  [[ -n "$UPDATE_ERROR_DETAIL" ]] || UPDATE_ERROR_DETAIL="Exact-SHA GitHub Actions did not pass"
  CURRENT_STAGE="verify"
  CURRENT_PERCENT="44"
  CURRENT_MESSAGE="GitHub Actions 精确提交校验未通过"
  log "deployment blocked by exact-SHA CI: ${UPDATE_ERROR_DETAIL}; failed_check=${FAILED_CHECK:-none}"
  exit 8
fi
UPDATE_ERROR_DETAIL=""
FAILED_CHECK=""
ROLLBACK_RESULT="not_required"
write_status "running" "verify" "48" "目标提交 ${TARGET_COMMIT:0:12} 的必需 GitHub Actions 全部通过：${CI_REQUIRED_CHECKS[*]}"

if [[ "$SMART_UPDATE_MODE" == "checks-only" ]]; then
  write_status "running" "verify" "85" "智能判断：只修改文档/测试，跳过 Docker 构建和容器重启"
  python3 - "$DEPLOYMENT_FILE" "$TARGET_COMMIT" "$FROM_COMMIT" <<'PY'
import os, sys
from pathlib import Path
sys.path.insert(0, str(Path(os.environ.get("APP_DIR", "/opt/chat2api")) / "scripts"))
from chat2api_update_storage import write_json_atomic
p=Path(sys.argv[1]); record={"commit":sys.argv[2],"previous_commit":sys.argv[3],
"repository":"b8vipvip/chat2api","update_mode":"checks-only"}
write_json_atomic(p, record)
PY
  write_status "succeeded" "completed" "100" "GPTAuto 智能更新：无运行时代码变更，跳过构建"
  UPDATE_SUCCEEDED="true"
  trap - EXIT
  cleanup
  exit 0
fi


if [[ "$SMART_UPDATE_MODE" == "runtime-hotfix" && -f "$SMART_APPLY_TOOL" ]]; then
  SMART_HOTFIX_ATTEMPTED="true"
  DEPLOYMENT_STARTED="true"
  HOTFIX_RESULT_FILE="$(mktemp "${DATA_DIR}/.admin-update-hotfix-result.XXXXXX")"
  port="$(health_port)"
  write_status "running" "hotfix" "60" "GPTAuto 智能热更新：校验精确 CI、运行镜像和文件 SHA256"
  cid="$(docker compose -f "$APP_DIR/docker-compose.yml" ps -q chat2api)"
  [[ -n "$cid" ]] || { log "No running chat2api service for hotfix"; exit 9; }
  if python3 "$SMART_APPLY_TOOL" \
    --repo chat2api --worktree "$APP_DIR" \
    --from-sha "$FROM_COMMIT" --target-sha "$TARGET_COMMIT" \
    --container "$cid" \
    --state-file "$DATA_DIR/smart-update-runtime.json" \
    --health-url "http://127.0.0.1:${port}/version" \
    >"$HOTFIX_RESULT_FILE"; then
    if ! python3 - "$HOTFIX_RESULT_FILE" "$FROM_COMMIT" "$TARGET_COMMIT" "$cid" <<'PY'
import json,sys
try:
    value=json.load(open(sys.argv[1],encoding="utf-8"))
    valid=(value["schema"] == "gptauto.runtime-hotfix/v1" and value["repo"] == "chat2api"
           and value["previous_sha"] == sys.argv[2] and value["deployed_sha"] == sys.argv[3]
           and value["container_id"].startswith(sys.argv[4]))
except (OSError, ValueError, KeyError, TypeError, AttributeError):
    valid=False
sys.exit(0 if valid else 1)
PY
    then
      ROLLBACK_RESULT="unknown"
      UPDATE_ERROR_DETAIL="Hotfix returned zero without matching runtime evidence"
      exit 9
    fi
    log "GPTAuto guarded runtime hotfix completed: target SHA and health verified"
  else
    hotfix_rc=$?
    hotfix_fields="$(python3 - "$HOTFIX_RESULT_FILE" <<'PY'
import json,sys
try:
    with open(sys.argv[1],encoding="utf-8") as handle:
        value=json.load(handle)
except Exception:
    value={}
values=[
    value.get("error") or "GPTAuto guarded runtime update failed",
    value.get("ci_status") or "",
    value.get("failed_check") or "",
    value.get("rollback_result") or "unknown",
    "true" if value.get("rollback_succeeded") is True else "false",
    "safe" if (value.get("failure_kind") == "unhealthy_baseline" and value.get("status") == "failed"
               and value.get("rollback_succeeded") is False and value.get("mutated") is False
               and not value.get("failed_check") and not value.get("ci_status")) else "unknown",
]
print("\x1f".join(str(item).replace("\x1f"," ").replace("\t"," ").replace("\r"," ").replace("\n"," ") for item in values))
PY
)"
    IFS=$'\x1f' read -r UPDATE_ERROR_DETAIL CI_STATUS FAILED_CHECK ROLLBACK_RESULT ROLLBACK_SUCCEEDED FALLBACK_GATE <<<"$hotfix_fields"
    if [[ "$ROLLBACK_SUCCEEDED" == "true" ]]; then ROLLBACK_COMMIT="$FROM_COMMIT"; fi
    if [[ "$hotfix_rc" == 2 && "$FALLBACK_GATE" == safe && "$UPDATE_ERROR_DETAIL" == "Previous version was unhealthy before update" && "$ROLLBACK_RESULT" == "not_required" && "$ROLLBACK_SUCCEEDED" == "false" ]]; then
      SMART_HOTFIX_ATTEMPTED="false"
      DEPLOYMENT_STARTED="false"
      log "runtime hotfix was rejected by its pre-mutation health gate; switching to verified Docker image deployment"
      # Full image deployment is allowed only after its own exact-SHA production
      # image smoke check. Runtime-hotfix mode above required CI only.
      CI_STATUS="failure"
      FALLBACK_CI_FILE="$(mktemp "${DATA_DIR}/.admin-update-fallback-ci.XXXXXX")"
      if python3 "$SMART_APPLY_TOOL" --check-ci-only --repo chat2api \
        --target-sha "$TARGET_COMMIT" --required-check "CI" \
        --required-check "Production image smoke" >"$FALLBACK_CI_FILE"; then
        fallback_ci_status="$(python3 - "$FALLBACK_CI_FILE" <<'PY'
import json,sys
try:
    payload=json.load(open(sys.argv[1],encoding="utf-8"))
except Exception:
    payload={}
print("success" if payload.get("ci_status") == payload.get("status") == "success" and not payload.get("failed_check") else "failure")
PY
)"
        rm -f -- "$FALLBACK_CI_FILE"
        if [[ "$fallback_ci_status" == "success" ]]; then
          SMART_UPDATE_MODE="verified-image"
          UPDATE_ERROR_DETAIL=""
          CI_STATUS="success"
          FAILED_CHECK=""
          ROLLBACK_RESULT="not_required"
          log "exact-SHA CI and Production image smoke passed; continuing with verified Docker image build"
        else
          UPDATE_ERROR_DETAIL="Production image fallback blocked: exact-SHA CI status=${fallback_ci_status:-unknown}"
          CURRENT_STAGE="verify"
          CURRENT_PERCENT="60"
          CURRENT_MESSAGE="完整镜像部署的生产 Smoke 校验未通过"
          log "$UPDATE_ERROR_DETAIL"
          exit 8
        fi
      else
        fallback_ci_rc=$?
        rm -f -- "$FALLBACK_CI_FILE"
        UPDATE_ERROR_DETAIL="Production image fallback blocked: exact-SHA checks unavailable or failed (exit ${fallback_ci_rc})"
        CURRENT_STAGE="verify"
        CURRENT_PERCENT="60"
        CURRENT_MESSAGE="完整镜像部署的生产 Smoke 校验未通过"
        log "$UPDATE_ERROR_DETAIL"
        exit 8
      fi
    else
      CURRENT_STAGE="hotfix"
      CURRENT_PERCENT="60"
      CURRENT_MESSAGE="GPTAuto 运行时热修复"
      log "GPTAuto guarded runtime update failed: ${UPDATE_ERROR_DETAIL}; ci_status=${CI_STATUS:-n/a}; failed_check=${FAILED_CHECK:-none}; rollback=${ROLLBACK_RESULT}"
      exit "$hotfix_rc"
    fi
  fi
  rm -f -- "$HOTFIX_RESULT_FILE"
  HOTFIX_RESULT_FILE=""
  if [[ "$SMART_UPDATE_MODE" == "runtime-hotfix" ]]; then
    python3 - "$DEPLOYMENT_FILE" "$TARGET_COMMIT" "$FROM_COMMIT" <<'PY'
import os, sys
from pathlib import Path
sys.path.insert(0, str(Path(os.environ.get("APP_DIR", "/opt/chat2api")) / "scripts"))
from chat2api_update_storage import write_json_atomic
p=Path(sys.argv[1]); record={"commit":sys.argv[2],"previous_commit":sys.argv[3],
"repository":"b8vipvip/chat2api","update_mode":"runtime-hotfix"}
write_json_atomic(p, record)
PY
    write_status "succeeded" "completed" "100" "GPTAuto 智能热修复成功：精确 CI、文件校验和健康检查通过"
    UPDATE_SUCCEEDED="true"
    trap - EXIT
    cleanup
    exit 0
  fi
fi

# Keep room for deployment status and rollback metadata on the host volume.
if ! python3 - "$APP_DIR" "$DATA_DIR" <<'PY'
import shutil, sys
if min(shutil.disk_usage(path).free for path in sys.argv[1:]) < 256 * 1024 ** 2:
    sys.exit("Insufficient space for verified image deployment")
PY
then
  UPDATE_ERROR_DETAIL="主机更新目录可用空间不足 256 MiB，已停止构建"
  exit 9
fi
write_status "running" "strategy" "50" "智能判断：需要经验证的 Docker 镜像，按原正式构建路径执行"

# Pin current production image IDs before BuildKit can replace their Compose tags.
# This preserves an immutable rollback target even if the build garbage-collects old IDs.
if ! snapshot_previous_images; then
  UPDATE_ERROR_DETAIL="无法在构建前固定当前生产镜像，已停止更新且未触碰运行中的容器"
  FAILED_CHECK="previous_image_snapshot"
  exit 8
fi

if [[ "$USE_BUILD_CACHE" == "false" ]]; then
  write_status "running" "build" "55" "正在校验 Compose 并无缓存构建新 Docker 镜像"
else
  write_status "running" "build" "55" "正在校验 Compose 并使用现有 Docker 缓存构建新镜像"
fi
build_new_image
if ! verify_prepared_image_aliases; then
  UPDATE_ERROR_DETAIL="Prepared image aliases changed before deployment; production containers left unchanged"
  FAILED_CHECK="prepared_image_aliases"
  exit 8
fi

write_status "running" "deploy" "76" "新镜像构建成功，正在有界停止旧容器并启动新 chat2api 容器"
if ! replace_chat2api_container "deploy"; then
  CURRENT_STAGE="deploy"
  CURRENT_PERCENT="76"
  CURRENT_MESSAGE="新版本容器切换"
  log "bounded container replacement failed"
  exit 7
fi

port="$(health_port)"
write_status "running" "health" "88" "正在等待新服务健康检查 127.0.0.1:${port}/version"
if ! wait_health "$port" 60 || ! verify_running_revision "$TARGET_COMMIT"; then
  log "new deployment health check failed or runtime SHA does not match target"
  docker compose -f "$APP_DIR/docker-compose.yml" ps || true
  docker compose -f "$APP_DIR/docker-compose.yml" logs --tail=160 chat2api || true
  CURRENT_STAGE="health"
  CURRENT_PERCENT="88"
  CURRENT_MESSAGE="新版本健康检查"
  exit 6
fi

if ! verify_live_image_receipt; then
  UPDATE_ERROR_DETAIL="Live container image IDs do not match prepared image proof"
  FAILED_CHECK="live_image_identity"
  exit 6
fi

python3 - "$DEPLOYMENT_FILE" "$TARGET_COMMIT" "$FROM_COMMIT" "$REQUEST_ACTION" "$REQUEST_PIN_ID" "$DEPLOYED_IMAGE_RECEIPT" <<'PY'
import json, os, sys
from datetime import datetime, timezone
from pathlib import Path
sys.path.insert(0, str(Path(os.environ.get("APP_DIR", "/opt/chat2api")) / "scripts"))
from chat2api_update_storage import write_json_atomic
path = Path(sys.argv[1]); sha = sys.argv[2]; previous = sys.argv[3]
action = sys.argv[4]; pin_id = sys.argv[5]
payload = {
    "commit": sha, "previous_commit": previous, "branch": "main",
    "repository": "b8vipvip/chat2api",
    "updated_at": datetime.now(timezone.utc).isoformat(),
    "image_preparation": json.loads(sys.argv[6]),
}
if action == "restore":
    payload["update_mode"] = "pinned-restore"
    payload["restored_from_pin"] = pin_id
write_json_atomic(path, payload)
PY
DEPLOYED_IMAGE_SOURCE="$PREPARED_IMAGE_SOURCE"

if [[ "$REQUEST_ACTION" == "restore" ]]; then
  write_status "succeeded" "completed" "100" "定版恢复成功：已恢复到 ${TARGET_COMMIT:0:12}，当前配置和业务数据保持不变"
else
  write_status "succeeded" "completed" "100" "服务端更新完成：${FROM_COMMIT:0:12} → ${TARGET_COMMIT:0:12}"
fi
UPDATE_SUCCEEDED="true"
trap - EXIT
cleanup
log "update completed successfully"
, source, re.M)
if not match or not re.fullmatch(r"0\.22\.\d+", match.group(1)):
    raise SystemExit("invalid SERVER_RUNTIME_VERSION for image metadata")
print(match.group(1))
PY
)" || {
    log "refusing local image build: target release version could not be resolved"
    return 1
  }
  args+=(--build-arg "CHAT2API_RELEASE_VERSION=$release_version")
  if [[ -n "$renderer_base" ]]; then
    args+=(--build-arg "VIDEO_RENDERER_BASE_IMAGE=$renderer_base")
  fi
  if [[ -n "$service" ]]; then
    args+=("$service")
  fi
  DOCKER_BUILDKIT=1 docker compose build "${args[@]}"
}

image_receipt_tool() {
  # Bootstrap executes the new main updater while a pinned restore can switch
  # the worktree back to an older commit without this helper. Use the same
  # immutable updater source for provenance throughout the transaction.
  local helper_sha="${CHAT2API_BOOTSTRAP_COMMIT:-}"
  if [[ -z "$helper_sha" ]]; then
    # A direct update (without bootstrap) can execute a freshly copied updater
    # against an older worktree; its exact target commit owns the helper.
    if [[ "${REQUEST_ACTION:-update}" == "update" ]]; then
      helper_sha="${TARGET_COMMIT:-${FROM_COMMIT:-}}"
    else
      helper_sha="${FROM_COMMIT:-}"
    fi
  fi
  if [[ "$helper_sha" =~ ^[a-f0-9]{40}$ ]]; then
    git -C "$APP_DIR" show "${helper_sha}:scripts/chat2api_image_receipt.py" | python3 - "$@"
  else
    python3 "$APP_DIR/scripts/chat2api_image_receipt.py" "$@"
  fi
}

fetch_release_manifest_api() {
  # User-independent public GitHub release asset. The helper authenticates
  # the exact release metadata/digest, not an alternate arbitrary URL.
  local manifest="$1" tag="$2" budget="$3"
  timeout --kill-after=1s "${budget}s" python3 "$APP_DIR/scripts/chat2api_release_manifest_transport.py" \
    "$tag" "$TARGET_COMMIT" "$manifest"
}

try_release_images() {
  local tag manifest verified config prepared engine_progress="0"
  [[ "$USE_BUILD_CACHE" != "false" && "${REQUEST_ACTION:-update}" == "update" ]] || return 1
  if [[ "${REQUEST_USE_ENGINE_PROGRESS:-false}" == "true" ]]; then
    engine_progress="1"
    log "per-request Engine byte progress requested for immutable release image preparation"
  fi
  tag="$(git -C "$APP_DIR" tag --points-at "$TARGET_COMMIT" --list 'v*' | head -n 1)" || return 1
  [[ "$tag" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || return 1
  manifest="$(mktemp)" || return 1
  # A short transient connection timeout should not skip the immutable
  # release path altogether. All attempts share the former 30s total
  # transport budget, including retry delay. Do not retry HTTP errors or
  # invalid metadata; only curl timeout (28) is eligible.
  local manifest_deadline=$((SECONDS + 30)) manifest_remaining manifest_window manifest_attempt=1 manifest_rc api_rc
  while true; do
    # SECONDS has integer resolution; reserve one second so its rounding
    # cannot extend the original transport budget.
    manifest_remaining=$((manifest_deadline - SECONDS - 1))
    if (( manifest_remaining <= 0 )) || ! : > "$manifest"; then
      rm -f "$manifest"
      return 1
    fi
    manifest_window="$manifest_remaining"
    # Leave time for the validated public-API path even when the first
    # connection succeeds but the response body/redirect stalls.
    if (( manifest_attempt == 1 && manifest_window > 10 )); then manifest_window=10; fi
    if curl -fsSL --connect-timeout 8 --max-time "$manifest_window" \
        "https://github.com/b8vipvip/chat2api/releases/download/$tag/images.json" -o "$manifest"; then
      break
    else
      manifest_rc=$?
    fi
    if (( manifest_rc == 28 && manifest_attempt == 1 )); then
      # Reserve two seconds for SECONDS rounding and timeout kill-after.
      manifest_remaining=$((manifest_deadline - SECONDS - 2))
      (( manifest_remaining <= 10 )) || manifest_remaining=10
      if (( manifest_remaining > 2 )); then
        : > "$manifest" || { rm -f "$manifest"; return 1; }
        log "release image manifest direct transport timed out; trying validated public API asset within original 30s budget"
        if fetch_release_manifest_api "$manifest" "$tag" "$manifest_remaining"; then
          break
        else
          api_rc=$?
          if (( api_rc == 2 )); then
            log "release image manifest API evidence invalid; refusing immutable release path"
            rm -f "$manifest"
            return 1
          fi
        fi
      fi
    fi
    if (( manifest_rc != 28 || manifest_attempt >= 3 || manifest_deadline - SECONDS <= 2 )); then
      rm -f "$manifest"
      return 1
    fi
    manifest_attempt=$((manifest_attempt + 1))
    log "release image manifest transport timed out; retrying within original 30s budget (attempt $manifest_attempt/3)"
    sleep 1 || { rm -f "$manifest"; return 1; }
  done
  # Set only on this child, including explicit default zero: inherited host
  # environment must never opt another queued request or rollback into Engine.
  if ! verified="$(CHAT2API_UPDATE_ENGINE_PROGRESS="$engine_progress" python3 "$APP_DIR/scripts/chat2api_image_manifest.py" "$manifest" "$TARGET_COMMIT" "$tag" --pull)"; then
    rm -f "$manifest"
    return 1
  fi
  rm -f "$manifest"
  config="$(docker compose config --format json)" || return 1
  # The published images are bound to the exact target Git SHA and verified by
  # digest + OCI revision/source labels. Local Compose overrides may customize
  # ports, volumes, environment, resource limits, and restart policy; preserve
  # those settings while reusing the already-built release images. Only Dockerfile
  # changes invalidate this image proof and force the local build fallback.
  git -C "$APP_DIR" diff --quiet "$TARGET_COMMIT" -- Dockerfile Dockerfile.video-renderer || return 1
  prepared="$(image_receipt_tool tag-release "$verified" "$config")" || return 1
  PREPARED_IMAGE_PROOF="$prepared"
  PREPARED_IMAGE_SOURCE="ghcr-verified"
}

capture_local_preparation() {
  local source="$1" config proof
  config="$(docker compose config --format json)" || return 1
  proof="$(image_receipt_tool capture-local "$config")" || return 1
  PREPARED_IMAGE_PROOF="$proof"
  PREPARED_IMAGE_SOURCE="$source"
}

build_new_image() {
  cd "$APP_DIR"
  PREPARED_IMAGE_SOURCE=""
  PREPARED_IMAGE_PROOF=""
  docker compose config -q
  if try_release_images; then
    log "verified GHCR images prepared under local Compose tags"
    return 0
  fi
  log "release images unavailable; using existing local build path"
  local build_log rc cache_label="cache"
  build_log="$(mktemp /tmp/chat2api-update-build.XXXXXX)"
  if [[ "$USE_BUILD_CACHE" == "false" ]]; then
    cache_label="no-cache"
    log "building Docker image without cache by administrator request"
  else
    log "building Docker image with existing BuildKit/layer cache"
  fi
  if run_compose_build "" "" 2>&1 | tee "$build_log"; then
    rm -f -- "$build_log"
    capture_local_preparation "local-build-${cache_label}" || return 1
    return 0
  else
    rc=$?
  fi

  # Some hosts have a Docker Hub mirror which incorrectly answers 404 for the
  # official Ubuntu 24.04 tag. Retry only this known resolver failure, using
  # Canonical's Amazon ECR Public mirror for the isolated renderer base image. Rebuild
  # the full Compose project so failures in any additional local service remain
  # fatal; the extra build arg is consumed only by Dockerfile.video-renderer.
  if grep -Eq 'failed to resolve source metadata for docker.io/library/ubuntu:24\.04|docker.io/library/ubuntu:24\.04: not found' "$build_log"; then
    log "Docker Hub mirror did not resolve ubuntu:24.04; retrying the full Compose build with Amazon ECR Public for the renderer"
    if run_compose_build "" "public.ecr.aws/docker/library/ubuntu:24.04"; then
      rm -f -- "$build_log"
      log "Full Compose image build succeeded after the isolated video-renderer base-image mirror fallback"
      capture_local_preparation "local-build-renderer-mirror-${cache_label}" || return 1
      return 0
    else
      rc=$?
    fi
  fi
  rm -f -- "$build_log"
  return "$rc"
}

service_container_ids() {
  local service="${1:-$COMPOSE_SERVICE}" ids=""
  # Empty output is authoritative only after a successful query. Include
  # stopped containers: multiple candidates cannot be backed up by one image.
  if ! ids="$(timeout --signal=TERM --kill-after=5s 15s \
    docker ps -aq --no-trunc \
      --filter "label=com.docker.compose.project.working_dir=${APP_DIR}" \
      --filter "label=com.docker.compose.service=${service}")"; then
    log "unable to enumerate $service containers; refusing to assume a fresh installation" >&2
    return 1
  fi
  printf '%s\n' "$ids"
}

capture_live_image_ids() {
  local api renderer
  api="$(service_container_ids "$COMPOSE_SERVICE")" || return 1
  renderer="$(service_container_ids video-renderer)" || return 1
  image_receipt_tool live "$api" "$renderer"
}

verify_prepared_image_aliases() {
  [[ -n "$PREPARED_IMAGE_SOURCE" && -n "$PREPARED_IMAGE_PROOF" ]] || return 1
  image_receipt_tool verify-aliases "$PREPARED_IMAGE_PROOF" >/dev/null
}

verify_live_image_receipt() {
  local live receipt
  live="$(capture_live_image_ids)" || return 1
  receipt="$(image_receipt_tool receipt "$PREPARED_IMAGE_SOURCE" "$PREPARED_IMAGE_PROOF" "$live")" || return 1
  DEPLOYED_IMAGE_RECEIPT="$receipt"
}

ensure_previous_image_available() {
  local image_id="$1" service="$2" container_id="$3" backup_ref="$4"
  local result="" backup_id="" tagged_id=""
  if [[ -z "$PREVIOUS_RUNTIME_VERSION" ]]; then
    log "previous $service image is missing and the old runtime release version cannot be determined" >&2
    return 1
  fi
  log "pinning previous $service image; if its image object is missing, reconstruct from the live container rootfs" >&2
  if ! result="$(python3 "$APP_DIR/scripts/chat2api_previous_image.py" \
    --image-id "$image_id" --service "$service" \
    --release-version "$PREVIOUS_RUNTIME_VERSION" --from-commit "$FROM_COMMIT" \
    --container-id "$container_id" --backup-ref "$backup_ref" \
    --repo-dir "$APP_DIR" --data-dir "$DATA_DIR" --export-timeout 180)"; then
    log "previous $service image could not be pinned or reconstructed; refusing build and container mutation" >&2
    return 1
  fi
  backup_id="$(python3 -c 'import json,sys; print(json.load(sys.stdin).get("backup_image_id", ""))' <<< "$result")" || return 1
  [[ "$backup_id" == sha256:* ]] || {
    log "previous $service rollback image ID is invalid" >&2
    return 1
  }
  tagged_id="$(docker image inspect --format '{{.Id}}' "$backup_ref")" || return 1
  [[ "$tagged_id" == "$backup_id" ]] || {
    log "previous $service rollback tag does not match the verified backup image ID" >&2
    return 1
  }
  log "pinned previous $service rollback image source=$(python3 -c 'import json,sys; print(json.load(sys.stdin).get("source", "unknown"))' <<< "$result")" >&2
  printf '%s' "$backup_id"
}

snapshot_previous_images() {
  local api_id="" renderer_id=""
  api_id="$(service_container_ids "$COMPOSE_SERVICE")" || return 1
  renderer_id="$(service_container_ids video-renderer)" || return 1
  # Never choose an arbitrary first container: a single retained image cannot
  # recover a service with ambiguous existing generations.
  if [[ -n "$api_id" && ! "$api_id" =~ ^[0-9a-f]{64}$ ]] ||
     [[ -n "$renderer_id" && ! "$renderer_id" =~ ^[0-9a-f]{64}$ ]]; then
    log "previous service container identity is ambiguous or invalid; refusing image snapshot"
    return 1
  fi
  if [[ -z "$api_id" ]]; then
    if [[ -n "$renderer_id" ]]; then
      log "renderer exists without previous API container; refusing a rollback-less deployment"
      return 1
    fi
    PREVIOUS_IMAGES_SNAPSHOTTED="true"
    log "no previous API or renderer container exists (fresh installation); no rollback image is available"
    return 0
  fi
  PREVIOUS_API_IMAGE_ID="$(docker inspect --format '{{.Image}}' "$api_id")" || return 1
  PREVIOUS_API_IMAGE_REF="$(docker inspect --format '{{.Config.Image}}' "$api_id")" || return 1
  [[ "$PREVIOUS_API_IMAGE_ID" == sha256:* && -n "$PREVIOUS_API_IMAGE_REF" ]] || {
    log "previous API image snapshot is incomplete"
    return 1
  }

  if [[ -n "$renderer_id" ]]; then
    PREVIOUS_RENDERER_IMAGE_ID="$(docker inspect --format '{{.Image}}' "$renderer_id")" || return 1
    PREVIOUS_RENDERER_IMAGE_REF="$(docker inspect --format '{{.Config.Image}}' "$renderer_id")" || return 1
    [[ "$PREVIOUS_RENDERER_IMAGE_ID" == sha256:* && -n "$PREVIOUS_RENDERER_IMAGE_REF" ]] || {
      log "previous video-renderer image snapshot is incomplete"
      return 1
    }
  fi
  PREVIOUS_API_ROLLBACK_IMAGE_ID="$(ensure_previous_image_available "$PREVIOUS_API_IMAGE_ID" chat2api "$api_id" chat2api-rollback-api:previous)" || return 1
  if [[ -n "$PREVIOUS_RENDERER_IMAGE_ID" ]]; then
    PREVIOUS_RENDERER_ROLLBACK_IMAGE_ID="$(ensure_previous_image_available "$PREVIOUS_RENDERER_IMAGE_ID" video-renderer "$renderer_id" chat2api-rollback-renderer:previous)" || return 1
  fi
  PREVIOUS_API_CONTAINER_ID="$api_id"
  PREVIOUS_RENDERER_CONTAINER_ID="$renderer_id"
  PREVIOUS_IMAGES_SNAPSHOTTED="true"
  log "captured rollback images before image build/replacement: api=$PREVIOUS_API_IMAGE_ID backup=$PREVIOUS_API_ROLLBACK_IMAGE_ID renderer=${PREVIOUS_RENDERER_IMAGE_ID:-none} renderer_backup=${PREVIOUS_RENDERER_ROLLBACK_IMAGE_ID:-none}"
}

restore_previous_image_tags() {
  local api_backup_ref="chat2api-rollback-api:previous"
  local renderer_backup_ref="chat2api-rollback-renderer:previous"
  local retained_id=""

  [[ "$PREVIOUS_API_ROLLBACK_IMAGE_ID" == sha256:* && -n "$PREVIOUS_API_IMAGE_REF" ]] || {
    log "previous API rollback image snapshot is incomplete; refusing unsafe rollback"
    return 1
  }

  # BuildKit/Compose may replace the original service tag during the forward
  # build. The dedicated rollback tag is the durable local reference captured
  # before that build; never address the old image by its now-stale ID alone.
  if ! docker image inspect "$api_backup_ref" >/dev/null 2>&1; then
    log "retained API rollback tag is missing: $api_backup_ref"
    return 1
  fi
  retained_id="$(docker image inspect --format '{{.Id}}' "$api_backup_ref")" || return 1
  if [[ "$retained_id" != "$PREVIOUS_API_ROLLBACK_IMAGE_ID" ]]; then
    log "retained API rollback tag ID mismatch: expected=$PREVIOUS_API_ROLLBACK_IMAGE_ID actual=$retained_id"
    return 1
  fi
  docker tag "$api_backup_ref" "$PREVIOUS_API_IMAGE_REF" || return 1
  retained_id="$(docker image inspect --format '{{.Id}}' "$PREVIOUS_API_IMAGE_REF")" || return 1
  [[ "$retained_id" == "$PREVIOUS_API_ROLLBACK_IMAGE_ID" ]] || {
    log "restored API image reference does not match the captured image ID"
    return 1
  }

  if [[ -n "$PREVIOUS_RENDERER_IMAGE_ID" ]]; then
    if ! docker image inspect "$renderer_backup_ref" >/dev/null 2>&1; then
      log "retained video-renderer rollback tag is missing: $renderer_backup_ref"
      return 1
    fi
    retained_id="$(docker image inspect --format '{{.Id}}' "$renderer_backup_ref")" || return 1
    if [[ "$retained_id" != "$PREVIOUS_RENDERER_ROLLBACK_IMAGE_ID" ]]; then
      log "retained video-renderer rollback tag ID mismatch: expected=$PREVIOUS_RENDERER_ROLLBACK_IMAGE_ID actual=$retained_id"
      return 1
    fi
    docker tag "$renderer_backup_ref" "$PREVIOUS_RENDERER_IMAGE_REF" || return 1
    retained_id="$(docker image inspect --format '{{.Id}}' "$PREVIOUS_RENDERER_IMAGE_REF")" || return 1
    [[ "$retained_id" == "$PREVIOUS_RENDERER_ROLLBACK_IMAGE_ID" ]] || {
      log "restored video-renderer image reference does not match the captured image ID"
      return 1
    }
  fi
  log "restored previous API and video-renderer tags from verified retained rollback references"
}

wait_renderer_healthy() {
  local container_id="$1"
  local timeout_seconds="${2:-240}"
  local elapsed=0 status=""
  local has_healthcheck=""
  has_healthcheck="$(docker inspect --format '{{if .Config.Healthcheck}}yes{{end}}' "$container_id" 2>/dev/null || true)"
  if [[ "$has_healthcheck" != "yes" ]]; then
    log "video-renderer has no Docker healthcheck; relying on running state"
    return 0
  fi
  while (( elapsed < timeout_seconds )); do
    status="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}missing{{end}}' "$container_id" 2>/dev/null || true)"
    case "$status" in
      healthy)
        log "video-renderer Docker healthcheck passed"
        return 0
        ;;
      unhealthy)
        log "video-renderer Docker healthcheck reported unhealthy"
        docker logs --tail=120 "$container_id" || true
        return 1
        ;;
      missing)
        log "video-renderer healthcheck metadata disappeared"
        return 1
        ;;
    esac
    sleep 2
    elapsed=$((elapsed + 2))
  done
  log "video-renderer did not become healthy within ${timeout_seconds}s (last status=${status:-unknown})"
  docker logs --tail=120 "$container_id" || true
  return 1
}

replace_chat2api_container() {
  local phase="$1"
  local ids=""
  local renderer_ids=""
  local renderer_id=""
  local renderer_running=""
  local compose_services=""
  if [[ -z "$phase" ]]; then phase="deploy"; fi
  cd "$APP_DIR"

  if [[ "$phase" == "deploy" ]]; then
    # Capture immutable local image IDs and their Compose tags before stopping
    # anything. Rollback must never need to contact Docker Hub or rebuild.
    # Do not mark deployment as started until this preflight succeeds: a
    # snapshot failure leaves the currently running containers untouched.
    if [[ "$PREVIOUS_IMAGES_SNAPSHOTTED" != "true" ]]; then
      snapshot_previous_images || return 1
    fi
  fi

  # Re-check before any stop/removal. A long pull/build may outlive the
  # original container generation. Also never treat discovery/config errors
  # as absence of a service, including during rollback.
  ids="$(service_container_ids)" || return 1
  renderer_ids="$(service_container_ids video-renderer)" || return 1
  compose_services="$(docker compose config --services)" || return 1
  if ! grep -Fxq "$COMPOSE_SERVICE" <<<"$compose_services"; then
    log "Compose API service is missing; refusing container mutation"
    return 1
  fi
  if [[ "$phase" == "deploy" ]]; then
    if [[ "$ids" != "$PREVIOUS_API_CONTAINER_ID" ||
          "$renderer_ids" != "$PREVIOUS_RENDERER_CONTAINER_ID" ]]; then
      log "previous service containers changed after rollback snapshot; refusing deployment mutation"
      return 1
    fi
    DEPLOYMENT_STARTED="true"
  fi

  if [[ -n "$ids" ]]; then
    log "$phase: stopping existing $COMPOSE_SERVICE container(s): $(tr '\n' ' ' <<<"$ids")"
    if ! timeout --signal=TERM --kill-after=5s "$CONTAINER_STOP_COMMAND_SECONDS"s \
      docker stop --timeout "$CONTAINER_STOP_SECONDS" $ids; then
      log "$phase: graceful stop timed out/failed; forcing old $COMPOSE_SERVICE container(s) down"
      timeout --signal=KILL 15s docker kill $ids >/dev/null 2>&1 || true
    fi

    # Never pass -v: /app/data is a host bind mount and update recovery must not
    # remove any persistent data. Remove only the old API service container.
    if ! timeout --signal=TERM --kill-after=5s "$CONTAINER_REMOVE_COMMAND_SECONDS"s \
      docker rm -f $ids; then
      log "$phase: failed to remove old $COMPOSE_SERVICE container(s) within bounded timeout"
      return 1
    fi
  fi

  log "$phase: creating $COMPOSE_SERVICE from the already-built image"
  if ! timeout --signal=TERM --kill-after=10s "$COMPOSE_UP_COMMAND_SECONDS"s \
    docker compose up -d --no-deps --no-build --pull never "$COMPOSE_SERVICE"; then
    # A Compose CLI can time out after the engine has already started the new
    # container. Accept that case only if the actual HTTP service is healthy.
    log "$phase: docker compose up did not finish in time; checking service health before failing"
    if ! wait_health "$(health_port)" 12; then
      return 1
    fi
    log "$phase: service is healthy despite Compose CLI timeout; continuing"
  fi

  # Reconcile the isolated renderer at the same exact source SHA as the API.
  if grep -qx "video-renderer" <<<"$compose_services"; then
    log "$phase: stopping the previous isolated video-renderer before replacement"
    if [[ -n "$renderer_ids" ]]; then
      timeout --signal=TERM --kill-after=5s "$CONTAINER_STOP_COMMAND_SECONDS"s \
        docker stop --timeout "$CONTAINER_STOP_SECONDS" $renderer_ids >/dev/null 2>&1 || true
      if ! timeout --signal=TERM --kill-after=5s "$CONTAINER_REMOVE_COMMAND_SECONDS"s \
        docker rm -f $renderer_ids >/dev/null; then
        log "$phase: failed to remove previous video-renderer container"
        return 1
      fi
    fi
    log "$phase: starting isolated video-renderer from the already-built exact-SHA image"
    if ! timeout --signal=TERM --kill-after=10s "$COMPOSE_UP_COMMAND_SECONDS"s \
      docker compose up -d --no-deps --no-build --pull never video-renderer; then
      log "$phase: video-renderer compose up failed or timed out"
      return 1
    fi
    renderer_id="$(docker compose ps -q video-renderer 2>/dev/null | head -n 1)"
    if [[ -z "$renderer_id" ]]; then
      log "$phase: video-renderer container id is unavailable after compose up"
      return 1
    fi
    renderer_running="$(docker inspect --format '{{.State.Running}}' "$renderer_id" 2>/dev/null || true)"
    if [[ "$renderer_running" != "true" ]]; then
      log "$phase: video-renderer container is not running after compose up"
      return 1
    fi
    log "$phase: isolated video-renderer is running"
    if ! wait_renderer_healthy "$renderer_id" 240; then
      log "$phase: isolated video-renderer failed its Docker healthcheck"
      return 1
    fi
  else
    if [[ -n "$renderer_ids" ]]; then
      log "$phase: removing video-renderer orphan from a release without video-generation support"
      timeout --signal=TERM --kill-after=5s "$CONTAINER_REMOVE_COMMAND_SECONDS"s \
        docker rm -f $renderer_ids >/dev/null || return 1
    fi
  fi
  return 0
}

rollback() {
  [[ "$CODE_SWITCHED" == "true" ]] || return 0
  ROLLBACK_COMMIT="${ROLLBACK_SOURCE_COMMIT:-$FROM_COMMIT}"

  # If CI/build failed before any production container mutation, restore only
  # the checked-out source/config. Rebuilding the untouched old container is
  # unnecessary and can itself create a second outage.
  if [[ "$DEPLOYMENT_STARTED" != "true" ]]; then
    set +e
    git -C "$APP_DIR" reset --hard "$ROLLBACK_COMMIT"
    local git_rc=$?
    local env_rc=0 compose_rc=0
    restore_env || env_rc=$?
    restore_local_compose_backup || compose_rc=$?
    if (( git_rc == 0 && env_rc == 0 && compose_rc == 0 )); then
      ROLLBACK_RESULT="not_required"
      log "production deployment never started; restored source/config and left the running container untouched"
    else
      ROLLBACK_RESULT="failed"
      log "pre-deployment source/config restoration failed (git=${git_rc}, env=${env_rc}, compose=${compose_rc})"
    fi
    set -e
    return 0
  fi

  if [[ "$SMART_HOTFIX_ATTEMPTED" == "true" ]]; then
    # The hotfix helper owns container file restoration and its health check.
    set +e
    git -C "$APP_DIR" reset --hard "$ROLLBACK_COMMIT"
    local git_rc=$?
    local env_rc=0 compose_rc=0
    restore_env || env_rc=$?
    restore_local_compose_backup || compose_rc=$?
    set -e
    if (( git_rc != 0 || env_rc != 0 || compose_rc != 0 )); then
      ROLLBACK_RESULT="failed"
      ROLLBACK_SUCCEEDED="false"
      log "hotfix rollback source/config restoration failed (git=${git_rc}, env=${env_rc}, compose=${compose_rc})"
    elif [[ "$ROLLBACK_RESULT" == "succeeded" && "$ROLLBACK_SUCCEEDED" == "true" ]]; then
      log "hotfix helper confirmed container rollback and old-version health"
    elif [[ "$ROLLBACK_RESULT" == "not_required" ]]; then
      log "hotfix helper rejected the update before mutating the production container"
    else
      ROLLBACK_RESULT="failed"
      log "hotfix helper could not verify container rollback; manual recovery evidence is required"
    fi
    return 0
  fi

  ROLLBACK_RESULT="failed"
  write_status "running" "rollback" "92" "新版本未通过验证，正在自动回滚到 ${ROLLBACK_COMMIT:0:12}"
  log "rolling back source to $ROLLBACK_COMMIT"
  set +e
  git -C "$APP_DIR" reset --hard "$ROLLBACK_COMMIT"
  local git_rc=$?
  local env_rc=0 compose_rc=0
  restore_env || env_rc=$?
  restore_local_compose_backup || compose_rc=$?
  if (( git_rc == 0 && env_rc == 0 && compose_rc == 0 )); then
    # The old container has already been replaced, but its image layers remain
    # addressable by the captured image ID. Reapply the original Compose tag and
    # recreate from that exact local image; do not invoke build or pull here.
    if restore_previous_image_tags; then
      replace_chat2api_container "rollback"
      local up_rc=$?
      if (( up_rc == 0 )) && wait_health "$(health_port)" 45 && verify_running_revision "$ROLLBACK_COMMIT"; then
        ROLLBACK_SUCCEEDED="true"
        ROLLBACK_RESULT="succeeded"
        log "automatic rollback succeeded from retained image IDs; previous service passed health check"
      fi
    else
      log "automatic rollback could not restore retained image IDs; no registry/build fallback will risk a second outage"
    fi
  else
    log "rollback source/config restoration failed (git=${git_rc}, env=${env_rc}, compose=${compose_rc}); recovery backups are preserved"
  fi
  set -e
}

restore_local_compose_backup() {
  [[ "$LOCAL_COMPOSE_BACKUP_CREATED" == "true" ]] || return 0
  LOCAL_COMPOSE_BACKUP_RESTORED="false"
  if [[ ! -f "$LOCAL_COMPOSE_BACKUP_FILE" && ! -L "$LOCAL_COMPOSE_BACKUP_FILE" ]]; then
    log "preserved docker-compose backup is missing; refusing to claim restoration"
    return 1
  fi
  python3 "$APP_DIR/scripts/chat2api_update_storage.py" copy-file \
    "$LOCAL_COMPOSE_BACKUP_FILE" "$APP_DIR/docker-compose.yml" --mode 0644
  LOCAL_COMPOSE_BACKUP_RESTORED="true"
  log "restored preserved local docker-compose.yml"
}

prepare_local_compose_override() {
  local paths=()
  mapfile -t paths < <({
    git -C "$APP_DIR" diff --name-only
    git -C "$APP_DIR" diff --cached --name-only
  } | sort -u)
  local path=""
  for path in "${paths[@]}"; do
    [[ -z "$path" ]] && continue
    if [[ "$path" != "docker-compose.yml" ]]; then
      return 1
    fi
  done
  [[ -f "$APP_DIR/docker-compose.yml" && ! -L "$APP_DIR/docker-compose.yml" ]] || return 1
  if [[ -e "$LOCAL_COMPOSE_BACKUP_FILE" || -L "$LOCAL_COMPOSE_BACKUP_FILE" ]]; then
    log "stale local compose backup exists; refusing to overwrite recovery evidence"
    return 1
  fi
  python3 "$APP_DIR/scripts/chat2api_update_storage.py" copy-file \
    "$APP_DIR/docker-compose.yml" "$LOCAL_COMPOSE_BACKUP_FILE" --mode 0600
  LOCAL_COMPOSE_BACKUP_CREATED="true"
  LOCAL_COMPOSE_OVERRIDE="true"
  log "detected local docker-compose.yml override; it will be three-way merged into the target release"
  return 0
}

merge_local_compose_override() {
  [[ "$LOCAL_COMPOSE_OVERRIDE" == "true" ]] || return 0
  LOCAL_COMPOSE_BASE_FILE="$(mktemp "${DATA_DIR}/.admin-update-compose-base.XXXXXX")"
  LOCAL_COMPOSE_REMOTE_FILE="$(mktemp "${DATA_DIR}/.admin-update-compose-remote.XXXXXX")"
  LOCAL_COMPOSE_MERGED_FILE="$(mktemp "${DATA_DIR}/.admin-update-compose-merged.XXXXXX")"
  git -C "$APP_DIR" show "${FROM_COMMIT}:docker-compose.yml" >"$LOCAL_COMPOSE_BASE_FILE"
  git -C "$APP_DIR" show "${TARGET_COMMIT}:docker-compose.yml" >"$LOCAL_COMPOSE_REMOTE_FILE"
  local merge_rc=0
  set +e
  git -C "$APP_DIR" merge-file -p -q \
    -L "local docker-compose.yml" \
    -L "base ${FROM_COMMIT:0:12}" \
    -L "remote ${TARGET_COMMIT:0:12}" \
    "$LOCAL_COMPOSE_BACKUP_FILE" "$LOCAL_COMPOSE_BASE_FILE" "$LOCAL_COMPOSE_REMOTE_FILE" \
    >"$LOCAL_COMPOSE_MERGED_FILE"
  merge_rc=$?
  set -e
  rm -f -- "$LOCAL_COMPOSE_BASE_FILE" "$LOCAL_COMPOSE_REMOTE_FILE"
  LOCAL_COMPOSE_BASE_FILE=""
  LOCAL_COMPOSE_REMOTE_FILE=""
  if (( merge_rc != 0 )); then
    log "local docker-compose.yml cannot be merged cleanly with target ${TARGET_COMMIT:0:12}; update remains non-destructive"
    return 1
  fi
  return 0
}

cleanup() {
  if [[ -n "$ENV_BACKUP_DIR" ]]; then
    if [[ "$CODE_SWITCHED" != "true" || "$ENV_BACKUP_RESTORED" == "true" || "$UPDATE_SUCCEEDED" == "true" ]]; then
      rm -rf -- "$ENV_BACKUP_DIR" || true
    else
      log "preserving .env backup for recovery: $ENV_BACKUP_DIR"
    fi
  fi
  [[ -n "$GITHUB_KNOWN_HOSTS_FILE" ]] && rm -f -- "$GITHUB_KNOWN_HOSTS_FILE" || true
  [[ -n "$LOCAL_COMPOSE_MERGED_FILE" ]] && rm -f -- "$LOCAL_COMPOSE_MERGED_FILE" || true
  [[ -n "$LOCAL_COMPOSE_BASE_FILE" ]] && rm -f -- "$LOCAL_COMPOSE_BASE_FILE" || true
  [[ -n "$LOCAL_COMPOSE_REMOTE_FILE" ]] && rm -f -- "$LOCAL_COMPOSE_REMOTE_FILE" || true
  [[ -n "$CI_RESULT_FILE" ]] && rm -f -- "$CI_RESULT_FILE" || true
  [[ -n "$HOTFIX_RESULT_FILE" ]] && rm -f -- "$HOTFIX_RESULT_FILE" || true
  [[ -n "$FALLBACK_CI_FILE" ]] && rm -f -- "$FALLBACK_CI_FILE" || true
  if [[ "$LOCAL_COMPOSE_BACKUP_CREATED" == "true" ]]; then
    if [[ "$CODE_SWITCHED" != "true" || "$LOCAL_COMPOSE_BACKUP_RESTORED" == "true" || "$UPDATE_SUCCEEDED" == "true" ]]; then
      rm -f -- "$LOCAL_COMPOSE_BACKUP_FILE" || true
    else
      log "preserving docker-compose backup because restoration was not confirmed: $LOCAL_COMPOSE_BACKUP_FILE"
    fi
  fi
}

on_exit() {
  local rc=$?
  trap - EXIT
  if (( rc != 0 )); then
    if [[ -z "$UPDATE_ERROR_DETAIL" ]]; then
      UPDATE_ERROR_DETAIL="${CURRENT_MESSAGE}失败（退出码 ${rc}）"
    fi
    rollback || true
    write_status "failed" "$CURRENT_STAGE" "$CURRENT_PERCENT" "${CURRENT_MESSAGE}失败（退出码 ${rc}）"
    if [[ "$ROLLBACK_SUCCEEDED" == "true" ]]; then
      write_status "failed" "rollback" "100" "更新失败，但已自动回滚并恢复旧版本服务"
    elif [[ "$ROLLBACK_RESULT" == "not_required" ]]; then
      log "rollback not required: production runtime was not changed"
    fi
  fi
  cleanup
  exit "$rc"
}
trap on_exit EXIT

if ! REQUEST_ID="$(read_request_id)" || ! USE_BUILD_CACHE="$(read_use_build_cache)" ||
   ! REQUEST_ACTION="$(read_request_field action)" ||
   ! REQUEST_USE_ENGINE_PROGRESS="$(read_use_engine_progress)" ||
   ! REQUEST_PIN_ID="$(read_request_field pin_id)" ||
   ! REQUEST_PIN_NAME="$(read_request_field name)" ||
   ! REQUEST_RUNTIME_SHA="$(read_request_field runtime_sha)" ||
   ! REQUEST_VERSION="$(read_request_field version)"; then
  log "updater request file failed private-storage validation; discarding only the request path"
  rm -f -- "$REQUEST_FILE"
  exit 74
fi
if [[ -n "${CHAT2API_BOOTSTRAP_REQUEST:-}" && "$REQUEST_ID" != "$CHAT2API_BOOTSTRAP_REQUEST" ]]; then
  log "request changed after bootstrap; leaving the pending request untouched"
  trap - EXIT
  exit 75
fi
rm -f -- "$REQUEST_FILE"
[[ -n "$REQUEST_VERSION" ]] || REQUEST_VERSION="unknown"
if [[ -e "$LOCAL_COMPOSE_BACKUP_FILE" || -L "$LOCAL_COMPOSE_BACKUP_FILE" ]]; then
  log "unreconciled local compose backup exists; refusing to start a second update"
  exit 73
fi
case "$REQUEST_ACTION" in
  update) write_status "running" "starting" "2" "主机更新助手已接管更新任务" ;;
  pin) CI_STATUS="not_required"; write_status "running" "starting" "2" "主机更新助手已接管定版任务" ;;
  restore) write_status "running" "starting" "2" "主机更新助手已接管定版恢复任务" ;;
  remove-pin) CI_STATUS="not_required"; write_status "running" "starting" "2" "主机更新助手已接管定版移除任务" ;;
  *) log "unsupported updater action: $REQUEST_ACTION"; exit 74 ;;
esac

python3 "$APP_DIR/scripts/chat2api_server_pins.py" recover-removals --data-dir "$DATA_DIR"

if [[ "$REQUEST_ACTION" == "remove-pin" ]]; then
  [[ "$REQUEST_PIN_ID" =~ ^pin_[0-9a-f]{18}$ ]] || exit 74
  python3 "$APP_DIR/scripts/chat2api_server_pins.py" remove --data-dir "$DATA_DIR" --pin-id "$REQUEST_PIN_ID"
  write_status "succeeded" "completed" "100" "定版已移除，当前运行服务未变更"
  UPDATE_SUCCEEDED="true"
  trap - EXIT
  cleanup
  exit 0
fi

write_status "running" "preflight" "8" "正在检查 Git、Docker Compose 与工作区"
[[ -d "$APP_DIR/.git" ]] || { log "missing git repository at $APP_DIR"; exit 2; }
command -v git >/dev/null
command -v docker >/dev/null
command -v curl >/dev/null
command -v timeout >/dev/null
docker compose version >/dev/null

remote_url="$(git -C "$APP_DIR" remote get-url origin 2>/dev/null || true)"
case "$remote_url" in
  "$EXPECTED_REPO"|"$GITHUB_HTTPS_URL"|"$GITHUB_SSH_URL"|"ssh://git@ssh.github.com:443/b8vipvip/chat2api.git") ;;
  *) log "unexpected origin remote: $remote_url"; exit 3 ;;
esac

FROM_COMMIT="$(git -C "$APP_DIR" rev-parse HEAD)"
PREVIOUS_RUNTIME_VERSION="$(python3 - "$APP_DIR/app/runtime_contract.py" <<'PY'
import re, sys
try:
    source = open(sys.argv[1], encoding="utf-8").read()
except OSError:
    source = ""
match = re.search(r'^SERVER_RUNTIME_VERSION\s*=\s*"([0-9]+\.[0-9]+\.[0-9]+)"', source, re.M)
print(match.group(1) if match else "")
PY
)"
normalize_legacy_updater_mode
tracked_dirty="$(git -C "$APP_DIR" status --porcelain --untracked-files=no)"
if [[ "$REQUEST_ACTION" == "pin" ]]; then
  if ! only_docker_compose_dirty; then
    log "定版前发现非 compose 本地修改或 Docker 构建上下文中的未跟踪文件，拒绝创建不完整代码快照"
    printf '%s\n' "$tracked_dirty"
    exit 4
  fi
elif [[ -n "$tracked_dirty" ]]; then
  if ! prepare_local_compose_override; then
    log "tracked working tree is dirty outside the supported docker-compose.yml local override; refusing destructive update"
    printf '%s\n' "$tracked_dirty"
    exit 4
  fi
fi
write_status "running" "backup" "14" "正在确认当前运行代码版本 ${FROM_COMMIT:0:12}"
if [[ "$REQUEST_ACTION" == "pin" ]]; then
  if [[ ! "$REQUEST_PIN_ID" =~ ^pin_[0-9a-f]{18}$ || ! "$REQUEST_RUNTIME_SHA" =~ ^[a-f0-9]{40}$ ]]; then
    log "pin request is missing a valid pin ID or runtime SHA"
    exit 74
  fi
  RUNTIME_CONTAINER="$(docker compose -f "$APP_DIR/docker-compose.yml" ps -q chat2api || true)"
  [[ -n "$RUNTIME_CONTAINER" ]] || { log "cannot create a pin without a running chat2api container"; exit 10; }
  RUNTIME_SHA="$(runtime_sha_for_container "$RUNTIME_CONTAINER")"
  if [[ -z "$RUNTIME_SHA" || "$RUNTIME_SHA" != "$REQUEST_RUNTIME_SHA" ]]; then
    log "runtime SHA changed or cannot be verified; refusing to pin a different checkout"
    exit 10
  fi
  git -C "$APP_DIR" cat-file -e "${RUNTIME_SHA}^{commit}"
  if ! wait_health "$(health_port)" 3; then
    log "running service did not pass the pre-pin health check"
    exit 10
  fi
  TARGET_COMMIT="$RUNTIME_SHA"
  write_status "running" "pin" "60" "正在为当前运行版本 ${TARGET_COMMIT:0:12} 创建 Git Bundle 并计算 SHA-256"
  python3 "$APP_DIR/scripts/chat2api_server_pins.py" create \
    --worktree "$APP_DIR" --data-dir "$DATA_DIR" --pin-id "$REQUEST_PIN_ID" \
    --commit "$TARGET_COMMIT" --version "$REQUEST_VERSION" --name "$REQUEST_PIN_NAME" --kind manual
  write_status "succeeded" "completed" "100" "定版成功：v${REQUEST_VERSION} · ${TARGET_COMMIT:0:12}，备份已校验并持久保存"
  UPDATE_SUCCEEDED="true"
  trap - EXIT
  cleanup
  exit 0
fi
if [[ -f "$APP_DIR/.env" || -L "$APP_DIR/.env" ]]; then
  ENV_BACKUP_DIR="$(mktemp -d /tmp/chat2api-env.XXXXXX)"
  ENV_BACKUP="${ENV_BACKUP_DIR}/.env"
  python3 "$APP_DIR/scripts/chat2api_update_storage.py" copy-file \
    "$APP_DIR/.env" "$ENV_BACKUP" --mode 0600
fi

# Keep HTTPS fallback on HTTP/1.1 because some Ubuntu/GnuTLS paths
# intermittently terminate GitHub HTTP/2 sessions early.
git -C "$APP_DIR" config http.version HTTP/1.1

if [[ "$REQUEST_ACTION" == "restore" ]]; then
  if [[ ! "$REQUEST_PIN_ID" =~ ^pin_[0-9a-f]{18}$ ]]; then
    log "restore request is missing a valid pin ID"
    exit 74
  fi
  RUNTIME_CONTAINER="$(docker compose -f "$APP_DIR/docker-compose.yml" ps -q chat2api || true)"
  [[ -n "$RUNTIME_CONTAINER" ]] || { log "cannot restore without a running chat2api container to protect"; exit 10; }
  RUNTIME_SHA="$(runtime_sha_for_container "$RUNTIME_CONTAINER")"
  [[ "$RUNTIME_SHA" =~ ^[a-f0-9]{40}$ ]] || { log "current running code SHA is unverified; refusing restore"; exit 10; }
  git -C "$APP_DIR" cat-file -e "${RUNTIME_SHA}^{commit}"
  ROLLBACK_SOURCE_COMMIT="$RUNTIME_SHA"
  AUTO_PIN_ID="pin_$(python3 -c 'import secrets; print(secrets.token_hex(9))')"
  python3 "$APP_DIR/scripts/chat2api_server_pins.py" create \
    --worktree "$APP_DIR" --data-dir "$DATA_DIR" --pin-id "$AUTO_PIN_ID" \
    --commit "$RUNTIME_SHA" --version "$REQUEST_VERSION" \
    --name "自动保护备份 · 恢复前" --kind automatic-rollback
  PIN_RECORD_JSON="$(python3 "$APP_DIR/scripts/chat2api_server_pins.py" verify \
    --worktree "$APP_DIR" --data-dir "$DATA_DIR" --pin-id "$REQUEST_PIN_ID")"
  TARGET_COMMIT="$(python3 -c 'import json,sys; print(json.load(sys.stdin)["commit"])' <<<"$PIN_RECORD_JSON")"
  [[ "$TARGET_COMMIT" =~ ^[a-f0-9]{40}$ ]] || { log "selected pin did not resolve to a valid commit"; exit 74; }
  write_status "running" "restore" "32" "定版备份 SHA-256 校验通过；已创建当前运行版本的自动保护点，目标 ${TARGET_COMMIT:0:12}"
else
  write_status "running" "fetch" "24" "正在从 GitHub 拉取 main：SSH-443 → SSH-22 → HTTPS 自动容灾"
  if [[ -n "${CHAT2API_BOOTSTRAP_COMMIT:-}" ]]; then
    TARGET_COMMIT="$CHAT2API_BOOTSTRAP_COMMIT"
    if [[ ! "$TARGET_COMMIT" =~ ^[a-f0-9]{40}$ || "$(git -C "$APP_DIR" rev-parse "origin/${BRANCH}")" != "$TARGET_COMMIT" ]]; then
      log "bootstrap target and remote tracking branch differ; refusing a moving deployment"
      exit 5
    fi
    FETCH_TRANSPORT="${CHAT2API_BOOTSTRAP_TRANSPORT:-bootstrap}"
    FETCH_ELAPSED_MS="${CHAT2API_BOOTSTRAP_MS:-0}"
    FETCH_ATTEMPTS="${CHAT2API_BOOTSTRAP_ATTEMPTS:-1}"
  else
    # Compatibility with a previously installed bootstrap launcher.
    if ! fetch_main; then
      log "git fetch failed on all bounded transports"
      exit 5
    fi
    TARGET_COMMIT="$(git -C "$APP_DIR" rev-parse "origin/${BRANCH}")"
  fi
  write_status "running" "fetch" "32" "GitHub main=${TARGET_COMMIT:0:12}；通道=${FETCH_TRANSPORT}；耗时=${FETCH_ELAPSED_MS}ms；尝试=${FETCH_ATTEMPTS}"
fi
if [[ "$LOCAL_COMPOSE_OVERRIDE" == "true" ]]; then
  write_status "running" "fetch" "34" "检测到本地 docker-compose.yml 修改，正在与目标提交做安全三方合并"
  if ! merge_local_compose_override; then
    exit 4
  fi
fi

# Git checkout != Docker runtime. Verify the actual running source SHA first.
RUNTIME_SHA=""
RUNTIME_CONTAINER="$(docker compose -f "$APP_DIR/docker-compose.yml" ps -q chat2api || true)"
if [[ -n "$RUNTIME_CONTAINER" ]]; then
  RUNTIME_SHA="$(runtime_sha_for_container "$RUNTIME_CONTAINER")"
fi
if [[ "$TARGET_COMMIT" == "$FROM_COMMIT" && "$RUNTIME_SHA" != "$TARGET_COMMIT" ]]; then
  log "Git already current but running container is unverified/old: ${RUNTIME_SHA:-unknown}; rebuilding"
fi
if [[ "$TARGET_COMMIT" == "$FROM_COMMIT" && "$RUNTIME_SHA" == "$TARGET_COMMIT" ]]; then
  if ! wait_health "$(health_port)" 3 || ! verify_running_revision "$TARGET_COMMIT"; then
    UPDATE_ERROR_DETAIL="Current revision failed health or identity verification"
    exit 6
  fi
  live_image_ids="$(capture_live_image_ids)" || live_image_ids="{}"
  retained_receipt="$(image_receipt_tool retain "$DEPLOYMENT_FILE" "$TARGET_COMMIT" "$live_image_ids")" || retained_receipt="null"
  DEPLOYED_IMAGE_SOURCE="$(python3 - "$DEPLOYMENT_FILE" "$TARGET_COMMIT" "$REQUEST_ACTION" "$REQUEST_PIN_ID" "$retained_receipt" <<'PY'
import json, os, sys
from datetime import datetime, timezone
from pathlib import Path
sys.path.insert(0, str(Path(os.environ.get("APP_DIR", "/opt/chat2api")) / "scripts"))
from chat2api_update_storage import write_json_atomic
path = Path(sys.argv[1]); sha = sys.argv[2]; action = sys.argv[3]; pin_id = sys.argv[4]
payload = {"commit": sha, "branch": "main", "repository": "b8vipvip/chat2api", "updated_at": datetime.now(timezone.utc).isoformat()}
receipt = json.loads(sys.argv[5])
if receipt is not None:
    payload["image_preparation"] = receipt
if action == "restore":
    payload["update_mode"] = "pinned-restore"
    payload["restored_from_pin"] = pin_id
write_json_atomic(path, payload)
print(receipt["source"] if receipt is not None else "")
PY
)"
  write_status "succeeded" "completed" "100" "当前已经是 GitHub main 最新提交 ${TARGET_COMMIT:0:12}"
  UPDATE_SUCCEEDED="true"
  trap - EXIT
  cleanup
  exit 0
fi

write_status "running" "checkout" "40" "正在切换到 GitHub main ${TARGET_COMMIT:0:12}"
# Mark the transition before the first mutating Git command so a partial
# checkout/reset failure still enters the rollback path.
CODE_SWITCHED="true"
git -C "$APP_DIR" checkout "$BRANCH"
git -C "$APP_DIR" reset --hard "$TARGET_COMMIT"
if [[ "$LOCAL_COMPOSE_OVERRIDE" == "true" ]]; then
  python3 "$APP_DIR/scripts/chat2api_update_storage.py" copy-file \
    "$LOCAL_COMPOSE_MERGED_FILE" "$APP_DIR/docker-compose.yml" --mode 0644
  log "reapplied merged local docker-compose.yml after source checkout"
fi
restore_env

# GPTAuto is the only change classifier. The existing host updater retains
# exclusive Docker deployment ownership and its systemd flock.
SMART_PLAN_TOOL="$APP_DIR/.github/gptauto/smart_update.py"
SMART_APPLY_TOOL="$APP_DIR/.github/gptauto/runtime_hotfix.py"
if [[ "$REQUEST_ACTION" == "restore" ]]; then
  SMART_UPDATE_MODE="verified-image"
  SMART_PLAN_JSON='{"required_checks":["CI","Production image smoke"]}'
  log "pinned restore always requires a full verified image build and exact-SHA CI"
elif [[ -f "$SMART_PLAN_TOOL" ]]; then
  if smart_plan="$(python3 "$SMART_PLAN_TOOL" --repo chat2api       --worktree "$APP_DIR" --from-sha "$FROM_COMMIT" --target-sha "$TARGET_COMMIT")"; then
    SMART_PLAN_JSON="$smart_plan"
    SMART_UPDATE_MODE="$(python3 -c 'import json,sys; print(json.load(sys.stdin)["mode"])' <<<"$smart_plan")"
    log "GPTAuto exact-SHA smart update: $SMART_UPDATE_MODE; $smart_plan"
  else
    log "GPTAuto smart plan invalid; full image verification is required"
    SMART_UPDATE_MODE="verified-image"
  fi
fi


# A live container can be hotpatched only when its *effective* source revision
# is proven. Unknown legacy images upgrade automatically via the existing
# verified Docker build, rather than failing an ordinary admin update.
if [[ "$SMART_UPDATE_MODE" == "runtime-hotfix" && -f "$SMART_APPLY_TOOL" ]]; then
  baseline_cid="$(docker compose -f "$APP_DIR/docker-compose.yml" ps -q chat2api || true)"
  if [[ -n "$baseline_cid" ]]; then
    baseline_json="$(python3 "$SMART_APPLY_TOOL" --baseline-only \
      --repo chat2api --worktree "$APP_DIR" \
      --from-sha "$FROM_COMMIT" --target-sha "$TARGET_COMMIT" \
      --container "$baseline_cid" \
      --state-file "$DATA_DIR/smart-update-runtime.json" \
      --health-url "http://127.0.0.1:$(health_port)/version")"
    SMART_UPDATE_MODE="$(python3 -c 'import json,sys;print(json.load(sys.stdin)["mode"])' <<<"$baseline_json")"
    log "GPTAuto running-container baseline selection: $SMART_UPDATE_MODE"
  else
    SMART_UPDATE_MODE="verified-image"
    log "No existing container to patch; use verified Docker image build"
  fi
fi


if [[ "$SMART_UPDATE_MODE" == "checks-only" ]] && {
  ! verify_running_revision "$FROM_COMMIT" || ! wait_health "$(health_port)" 3;
}; then
  log "checks-only baseline is not healthy or the live revision is different; requiring verified image"
  SMART_UPDATE_MODE="verified-image"
fi
case "$SMART_UPDATE_MODE" in
  runtime-hotfix|checks-only|verified-image) ;;
  no-op|client-build) SMART_UPDATE_MODE="verified-image" ;;
  *) UPDATE_ERROR_DETAIL="Invalid or blocked smart update plan"; exit 8 ;;
esac

# Every deployment mode is gated on the exact target SHA. Completed failures
# and cancellations fail immediately; only missing/in-progress runs are polled.
CI_REQUIRED_CHECKS=()
mapfile -t CI_REQUIRED_CHECKS < <(python3 - "$SMART_PLAN_JSON" "$SMART_UPDATE_MODE" <<'PY'
import json, sys
try:
    plan = json.loads(sys.argv[1]) if sys.argv[1] else {}
except (TypeError, ValueError):
    plan = {}
checks = plan.get("required_checks", [])
if not isinstance(checks, list):
    checks = []
checks = [item for item in checks if isinstance(item, str) and item]
mode = sys.argv[2]
if "CI" not in checks:
    checks.append("CI")
if mode == "verified-image" and "Production image smoke" not in checks:
    checks.append("Production image smoke")
for check in dict.fromkeys(checks):
    print(check)
PY
)
if [[ ! -f "$SMART_APPLY_TOOL" ]]; then
  UPDATE_ERROR_DETAIL="GPTAuto exact-SHA CI verifier is missing; refusing unverified deployment"
  CI_STATUS="unavailable"
  CURRENT_STAGE="verify"
  CURRENT_PERCENT="44"
  CURRENT_MESSAGE="缺少精确 SHA CI 校验器"
  log "$UPDATE_ERROR_DETAIL"
  exit 8
fi
(( ${#CI_REQUIRED_CHECKS[@]} > 0 )) || { log "required check selection failed"; exit 8; }
CI_CHECK_ARGS=()
for check in "${CI_REQUIRED_CHECKS[@]}"; do
  CI_CHECK_ARGS+=(--required-check "$check")
done
ci_rc=0
CI_RESULT_FILE="$(mktemp "${DATA_DIR}/.admin-update-ci-result.XXXXXX")"
write_status "running" "verify" "44" "正在校验目标提交 ${TARGET_COMMIT:0:12} 的必需 GitHub Actions：${CI_REQUIRED_CHECKS[*]}"
if python3 "$SMART_APPLY_TOOL" --check-ci-only --repo chat2api \
  --target-sha "$TARGET_COMMIT" "${CI_CHECK_ARGS[@]}" >"$CI_RESULT_FILE"; then
  :
else
  ci_rc=$?
  CI_STATUS="failure"
  UPDATE_ERROR_DETAIL="Exact-SHA GitHub Actions verification failed (exit ${ci_rc})"
fi
if [[ -f "$CI_RESULT_FILE" ]]; then
  ci_fields="$(python3 - "$CI_RESULT_FILE" <<'PY'
import json, sys
try:
    with open(sys.argv[1], encoding="utf-8") as handle:
        payload = json.load(handle)
except (OSError, ValueError):
    payload = None
# An empty/malformed result must not compare missing fields as None == None.
# Only the verifier's explicit matching terminal statuses are meaningful.
valid_terminal = (
    isinstance(payload, dict)
    and payload.get("ci_status") in ("success", "failure", "timeout", "unavailable")
    and payload.get("ci_status") == payload.get("status")
)
if not valid_terminal:
    payload = {}
values = [
    payload.get("ci_status") if valid_terminal else "unavailable",
    payload.get("error") or payload.get("detail") or (
        "" if valid_terminal else "Exact-SHA CI verifier returned no valid terminal result"),
    payload.get("failed_check") or "",
    payload.get("rollback_result") or "not_required",
    "true" if payload.get("rollback_succeeded") is True else "false",
]
print("\x1f".join(str(value).replace("\x1f", " ").replace("\t", " ").replace("\r", " ").replace("\n", " ") for value in values))
PY
)"
  IFS=$'\x1f' read -r RESULT_STATUS RESULT_DETAIL RESULT_FAILED_CHECK RESULT_ROLLBACK_RESULT RESULT_ROLLBACK_SUCCEEDED <<<"$ci_fields"
  [[ -n "$RESULT_STATUS" ]] && CI_STATUS="$RESULT_STATUS"
  [[ -n "$RESULT_DETAIL" ]] && UPDATE_ERROR_DETAIL="$RESULT_DETAIL"
  FAILED_CHECK="$RESULT_FAILED_CHECK"
  ROLLBACK_RESULT="$RESULT_ROLLBACK_RESULT"
  ROLLBACK_SUCCEEDED="$RESULT_ROLLBACK_SUCCEEDED"
fi
rm -f -- "$CI_RESULT_FILE"
CI_RESULT_FILE=""
if (( ci_rc != 0 )) && [[ "$CI_STATUS" == "success" ]]; then CI_STATUS="failure"; fi
if [[ "$CI_STATUS" != "success" || -n "$FAILED_CHECK" ]]; then
  [[ -n "$UPDATE_ERROR_DETAIL" ]] || UPDATE_ERROR_DETAIL="Exact-SHA GitHub Actions did not pass"
  CURRENT_STAGE="verify"
  CURRENT_PERCENT="44"
  CURRENT_MESSAGE="GitHub Actions 精确提交校验未通过"
  log "deployment blocked by exact-SHA CI: ${UPDATE_ERROR_DETAIL}; failed_check=${FAILED_CHECK:-none}"
  exit 8
fi
UPDATE_ERROR_DETAIL=""
FAILED_CHECK=""
ROLLBACK_RESULT="not_required"
write_status "running" "verify" "48" "目标提交 ${TARGET_COMMIT:0:12} 的必需 GitHub Actions 全部通过：${CI_REQUIRED_CHECKS[*]}"

if [[ "$SMART_UPDATE_MODE" == "checks-only" ]]; then
  write_status "running" "verify" "85" "智能判断：只修改文档/测试，跳过 Docker 构建和容器重启"
  python3 - "$DEPLOYMENT_FILE" "$TARGET_COMMIT" "$FROM_COMMIT" <<'PY'
import os, sys
from pathlib import Path
sys.path.insert(0, str(Path(os.environ.get("APP_DIR", "/opt/chat2api")) / "scripts"))
from chat2api_update_storage import write_json_atomic
p=Path(sys.argv[1]); record={"commit":sys.argv[2],"previous_commit":sys.argv[3],
"repository":"b8vipvip/chat2api","update_mode":"checks-only"}
write_json_atomic(p, record)
PY
  write_status "succeeded" "completed" "100" "GPTAuto 智能更新：无运行时代码变更，跳过构建"
  UPDATE_SUCCEEDED="true"
  trap - EXIT
  cleanup
  exit 0
fi


if [[ "$SMART_UPDATE_MODE" == "runtime-hotfix" && -f "$SMART_APPLY_TOOL" ]]; then
  SMART_HOTFIX_ATTEMPTED="true"
  DEPLOYMENT_STARTED="true"
  HOTFIX_RESULT_FILE="$(mktemp "${DATA_DIR}/.admin-update-hotfix-result.XXXXXX")"
  port="$(health_port)"
  write_status "running" "hotfix" "60" "GPTAuto 智能热更新：校验精确 CI、运行镜像和文件 SHA256"
  cid="$(docker compose -f "$APP_DIR/docker-compose.yml" ps -q chat2api)"
  [[ -n "$cid" ]] || { log "No running chat2api service for hotfix"; exit 9; }
  if python3 "$SMART_APPLY_TOOL" \
    --repo chat2api --worktree "$APP_DIR" \
    --from-sha "$FROM_COMMIT" --target-sha "$TARGET_COMMIT" \
    --container "$cid" \
    --state-file "$DATA_DIR/smart-update-runtime.json" \
    --health-url "http://127.0.0.1:${port}/version" \
    >"$HOTFIX_RESULT_FILE"; then
    if ! python3 - "$HOTFIX_RESULT_FILE" "$FROM_COMMIT" "$TARGET_COMMIT" "$cid" <<'PY'
import json,sys
try:
    value=json.load(open(sys.argv[1],encoding="utf-8"))
    valid=(value["schema"] == "gptauto.runtime-hotfix/v1" and value["repo"] == "chat2api"
           and value["previous_sha"] == sys.argv[2] and value["deployed_sha"] == sys.argv[3]
           and value["container_id"].startswith(sys.argv[4]))
except (OSError, ValueError, KeyError, TypeError, AttributeError):
    valid=False
sys.exit(0 if valid else 1)
PY
    then
      ROLLBACK_RESULT="unknown"
      UPDATE_ERROR_DETAIL="Hotfix returned zero without matching runtime evidence"
      exit 9
    fi
    log "GPTAuto guarded runtime hotfix completed: target SHA and health verified"
  else
    hotfix_rc=$?
    hotfix_fields="$(python3 - "$HOTFIX_RESULT_FILE" <<'PY'
import json,sys
try:
    with open(sys.argv[1],encoding="utf-8") as handle:
        value=json.load(handle)
except Exception:
    value={}
values=[
    value.get("error") or "GPTAuto guarded runtime update failed",
    value.get("ci_status") or "",
    value.get("failed_check") or "",
    value.get("rollback_result") or "unknown",
    "true" if value.get("rollback_succeeded") is True else "false",
    "safe" if (value.get("failure_kind") == "unhealthy_baseline" and value.get("status") == "failed"
               and value.get("rollback_succeeded") is False and value.get("mutated") is False
               and not value.get("failed_check") and not value.get("ci_status")) else "unknown",
]
print("\x1f".join(str(item).replace("\x1f"," ").replace("\t"," ").replace("\r"," ").replace("\n"," ") for item in values))
PY
)"
    IFS=$'\x1f' read -r UPDATE_ERROR_DETAIL CI_STATUS FAILED_CHECK ROLLBACK_RESULT ROLLBACK_SUCCEEDED FALLBACK_GATE <<<"$hotfix_fields"
    if [[ "$ROLLBACK_SUCCEEDED" == "true" ]]; then ROLLBACK_COMMIT="$FROM_COMMIT"; fi
    if [[ "$hotfix_rc" == 2 && "$FALLBACK_GATE" == safe && "$UPDATE_ERROR_DETAIL" == "Previous version was unhealthy before update" && "$ROLLBACK_RESULT" == "not_required" && "$ROLLBACK_SUCCEEDED" == "false" ]]; then
      SMART_HOTFIX_ATTEMPTED="false"
      DEPLOYMENT_STARTED="false"
      log "runtime hotfix was rejected by its pre-mutation health gate; switching to verified Docker image deployment"
      # Full image deployment is allowed only after its own exact-SHA production
      # image smoke check. Runtime-hotfix mode above required CI only.
      CI_STATUS="failure"
      FALLBACK_CI_FILE="$(mktemp "${DATA_DIR}/.admin-update-fallback-ci.XXXXXX")"
      if python3 "$SMART_APPLY_TOOL" --check-ci-only --repo chat2api \
        --target-sha "$TARGET_COMMIT" --required-check "CI" \
        --required-check "Production image smoke" >"$FALLBACK_CI_FILE"; then
        fallback_ci_status="$(python3 - "$FALLBACK_CI_FILE" <<'PY'
import json,sys
try:
    payload=json.load(open(sys.argv[1],encoding="utf-8"))
except Exception:
    payload={}
print("success" if payload.get("ci_status") == payload.get("status") == "success" and not payload.get("failed_check") else "failure")
PY
)"
        rm -f -- "$FALLBACK_CI_FILE"
        if [[ "$fallback_ci_status" == "success" ]]; then
          SMART_UPDATE_MODE="verified-image"
          UPDATE_ERROR_DETAIL=""
          CI_STATUS="success"
          FAILED_CHECK=""
          ROLLBACK_RESULT="not_required"
          log "exact-SHA CI and Production image smoke passed; continuing with verified Docker image build"
        else
          UPDATE_ERROR_DETAIL="Production image fallback blocked: exact-SHA CI status=${fallback_ci_status:-unknown}"
          CURRENT_STAGE="verify"
          CURRENT_PERCENT="60"
          CURRENT_MESSAGE="完整镜像部署的生产 Smoke 校验未通过"
          log "$UPDATE_ERROR_DETAIL"
          exit 8
        fi
      else
        fallback_ci_rc=$?
        rm -f -- "$FALLBACK_CI_FILE"
        UPDATE_ERROR_DETAIL="Production image fallback blocked: exact-SHA checks unavailable or failed (exit ${fallback_ci_rc})"
        CURRENT_STAGE="verify"
        CURRENT_PERCENT="60"
        CURRENT_MESSAGE="完整镜像部署的生产 Smoke 校验未通过"
        log "$UPDATE_ERROR_DETAIL"
        exit 8
      fi
    else
      CURRENT_STAGE="hotfix"
      CURRENT_PERCENT="60"
      CURRENT_MESSAGE="GPTAuto 运行时热修复"
      log "GPTAuto guarded runtime update failed: ${UPDATE_ERROR_DETAIL}; ci_status=${CI_STATUS:-n/a}; failed_check=${FAILED_CHECK:-none}; rollback=${ROLLBACK_RESULT}"
      exit "$hotfix_rc"
    fi
  fi
  rm -f -- "$HOTFIX_RESULT_FILE"
  HOTFIX_RESULT_FILE=""
  if [[ "$SMART_UPDATE_MODE" == "runtime-hotfix" ]]; then
    python3 - "$DEPLOYMENT_FILE" "$TARGET_COMMIT" "$FROM_COMMIT" <<'PY'
import os, sys
from pathlib import Path
sys.path.insert(0, str(Path(os.environ.get("APP_DIR", "/opt/chat2api")) / "scripts"))
from chat2api_update_storage import write_json_atomic
p=Path(sys.argv[1]); record={"commit":sys.argv[2],"previous_commit":sys.argv[3],
"repository":"b8vipvip/chat2api","update_mode":"runtime-hotfix"}
write_json_atomic(p, record)
PY
    write_status "succeeded" "completed" "100" "GPTAuto 智能热修复成功：精确 CI、文件校验和健康检查通过"
    UPDATE_SUCCEEDED="true"
    trap - EXIT
    cleanup
    exit 0
  fi
fi

# Keep room for deployment status and rollback metadata on the host volume.
if ! python3 - "$APP_DIR" "$DATA_DIR" <<'PY'
import shutil, sys
if min(shutil.disk_usage(path).free for path in sys.argv[1:]) < 256 * 1024 ** 2:
    sys.exit("Insufficient space for verified image deployment")
PY
then
  UPDATE_ERROR_DETAIL="主机更新目录可用空间不足 256 MiB，已停止构建"
  exit 9
fi
write_status "running" "strategy" "50" "智能判断：需要经验证的 Docker 镜像，按原正式构建路径执行"

# Pin current production image IDs before BuildKit can replace their Compose tags.
# This preserves an immutable rollback target even if the build garbage-collects old IDs.
if ! snapshot_previous_images; then
  UPDATE_ERROR_DETAIL="无法在构建前固定当前生产镜像，已停止更新且未触碰运行中的容器"
  FAILED_CHECK="previous_image_snapshot"
  exit 8
fi

if [[ "$USE_BUILD_CACHE" == "false" ]]; then
  write_status "running" "build" "55" "正在校验 Compose 并无缓存构建新 Docker 镜像"
else
  write_status "running" "build" "55" "正在校验 Compose 并使用现有 Docker 缓存构建新镜像"
fi
build_new_image
if ! verify_prepared_image_aliases; then
  UPDATE_ERROR_DETAIL="Prepared image aliases changed before deployment; production containers left unchanged"
  FAILED_CHECK="prepared_image_aliases"
  exit 8
fi

write_status "running" "deploy" "76" "新镜像构建成功，正在有界停止旧容器并启动新 chat2api 容器"
if ! replace_chat2api_container "deploy"; then
  CURRENT_STAGE="deploy"
  CURRENT_PERCENT="76"
  CURRENT_MESSAGE="新版本容器切换"
  log "bounded container replacement failed"
  exit 7
fi

port="$(health_port)"
write_status "running" "health" "88" "正在等待新服务健康检查 127.0.0.1:${port}/version"
if ! wait_health "$port" 60 || ! verify_running_revision "$TARGET_COMMIT"; then
  log "new deployment health check failed or runtime SHA does not match target"
  docker compose -f "$APP_DIR/docker-compose.yml" ps || true
  docker compose -f "$APP_DIR/docker-compose.yml" logs --tail=160 chat2api || true
  CURRENT_STAGE="health"
  CURRENT_PERCENT="88"
  CURRENT_MESSAGE="新版本健康检查"
  exit 6
fi

if ! verify_live_image_receipt; then
  UPDATE_ERROR_DETAIL="Live container image IDs do not match prepared image proof"
  FAILED_CHECK="live_image_identity"
  exit 6
fi

python3 - "$DEPLOYMENT_FILE" "$TARGET_COMMIT" "$FROM_COMMIT" "$REQUEST_ACTION" "$REQUEST_PIN_ID" "$DEPLOYED_IMAGE_RECEIPT" <<'PY'
import json, os, sys
from datetime import datetime, timezone
from pathlib import Path
sys.path.insert(0, str(Path(os.environ.get("APP_DIR", "/opt/chat2api")) / "scripts"))
from chat2api_update_storage import write_json_atomic
path = Path(sys.argv[1]); sha = sys.argv[2]; previous = sys.argv[3]
action = sys.argv[4]; pin_id = sys.argv[5]
payload = {
    "commit": sha, "previous_commit": previous, "branch": "main",
    "repository": "b8vipvip/chat2api",
    "updated_at": datetime.now(timezone.utc).isoformat(),
    "image_preparation": json.loads(sys.argv[6]),
}
if action == "restore":
    payload["update_mode"] = "pinned-restore"
    payload["restored_from_pin"] = pin_id
write_json_atomic(path, payload)
PY
DEPLOYED_IMAGE_SOURCE="$PREPARED_IMAGE_SOURCE"

if [[ "$REQUEST_ACTION" == "restore" ]]; then
  write_status "succeeded" "completed" "100" "定版恢复成功：已恢复到 ${TARGET_COMMIT:0:12}，当前配置和业务数据保持不变"
else
  write_status "succeeded" "completed" "100" "服务端更新完成：${FROM_COMMIT:0:12} → ${TARGET_COMMIT:0:12}"
fi
UPDATE_SUCCEEDED="true"
trap - EXIT
cleanup
log "update completed successfully"
