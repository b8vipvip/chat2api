#!/usr/bin/env bash
set -Eeuo pipefail

MODE="${1:---schedule}"
HELPER_NAME="$(basename -- "$0")"
if [[ "$HELPER_NAME" =~ ^chat2api-worker-upgrade-slot([0-9]+)$ ]]; then
  SLOT="${BASH_REMATCH[1]}"
  if (( SLOT < 2 || SLOT > 32 )); then
    echo '{"ok":false,"error":"invalid_worker_slot"}'
    exit 2
  fi
  CONFIG="/etc/chat2api-worker/slot${SLOT}/worker.json"
  STATE_DIR="/var/lib/chat2api-worker/slot${SLOT}"
else
  CONFIG="${CHAT2API_WORKER_CONFIG:-/etc/chat2api-worker/worker.json}"
  STATE_DIR="${CHAT2API_WORKER_STATE_DIR:-/var/lib/chat2api-worker}"
fi
STATE_FILE="${STATE_DIR}/upgrade-state.json"
LOG_FILE="${STATE_DIR}/upgrade.log"
# One physical host owns one shared /opt/chat2api-worker runtime. Keep one lock
# across primary and slot-specific helper names so it cannot be replaced twice
# concurrently by different logical Workers on that host.
LOCK_FILE="/run/chat2api-worker-upgrade.lock"

log() {
  printf '%s [chat2api-worker-upgrade] %s\n' "$(date -Is)" "$*"
}

load_identity() {
  [[ -r "$CONFIG" ]] || return 1
  WORKER_ID="$(jq -er '.worker_id | select(type == "string" and length > 0)' "$CONFIG")"
  WORKER_TOKEN="$(jq -er '.worker_token | select(type == "string" and length > 0)' "$CONFIG")"
  WS_URL="$(jq -er '.websocket_url | select(type == "string" and length > 0)' "$CONFIG")"
  SERVER_URL="$(python3 - "$WS_URL" <<'PY'
from urllib.parse import urlsplit, urlunsplit
import sys
p=urlsplit(sys.argv[1])
if p.scheme not in {'ws','wss'} or not p.netloc:
    raise SystemExit(1)
scheme='https' if p.scheme == 'wss' else 'http'
print(urlunsplit((scheme,p.netloc,'','','')).rstrip('/'))
PY
)"
  [[ "$SERVER_URL" == https://* || "${CHAT2API_ALLOW_INSECURE_HTTP:-0}" == "1" ]]
}

write_local_state() {
  local state="$1" stage="$2" percent="$3" message="$4"
  install -d -m 0755 "$STATE_DIR"
  jq -n \
    --arg state "$state" \
    --arg stage "$stage" \
    --arg message "$message" \
    --argjson percent "$percent" \
    --arg updated_at "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
    '{state:$state,stage:$stage,percent:$percent,message:$message,updated_at:$updated_at}' \
    >"${STATE_FILE}.tmp"
  mv "${STATE_FILE}.tmp" "$STATE_FILE"
}

report() {
  local state="$1" stage="$2" percent="$3" message="$4"
  message="${message//$'\r'/ }"
  message="${message//$'\n'/ }"
  message="${message:0:700}"
  write_local_state "$state" "$stage" "$percent" "$message"
  jq -n \
    --arg state "$state" \
    --arg stage "$stage" \
    --arg message "$message" \
    --argjson percent "$percent" \
    '{state:$state,stage:$stage,percent:$percent,message:$message}' \
    | curl -fsS --connect-timeout 5 --max-time 10 \
        -H 'Content-Type: application/json' \
        -H "X-Worker-ID: ${WORKER_ID}" \
        -H "X-Worker-Token: ${WORKER_TOKEN}" \
        --data-binary @- \
        "${SERVER_URL}/api/workers/${WORKER_ID}/upgrade-progress" >/dev/null 2>&1 || true
}

stage_percent() {
  case "$1" in
    starting) echo 2;;
    system-check) echo 6;;
    cleanup) echo 10;;
    packages) echo 20;;
    worker-bundle) echo 42;;
    python) echo 58;;
    xray) echo 67;;
    enrollment) echo 74;;
    systemd) echo 84;;
    health) echo 94;;
    shared-slots) echo 98;;
    complete) echo 100;;
    *) echo 5;;
  esac
}

repair_same_host_slot_privileged_helpers() {
  local config_dir instance slot sudoers_file proxy_helper upgrade_helper initialize_helper diagnostics_helper
  for config_dir in /etc/chat2api-worker/slot*; do
    [[ -d "$config_dir" ]] || continue
    instance="$(basename -- "$config_dir")"
    [[ "$instance" =~ ^slot([0-9]+)$ ]] || continue
    slot="${BASH_REMATCH[1]}"
    (( slot >= 2 && slot <= 32 )) || continue
    [[ -s "${config_dir}/worker.json" ]] || continue
    proxy_helper="/usr/local/sbin/chat2api-worker-proxy-apply-${instance}"
    upgrade_helper="/usr/local/sbin/chat2api-worker-upgrade-${instance}"
    initialize_helper="/usr/local/sbin/chat2api-worker-initialize-${instance}"
    diagnostics_helper="/usr/local/sbin/chat2api-worker-diagnostics-${instance}"
    ln -sfn /usr/local/sbin/chat2api-worker-proxy-apply "$proxy_helper"
    ln -sfn /usr/local/sbin/chat2api-worker-upgrade "$upgrade_helper"
    ln -sfn /usr/local/sbin/chat2api-worker-initialize "$initialize_helper"
    ln -sfn /usr/local/sbin/chat2api-worker-diagnostics "$diagnostics_helper"
    chown -h root:root "$proxy_helper" "$upgrade_helper" "$initialize_helper" "$diagnostics_helper"
    sudoers_file="/etc/sudoers.d/chat2api-worker-${instance}"
    cat >"$sudoers_file" <<SUDO
chat2api ALL=(root) NOPASSWD: /bin/systemctl restart chat2api-chrome-${instance}.service, /bin/systemctl restart chat2api-xray-${instance}.service, /bin/systemctl restart chat2api-xvfb-${instance}.service, ${proxy_helper}, ${upgrade_helper}, ${initialize_helper}, ${diagnostics_helper}
SUDO
    chmod 440 "$sudoers_file"
    visudo -cf "$sudoers_file" >/dev/null
  done
}

restart_same_host_slots() {
  local unit
  local -a chrome_units=() agent_units=() restarted_chrome_units=()
  mapfile -t chrome_units < <(
    systemctl list-unit-files --type=service --no-legend 'chat2api-chrome-slot*.service' 2>/dev/null \
      | awk '{print $1}' | sort -u
  )
  mapfile -t agent_units < <(
    systemctl list-unit-files --type=service --no-legend 'chat2api-worker-agent-slot*.service' 2>/dev/null \
      | awk '{print $1}' | sort -u
  )

  # Chrome must reload the new unpacked extension source; Agent must reload the
  # new shared Python runtime. Xray/Xvfb keep their slot-local state and do not
  # need a disruptive restart for a normal bundle update.
  for unit in "${chrome_units[@]}"; do
    [[ -n "$unit" ]] || continue
    if systemctl restart "$unit" >/dev/null 2>&1; then
      restarted_chrome_units+=("$unit")
    else
      log "warning: failed to restart same-host Chrome unit $unit"
    fi
  done
  for unit in "${agent_units[@]}"; do
    [[ -n "$unit" ]] || continue
    if ! systemctl restart "$unit" >/dev/null 2>&1; then
      log "warning: failed to restart same-host Agent unit $unit"
    fi
  done

  # This is the already drained physical upgrade, not a generic periodic
  # restart. Only a proven failure of an exact secondary extension can cause
  # one reversible recovery. Bound the total readiness work across all slots.
  local recovery_helper="/opt/chat2api-worker/scripts/linux_worker_slot_service_worker_recovery.py"
  local recovery_deadline=$((SECONDS + 90)) remaining
  if [[ -f "$recovery_helper" ]]; then
    for unit in "${restarted_chrome_units[@]}"; do
      remaining=$((recovery_deadline - SECONDS))
      if (( remaining <= 0 )); then
        log "warning: slot extension recovery budget exhausted; remaining readiness unverified"
        break
      fi
      if ! python3 "$recovery_helper" --unit "$unit" --budget-seconds "$remaining"; then
        log "warning: slot extension runtime readiness unverified for $unit; no profile reset"
      fi
    done
  fi
}

run_upgrade() {
  exec 9>"$LOCK_FILE"
  if ! flock -n 9; then
    report running queued 1 "已有同机 Worker 更新任务正在执行"
    return 0
  fi

  # The request arrives through the Agent. Give it time to return command.result
  # before bootstrap restarts the primary chat2api-worker-agent.service.
  sleep 2
  local bootstrap rc
  install -d -m 0755 "$STATE_DIR"
  : >"$LOG_FILE" || {
    rc=$?
    report failed starting 2 "无法初始化 Worker 更新日志，未开始下载安装器"
    return "$rc"
  }
  report running starting 2 "正在准备在线更新 Worker"

  bootstrap="$(mktemp)" || {
    rc=$?
    report failed starting 2 "无法创建临时安装器文件，未开始下载"
    return "$rc"
  }
  trap 'rm -f "$bootstrap"' EXIT
  report running download 4 "从中心服务器下载最新 Worker 安装器"
  if ! curl -fSL --retry 3 --retry-delay 1 --retry-all-errors --connect-timeout 8 --max-time 60 \
      -o "$bootstrap" "${SERVER_URL}/bootstrap/linux-worker.sh"; then
    report failed download 4 "下载最新 Worker 安装器失败"
    return 1
  fi
  chmod 700 "$bootstrap"

  set +e
  stdbuf -oL -eL bash "$bootstrap" --server "$SERVER_URL" --upgrade 2>&1 \
    | while IFS= read -r line; do
        printf '%s\n' "$line" | tee -a "$LOG_FILE"
        stage=""
        if [[ "$line" =~ ^\[([^]]+)\][[:space:]](.*)$ ]]; then
          stage="${BASH_REMATCH[1]}"
          message="${BASH_REMATCH[2]}"
          percent="$(stage_percent "$stage")"
          report running "$stage" "$percent" "$message"
        else
          now="$(date +%s)"
          last="$(cat "${STATE_DIR}/upgrade-last-report.epoch" 2>/dev/null || echo 0)"
          if (( now - last >= 2 )); then
            printf '%s\n' "$now" >"${STATE_DIR}/upgrade-last-report.epoch"
            current_stage="$(jq -r '.stage // "running"' "$STATE_FILE" 2>/dev/null || echo running)"
            current_percent="$(jq -r '.percent // 5' "$STATE_FILE" 2>/dev/null || echo 5)"
            report running "$current_stage" "$current_percent" "$line"
          fi
        fi
      done
  rc=${PIPESTATUS[0]}
  set -e

  rm -f "${STATE_DIR}/upgrade-last-report.epoch"
  if [[ "$rc" -ne 0 ]]; then
    tail_line="$(tail -n 1 "$LOG_FILE" 2>/dev/null || true)"
    report failed failed 100 "Worker 更新失败（exit=${rc}）${tail_line:+：$tail_line}"
    return "$rc"
  fi

  report running shared-slots 98 "共享 Worker 运行时已更新，正在修复并重启同机隔离 Slot"
  repair_same_host_slot_privileged_helpers
  restart_same_host_slots
  report succeeded complete 100 "Worker 及同机隔离 Slot 已更新到中心服务器当前版本"
  log "online upgrade completed successfully"
  trap - EXIT
  rm -f "$bootstrap"
  return 0
}

if [[ "$EUID" -ne 0 ]]; then
  echo '{"ok":false,"error":"root_required"}'
  exit 1
fi

if ! load_identity; then
  echo '{"ok":false,"error":"worker_identity_invalid"}'
  exit 1
fi

case "$MODE" in
  --schedule)
    unit="chat2api-worker-upgrade-$(date +%s)-$$"
    if systemctl list-units --all --no-legend 'chat2api-worker-upgrade-*' 2>/dev/null | grep -q ' running '; then
      printf '{"ok":true,"scheduled":true,"already_running":true,"unit":"existing"}\n'
      exit 0
    fi
    systemd-run --quiet --collect --no-block --unit="$unit" "$0" --run
    printf '{"ok":true,"scheduled":true,"unit":"%s"}\n' "$unit"
    ;;
  --run)
    run_upgrade
    ;;
  *)
    echo '{"ok":false,"error":"unsupported_mode"}'
    exit 2
    ;;
esac
