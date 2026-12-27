#!/usr/bin/env bash
set -euo pipefail

# Root-only, fixed-scope diagnostic collector for the Linux Worker Agent.
# It accepts no arguments so a compromised unprivileged Agent cannot turn it
# into an arbitrary journal reader or command runner.

HELPER_NAME="$(basename -- "$0")"
SLOT=""
if [[ "$HELPER_NAME" =~ ^chat2api-worker-diagnostics-slot([0-9]+)$ ]]; then
  SLOT="${BASH_REMATCH[1]}"
  (( SLOT >= 2 && SLOT <= 32 )) || { echo 'invalid Worker slot' >&2; exit 2; }
  SLOT_TAG="slot${SLOT}"
  AGENT_UNIT="chat2api-worker-agent-${SLOT_TAG}.service"
  CHROME_UNIT="chat2api-chrome-${SLOT_TAG}.service"
  XRAY_UNIT="chat2api-xray-${SLOT_TAG}.service"
  XVFB_UNIT="chat2api-xvfb-${SLOT_TAG}.service"
  WATCHDOG_SERVICE="chat2api-worker-watchdog-${SLOT_TAG}.service"
  WATCHDOG_TIMER="chat2api-worker-watchdog-${SLOT_TAG}.timer"
  AUTORELOAD_SERVICE="chat2api-extension-autoreload-${SLOT_TAG}.service"
  AUTORELOAD_TIMER="chat2api-extension-autoreload-${SLOT_TAG}.timer"
  STATE_DIR="/var/lib/chat2api-worker/${SLOT_TAG}"
  PROFILE_DIR="/home/chat2api/.config/chat2api-chrome-worker-$(printf '%02d' "$SLOT")"
  CDP_PORT=$((9221 + SLOT))
else
  SLOT_TAG="primary"
  AGENT_UNIT="chat2api-worker-agent.service"
  CHROME_UNIT="chat2api-chrome.service"
  XRAY_UNIT="chat2api-xray.service"
  XVFB_UNIT="chat2api-xvfb.service"
  WATCHDOG_SERVICE="chat2api-worker-watchdog.service"
  WATCHDOG_TIMER="chat2api-worker-watchdog.timer"
  AUTORELOAD_SERVICE="chat2api-extension-autoreload.service"
  AUTORELOAD_TIMER="chat2api-extension-autoreload.timer"
  STATE_DIR="/var/lib/chat2api-worker"
  PROFILE_DIR="/home/chat2api/.config/chat2api-chrome-worker-01"
  CDP_PORT=9222
fi
DEBUG_URL="http://127.0.0.1:${CDP_PORT}"
UNITS=("$AGENT_UNIT" "$CHROME_UNIT" "$XRAY_UNIT" "$XVFB_UNIT" "$WATCHDOG_SERVICE" "$AUTORELOAD_SERVICE")
EXTENSION_DIR=/opt/chat2api-worker/chrome_extension
WORKER_PYTHON=/opt/chat2api-worker-venv/bin/python

redact() {
  sed -E \
    -e 's/wbind_[A-Za-z0-9._-]+/wbind_[REDACTED]/g' \
    -e 's/(worker_token["=: ]+)[A-Za-z0-9._-]+/\1[REDACTED]/Ig' \
    -e 's/(client_token["=: ]+)[A-Za-z0-9._-]+/\1[REDACTED]/Ig' \
    -e 's/(authorization:[[:space:]]*(bearer|basic)[[:space:]]+)[A-Za-z0-9+\/_=.-]+/\1[REDACTED]/Ig' \
    -e 's/([?&](token|code|key|api_key)=)[^&[:space:]]+/\1[REDACTED]/Ig'
}

run_upgrade_execution_evidence() {
  # This path is selected only by the fixed helper filename above. Do not
  # export arbitrary journal text, configuration or upgrade messages.
  python3 -I - "$STATE_DIR" <<'PY' || printf 'upgrade_evidence_receipt={"status":"collector-unavailable"}\n'
import datetime
import json
import os
import re
import stat
import sys
from pathlib import Path

state_dir = Path(sys.argv[1])
def utc_timestamp(value):
    return datetime.datetime.fromtimestamp(value, datetime.timezone.utc).isoformat()

def fixed_metadata(path):
    try:
        info = path.stat(follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode):
            return {"status": "not-regular"}
        return {"status": "present", "mtime": utc_timestamp(info.st_mtime), "bytes": info.st_size}
    except OSError:
        return {"status": "unavailable"}

def local_receipt(path):
    fd = None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > 8192:
            return {"status": "invalid"}
        raw = os.read(fd, 8193)
        if len(raw) > 8192:
            return {"status": "invalid"}
        obj = json.loads(raw)
        if not isinstance(obj, dict):
            return {"status": "invalid"}
        state = obj.get("state")
        stage = obj.get("stage")
        percent = obj.get("percent")
        at = obj.get("updated_at")
        states = {"queued", "running", "succeeded", "failed", "unsupported"}
        stages = {"queued", "starting", "download", "system-check", "cleanup",
                  "packages", "worker-bundle", "python", "xray", "enrollment",
                  "systemd", "health", "shared-slots", "complete", "failed", "running"}
        if (not isinstance(state, str) or state not in states
                or not isinstance(stage, str) or stage not in stages
                or type(percent) is not int or not 0 <= percent <= 100
                or not isinstance(at, str) or not re.fullmatch(
                    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z", at)):
            return {"status": "invalid"}
        return {"status": "present", "state": state, "stage": stage,
                "percent": percent, "updated_at": at,
                "evidence": "local-last-receipt-not-attempt-correlated"}
    except (OSError, ValueError, UnicodeError):
        return {"status": "unavailable"}
    finally:
        if fd is not None:
            os.close(fd)

for key, value in (
    ("receipt", local_receipt(state_dir / "upgrade-state.json")),
    ("log_metadata", fixed_metadata(state_dir / "upgrade.log")),
    ("shared_lock_metadata", fixed_metadata(Path("/run/chat2api-worker-upgrade.lock"))),
):
    print("upgrade_evidence_" + key + "=" + json.dumps(value, separators=(",", ":")))
PY
  # A current unit sample is not a historical terminal receipt.
  local units
  if units="$(timeout --kill-after=1s 3s systemctl list-units --all --plain --no-legend --no-pager 'chat2api-worker-upgrade-*' 2>/dev/null)"; then
    printf 'upgrade_evidence_unit_sample=available\n'
    printf '%s\n' "$units" | awk '
      $1 ~ /^chat2api-worker-upgrade-[0-9]+-[0-9]+[.]service$/ &&
      $2 ~ /^(loaded|not-found|error|masked)$/ &&
      $3 ~ /^(active|inactive|activating|deactivating|failed|reloading|maintenance)$/ &&
      $4 ~ /^(running|exited|dead|failed|start|stop|auto-restart)$/ {
        if (++n <= 32) print "upgrade_evidence_unit=" $1 " " $2 " " $3 " " $4
      }' || true
  else
    printf 'upgrade_evidence_unit_sample=unavailable\n'
  fi
}

run_extension_runtime_probe() {
  if [[ ! -x "${WORKER_PYTHON}" ]]; then
    printf 'probe_status=skipped worker_python_missing=%s\n' "${WORKER_PYTHON}"
    return 0
  fi
  "${WORKER_PYTHON}" "$DEBUG_URL" <<'PY'
import asyncio
import json
import sys
import urllib.request

try:
    import websockets
except Exception as exc:
    print(f"probe_status=skipped websockets_import_error={exc}")
    raise SystemExit(0)

BASE = sys.argv[1].rstrip("/")


def http_json(path):
    with urllib.request.urlopen(BASE + path, timeout=4) as response:
        return json.loads(response.read().decode("utf-8", errors="replace"))


def safe_target(value):
    return {
        "id": str(value.get("id") or value.get("targetId") or ""),
        "type": str(value.get("type") or ""),
        "title": str(value.get("title") or "")[:240],
        "url": str(value.get("url") or "")[:500],
    }


EXPRESSION = r'''(async () => {
  const v35 = globalThis.__CHAT2API_CAPACITY_CONTROL_V35__ || null;
  const v36 = globalThis.__CHAT2API_CAPACITY_CONTROL_V36__ || null;
  const v37 = globalThis.__CHAT2API_CAPACITY_CAPABILITY_V37__ || null;
  let storage = {};
  let storageError = "";
  try {
    storage = await chrome.storage.local.get([
      "socketState", "socketError", "socketUpdatedAt", "clientId", "boundTabId",
      "chatgptRuntimeLastError", "modelDiscoveryError"
    ]);
    if (storage.clientId) storage.clientId = String(storage.clientId);
  } catch (error) {
    storageError = String(error?.stack || error?.message || error);
  }
  let socketInfo = {};
  try {
    socketInfo = {
      socketReady: typeof socketReady === "function" ? Boolean(socketReady()) : null,
      readyState: typeof socket !== "undefined" && socket ? Number(socket.readyState) : null,
      sendSocketType: typeof sendSocket,
      trySendSocketType: typeof trySendSocket,
    };
  } catch (error) {
    socketInfo = {error: String(error?.stack || error?.message || error)};
  }
  return {
    href: globalThis.location?.href || "",
    v35: v35 ? {
      installed: true,
      handle: typeof v35.handle,
      snapshot: typeof v35.snapshot,
      resize: typeof v35.resize,
      lastResult: v35.lastResult || null,
    } : {installed:false},
    v36: v36 ? {
      installed: true,
      version: v36.version || null,
      ready: v36.ready === true,
      installed_at: v36.installed_at || null,
      last_dispatch_at: v36.last_dispatch_at || null,
      last_error: v36.last_error || "",
    } : {installed:false},
    v37: v37 ? {
      installed: true,
      version: v37.version || null,
      ready: v37.ready === true,
      installed_at: v37.installed_at || null,
      last_report_at: v37.last_report_at || null,
      last_report_reason: v37.last_report_reason || "",
      last_report_ok: v37.last_report_ok === true,
      last_error: v37.last_error || "",
      report_count: Number(v37.report_count || 0),
    } : {installed:false},
    handler: {
      type: typeof globalThis.handleServerMessage,
      v35: globalThis.handleServerMessage?.__chat2apiCapacityControlV35 === true,
      v36: globalThis.handleServerMessage?.__chat2apiCapacityControlV36 === true,
    },
    socket: socketInfo,
    storage,
    storageError,
  };
})()'''

TRIGGER = r'''(async () => {
  const v37 = globalThis.__CHAT2API_CAPACITY_CAPABILITY_V37__;
  if (!v37 || typeof v37.report !== "function") {
    return {ok:false, reason:"capacity capability v37 reporter is unavailable"};
  }
  try {
    const ok = await v37.report("diagnostics-cdp-probe");
    return {ok:Boolean(ok), state:{
      ready:v37.ready === true,
      last_report_at:v37.last_report_at || null,
      last_report_reason:v37.last_report_reason || "",
      last_report_ok:v37.last_report_ok === true,
      last_error:v37.last_error || "",
      report_count:Number(v37.report_count || 0),
    }};
  } catch (error) {
    return {ok:false, reason:String(error?.stack || error?.message || error)};
  }
})()'''


class CDP:
    def __init__(self, ws, session_id=None):
        self.ws = ws
        self.session_id = session_id
        self.next_id = 20
        self.events = []

    async def command(self, method, params=None):
        self.next_id += 1
        command_id = self.next_id
        payload = {"id": command_id, "method": method, "params": params or {}}
        if self.session_id:
            payload["sessionId"] = self.session_id
        await self.ws.send(json.dumps(payload))
        while True:
            raw = await asyncio.wait_for(self.ws.recv(), timeout=7)
            message = json.loads(raw)
            if message.get("id") == command_id:
                return message
            method_name = str(message.get("method") or "")
            if method_name in {"Runtime.exceptionThrown", "Runtime.consoleAPICalled"}:
                self.events.append(message)

    async def drain_events(self, seconds=0.6):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + seconds
        while loop.time() < deadline:
            try:
                raw = await asyncio.wait_for(self.ws.recv(), timeout=min(0.15, deadline - loop.time()))
            except asyncio.TimeoutError:
                continue
            try:
                message = json.loads(raw)
            except Exception:
                continue
            method_name = str(message.get("method") or "")
            if method_name in {"Runtime.exceptionThrown", "Runtime.consoleAPICalled"}:
                self.events.append(message)


async def evaluate(cdp, expression):
    response = await cdp.command("Runtime.evaluate", {
        "expression": expression,
        "awaitPromise": True,
        "returnByValue": True,
        "generatePreview": True,
    })
    result = response.get("result") or {}
    if result.get("exceptionDetails"):
        return {"exceptionDetails": result.get("exceptionDetails")}
    remote = result.get("result") or {}
    return remote.get("value") if "value" in remote else remote


async def probe_direct(target):
    ws_url = str(target.get("webSocketDebuggerUrl") or "")
    if not ws_url:
        return False
    async with websockets.connect(ws_url, open_timeout=5, close_timeout=1, max_size=4 * 1024 * 1024) as ws:
        cdp = CDP(ws)
        await cdp.command("Runtime.enable")
        print("probe_transport=direct-target")
        print("runtime_before=" + json.dumps(await evaluate(cdp, EXPRESSION), ensure_ascii=False, default=str))
        print("report_trigger=" + json.dumps(await evaluate(cdp, TRIGGER), ensure_ascii=False, default=str))
        await cdp.drain_events()
        print("runtime_after=" + json.dumps(await evaluate(cdp, EXPRESSION), ensure_ascii=False, default=str))
        if cdp.events:
            print("runtime_events=" + json.dumps(cdp.events, ensure_ascii=False, default=str))
        else:
            print("runtime_events=[]")
    return True


async def probe_browser(browser_ws):
    async with websockets.connect(browser_ws, open_timeout=5, close_timeout=1, max_size=4 * 1024 * 1024) as ws:
        browser = CDP(ws)
        targets_response = await browser.command("Target.getTargets")
        infos = ((targets_response.get("result") or {}).get("targetInfos") or [])
        candidates = [
            item for item in infos
            if str(item.get("url") or "").startswith("chrome-extension://")
            and str(item.get("type") or "") in {"service_worker", "background_page", "worker", "other"}
        ]
        if not candidates:
            print("probe_status=no-extension-runtime-target")
            print("target_types=" + json.dumps(sorted({str(item.get('type') or '') for item in infos}), ensure_ascii=False))
            return False
        target = sorted(candidates, key=lambda item: (str(item.get("type")) != "service_worker", str(item.get("url"))))[0]
        print("runtime_target=" + json.dumps(safe_target(target), ensure_ascii=False))
        attached = await browser.command("Target.attachToTarget", {"targetId": target["targetId"], "flatten": True})
        session_id = str(((attached.get("result") or {}).get("sessionId") or ""))
        if not session_id:
            print("probe_status=target-attach-failed")
            return False
        cdp = CDP(ws, session_id=session_id)
        await cdp.command("Runtime.enable")
        print("probe_transport=browser-target-session")
        print("runtime_before=" + json.dumps(await evaluate(cdp, EXPRESSION), ensure_ascii=False, default=str))
        print("report_trigger=" + json.dumps(await evaluate(cdp, TRIGGER), ensure_ascii=False, default=str))
        await cdp.drain_events()
        print("runtime_after=" + json.dumps(await evaluate(cdp, EXPRESSION), ensure_ascii=False, default=str))
        if cdp.events:
            print("runtime_events=" + json.dumps(cdp.events, ensure_ascii=False, default=str))
        else:
            print("runtime_events=[]")
        return True


async def main():
    try:
        targets = http_json("/json/list")
    except Exception as exc:
        print(f"probe_status=cdp-list-failed error={exc}")
        return
    direct = [
        item for item in targets
        if str(item.get("url") or "").startswith("chrome-extension://")
        and str(item.get("type") or "") in {"service_worker", "background_page", "worker", "other"}
    ]
    if direct:
        target = sorted(direct, key=lambda item: (str(item.get("type")) != "service_worker", str(item.get("url"))))[0]
        print("runtime_target=" + json.dumps(safe_target(target), ensure_ascii=False))
        try:
            if await probe_direct(target):
                print("probe_status=ok")
                return
        except Exception as exc:
            print("direct_probe_error=" + repr(exc))

    try:
        version = http_json("/json/version")
        browser_ws = str(version.get("webSocketDebuggerUrl") or "")
        if not browser_ws:
            print("probe_status=browser-websocket-missing")
            return
        ok = await probe_browser(browser_ws)
        print("probe_status=ok" if ok else "probe_status=runtime-target-unavailable")
    except Exception as exc:
        print("probe_status=browser-probe-failed error=" + repr(exc))


try:
    asyncio.run(main())
except Exception as exc:
    print("probe_status=unexpected-failure error=" + repr(exc))
PY
}

printf 'chat2api Linux Worker diagnostic bundle\n'
printf 'generated_at=%s\n' "$(date -Is)"
printf 'hostname=%s\n' "$(hostname 2>/dev/null || true)"
printf 'kernel=%s\n' "$(uname -srmo 2>/dev/null || true)"
printf '\n===== host memory / pressure =====\n'
if [[ -r "${STATE_DIR}/host-resources.json" ]]; then
  printf '%s\n' '--- last watchdog resource snapshot ---'
  cat "${STATE_DIR}/host-resources.json" 2>/dev/null || true
fi
if command -v free >/dev/null 2>&1; then free -b; fi
if command -v swapon >/dev/null 2>&1; then swapon --show --bytes 2>&1 || true; fi
printf '%s\n' '--- /proc/meminfo ---'
grep -E '^(MemTotal|MemFree|MemAvailable|Buffers|Cached|SReclaimable|Shmem|SwapTotal|SwapFree):' /proc/meminfo 2>/dev/null || true
printf 'loadavg='; cat /proc/loadavg 2>/dev/null || true
for pressure in memory io cpu; do
  if [[ -r "/proc/pressure/${pressure}" ]]; then
    printf '%s\n' "--- /proc/pressure/${pressure} ---"
    cat "/proc/pressure/${pressure}" 2>/dev/null || true
  fi
done
printf '%s\n' '--- root filesystem ---'
df -h / 2>&1 || true
if command -v vmstat >/dev/null 2>&1; then vmstat 1 2 2>&1 || true; fi
printf '%s\n' '--- top resident processes (no command arguments) ---'
ps -eo pid,ppid,user,rss,%mem,%cpu,comm --sort=-rss 2>/dev/null | head -n 25 || true

printf '\n===== systemd resource accounting =====\n'
for unit in "$AGENT_UNIT" "$CHROME_UNIT" "$XRAY_UNIT" "$XVFB_UNIT"; do
  printf '\n--- %s ---\n' "$unit"
  systemctl show "$unit" \
    -p MemoryCurrent -p MemoryPeak -p MemoryHigh -p MemoryMax \
    -p TasksCurrent -p OOMPolicy -p NRestarts -p CPUUsageNSec \
    --no-pager 2>/dev/null || true
done
printf 'systemd_oomd='
systemctl is-active systemd-oomd 2>/dev/null || true

printf '\n===== boot history / kernel OOM and stall evidence =====\n'
journalctl --list-boots --no-pager 2>&1 | tail -n 10 || true
for boot in -1 0; do
  printf '\n--- kernel boot=%s (OOM / blocked task / I/O / lockup matches) ---\n' "$boot"
  journalctl -b "$boot" -k --no-pager -n 260 -o short-iso 2>&1 \
    | grep -Ei 'out of memory|oom-kill|oom killer|killed process|memory cgroup out of memory|blocked for more than|hung task|I/O error|buffer I/O|ext4.*error|nvme.*(timeout|reset)|soft lockup|hard lockup|watchdog:|segfault' \
    | tail -n 120 || true
done | redact
printf '\n===== systemd-oomd journal =====\n'
journalctl -u systemd-oomd --since '-24 hours' -n 120 --no-pager -o short-iso 2>&1 | redact || true

printf '\n===== service state =====\n'
for unit in "${UNITS[@]}" "$WATCHDOG_TIMER" "$AUTORELOAD_TIMER"; do
  printf '%s: ' "$unit"
  systemctl is-active "$unit" 2>/dev/null || true
done

printf '\n===== service properties =====\n'
for unit in "$AGENT_UNIT" "$CHROME_UNIT" "$XRAY_UNIT" "$XVFB_UNIT"; do
  printf '\n--- %s ---\n' "$unit"
  systemctl show "$unit" \
    -p ActiveState -p SubState -p MainPID -p ExecMainPID -p ExecMainStatus \
    -p NRestarts -p ActiveEnterTimestamp -p FragmentPath --no-pager 2>/dev/null || true
done

printf '\n===== browser / extension =====\n'
if [[ -L /home/chat2api/.cache/chat2api-chrome-for-testing/chrome ]]; then
  printf 'chrome_link=%s\n' "$(readlink -f /home/chat2api/.cache/chat2api-chrome-for-testing/chrome 2>/dev/null || true)"
fi
if [[ -r "${EXTENSION_DIR}/manifest.json" ]]; then
  printf 'extension_version=%s\n' "$(jq -r '.version // ""' "${EXTENSION_DIR}/manifest.json" 2>/dev/null || true)"
fi
printf 'capacity_control_v35_source=%s\n' "$([[ -r "${EXTENSION_DIR}/background_capacity_control_v35.js" ]] && echo present || echo missing)"
printf 'capacity_control_v36_source=%s\n' "$([[ -r "${EXTENSION_DIR}/background_capacity_control_v36.js" ]] && echo present || echo missing)"
printf 'capacity_capability_v37_source=%s\n' "$([[ -r "${EXTENSION_DIR}/background_capacity_capability_v37.js" ]] && echo present || echo missing)"
printf 'capacity_control_v35_loaded_by_entry=%s\n' "$([[ -r "${EXTENSION_DIR}/background_entry.js" ]] && grep -q 'background_capacity_control_v35.js' "${EXTENSION_DIR}/background_entry.js" && echo yes || echo no)"
printf 'capacity_control_v36_loaded_by_entry=%s\n' "$([[ -r "${EXTENSION_DIR}/background_entry.js" ]] && grep -q 'background_capacity_control_v36.js' "${EXTENSION_DIR}/background_entry.js" && echo yes || echo no)"
printf 'capacity_capability_v37_loaded_by_entry=%s\n' "$([[ -r "${EXTENSION_DIR}/background_entry.js" ]] && grep -q 'background_capacity_capability_v37.js' "${EXTENSION_DIR}/background_entry.js" && echo yes || echo no)"
if [[ -r "${STATE_DIR}/extension-state.env" ]]; then
  printf '%s\n' '--- extension-state.env ---'
  grep -E '^(EXTENSION_VERSION|EXTENSION_FINGERPRINT|GIT_COMMIT|CENTRAL_BUNDLE_SHA256|APPLIED_AT)=' "${STATE_DIR}/extension-state.env" 2>/dev/null || true
fi
for marker in extension-applied.sha256 extension-failed.sha256 extension-central-bundle.sha256; do
  if [[ -r "${STATE_DIR}/${marker}" ]]; then
    printf '%s=%s\n' "${marker}" "$(head -c 80 "${STATE_DIR}/${marker}" 2>/dev/null || true)"
  fi
done
printf 'chrome_processes_for_profile=%s\n' "$(ps -u chat2api -o args= 2>/dev/null | grep -F -- "--user-data-dir=${PROFILE_DIR}" | grep -Ec '[Cc]hrome' || true)"
printf 'cdp_endpoint=%s\n' "$DEBUG_URL"
if curl -fsS --connect-timeout 1 --max-time 2 "${DEBUG_URL}/json/version" >/dev/null 2>&1; then printf 'cdp_status=listening\n'; else printf 'cdp_status=not_listening\n'; fi

printf '\n===== extension service worker runtime / CDP probe =====\n'
run_extension_runtime_probe 2>&1 | redact || true

printf '\n===== recent journal (last 90 minutes, max 600 lines per unit) =====\n'
for unit in "${UNITS[@]}"; do
  printf '\n--- %s ---\n' "$unit"
  journalctl -u "$unit" --since '-90 min' -n 600 --no-pager -o short-iso 2>&1 || true
done | redact


printf '\n===== Worker upgrade execution evidence (read-only sample) =====\n'
run_upgrade_execution_evidence
