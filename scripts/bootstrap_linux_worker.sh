#!/usr/bin/env bash
set -euo pipefail

STAGE="arguments"
SERVER="https://chat2api.mv3.cn"
ENROLL_CODE=""
PAIRING_CODE=""
EXTENSION_NAME="Linux Worker"
UPGRADE_ONLY=0
WORKER_DIR="/opt/chat2api-worker"
PROFILE_DIR="/home/chat2api/.config/chat2api-chrome-worker-01"
PIP_INDEX_URL="${CHAT2API_PIP_INDEX_URL:-https://pypi.tuna.tsinghua.edu.cn/simple}"
INSTALL_SUCCESS=0
LAST_MESSAGE="安装过程异常退出"
REGISTRATION_MODE="existing"

while (($#)); do
  case "$1" in
    --server) SERVER="${2%/}"; shift 2;;
    --enroll-code) ENROLL_CODE="$2"; shift 2;;
    --pairing-code) PAIRING_CODE="$2"; shift 2;;
    --device-name) EXTENSION_NAME="$2"; shift 2;;
    --upgrade) UPGRADE_ONLY=1; shift;;
    --repo-url) echo "[INFO] --repo-url 已弃用；Worker 代码现在从中心服务器 Bundle 获取" >&2; shift 2;;
    *) echo "Unknown argument: $1" >&2; exit 2;;
  esac
done

[[ $EUID -eq 0 ]] || { echo "Run with sudo/root" >&2; exit 1; }
# Never install over an unfinished, boot-resumable host removal.
if [[ -e /var/lib/chat2api-device-uninstall/receipt.json ]]; then
  echo "Device uninstall pending; wait for the host completion receipt before installing" >&2
  exit 3
fi
if [[ $UPGRADE_ONLY -ne 1 && -z "$ENROLL_CODE" ]]; then
  echo "--enroll-code is required for a new Worker; use --upgrade only on an already enrolled Worker" >&2
  exit 2
fi
[[ "$SERVER" == https://* || "${CHAT2API_ALLOW_INSECURE_HTTP:-0}" == 1 ]] || { echo "Server must use HTTPS" >&2; exit 2; }

report_progress() {
  local state="$1" stage="$2" message="$3"
  [[ -n "$ENROLL_CODE" ]] || return 0
  command -v python3 >/dev/null 2>&1 || return 0
  {
    printf '%s\n' "$ENROLL_CODE" "$state" "$stage" "$message" "$(hostname 2>/dev/null || true)" "$(uname -m 2>/dev/null || true)"
    if [[ -r /etc/os-release ]]; then . /etc/os-release; printf '%s\n' "${PRETTY_NAME:-}"; else printf '\n'; fi
  } | python3 -c 'import json,sys; v=[x.rstrip("\n") for x in sys.stdin.readlines()]; print(json.dumps({"enroll_code":v[0],"state":v[1],"stage":v[2],"message":v[3],"hostname":v[4],"arch":v[5],"os_version":v[6]}))' \
    | curl -fsS --connect-timeout 8 --max-time 15 -H 'Content-Type: application/json' --data-binary @- "$SERVER/api/workers/install-progress" >/dev/null 2>&1 || true
}

set_stage() {
  STAGE="$1"; LAST_MESSAGE="$2"
  echo "[${STAGE}] ${LAST_MESSAGE}"
  report_progress "installing" "$STAGE" "$LAST_MESSAGE"
}

on_exit() {
  local rc=$?
  if [[ $rc -ne 0 && $INSTALL_SUCCESS -ne 1 ]]; then
    report_progress "failed" "$STAGE" "${LAST_MESSAGE}（exit=${rc}）"
    echo "[ERROR] stage=${STAGE} exit=${rc}" >&2
    echo "Diagnose: journalctl -u chat2api-worker-agent -u chat2api-chrome -u chat2api-xray -n 100 --no-pager" >&2
  fi
}
trap on_exit EXIT

set_stage "system-check" "检查 Ubuntu、架构、systemd、磁盘和中心服务器"
. /etc/os-release
[[ "$ID" == ubuntu && ("$VERSION_ID" == 22.04 || "$VERSION_ID" == 24.04) ]] || { LAST_MESSAGE="仅支持 Ubuntu 22.04/24.04"; exit 1; }
[[ "$(uname -m)" == x86_64 ]] || { LAST_MESSAGE="当前仅支持 x86_64"; exit 1; }
[[ -d /run/systemd/system ]] || { LAST_MESSAGE="systemd 不可用"; exit 1; }
(( $(df -Pk / | awk 'NR==2{print $4}') >= 2097152 )) || { LAST_MESSAGE="根分区至少需要 2 GiB 可用空间"; exit 1; }
curl -fsS --retry 3 --retry-all-errors --connect-timeout 8 --max-time 20 "$SERVER/version" >/dev/null
id chat2api >/dev/null 2>&1 || useradd --create-home --shell /usr/sbin/nologin chat2api
install -d -o chat2api -g chat2api -m 750 /home/chat2api
install -d -o chat2api -g chat2api -m 700 /home/chat2api/.config /home/chat2api/.cache
install -d -o chat2api -g chat2api -m 700 "$PROFILE_DIR"
install -d -o chat2api -g chat2api -m 700 /home/chat2api/.config/google-chrome "/home/chat2api/.config/google-chrome/Crash Reports"

set_stage "cleanup" "检查并清理上次未完成安装残留（保留 Chrome Profile）"
VALID_IDENTITY=0
if [[ -s /etc/chat2api-worker/worker.json ]] && python3 - /etc/chat2api-worker/worker.json <<'PY' >/dev/null 2>&1
import json,sys
obj=json.load(open(sys.argv[1],encoding='utf-8'))
assert isinstance(obj, dict)
assert obj.get('worker_id') and obj.get('worker_token') and obj.get('websocket_url')
PY
then
  VALID_IDENTITY=1
fi

if [[ $UPGRADE_ONLY -eq 1 && $VALID_IDENTITY -ne 1 ]]; then
  LAST_MESSAGE="升级模式要求现有有效 Worker 身份；请使用后台生成的新安装命令重新注册"
  exit 1
fi

# A fresh install command must not reuse an arbitrary, syntactically valid
# worker.json. Resume only when the current server proves that this exact
# enrollment code was already consumed by this exact worker identity.
if [[ $UPGRADE_ONLY -ne 1 && $VALID_IDENTITY -eq 1 ]]; then
  RESUME_RESPONSE="$(
    python3 - "$ENROLL_CODE" /etc/chat2api-worker/worker.json <<'PY' |
import json,sys
from pathlib import Path
identity=json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
print(json.dumps({
    "enroll_code": sys.argv[1],
    "worker_id": identity.get("worker_id", ""),
    "worker_token": identity.get("worker_token", ""),
}))
PY
    curl -fsS --connect-timeout 8 --max-time 15 \
      -H 'Content-Type: application/json' --data-binary @- \
      "$SERVER/api/workers/install-resume" 2>/dev/null
  )" || RESUME_RESPONSE=""
  if [[ -n "$RESUME_RESPONSE" ]] && python3 - "$RESUME_RESPONSE" <<'PY' >/dev/null 2>&1
import json,sys
assert json.loads(sys.argv[1]).get("valid") is True
PY
  then
    echo "[cleanup] 当前 Worker 身份已由服务端确认为本安装记录，按幂等升级处理"
  else
    echo "[cleanup] 现有 Worker 身份不属于当前安装记录，重新注册（保留 Chrome Profile）"
    VALID_IDENTITY=0
  fi
fi

if [[ $VALID_IDENTITY -eq 0 ]]; then
  for unit in \
    chat2api-worker-agent.service chat2api-chrome.service chat2api-xray.service chat2api-xvfb.service \
    chat2api-worker-watchdog.timer chat2api-worker-watchdog.service \
    chat2api-extension-autoreload.timer chat2api-extension-autoreload.service; do
    systemctl disable --now "$unit" >/dev/null 2>&1 || true
    rm -f "/etc/systemd/system/$unit"
  done
  rm -f /etc/default/chat2api-worker-watchdog /etc/sudoers.d/chat2api-worker
  rm -f /usr/local/sbin/chat2api-linux-worker-watchdog /usr/local/sbin/chat2api-linux-extension-autoreload /usr/local/sbin/chat2api-worker-proxy-apply /usr/local/sbin/chat2api-worker-initialize /usr/local/sbin/chat2api-worker-diagnostics /usr/local/sbin/chat2api-device-controller
  rm -rf /opt/chat2api-worker-venv "$WORKER_DIR" /etc/chat2api-worker /var/lib/chat2api-worker
  systemctl daemon-reload
  systemctl reset-failed >/dev/null 2>&1 || true
else
  echo "[cleanup] 检测到完整 Worker 身份，按幂等升级处理，不删除身份和 Profile"
  for slot in $(seq 2 32); do
    agent_unit="chat2api-worker-agent-slot${slot}.service"
    xray_unit="chat2api-xray-slot${slot}.service"
    if [[ -e "/etc/systemd/system/${agent_unit}" || -e "/etc/systemd/system/${xray_unit}" ]]; then
      echo "[cleanup] 退役旧 Slot ${slot} 独立 Agent/Xray 控制层（保留 Chrome Profile）"
      for unit in "$agent_unit" "$xray_unit" "chat2api-chrome-slot${slot}.service" "chat2api-xvfb-slot${slot}.service"; do
        systemctl disable --now "$unit" >/dev/null 2>&1 || true
        rm -f "/etc/systemd/system/${unit}"
      done
      rm -rf "/etc/chat2api-worker-slot${slot}" "/var/lib/chat2api-worker-slot${slot}" "/opt/chat2api-worker-venv-slot${slot}"
    fi
  done
  systemctl daemon-reload
fi

set_stage "packages" "安装 Worker 基础依赖（沿用系统现有 APT 镜像）"
export DEBIAN_FRONTEND=noninteractive
apt-get update
# Let APT wait for unattended upgrades instead of failing immediately on dpkg locks.
# Keep the wait bounded and let a persistent lock fail normally; never remove lock files.
apt-get install -y -o DPkg::Lock::Timeout=120 ca-certificates curl wget git jq unzip xvfb xauth x11-apps xdotool imagemagick procps iproute2 lsof fonts-liberation python3 python3-venv sudo
# Keep the regular Google Chrome package installed for its Linux runtime
# dependencies. The Worker itself runs Chrome for Testing because official
# branded Chrome 137+ no longer honors --load-extension.
if ! command -v google-chrome >/dev/null; then
  LAST_MESSAGE="下载并安装 Google Chrome 运行依赖"
  report_progress "installing" "$STAGE" "$LAST_MESSAGE"
  curl -fSL --retry 5 --retry-delay 2 --retry-all-errors --connect-timeout 15 --max-time 300 -o /tmp/google-chrome.deb https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb
  apt-get install -y -o DPkg::Lock::Timeout=120 /tmp/google-chrome.deb
  rm -f /tmp/google-chrome.deb
fi

set_stage "worker-bundle" "从 chat2api 中心服务器下载并校验 Worker Bundle"
BUNDLE_META="$(mktemp -t chat2api-worker-manifest.XXXXXXXXXX)"; BUNDLE_FILE="$(mktemp -t chat2api-worker-bundle.XXXXXXXXXX)"; BUNDLE_TMP="$(mktemp -d)"
curl -fSL --retry 5 --retry-delay 2 --retry-all-errors --connect-timeout 10 --max-time 120 -o "$BUNDLE_META" "$SERVER/bootstrap/linux-worker-bundle.json"
EXPECTED_SHA="$(jq -er '.sha256' "$BUNDLE_META")"
curl -fSL --retry 5 --retry-delay 2 --retry-all-errors --connect-timeout 10 --max-time 300 -o "$BUNDLE_FILE" "$SERVER/bootstrap/linux-worker-bundle.tar.gz"
echo "$EXPECTED_SHA  $BUNDLE_FILE" | sha256sum -c -
tar -xzf "$BUNDLE_FILE" -C "$BUNDLE_TMP"
[[ -f "$BUNDLE_TMP/chrome_extension/manifest.json" && -f "$BUNDLE_TMP/scripts/linux_worker_device_controller.py" && -f "$BUNDLE_TMP/scripts/linux_worker_device_controller_helper.sh" && -f "$BUNDLE_TMP/scripts/linux_worker_chrome_launcher.sh" ]] || { LAST_MESSAGE="Worker Bundle 内容不完整"; exit 1; }
rm -rf "${WORKER_DIR}.new"
install -d -m 755 "${WORKER_DIR}.new"
cp -a "$BUNDLE_TMP"/. "${WORKER_DIR}.new"/
# cp -a SOURCE/. DEST/ preserves SOURCE directory metadata; mktemp -d creates
# SOURCE as 0700. Restore traversal/readability so the unprivileged Worker and
# Chrome can execute/read the center-hosted bundle.
chown -R root:root "${WORKER_DIR}.new"
chmod -R a+rX "${WORKER_DIR}.new"
chmod 755 "${WORKER_DIR}.new"
if [[ -d "$WORKER_DIR" ]]; then rm -rf "${WORKER_DIR}.previous"; mv "$WORKER_DIR" "${WORKER_DIR}.previous"; fi
mv "${WORKER_DIR}.new" "$WORKER_DIR"
rm -rf "${WORKER_DIR}.previous" "$BUNDLE_TMP"
rm -f "$BUNDLE_META" "$BUNDLE_FILE"

set_stage "python" "创建 Worker Python 环境并从国内 PyPI 镜像安装运行库"
rm -rf /opt/chat2api-worker-venv
python3 -m venv /opt/chat2api-worker-venv
PIP_DEFAULT_TIMEOUT=120 /opt/chat2api-worker-venv/bin/pip install --disable-pip-version-check --retries 5 --timeout 120 --index-url "$PIP_INDEX_URL" 'websockets>=13,<16'

set_stage "xray" "从 chat2api 中心服务器下载并校验 Xray Core"
if ! command -v xray >/dev/null; then
  XRAY_META="$(mktemp)"; XRAY_ZIP="$(mktemp)"; XRAY_READY=0
  for attempt in $(seq 1 90); do
    curl -fsS --connect-timeout 5 --max-time 10 -o "$XRAY_META" "$SERVER/bootstrap/xray/latest.json" || true
    if jq -e '.ready == true and (.sha256 | type == "string")' "$XRAY_META" >/dev/null 2>&1; then
      XRAY_READY=1
      break
    fi
    XRAY_STATE="$(jq -r '.state // "preparing"' "$XRAY_META" 2>/dev/null || echo preparing)"
    XRAY_MESSAGE="$(jq -r '.message // "等待中心服务器准备 Xray 缓存"' "$XRAY_META" 2>/dev/null || echo '等待中心服务器准备 Xray 缓存')"
    if [[ "$XRAY_STATE" == "error" ]]; then
      LAST_MESSAGE="中心服务器准备 Xray 失败：$XRAY_MESSAGE"
      exit 1
    fi
    if (( attempt == 1 || attempt % 5 == 0 )); then
      LAST_MESSAGE="等待中心服务器准备 Xray 缓存（${attempt}/90）"
      echo "[xray] $LAST_MESSAGE"
      report_progress "installing" "$STAGE" "$LAST_MESSAGE"
    fi
    sleep 2
  done
  [[ $XRAY_READY -eq 1 ]] || { LAST_MESSAGE="中心服务器未能在限定时间内准备 Xray"; exit 1; }
  XRAY_SHA="$(jq -er '.sha256' "$XRAY_META")"
  curl -fSL --retry 5 --retry-delay 2 --retry-all-errors --connect-timeout 10 --max-time 600 -o "$XRAY_ZIP" "$SERVER/bootstrap/xray/latest.zip"
  echo "$XRAY_SHA  $XRAY_ZIP" | sha256sum -c -
  install -d -m 755 /usr/local/share/xray
  unzip -qo "$XRAY_ZIP" xray geoip.dat geosite.dat -d /usr/local/share/xray
  install -m 755 /usr/local/share/xray/xray /usr/local/bin/xray
  rm -f "$XRAY_META" "$XRAY_ZIP"
fi
install -d -o root -g chat2api -m 750 /etc/chat2api-worker
install -d -o root -g root -m 700 /var/lib/chat2api-worker/state
if [[ ! -s /etc/chat2api-worker/xray.json ]]; then
cat >/etc/chat2api-worker/xray.json <<'JSON'
{"log":{"loglevel":"warning"},"inbounds":[{"listen":"127.0.0.1","port":10808,"protocol":"socks","settings":{"udp":true}}],"outbounds":[{"protocol":"freedom","tag":"direct"}]}
JSON
fi
chown root:chat2api /etc/chat2api-worker/xray.json
chmod 640 /etc/chat2api-worker/xray.json

if [[ $UPGRADE_ONLY -eq 1 ]]; then
  set_stage "enrollment" "校验现有 Worker 身份"
else
  set_stage "enrollment" "向中心服务器注册 Worker 身份"
  report_progress "enrolling" "$STAGE" "$LAST_MESSAGE"
fi
if [[ ! -s /etc/chat2api-worker/worker.json ]]; then
  payload="$(jq -n --arg code "$ENROLL_CODE" --arg host "$(hostname)" --arg arch "$(uname -m)" --arg os "$PRETTY_NAME" '{enroll_code:$code,hostname:$host,device_id:$host,platform:"linux",arch:$arch,os_version:$os,agent_version:"0.3.20"}')"
  ENROLL_RESPONSE="$(mktemp)"
  if ! printf '%s' "$payload" | curl -fsSL --retry 3 --retry-all-errors -H 'Content-Type: application/json' --data-binary @- -o "$ENROLL_RESPONSE" "$SERVER/api/workers/enroll"; then
    rm -f "$ENROLL_RESPONSE"
    LAST_MESSAGE="Worker enrollment 请求失败"
    exit 1
  fi
  if ! jq -e '.worker_id and .worker_token and .websocket_url' "$ENROLL_RESPONSE" >/dev/null; then
    rm -f "$ENROLL_RESPONSE"
    LAST_MESSAGE="Worker enrollment 返回无效身份"
    exit 1
  fi
  install -o root -g chat2api -m 640 "$ENROLL_RESPONSE" /etc/chat2api-worker/worker.json
  rm -f "$ENROLL_RESPONSE"
  REGISTRATION_MODE="enrolled"
fi
# Always validate an existing identity before any service starts. This also
# rejects the historical five-byte "true\n" file produced by the old jq pipe.
if ! jq -e 'type == "object" and (.worker_id | type == "string" and length > 0) and (.worker_token | type == "string" and length > 0) and (.websocket_url | type == "string" and length > 0)' /etc/chat2api-worker/worker.json >/dev/null 2>&1; then
  LAST_MESSAGE="Worker 身份文件无效，请使用新的安装命令重新注册"
  exit 1
fi
if [[ -n "$PAIRING_CODE" ]]; then
  identity_tmp="$(mktemp)"
  jq --arg pairing "$PAIRING_CODE" --arg name "$EXTENSION_NAME" '. + {extension_pairing_code:$pairing,extension_name:$name}' /etc/chat2api-worker/worker.json >"$identity_tmp"
  install -o root -g chat2api -m 640 "$identity_tmp" /etc/chat2api-worker/worker.json
  rm -f "$identity_tmp"
fi
chown root:chat2api /etc/chat2api-worker/worker.json
chmod 640 /etc/chat2api-worker/worker.json
install -d -o chat2api -g chat2api -m 700 "$PROFILE_DIR"

set_stage "systemd" "安装并启动共享 Xray、Worker 1 Chrome 和设备总控 Agent"
cat >/etc/systemd/system/chat2api-xray.service <<'UNIT'
[Unit]
After=network-online.target
[Service]
MemoryAccounting=true
User=chat2api
ExecStart=/usr/local/bin/xray run -c /etc/chat2api-worker/xray.json
Restart=always
NoNewPrivileges=true
[Install]
WantedBy=multi-user.target
UNIT
cat >/etc/systemd/system/chat2api-xvfb.service <<'UNIT'
[Service]
MemoryAccounting=true
User=chat2api
ExecStart=/usr/bin/Xvfb :99 -screen 0 1920x1080x24 -nolisten tcp -ac
Restart=always
[Install]
WantedBy=multi-user.target
UNIT
cat >/etc/systemd/system/chat2api-chrome.service <<UNIT
[Unit]
Requires=chat2api-xray.service chat2api-xvfb.service
After=chat2api-xray.service chat2api-xvfb.service
[Service]
MemoryAccounting=true
User=chat2api
Environment=HOME=/home/chat2api
Environment=DISPLAY=:99
Environment=XDG_CONFIG_HOME=/home/chat2api/.config
Environment=XDG_CACHE_HOME=/home/chat2api/.cache
Environment=CHAT2API_CHROME_HOME=/home/chat2api
Environment=CHAT2API_CHROME_PROFILE=${PROFILE_DIR}
Environment=CHAT2API_EXTENSION_DIR=${WORKER_DIR}/chrome_extension
Environment=CHAT2API_PROXY_PORT=10808
Environment=CHAT2API_SERVER_URL=${SERVER}
ExecStart=/bin/bash ${WORKER_DIR}/scripts/linux_worker_chrome_launcher.sh
Restart=always
RestartSec=3
[Install]
WantedBy=multi-user.target
UNIT
install -d -o root -g root -m 700 /var/lib/chat2api-device-uninstall
cat >/etc/systemd/system/chat2api-worker-agent.service <<UNIT
[Unit]
After=network-online.target chat2api-chrome.service
[Service]
MemoryAccounting=true
User=chat2api
Environment=DISPLAY=:99
Environment=CHAT2API_DEVICE_WORKERS=/var/lib/chat2api-worker/controller/workers.json
Environment=CHAT2API_DEVICE_CONTROLLER_HELPER=/usr/local/sbin/chat2api-device-controller
ExecStart=/opt/chat2api-worker-venv/bin/python ${WORKER_DIR}/scripts/linux_worker_device_controller.py
Restart=always
RestartSec=5
ProtectSystem=strict
ReadWritePaths=/etc/chat2api-worker /var/lib/chat2api-worker/controller /etc/systemd/system /home/chat2api/.config
ReadWritePaths=/var/lib/chat2api-device-uninstall
[Install]
WantedBy=multi-user.target
UNIT
install -m 755 "$WORKER_DIR/scripts/linux_worker_watchdog.sh" /usr/local/sbin/chat2api-linux-worker-watchdog
install -m 755 "$WORKER_DIR/scripts/linux_extension_autoreload.sh" /usr/local/sbin/chat2api-linux-extension-autoreload
install -o root -g root -m 755 "$WORKER_DIR/scripts/linux_worker_proxy_apply.sh" /usr/local/sbin/chat2api-worker-proxy-apply
install -o root -g root -m 755 "$WORKER_DIR/scripts/linux_worker_initialize.sh" /usr/local/sbin/chat2api-worker-initialize
install -o root -g root -m 755 "$WORKER_DIR/scripts/linux_worker_diagnostics.sh" /usr/local/sbin/chat2api-worker-diagnostics
install -o root -g root -m 755 "$WORKER_DIR/scripts/linux_worker_device_controller_helper.sh" /usr/local/sbin/chat2api-device-controller
install -d -o chat2api -g chat2api -m 700 /var/lib/chat2api-worker/controller
# Bundled v1 is installed on first deployment and refreshed with a normal
# Worker upgrade. Later tool-only updates use the same atomic destination.
if [[ -f "$WORKER_DIR/scripts/native_page_diagnostic_v1.py" ]]; then
  tool_tmp="$(mktemp /var/lib/chat2api-worker/controller/.native-page-XXXXXX)"
  install -o chat2api -g chat2api -m 600 "$WORKER_DIR/scripts/native_page_diagnostic_v1.py" "$tool_tmp"
  mv -f "$tool_tmp" /var/lib/chat2api-worker/controller/native_page_diagnostic_v1.py
fi
cat >/etc/default/chat2api-worker-controller <<ENV
WORKER_DIR=$WORKER_DIR
WORKER_USER=chat2api
PROXY_PORT=10808
CHAT2API_SERVER_URL=$SERVER
ENV
chmod 640 /etc/default/chat2api-worker-controller
cat >/etc/default/chat2api-worker-watchdog <<ENV
REPO_DIR=$WORKER_DIR
WORKER_USER=chat2api
PROFILE_DIR=$PROFILE_DIR
EXTENSION_DIR=$WORKER_DIR/chrome_extension
PROXY_PORT=10808
CHATGPT_URL=https://chatgpt.com/
CHAT2API_SERVER_URL=$SERVER
CHROME_UNIT=chat2api-chrome.service
STATE_DIR=/var/lib/chat2api-worker
ENV
cat >/etc/systemd/system/chat2api-worker-watchdog.service <<'UNIT'
[Service]
MemoryAccounting=true
Type=oneshot
EnvironmentFile=/etc/default/chat2api-worker-watchdog
ExecStart=/usr/local/sbin/chat2api-linux-worker-watchdog
UNIT
cat >/etc/systemd/system/chat2api-worker-watchdog.timer <<'UNIT'
[Timer]
OnBootSec=90s
OnUnitActiveSec=2min
Persistent=true
[Install]
WantedBy=timers.target
UNIT
cat >/etc/systemd/system/chat2api-extension-autoreload.service <<'UNIT'
[Service]
MemoryAccounting=true
Type=oneshot
EnvironmentFile=/etc/default/chat2api-worker-watchdog
ExecStart=/usr/local/sbin/chat2api-linux-extension-autoreload
UNIT
cat >/etc/systemd/system/chat2api-extension-autoreload.timer <<'UNIT'
[Timer]
OnBootSec=2min
OnUnitActiveSec=1min
Persistent=true
[Install]
WantedBy=timers.target
UNIT
cat >/etc/sudoers.d/chat2api-worker <<'SUDO'
chat2api ALL=(root) NOPASSWD: /bin/systemctl restart chat2api-chrome.service, /bin/systemctl restart chat2api-xray.service, /bin/systemctl restart chat2api-xvfb.service, /usr/local/sbin/chat2api-worker-proxy-apply, /usr/local/sbin/chat2api-worker-initialize, /usr/local/sbin/chat2api-worker-diagnostics, /usr/local/sbin/chat2api-device-controller
SUDO
chmod 440 /etc/sudoers.d/chat2api-worker
visudo -cf /etc/sudoers.d/chat2api-worker

# Keep previous-boot kernel OOM and hung-task evidence after a host restart.
install -d -m 0755 /etc/systemd/journald.conf.d
cat >/etc/systemd/journald.conf.d/chat2api-worker.conf <<'JOURNAL'
[Journal]
Storage=persistent
SystemMaxUse=100M
SystemKeepFree=1G
MaxRetentionSec=14day
JOURNAL
if getent group systemd-journal >/dev/null 2>&1; then
  install -d -o root -g systemd-journal -m 2755 /var/log/journal
else
  install -d -m 2755 /var/log/journal
fi
systemd-tmpfiles --create --prefix /var/log/journal >/dev/null 2>&1 || true
systemctl restart systemd-journald
systemctl daemon-reload
systemctl reset-failed chat2api-chrome.service chat2api-worker-agent.service >/dev/null 2>&1 || true
# Serialize the upgrade with both background recovery timers. The
# extension-autoreload oneshot owns the only Chrome restart: it verifies the
# Bridge already installed from this Worker Bundle, then restarts Chrome and
# records the applied fingerprint. Independent central pulls are opt-in only;
# production updates arrive through the server drain coordinator.
systemctl enable chat2api-xray chat2api-xvfb chat2api-chrome chat2api-worker-agent chat2api-worker-watchdog.timer chat2api-extension-autoreload.timer
systemctl stop chat2api-worker-watchdog.timer chat2api-extension-autoreload.timer >/dev/null 2>&1 || true
systemctl stop chat2api-worker-watchdog.service >/dev/null 2>&1 || true
systemctl restart chat2api-xray.service
systemctl restart chat2api-xvfb.service
systemctl start chat2api-extension-autoreload.service
systemctl start chat2api-chrome.service
systemctl restart chat2api-worker-agent.service
systemctl enable --now chat2api-worker-watchdog.timer chat2api-extension-autoreload.timer
systemctl restart chat2api-worker-watchdog.timer chat2api-extension-autoreload.timer

set_stage "health" "验证 Worker 服务状态、Chrome for Testing 和自动加载浏览器"
BROWSER_READY=0
for attempt in $(seq 1 180); do
  CORE_OK=1
  for unit in chat2api-xray.service chat2api-xvfb.service chat2api-chrome.service chat2api-worker-agent.service; do
    if ! systemctl is-active --quiet "$unit"; then CORE_OK=0; break; fi
  done
  if [[ $CORE_OK -eq 1 ]] \
      && [[ -x /home/chat2api/.cache/chat2api-chrome-for-testing/chrome ]] \
      && ps -u chat2api -o args= 2>/dev/null \
          | grep -F -- "--user-data-dir=${PROFILE_DIR}" \
          | grep -E '[Cc]hrome' >/dev/null 2>&1; then
    BROWSER_READY=1
    break
  fi
  if (( attempt == 1 || attempt % 10 == 0 )); then
    LAST_MESSAGE="等待 Worker 浏览器就绪；首次运行可能正在下载 Chrome for Testing（${attempt}/180）"
    echo "[health] $LAST_MESSAGE"
    report_progress "installing" "$STAGE" "$LAST_MESSAGE"
  fi
  sleep 1
done
if [[ $BROWSER_READY -ne 1 ]]; then
  FAILED_UNITS=""
  for unit in chat2api-xray.service chat2api-xvfb.service chat2api-chrome.service chat2api-worker-agent.service; do
    systemctl is-active --quiet "$unit" || FAILED_UNITS="${FAILED_UNITS}${FAILED_UNITS:+, }${unit}"
  done
  LAST_MESSAGE="Worker 浏览器未在限定时间内就绪；失败服务：${FAILED_UNITS:-none}"
  exit 1
fi

if [[ -n "$PAIRING_CODE" ]]; then
  set_stage "extension-pairing" "使用所选授权码自动配对 Chrome Bridge"
  if ! "$WORKER_DIR/../chat2api-worker-venv/bin/python" "$WORKER_DIR/scripts/linux_worker_extension_pair.py" --config /etc/chat2api-worker/worker.json --cdp-url http://127.0.0.1:9222; then
    LAST_MESSAGE="Chrome Bridge 自动配对失败"
    exit 1
  fi
fi

set_stage "worker-connection" "验证服务端 Worker 身份并等待 WebSocket 在线"
WORKER_CONNECTED=0
for attempt in $(seq 1 45); do
  IDENTITY_RESPONSE="$(
    python3 - /etc/chat2api-worker/worker.json <<'PY' |
import json,sys
from pathlib import Path
identity=json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
print(json.dumps({
    "worker_id": identity.get("worker_id", ""),
    "worker_token": identity.get("worker_token", ""),
}))
PY
    curl -fsS --connect-timeout 2 --max-time 4 \
      -H 'Content-Type: application/json' --data-binary @- \
      "$SERVER/api/workers/identity/validate" 2>/dev/null
  )" || IDENTITY_RESPONSE=""

  VALIDATE_STATE=""
  if [[ -n "$IDENTITY_RESPONSE" ]]; then
    VALIDATE_STATE="$(python3 - "$IDENTITY_RESPONSE" <<'PY' 2>/dev/null || true
import json,sys
try:
    payload=json.loads(sys.argv[1])
except Exception:
    print("waiting")
else:
    if payload.get("valid") is not True:
        print("invalid")
    elif payload.get("connected") is True:
        print("connected")
    else:
        print("waiting")
PY
)"
  fi

  if [[ "$VALIDATE_STATE" == "connected" ]]; then
    WORKER_CONNECTED=1
    break
  fi
  if [[ "$VALIDATE_STATE" == "invalid" ]]; then
    LAST_MESSAGE="当前 Worker 身份未被服务端接受，安装未完成"
    exit 1
  fi
  if (( attempt == 1 || attempt % 10 == 0 )); then
    LAST_MESSAGE="等待 Worker Agent 与当前服务端建立 WebSocket 连接（${attempt}/45）"
    echo "[worker-connection] $LAST_MESSAGE"
    report_progress "installing" "$STAGE" "$LAST_MESSAGE"
  fi
  sleep 2
done
if [[ $WORKER_CONNECTED -ne 1 ]]; then
  LAST_MESSAGE="Worker Agent 未能在 90 秒内连接当前服务端，安装未完成；请检查 WebSocket 握手和 Agent 日志"
  exit 1
fi

INSTALL_SUCCESS=1
report_progress "installed" "complete" "Worker 安装完成，Chrome Bridge 已自动加载并配对"
echo "=== chat2api Linux Worker installed ==="
echo "Worker ID: $(jq -r .worker_id /etc/chat2api-worker/worker.json)"
echo "Server: $SERVER"
echo "Registration: $REGISTRATION_MODE"
for unit in xray xvfb chrome worker-agent worker-watchdog.timer extension-autoreload.timer; do echo "$unit: $(systemctl is-active chat2api-$unit || true)"; done
echo "Worker Browser: $(/home/chat2api/.cache/chat2api-chrome-for-testing/chrome --version 2>/dev/null || echo Chrome-for-Testing)"
echo "Chrome Bridge: $(jq -r .version "$WORKER_DIR/chrome_extension/manifest.json") (自动加载 / 自动配对，无需手工配对码)"
echo "Next: $SERVER/admin#linux-workers"