#!/usr/bin/env bash
set -Eeuo pipefail

# Stable host entrypoint. It fetches the latest main updater into data/ and
# executes that copy, so a running Bash process never continues with stale
# updater code after git reset --hard replaces the tracked script.
APP_DIR="${APP_DIR:-/opt/chat2api}"
DATA_DIR="${APP_DIR}/data"
REQUEST_FILE="${DATA_DIR}/admin-update-request.json"
STATUS_FILE="${DATA_DIR}/admin-update-status.json"
BOOTSTRAP_LOCK="${DATA_DIR}/.admin-update-bootstrap.lock"
GITHUB_HTTPS_URL="https://github.com/b8vipvip/chat2api.git"
GITHUB_SSH_URL="git@github.com:b8vipvip/chat2api.git"
GITHUB_KNOWN_HOSTS_FILE=""
TEMP_SCRIPT=""
TEMP_INSTALLER=""
REQUEST_ID=""
TARGET_COMMIT=""
TARGET_VERSION=""
PATH_WAS_ACTIVE="false"
MANUAL_BOOTSTRAP="false"
USE_BUILD_CACHE="${CHAT2API_UPDATE_USE_BUILD_CACHE:-true}"
GITHUB_SSH_CONNECT_SECONDS="${CHAT2API_UPDATE_GITHUB_SSH_CONNECT_SECONDS:-8}"
GITHUB_SSH_FETCH_SECONDS="${CHAT2API_UPDATE_GITHUB_SSH_FETCH_SECONDS:-25}"
GITHUB_HTTPS_FETCH_SECONDS="${CHAT2API_UPDATE_GITHUB_HTTPS_FETCH_SECONDS:-35}"
GITHUB_HTTPS_LOW_SPEED_SECONDS="${CHAT2API_UPDATE_GITHUB_HTTPS_LOW_SPEED_SECONDS:-12}"

if [[ "${1:-}" == "--bootstrap" ]]; then
  MANUAL_BOOTSTRAP="true"
elif [[ $# -gt 0 ]]; then
  echo "usage: $0 [--bootstrap]" >&2
  exit 64
fi

log() {
  printf '%s [chat2api-update-bootstrap] %s\n' "$(date -Is)" "$*"
}

if [[ "$EUID" -ne 0 ]]; then
  echo "chat2api update bootstrap must run as root" >&2
  exit 1
fi
command -v systemctl >/dev/null 2>&1 || { echo "systemd is required for the host updater" >&2; exit 1; }
[[ -d "$APP_DIR/.git" ]] || { echo "APP_DIR is not a Git worktree: $APP_DIR" >&2; exit 2; }
[[ -f "$APP_DIR/scripts/chat2api_update_storage.py" ]] || {
  echo "the installed updater storage helper is missing; cannot bootstrap safely" >&2
  exit 2
}

origin="$(git -C "$APP_DIR" remote get-url origin 2>/dev/null || true)"
case "$origin" in
  https://github.com/b8vipvip/chat2api.git|git@github.com:b8vipvip/chat2api.git|ssh://git@ssh.github.com:443/b8vipvip/chat2api.git) ;;
  *) echo "origin is not the expected chat2api repository: $origin" >&2; exit 3 ;;
esac

if [[ "$MANUAL_BOOTSTRAP" == "true" ]] && systemctl is-active --quiet chat2api-admin-update.service; then
  echo "the host updater service is already active; refusing to interrupt it" >&2
  exit 75
fi

python3 "$APP_DIR/scripts/chat2api_update_storage.py" ensure-dir "$DATA_DIR"
python3 "$APP_DIR/scripts/chat2api_update_storage.py" prepare-lock "$BOOTSTRAP_LOCK"
exec 8<>"$BOOTSTRAP_LOCK"
# A path event can arrive while the API is finishing its atomic enqueue.
if ! flock -w 2 8; then
  echo "another updater bootstrap already holds the lock" >&2
  exit 75
fi

if [[ "$MANUAL_BOOTSTRAP" == "true" ]]; then
  if [[ -e "$REQUEST_FILE" || -L "$REQUEST_FILE" ]]; then
    echo "an updater request already exists; inspect admin-update-status.json before retrying" >&2
    exit 73
  fi
  if systemctl is-active --quiet chat2api-admin-update.path; then
    PATH_WAS_ACTIVE="true"
    systemctl stop chat2api-admin-update.path
  fi
else
  if [[ ! -f "$REQUEST_FILE" ]]; then
    log "no pending admin update request; nothing to do"
    exit 0
  fi
fi

cleanup() {
  local rc=$?
  trap - EXIT
  [[ -n "$TEMP_SCRIPT" ]] && rm -f -- "$TEMP_SCRIPT" || true
  [[ -n "$TEMP_INSTALLER" ]] && rm -f -- "$TEMP_INSTALLER" || true
  [[ -n "$GITHUB_KNOWN_HOSTS_FILE" ]] && rm -f -- "$GITHUB_KNOWN_HOSTS_FILE" || true
  if [[ "$MANUAL_BOOTSTRAP" == "true" && "$PATH_WAS_ACTIVE" == "true" ]]; then
    systemctl start chat2api-admin-update.path || log "warning: could not restart chat2api-admin-update.path"
  fi
  exit "$rc"
}
trap cleanup EXIT

fail_request() {
  local message="$1"
  if [[ "$MANUAL_BOOTSTRAP" != "true" && -f "$REQUEST_FILE" ]]; then
    REQUEST_ID="$(python3 "$APP_DIR/scripts/chat2api_update_storage.py" read-request-id "$REQUEST_FILE" 2>/dev/null || true)"
    rm -f -- "$REQUEST_FILE"
  fi
  python3 - "$STATUS_FILE" "$REQUEST_ID" "$message" "$APP_DIR" <<'PY'
import sys
from datetime import datetime, timezone
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[4]) / "scripts"))
from chat2api_update_storage import read_json, write_json_atomic
path = Path(sys.argv[1])
try:
    payload = read_json(path)
except Exception:
    payload = {}
now = datetime.now(timezone.utc).isoformat()
message = sys.argv[3]
payload.update({
    "status": "failed",
    "stage": "bootstrap",
    "percent": 100,
    "message": message,
    "request_id": sys.argv[2],
    "updated_at": now,
    "completed_at": now,
    "error_detail": message,
    "rollback_succeeded": False,
})
write_json_atomic(path, payload)
PY
}

prepare_github_known_hosts() {
  GITHUB_KNOWN_HOSTS_FILE="$(mktemp /run/chat2api-bootstrap-known-hosts.XXXXXX)"
  cat >"$GITHUB_KNOWN_HOSTS_FILE" <<'EOF'
github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl
ssh.github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl
EOF
}

run_fetch_transport() {
  local transport="$1"
  local rc=0
  local refspec="+refs/heads/main:refs/remotes/origin/main"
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
      return 2
      ;;
  esac
  return "$rc"
}

fetch_main() {
  local cycle transport
  FETCH_STARTED="$(date +%s%3N)"
  FETCH_COUNT=0
  prepare_github_known_hosts
  for cycle in 1 2; do
    log "GitHub fetch transport cycle ${cycle}/2: SSH-443 -> SSH-22 -> HTTPS"
    for transport in ssh-443 ssh-22 https; do
      if [[ "$transport" != "https" ]] && ! command -v ssh >/dev/null 2>&1; then
        continue
      fi
      FETCH_COUNT=$((FETCH_COUNT + 1))
      if run_fetch_transport "$transport"; then
        FETCH_USED="$transport"
        FETCH_MS=$(($(date +%s%3N) - FETCH_STARTED))
        log "GitHub main fetch succeeded using ${transport}"
        return 0
      fi
      log "GitHub fetch failed using ${transport}; trying next transport"
    done
    if (( cycle < 2 )); then sleep $((cycle * 2)); fi
  done
  return 1
}

if ! fetch_main; then
  fail_request "无法通过 SSH-443、SSH-22 或 HTTPS 获取 GitHub main；更新请求已安全终止"
  exit 69
fi

TARGET_COMMIT="$(git -C "$APP_DIR" rev-parse "refs/remotes/origin/main^{commit}")"
if [[ ! "$TARGET_COMMIT" =~ ^[a-f0-9]{40}$ ]]; then
  fail_request "GitHub main 未解析为有效提交；更新请求已安全终止"
  exit 69
fi

TEMP_SCRIPT="$(mktemp "${DATA_DIR}/.chat2api-server-update.XXXXXX.sh")"
if ! git -C "$APP_DIR" show "${TARGET_COMMIT}:scripts/chat2api_server_update.sh" >"$TEMP_SCRIPT"; then
  fail_request "目标提交缺少主机更新脚本；更新请求已安全终止"
  exit 69
fi
chmod 0700 "$TEMP_SCRIPT"
if ! grep -Fq "public.ecr.aws/docker/library/ubuntu:24.04" "$TEMP_SCRIPT"; then
  fail_request "目标更新脚本不包含受信任的 Ubuntu 24.04 镜像回退；拒绝运行未修复的更新助手"
  exit 69
fi
TARGET_VERSION="$(git -C "$APP_DIR" show "${TARGET_COMMIT}:app/runtime_contract.py" |
  sed -n 's/^SERVER_RUNTIME_VERSION = "\([^"]*\)"/\1/p' | head -n 1)"
[[ -n "$TARGET_VERSION" ]] || {
  fail_request "目标提交缺少服务器版本契约；更新请求已安全终止"
  exit 69
}
log "using updater from target main ${TARGET_COMMIT:0:12} (server ${TARGET_VERSION})"

if [[ "$MANUAL_BOOTSTRAP" == "true" ]]; then
  case "$USE_BUILD_CACHE" in true|false) ;; *) echo "CHAT2API_UPDATE_USE_BUILD_CACHE must be true or false" >&2; exit 64 ;; esac
  if [[ -e "$REQUEST_FILE" || -L "$REQUEST_FILE" ]]; then
    log "a pending request appeared during fetch; refusing to overwrite it"
    exit 73
  fi
  REQUEST_ID="upd_$(python3 -c 'import secrets; print(secrets.token_hex(9))')"
  REQUESTED_AT="$(date -u +'%Y-%m-%dT%H:%M:%SZ')"
  python3 "$APP_DIR/scripts/chat2api_update_storage.py" write-json "$REQUEST_FILE" --mode 600 <<JSON
{"request_id":"$REQUEST_ID","requested_at":"$REQUESTED_AT","repository":"b8vipvip/chat2api","action":"update","use_build_cache":${USE_BUILD_CACHE},"version":"${TARGET_VERSION}"}
JSON
else
  REQUEST_ID="$(python3 "$APP_DIR/scripts/chat2api_update_storage.py" read-request-id "$REQUEST_FILE" 2>/dev/null || true)"
  if [[ -z "$REQUEST_ID" ]]; then
    fail_request "更新请求文件无效；已清理请求以防 systemd 重复触发"
    exit 74
  fi
fi

log "starting the target updater in a fresh Bash process; APP_DIR=${APP_DIR}"
export CHAT2API_BOOTSTRAP_COMMIT="$TARGET_COMMIT" CHAT2API_BOOTSTRAP_REQUEST="$REQUEST_ID"
export CHAT2API_BOOTSTRAP_TRANSPORT="$FETCH_USED" CHAT2API_BOOTSTRAP_MS="$FETCH_MS" CHAT2API_BOOTSTRAP_ATTEMPTS="$FETCH_COUNT"
if APP_DIR="$APP_DIR" BRANCH=main bash "$TEMP_SCRIPT"; then
  UPDATE_RC=0
else
  UPDATE_RC=$?
fi

if (( UPDATE_RC != 0 )); then
  log "target updater failed with exit code ${UPDATE_RC}; inspect ${DATA_DIR}/admin-update.log"
  exit "$UPDATE_RC"
fi

FINAL_STATUS="$(python3 - "$STATUS_FILE" "$REQUEST_ID" "$TARGET_COMMIT" "$APP_DIR" <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[4]) / "scripts"))
from chat2api_update_storage import read_json
value = read_json(Path(sys.argv[1]))
match = (value.get("request_id") == sys.argv[2] and value.get("stage") == "completed"
         and value.get("percent") == 100 and (value.get("operation") in {"pin", "restore", "remove-pin"}
         or value.get("deployed_commit") == sys.argv[3]))
print(value.get("status", "") if match else "unverified")
PY
)"
if [[ "$FINAL_STATUS" != "succeeded" ]]; then
  log "target updater returned zero but final status is ${FINAL_STATUS:-missing}; refusing to report bootstrap success"
  exit 1
fi

# Reinstall the unit using the same immutable main commit as the updater,
# not an older checkout restored from a pin (whose installer could overwrite
# the just-verified deployment receipt).
if git -C "$APP_DIR" cat-file -e "${TARGET_COMMIT}:scripts/install_chat2api_server_updater.sh"; then
  if TEMP_INSTALLER="$(mktemp "${DATA_DIR}/.chat2api-installer.XXXXXX.sh")" &&
      git -C "$APP_DIR" show "${TARGET_COMMIT}:scripts/install_chat2api_server_updater.sh" >"$TEMP_INSTALLER" &&
      APP_DIR="$APP_DIR" bash "$TEMP_INSTALLER"; then
    log "systemd updater unit now points to the stable bootstrap launcher"
  else
    log "warning: update succeeded, but the updater unit could not be reinstalled"
  fi
fi
log "server update bootstrap completed successfully"
