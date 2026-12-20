#!/usr/bin/env bash
set -euo pipefail

ACTION="${1:-}"
SLOT="${2:-}"
JOB_ID="${3:-}"
SERVER_URL="${4:-}"
DEVICE_ID="${5:-}"
COMPLETION_TOKEN="${6:-}"
ENV_FILE="/etc/default/chat2api-worker-controller"
[[ -r "$ENV_FILE" ]] || { echo "controller environment missing" >&2; exit 1; }
# shellcheck disable=SC1090
. "$ENV_FILE"

[[ "$SLOT" =~ ^[0-9]+$ ]] || { echo "invalid slot" >&2; exit 2; }
(( SLOT >= 1 && SLOT <= 32 )) || { echo "slot out of range" >&2; exit 2; }
[[ "${WORKER_DIR:-}" == "/opt/chat2api-worker" ]] || { echo "invalid worker dir" >&2; exit 2; }
[[ "${WORKER_USER:-}" == "chat2api" ]] || { echo "invalid worker user" >&2; exit 2; }
[[ "${PROXY_PORT:-}" == "10808" ]] || { echo "invalid shared proxy port" >&2; exit 2; }

if (( SLOT == 1 )); then
  PROFILE_DIR="/home/chat2api/.config/chat2api-chrome-worker-01"
  DISPLAY_NUM=99
  CDP_PORT=9222
  XVFB_UNIT="chat2api-xvfb.service"
  CHROME_UNIT="chat2api-chrome.service"
else
  PROFILE_DIR="/home/chat2api/.config/chat2api-chrome-worker-$(printf '%02d' "$SLOT")"
  DISPLAY_NUM=$((98 + SLOT))
  CDP_PORT=$((9221 + SLOT))
  XVFB_UNIT="chat2api-xvfb-slot${SLOT}.service"
  CHROME_UNIT="chat2api-chrome-slot${SLOT}.service"
fi

slot_lock() {
  command -v flock >/dev/null 2>&1 || { echo "flock is required for safe Worker Slot lifecycle operations" >&2; exit 8; }
  install -d -m 755 /run/lock
  exec 9>"/run/lock/chat2api-worker-slot-${SLOT}.lock"
  flock -x 9
}

provision() {
  slot_lock
  (( SLOT >= 2 )) || { echo "slot 1 is provisioned by bootstrap" >&2; exit 2; }
  [[ -x /home/chat2api/.cache/chat2api-chrome-for-testing/chrome ]] || { echo "Chrome for Testing is not ready" >&2; exit 1; }
  [[ -f "$WORKER_DIR/scripts/linux_worker_slot_chrome_launcher.sh" ]] || { echo "slot Chrome launcher missing" >&2; exit 1; }
  if ss -ltnH "sport = :${CDP_PORT}" 2>/dev/null | grep -q . && ! systemctl is-active --quiet "$CHROME_UNIT"; then
    echo "CDP port ${CDP_PORT} already in use" >&2
    exit 1
  fi
  install -d -o chat2api -g chat2api -m 700 "$PROFILE_DIR"

  cat >"/etc/systemd/system/${XVFB_UNIT}" <<UNIT
[Service]
MemoryAccounting=true
User=chat2api
ExecStart=/usr/bin/Xvfb :${DISPLAY_NUM} -screen 0 1920x1080x24 -nolisten tcp -ac
Restart=always
[Install]
WantedBy=multi-user.target
UNIT

  cat >"/etc/systemd/system/${CHROME_UNIT}" <<UNIT
[Unit]
Requires=chat2api-xray.service ${XVFB_UNIT}
After=chat2api-xray.service ${XVFB_UNIT}
[Service]
MemoryAccounting=true
User=chat2api
Environment=HOME=/home/chat2api
Environment=DISPLAY=:${DISPLAY_NUM}
Environment=XDG_CONFIG_HOME=/home/chat2api/.config
Environment=XDG_CACHE_HOME=/home/chat2api/.cache
Environment=CHAT2API_CHROME_HOME=/home/chat2api
Environment=CHAT2API_CHROME_PROFILE=${PROFILE_DIR}
Environment=CHAT2API_EXTENSION_DIR=${WORKER_DIR}/chrome_extension
Environment=CHAT2API_PROXY_PORT=${PROXY_PORT}
Environment=CHAT2API_CDP_PORT=${CDP_PORT}
Environment=CHAT2API_SERVER_URL=${CHAT2API_SERVER_URL}
ExecStart=/bin/bash ${WORKER_DIR}/scripts/linux_worker_slot_chrome_launcher.sh
Restart=always
RestartSec=3
[Install]
WantedBy=multi-user.target
UNIT

  systemctl daemon-reload
  systemctl enable "$XVFB_UNIT" "$CHROME_UNIT" >/dev/null
  systemctl restart "$XVFB_UNIT"
  systemctl restart "$CHROME_UNIT"
  for _ in $(seq 1 60); do
    if systemctl is-active --quiet "$XVFB_UNIT" \
      && systemctl is-active --quiet "$CHROME_UNIT" \
      && ps -u chat2api -o args= | grep -F -- "--user-data-dir=${PROFILE_DIR}" | grep -E '[Cc]hrome' >/dev/null 2>&1; then
      printf '{"ok":true,"slot":%s,"profile":"%s","cdp_port":%s}\n' "$SLOT" "$PROFILE_DIR" "$CDP_PORT"
      return 0
    fi
    sleep 1
  done
  echo "Worker Chrome profile did not become ready" >&2
  return 1
}

initialize() {
  slot_lock
  install -d -o chat2api -g chat2api -m 700 "$PROFILE_DIR"
  rm -rf "$PROFILE_DIR/Default/Service Worker" 2>/dev/null || true
  systemctl restart "$XVFB_UNIT"
  systemctl restart "$CHROME_UNIT"
  printf '{"ok":true,"slot":%s}\n' "$SLOT"
}

restart_chrome() {
  slot_lock
  systemctl restart "$CHROME_UNIT"
  printf '{"ok":true,"slot":%s}\n' "$SLOT"
}

restart_xvfb() {
  slot_lock
  systemctl restart "$XVFB_UNIT"
  printf '{"ok":true,"slot":%s}\n' "$SLOT"
}

diagnostics() {
  echo "=== chat2api device Worker diagnostics ==="
  echo "slot=${SLOT}"
  echo "profile=${PROFILE_DIR}"
  echo "display=:${DISPLAY_NUM}"
  echo "cdp_port=${CDP_PORT}"
  echo "shared_proxy_port=${PROXY_PORT}"
  echo "chrome_unit=${CHROME_UNIT}"
  echo "xvfb_unit=${XVFB_UNIT}"
  echo
  echo "=== service state ==="
  systemctl is-active chat2api-worker-agent.service || true
  systemctl is-active chat2api-xray.service || true
  systemctl is-active "$XVFB_UNIT" || true
  systemctl is-active "$CHROME_UNIT" || true
  echo
  echo "=== target unit logs ==="
  journalctl -u "$XVFB_UNIT" -u "$CHROME_UNIT" -n 120 --no-pager 2>&1 || true
  echo
  echo "=== controller logs ==="
  journalctl -u chat2api-worker-agent.service -n 120 --no-pager 2>&1 || true
  echo
  echo "=== Chrome target ==="
  curl -fsS --connect-timeout 2 --max-time 4 "http://127.0.0.1:${CDP_PORT}/json/version" 2>&1 || true
  echo
  echo "=== profile process ==="
  ps -u chat2api -o pid=,etimes=,args= | grep -F -- "--user-data-dir=${PROFILE_DIR}" | tail -20 || true
}

cleanup_device() {
  (( SLOT == 1 )) || { echo "device cleanup is controller-only" >&2; exit 2; }
  local before after freed cleaned=() skipped=()
  before="$(df -PB1 / | awk 'NR==2 {print $4}')"
  [[ "$before" =~ ^[0-9]+$ ]] || { echo "cannot read root filesystem free space" >&2; exit 1; }

  # APT package download cache is reproducible and contains no installed packages.
  if command -v apt-get >/dev/null 2>&1; then
    if timeout 90 apt-get clean >/dev/null 2>&1; then cleaned+=("apt_download_cache"); else skipped+=("apt_download_cache"); fi
  else
    skipped+=("apt_not_installed")
  fi

  # Vacuum only journal entries older than 14 days. Never truncate active logs.
  if command -v journalctl >/dev/null 2>&1; then
    if timeout 60 journalctl --vacuum-time=14d >/dev/null 2>&1; then cleaned+=("systemd_journal_older_than_14d"); else skipped+=("systemd_journal"); fi
  else
    skipped+=("journalctl_not_installed")
  fi

  after="$(df -PB1 / | awk 'NR==2 {print $4}')"
  [[ "$after" =~ ^[0-9]+$ ]] || { echo "cannot verify root filesystem free space" >&2; exit 1; }
  freed=$(( after > before ? after - before : 0 ))
  printf '{"ok":true,"freed_bytes":%s,"cleaned":[' "$freed"
  local first=1 item
  for item in "${cleaned[@]}"; do
    (( first )) || printf ','
    printf '"%s"' "$item"
    first=0
  done
  printf '],"skipped":['
  first=1
  for item in "${skipped[@]}"; do
    (( first )) || printf ','
    printf '"%s"' "$item"
    first=0
  done
  printf '],"protected":["worker_profiles","chatgpt_sessions","proxy_config","xray_runtime","worker_processes","agent_controller"]}\n'
}

remove_worker() {
  slot_lock
  (( SLOT >= 2 )) || { echo "refusing to remove primary Worker slot" >&2; exit 2; }
  local expected_profile="/home/chat2api/.config/chat2api-chrome-worker-$(printf '%02d' "$SLOT")"
  local expected_chrome="chat2api-chrome-slot${SLOT}.service"
  local expected_xvfb="chat2api-xvfb-slot${SLOT}.service"
  local chrome_unit="/etc/systemd/system/${expected_chrome}"
  local xvfb_unit="/etc/systemd/system/${expected_xvfb}"
  local pids

  [[ "$PROFILE_DIR" == "$expected_profile" ]] || { echo "profile path identity mismatch" >&2; exit 3; }
  [[ "$CHROME_UNIT" == "$expected_chrome" && "$XVFB_UNIT" == "$expected_xvfb" ]] || {
    echo "systemd unit identity mismatch" >&2; exit 3;
  }
  [[ "$PROFILE_DIR" != "/" && "$PROFILE_DIR" != "/home/chat2api" ]] || {
    echo "refusing unsafe profile path" >&2; exit 3;
  }
  [[ ! -L "$PROFILE_DIR" ]] || { echo "refusing symlinked Chrome profile" >&2; exit 3; }

  # Stop only this logical Worker's dedicated services. Shared Xray and the
  # primary Agent are deliberately outside this removal path.
  if ! timeout 30 systemctl disable --now "$CHROME_UNIT" >/dev/null 2>&1; then
    if systemctl is-active --quiet "$CHROME_UNIT"; then
      echo "child Chrome unit did not stop" >&2
      exit 4
    fi
  fi
  if ! timeout 30 systemctl disable --now "$XVFB_UNIT" >/dev/null 2>&1; then
    if systemctl is-active --quiet "$XVFB_UNIT"; then
      echo "child Xvfb unit did not stop" >&2
      exit 4
    fi
  fi
  if systemctl is-active --quiet "$CHROME_UNIT" || systemctl is-active --quiet "$XVFB_UNIT"; then
    echo "child Worker unit remains active after stop request" >&2
    exit 4
  fi

  # Do not delete profile data while a Chrome process or CDP listener remains.
  pids="$(ps -u chat2api -o pid=,args= | awk -v marker="--user-data-dir=$PROFILE_DIR" 'index($0, marker) {print $1}')"
  [[ -z "$pids" ]] || { echo "Chrome still owns child profile; refusing deletion" >&2; exit 5; }
  if ss -ltnH "sport = :${CDP_PORT}" 2>/dev/null | grep -q .; then
    echo "child CDP port remains in use; refusing profile deletion" >&2
    exit 5
  fi

  rm -f -- "$chrome_unit" "$xvfb_unit"
  systemctl daemon-reload
  if [[ -e "$PROFILE_DIR" ]]; then
    [[ -d "$PROFILE_DIR" && ! -L "$PROFILE_DIR" ]] || { echo "profile is not a real directory" >&2; exit 6; }
    rm -rf --one-file-system -- "$PROFILE_DIR"
  fi
  [[ ! -e "$PROFILE_DIR" && ! -e "$chrome_unit" && ! -e "$xvfb_unit" ]] || {
    echo "child Worker files remain after removal" >&2; exit 7;
  }
  printf '{"ok":true,"slot":%s,"removed":["chrome_unit","xvfb_unit","chrome_profile"],"protected":["primary_worker","agent_controller","shared_xray","other_worker_profiles","device_pairing_store"]}\n' "$SLOT"
}

uninstall_device() {
  (( SLOT == 1 )) || { echo "device uninstall is controller-only" >&2; exit 2; }
  local server_url="$SERVER_URL" device_id="$DEVICE_ID" completion_token="$COMPLETION_TOKEN"
  [[ "$server_url" =~ ^https://[A-Za-z0-9.-]+(:[0-9]+)?$ ]] || { echo "invalid uninstall callback URL" >&2; exit 2; }
  [[ "$device_id" =~ ^[A-Za-z0-9_-]{1,128}$ ]] || { echo "invalid uninstall device identity" >&2; exit 2; }
  [[ "$completion_token" =~ ^[A-Za-z0-9_-]{32,}$ ]] || { echo "invalid uninstall completion token" >&2; exit 2; }
  local receipt_dir="/var/lib/chat2api-device-uninstall"
  local receipt_file="$receipt_dir/receipt.json"
  local script="/usr/local/sbin/chat2api-device-uninstall"
  local service="/etc/systemd/system/chat2api-device-uninstall.service"
  local timer="/etc/systemd/system/chat2api-device-uninstall.timer"
  [[ ! -e "$receipt_file" && ! -e "$script" ]] || { echo "device uninstall is already scheduled or awaiting receipt" >&2; exit 3; }

  # Persist and fsync the callback identity before scheduling any destructive work.
  install -d -o root -g root -m 700 "$receipt_dir"
  if ! python3 - "$receipt_file" "$server_url" "$device_id" "$completion_token" <<'PY'
import json, os, sys
path, server, device, token = sys.argv[1:]
tmp = path + ".tmp"
fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w", encoding="utf-8") as stream:
    json.dump({"server_url": server, "device_id": device, "completion_token": token}, stream)
    stream.flush()
    os.fsync(stream.fileno())
os.replace(tmp, path)
dir_fd = os.open(os.path.dirname(path), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
try:
    os.fsync(dir_fd)
finally:
    os.close(dir_fd)
PY
  then
    rm -f -- "$receipt_file" "$receipt_file.tmp"
    rmdir "$receipt_dir" 2>/dev/null || true
    echo "could not persist device uninstall receipt" >&2
    exit 4
  fi

  cat >"$script" <<'UNINSTALL'
#!/usr/bin/env bash
set -euo pipefail

receipt_dir="/var/lib/chat2api-device-uninstall"
receipt_file="$receipt_dir/receipt.json"
[[ -s "$receipt_file" ]] || { echo "uninstall receipt absent; nothing to resume"; exit 0; }
mapfile -t uninstall_values < <(python3 - "$receipt_file" <<'PY'
import json, sys
with open(sys.argv[1], encoding="utf-8") as stream:
    data = json.load(stream)
for key in ("server_url", "device_id", "completion_token"):
    value = data.get(key)
    if not isinstance(value, str) or not value:
        raise SystemExit("invalid uninstall receipt")
    print(value)
PY
)
[[ "${#uninstall_values[@]}" -eq 3 ]] || { echo "invalid uninstall receipt fields" >&2; exit 7; }
CHAT2API_UNINSTALL_SERVER_URL="${uninstall_values[0]}"
CHAT2API_UNINSTALL_DEVICE_ID="${uninstall_values[1]}"
CHAT2API_UNINSTALL_TOKEN="${uninstall_values[2]}"
[[ "$CHAT2API_UNINSTALL_SERVER_URL" =~ ^https://[A-Za-z0-9.-]+(:[0-9]+)?$ ]] || { echo "invalid receipt server URL" >&2; exit 7; }
[[ "$CHAT2API_UNINSTALL_DEVICE_ID" =~ ^[A-Za-z0-9_-]{1,128}$ ]] || { echo "invalid receipt device identity" >&2; exit 7; }
[[ "$CHAT2API_UNINSTALL_TOKEN" =~ ^[A-Za-z0-9_-]{32,}$ ]] || { echo "invalid receipt completion token" >&2; exit 7; }

# Acquire every Slot lock so a previous Agent/helper process cannot recreate a Profile.
install -d -m 755 /run/lock
lock_fds=()
for slot in $(seq 1 32); do
  exec {lock_fd}>"/run/lock/chat2api-worker-slot-${slot}.lock"
  flock -x "$lock_fd"
  lock_fds+=("$lock_fd")
  unset lock_fd
done

units=(
  chat2api-worker-watchdog.timer chat2api-worker-watchdog.service
  chat2api-extension-autoreload.timer chat2api-extension-autoreload.service
  chat2api-chrome.service chat2api-xvfb.service chat2api-xray.service
  chat2api-worker-agent.service
)
for slot in $(seq 2 32); do
  units+=(
    "chat2api-chrome-slot${slot}.service"
    "chat2api-xvfb-slot${slot}.service"
  )
done
for unit in "${units[@]}"; do
  systemctl disable --now "$unit" >/dev/null 2>&1 || true
done

if pgrep -u chat2api -af 'chat2api-worker|chat2api-chrome|chat2api-device-controller|chrome.*chat2api-chrome-worker|xray.*chat2api-worker' >/dev/null 2>&1; then
  echo "chat2api Worker processes remain after service shutdown; unit definitions and data are preserved for recovery" >&2
  exit 5
fi

for unit in "${units[@]}"; do
  rm -f -- "/etc/systemd/system/$unit"
done
systemctl daemon-reload

rm -rf --one-file-system -- \
  /opt/chat2api-worker \
  /opt/chat2api-worker-venv \
  /etc/chat2api-worker \
  /var/lib/chat2api-worker \
  /etc/chat2api-worker-slot* \
  /var/lib/chat2api-worker-slot* \
  /opt/chat2api-worker-venv-slot* \
  /home/chat2api/.config/chat2api-chrome-worker-*
rm -rf --one-file-system -- /home/chat2api/.cache/chat2api-chrome-for-testing
rm -f -- \
  /etc/default/chat2api-worker-controller \
  /etc/default/chat2api-worker-watchdog \
  /etc/sudoers.d/chat2api-worker \
  /usr/local/sbin/chat2api-linux-worker-watchdog \
  /usr/local/sbin/chat2api-linux-extension-autoreload \
  /usr/local/sbin/chat2api-worker-proxy-apply \
  /usr/local/sbin/chat2api-worker-initialize \
  /usr/local/sbin/chat2api-worker-diagnostics \
  /usr/local/sbin/chat2api-device-controller \
  /etc/systemd/journald.conf.d/chat2api-worker.conf
systemctl daemon-reload
systemctl reset-failed >/dev/null 2>&1 || true

for path in /opt/chat2api-worker /opt/chat2api-worker-venv /etc/chat2api-worker /var/lib/chat2api-worker /usr/local/sbin/chat2api-device-controller; do
  [[ ! -e "$path" ]] || { echo "Worker uninstall left files: $path" >&2; exit 6; }
done

payload="$(python3 - "$CHAT2API_UNINSTALL_DEVICE_ID" "$CHAT2API_UNINSTALL_TOKEN" <<'PY'
import json, sys
print(json.dumps({"device_id": sys.argv[1], "completion_token": sys.argv[2]}))
PY
)"
# Keep this persistent service alive across temporary network outages and reboots.
while true; do
  if curl -fsS --connect-timeout 8 --max-time 20 --retry 5 --retry-all-errors --retry-delay 5 \
    -H 'Content-Type: application/json' --data-binary "$payload" \
    "$CHAT2API_UNINSTALL_SERVER_URL/api/workers/device-uninstall/complete" >/dev/null; then
    break
  fi
  echo "host uninstall completed; control-plane receipt pending, retrying in 60s; protected receipt: $receipt_file" >&2
  sleep 60
done

# Server acknowledgement is idempotent. Only now retire the persistent recovery units.
systemctl disable --now chat2api-device-uninstall.timer >/dev/null 2>&1 || true
systemctl disable chat2api-device-uninstall.service >/dev/null 2>&1 || true
rm -f -- /etc/systemd/system/chat2api-device-uninstall.timer /etc/systemd/system/chat2api-device-uninstall.service
systemctl daemon-reload
rm -f -- "$receipt_file" "$receipt_file.tmp"
rmdir "$receipt_dir" 2>/dev/null || true
printf '{"ok":true,"completed":true,"removed":["worker_services","slot_services","worker_bundle","python_venv","worker_identity","worker_registry","chrome_profiles","chrome_for_testing","worker_sudoers","worker_helpers","worker_journald_config"],"preserved":["system_packages","google_chrome_package","shared_xray_binary","chat2api_os_account","unrelated_host_data"]}\n'
rm -f -- /usr/local/sbin/chat2api-device-uninstall
UNINSTALL
  chmod 700 "$script"

  cat >"$service" <<'UNIT'
[Unit]
Description=chat2api Linux device uninstall and receipt recovery
After=network-online.target
Wants=network-online.target
ConditionPathExists=/var/lib/chat2api-device-uninstall/receipt.json
StartLimitIntervalSec=0

[Service]
Type=simple
ExecStartPre=/bin/sleep 15
ExecStart=/usr/local/sbin/chat2api-device-uninstall
Restart=on-failure
RestartSec=60

[Install]
WantedBy=multi-user.target
UNIT

  cat >"$timer" <<'TIMER'
[Unit]
Description=Delayed chat2api Linux device uninstall

[Timer]
OnActiveSec=1s
Unit=chat2api-device-uninstall.service

[Install]
WantedBy=timers.target
TIMER

  chmod 644 "$service" "$timer"
  systemctl daemon-reload
  if ! systemctl enable chat2api-device-uninstall.service >/dev/null 2>&1; then
    systemctl disable chat2api-device-uninstall.service >/dev/null 2>&1 || true
    rm -f -- "$script" "$service" "$timer" "$receipt_file" "$receipt_file.tmp"
    rmdir "$receipt_dir" 2>/dev/null || true
    systemctl daemon-reload
    echo "could not enable persistent device uninstall service" >&2
    exit 4
  fi
  if ! systemctl enable --now chat2api-device-uninstall.timer >/dev/null 2>&1; then
    systemctl disable --now chat2api-device-uninstall.timer >/dev/null 2>&1 || true
    systemctl disable chat2api-device-uninstall.service >/dev/null 2>&1 || true
    rm -f -- "$script" "$service" "$timer" "$receipt_file" "$receipt_file.tmp"
    rmdir "$receipt_dir" 2>/dev/null || true
    systemctl daemon-reload
    echo "could not enable persistent device uninstall timer" >&2
    exit 4
  fi
  printf '{"ok":true,"scheduled":true,"delay_seconds":15,"persistent":true,"scope":"chat2api_worker_installation_only"}\n'
}

resource_diagnostic_paths() {
  [[ "$JOB_ID" =~ ^[a-f0-9]{32}$ ]] || { echo "invalid resource diagnostic job id" >&2; exit 2; }
  install -d -o root -g root -m 700 /run/chat2api-resource-diagnostics
  RESOURCE_PID_FILE="/run/chat2api-resource-diagnostics/${SLOT}-${JOB_ID}.pid"
  RESOURCE_CANCEL_FILE="/run/chat2api-resource-diagnostics/${SLOT}-${JOB_ID}.cancel"
}

resource_diagnostics() {
  resource_diagnostic_paths
  TOOL="/var/lib/chat2api-worker/controller/worker_resource_diagnostic.py"
  [[ -r "$TOOL" ]] || { echo "resource diagnostic tool not installed" >&2; exit 3; }
  if [[ -e "$RESOURCE_CANCEL_FILE" ]]; then
    rm -f "$RESOURCE_CANCEL_FILE"
    printf '{"ok":false,"error":"resource_diagnostic_cancelled"}\n'
    return 130
  fi
  /usr/bin/setsid /usr/bin/python3 "$TOOL" --collect --slot "$SLOT" --job-id "$JOB_ID" &
  COLLECTOR_PID=$!
  printf '%s\n' "$COLLECTOR_PID" > "$RESOURCE_PID_FILE"
  chmod 600 "$RESOURCE_PID_FILE"
  if [[ -e "$RESOURCE_CANCEL_FILE" ]]; then
    kill -TERM -- "-$COLLECTOR_PID" 2>/dev/null || true
  fi
  if wait "$COLLECTOR_PID"; then
    COLLECTOR_RC=0
  else
    COLLECTOR_RC=$?
  fi
  rm -f "$RESOURCE_PID_FILE"
  if [[ -e "$RESOURCE_CANCEL_FILE" ]]; then
    rm -f "$RESOURCE_CANCEL_FILE"
    printf '{"ok":false,"error":"resource_diagnostic_cancelled"}\n'
    return 130
  fi
  return "$COLLECTOR_RC"
}

resource_diagnostics_cancel() {
  resource_diagnostic_paths
  touch "$RESOURCE_CANCEL_FILE"
  chmod 600 "$RESOURCE_CANCEL_FILE"
  COLLECTOR_PID=""
  for _ in $(seq 1 20); do
    if [[ -r "$RESOURCE_PID_FILE" ]]; then
      COLLECTOR_PID="$(cat "$RESOURCE_PID_FILE" 2>/dev/null || true)"
      break
    fi
    sleep 0.1
  done
  if [[ ! "$COLLECTOR_PID" =~ ^[0-9]+$ ]]; then
    rm -f "$RESOURCE_CANCEL_FILE"
    printf '{"ok":true,"cancel_requested":false,"already_finished":true}\n'
    return 0
  fi
  if [[ ! -r "/proc/${COLLECTOR_PID}/cmdline" ]]; then
    rm -f "$RESOURCE_PID_FILE" "$RESOURCE_CANCEL_FILE"
    printf '{"ok":true,"cancel_requested":false,"already_finished":true}\n'
    return 0
  fi
  CMDLINE="$(tr '\0' ' ' < "/proc/${COLLECTOR_PID}/cmdline" 2>/dev/null || true)"
  PGID="$(ps -o pgid= -p "$COLLECTOR_PID" 2>/dev/null | tr -d '[:space:]' || true)"
  SESSION="$(ps -o sid= -p "$COLLECTOR_PID" 2>/dev/null | tr -d '[:space:]' || true)"
  if [[ "$PGID" != "$COLLECTOR_PID" || "$SESSION" != "$COLLECTOR_PID" ||
        "$CMDLINE" != *"linux_worker_resource_diagnostic.py"* ||
        "$CMDLINE" != *"--job-id $JOB_ID"* || "$CMDLINE" != *"--slot $SLOT"* ]]; then
    rm -f "$RESOURCE_PID_FILE" "$RESOURCE_CANCEL_FILE"
    printf '{"ok":true,"cancel_requested":false,"already_finished":true}\n'
    return 0
  fi
  kill -TERM -- "-$COLLECTOR_PID" 2>/dev/null || true
  for _ in $(seq 1 50); do
    STATE="$(ps -o stat= -p "$COLLECTOR_PID" 2>/dev/null | tr -d '[:space:]' || true)"
    [[ -z "$STATE" || "$STATE" == Z* ]] && break
    sleep 0.1
  done
  STATE="$(ps -o stat= -p "$COLLECTOR_PID" 2>/dev/null | tr -d '[:space:]' || true)"
  if [[ -n "$STATE" && "$STATE" != Z* ]]; then
    CMDLINE="$(tr '\0' ' ' < "/proc/${COLLECTOR_PID}/cmdline" 2>/dev/null || true)"
    PGID="$(ps -o pgid= -p "$COLLECTOR_PID" 2>/dev/null | tr -d '[:space:]' || true)"
    if [[ "$PGID" == "$COLLECTOR_PID" && "$CMDLINE" == *"linux_worker_resource_diagnostic.py"* &&
          "$CMDLINE" == *"--job-id $JOB_ID"* && "$CMDLINE" == *"--slot $SLOT"* ]]; then
      kill -KILL -- "-$COLLECTOR_PID" 2>/dev/null || true
    fi
  fi
  printf '{"ok":true,"cancel_requested":true}\n'
}

case "$ACTION" in
  remove-worker) remove_worker ;;
  uninstall-device) uninstall_device ;;
  cleanup-device) cleanup_device ;;
  provision) provision ;;
  initialize) initialize ;;
  restart-chrome) restart_chrome ;;
  restart-xvfb) restart_xvfb ;;
  diagnostics) diagnostics ;;
  resource-diagnostics) resource_diagnostics ;;
  resource-diagnostics-cancel) resource_diagnostics_cancel ;;
  *) echo "unsupported controller action" >&2; exit 2 ;;
esac
