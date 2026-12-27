from __future__ import annotations

import io
import json
import logging
import re
import zipfile
import time

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response

from .admin_auth import SESSION_COOKIE


PATCH_VERSION = "0.22.24"
STABLE_TABLE_ASSET = "/assets/chat2api-linux-worker-stable-table-v22-19.js"
BOOTSTRAP_PATH = "/bootstrap/linux-worker.sh"
MAX_DIAGNOSTICS_BYTES = 50 * 1024 * 1024
logger = logging.getLogger("chat2api.worker_diagnostics")


_SECRET_JSON_RE = re.compile(
    r"""(?i)(["'](?:authorization|proxy-authorization|x-worker-token|worker[_-]?token|api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|password|totp[_-]?secret|cookie|set-cookie)["']\s*:\s*")[^"\r\n]*(")"""
)
_SECRET_PLAIN_RE = re.compile(
    r"(?i)(\b(?:x-worker-token|worker[_-]?token|api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|password|totp[_-]?secret)\b\s*[:=]\s*)[^\s,;&]+"
)
_AUTH_RE = re.compile(r"(?i)(\b(?:authorization|proxy-authorization)\s*:\s*(?:bearer|basic)\s+)[^\s,;]+")
_COOKIE_RE = re.compile(r"(?im)(\b(?:cookie|set-cookie)\s*:\s*)[^\r\n]+")
_QUERY_SECRET_RE = re.compile(r"(?i)([?&](?:access_token|refresh_token|token|api_key|signature|sig)=)[^&\s]+")
_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.DOTALL,
)


def _redact_diagnostic_text(value: str) -> str:
    """Remove credentials and session material before logs leave the Worker/device."""
    text = str(value or "")
    text = _PRIVATE_KEY_RE.sub("[REDACTED PRIVATE KEY]", text)
    text = _AUTH_RE.sub(r"\1[REDACTED]", text)
    text = _COOKIE_RE.sub(r"\1[REDACTED]", text)
    text = _SECRET_JSON_RE.sub(r"\1[REDACTED]\2", text)
    text = _SECRET_PLAIN_RE.sub(r"\1[REDACTED]", text)
    text = _QUERY_SECRET_RE.sub(r"\1[REDACTED]", text)
    return text



def _upgrade_control_plane_evidence(worker: dict) -> dict:
    """Safe metadata-only view; never turn an ACK into a device receipt."""
    from .server_worker_sync_patch import _public_schedule_receipt

    metadata = worker.get("metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    sync = metadata.get("server_update_sync")
    sync = sync if isinstance(sync, dict) else {}
    upgrade = metadata.get("worker_upgrade")
    upgrade = upgrade if isinstance(upgrade, dict) else {}

    def commit(value):
        return value if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value) else None

    def timestamp(value):
        return value if isinstance(value, str) and re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})", value
        ) else None

    def choice(value, allowed):
        return value if isinstance(value, str) and value in allowed else None

    attempts = sync.get("attempts")
    percent = upgrade.get("percent")
    return {
        "evidence_scope": "server-record-only-not-physical-start-or-terminal",
        "target_commit": commit(sync.get("target_commit")),
        "scheduled_commit": commit(sync.get("scheduled_commit")),
        "attempts": attempts if type(attempts) is int and 0 <= attempts <= 1000000 else None,
        "sync_state": choice(sync.get("state"), {
            "queued", "scheduled", "running", "failed", "synced", "pending-offline",
            "manual-repair-required", "shared-host-waiting", "busy",
        }),
        "upgrade_state": choice(upgrade.get("state"), {"queued", "running", "failed", "succeeded", "unsupported"}),
        "upgrade_stage": choice(upgrade.get("stage"), {
            "queued", "scheduled", "server-update-sync", "drain-deferred", "control-plane", "one-time-enable",
            "schedule", "stale-timeout", "shared-host-waiting", "starting", "download", "system-check", "cleanup",
            "packages", "worker-bundle", "python", "xray", "enrollment", "systemd", "health", "shared-slots",
            "complete", "completed", "failed", "running",
        }),
        "upgrade_percent": percent if type(percent) is int and 0 <= percent <= 100 else None,
        "upgrade_started_at": timestamp(upgrade.get("started_at")),
        "upgrade_updated_at": timestamp(upgrade.get("updated_at")),
        "schedule_receipt": _public_schedule_receipt(sync),
    }


async def _response_bytes(response: Response) -> bytes:
    body = getattr(response, "body", None)
    if body is not None:
        return bytes(body)
    chunks: list[bytes] = []
    iterator = getattr(response, "body_iterator", None)
    if iterator is not None:
        async for chunk in iterator:
            chunks.append(chunk.encode() if isinstance(chunk, str) else bytes(chunk))
    return b"".join(chunks)


def _patch_bootstrap(text: str) -> str:
    # The historical bootstrap source still carries the previous Agent label;
    # the served installer deploys the Agent from the verified central bundle.
    text = text.replace('agent_version:"0.3.2"', 'agent_version:"0.3.3"')

    proxy_install = 'install -o root -g root -m 755 "$WORKER_DIR/scripts/linux_worker_proxy_apply.sh" /usr/local/sbin/chat2api-worker-proxy-apply'
    diagnostics_install = proxy_install + '\ninstall -o root -g root -m 755 "$WORKER_DIR/scripts/linux_worker_diagnostics.sh" /usr/local/sbin/chat2api-worker-diagnostics'
    if "/usr/local/sbin/chat2api-worker-diagnostics" not in text and proxy_install in text:
        text = text.replace(proxy_install, diagnostics_install, 1)

    cleanup = "rm -f /usr/local/sbin/chat2api-linux-worker-watchdog /usr/local/sbin/chat2api-linux-extension-autoreload /usr/local/sbin/chat2api-worker-proxy-apply"
    cleanup_new = cleanup + " /usr/local/sbin/chat2api-worker-diagnostics"
    if cleanup in text and cleanup_new not in text:
        text = text.replace(cleanup, cleanup_new, 1)

    sudo_line = "chat2api ALL=(root) NOPASSWD: /bin/systemctl restart chat2api-chrome.service, /bin/systemctl restart chat2api-xray.service, /bin/systemctl restart chat2api-xvfb.service, /usr/local/sbin/chat2api-worker-proxy-apply"
    sudo_new = sudo_line + ", /usr/local/sbin/chat2api-worker-diagnostics"
    if sudo_line in text and sudo_new not in text:
        text = text.replace(sudo_line, sudo_new, 1)
    return text


def _patch_stable_table(text: str) -> str:
    marker = "data-worker-diagnostics-v2222"
    if marker in text:
        text = text.replace(
            "下载该 Worker 最近 30 分钟的服务状态与运行日志",
            "下载该 Worker 最近 90 分钟日志、扩展 Service Worker 运行态与服务端关联诊断",
        )
        return text

    delete_block = '''        if (row.worker_id && !cells[11].querySelector("[data-worker-delete-v2219]")) {
          const remove = document.createElement("button");'''
    diagnostics_block = '''        if (row.worker_id && !cells[11].querySelector("[data-worker-diagnostics-v2222]")) {
          const diagnostics = document.createElement("button");
          diagnostics.className = "action";
          diagnostics.type = "button";
          diagnostics.textContent = "诊断日志";
          diagnostics.dataset.workerDiagnosticsV2222 = String(row.worker_id);
          diagnostics.dataset.workerName = String(row.name || row.hostname || row.worker_id);
          diagnostics.title = "下载该 Worker 最近 90 分钟日志、扩展 Service Worker 运行态与服务端关联诊断";
          cells[11].appendChild(diagnostics);
        }
        if (row.worker_id && !cells[11].querySelector("[data-worker-delete-v2219]")) {
          const remove = document.createElement("button");'''
    if delete_block in text:
        text = text.replace(delete_block, diagnostics_block, 1)

    pairing_line = '''      const pairing = event.target.closest?.("[data-worker-pairing-v2219]");'''
    handler = '''      const diagnostics = event.target.closest?.("[data-worker-diagnostics-v2222]");
      if (diagnostics) {
        event.preventDefault();
        event.stopImmediatePropagation();
        const workerId = String(diagnostics.dataset.workerDiagnosticsV2222 || "");
        if (!workerId) return;
        const original = diagnostics.textContent;
        diagnostics.disabled = true;
        diagnostics.textContent = "生成中…";
        fetch(`/api/admin/linux-worker/${encodeURIComponent(workerId)}/diagnostics/logs`, {credentials:"same-origin",cache:"no-store"}).then(async response => {
          if (!response.ok) throw new Error((await response.text()) || `HTTP ${response.status}`);
          const blob = await response.blob();
          const filename = `chat2api-worker-${workerId}-diagnostics.zip`;
          const url = URL.createObjectURL(blob);
          const anchor = document.createElement("a");
          anchor.href = url;
          anchor.download = filename;
          document.body.appendChild(anchor);
          anchor.click();
          anchor.remove();
          setTimeout(() => URL.revokeObjectURL(url), 1200);
          diagnostics.textContent = "已下载";
          diagnostics.title = "Worker 诊断 ZIP 已下载";
          setTimeout(() => {
            if (diagnostics.isConnected) {
              diagnostics.disabled = false;
              diagnostics.textContent = original;
            }
          }, 1600);
        }).catch(error => {
          diagnostics.disabled = false;
          diagnostics.textContent = original;
          alert(`诊断日志获取失败：${error.message}`);
        });
        return;
      }
      const pairing = event.target.closest?.("[data-worker-pairing-v2219]");'''
    if pairing_line in text:
        text = text.replace(pairing_line, handler, 1)
    return text


def _safe_window_manager_diagnostics(value: object) -> dict | None:
    """Keep close-causality evidence in diagnostics without exporting screenshots or route keys."""
    if not isinstance(value, dict):
        return None

    integer_fields = {
        "window_no", "window_id", "tab_id", "sequence", "at_ms",
        "opened_at_ms", "lease_until_ms", "ready_at_ms", "last_seen_at_ms",
        "closed_at_ms", "close_after_ms",
    }
    string_limits = {
        "type": 32,
        "status": 32,
        "source": 80,
        "request_id": 160,
        "last_terminal_request_id": 160,
        "last_rotation_reason": 160,
        "close_reason": 200,
        "opened_at": 48,
        "closed_at": 48,
    }

    def safe_rows(rows: object, limit: int) -> list[dict]:
        if not isinstance(rows, list):
            return []
        result: list[dict] = []
        for row in rows[:limit]:
            if not isinstance(row, dict):
                continue
            clean: dict = {}
            for field in integer_fields:
                raw = row.get(field)
                if isinstance(raw, bool) or raw is None:
                    continue
                try:
                    clean[field] = int(raw)
                except (TypeError, ValueError, OverflowError):
                    continue
            for field, max_length in string_limits.items():
                raw = row.get(field)
                if isinstance(raw, str) and raw:
                    clean[field] = raw[:max_length]
            if clean:
                result.append(clean)
        return result

    def safe_int(field: str) -> int | None:
        raw = value.get(field)
        if isinstance(raw, bool) or raw is None:
            return None
        try:
            return int(raw)
        except (TypeError, ValueError, OverflowError):
            return None

    def safe_text(field: str, limit: int = 100) -> str | None:
        raw = value.get(field)
        return raw[:limit] if isinstance(raw, str) and raw else None

    result = {
        "revision": safe_int("revision") or 0,
        "policy": safe_text("policy"),
        "logical_route_authority": safe_text("logical_route_authority"),
        "window_decision_authority": safe_text("window_decision_authority"),
        "persistent_window_pool": value.get("persistent_window_pool") is True,
        "persistent_window_pool_revision": safe_int("persistent_window_pool_revision"),
        "persistent_window_target": safe_int("persistent_window_target"),
        "standby_semantics_revision": safe_int("standby_semantics_revision"),
        "standby_excludes_routed_windows": value.get("standby_excludes_routed_windows") is True,
        "prewarmed_windows": value.get("prewarmed_windows") is True,
        "speculative_windows": value.get("speculative_windows") is True,
        "standby_count": safe_int("standby_count") or 0,
        "leased_count": safe_int("leased_count") or 0,
        "in_use_count": safe_int("in_use_count") or 0,
        "active": safe_rows(value.get("active"), 32),
        "closed": safe_rows(value.get("closed"), 80),
        "events": safe_rows(value.get("events"), 120),
        "updated_at_ms": safe_int("updated_at_ms"),
    }
    return {key: item for key, item in result.items() if item is not None}


def _safe_live_proxy_probe(value: object) -> dict | None:
    if not isinstance(value, dict):
        return None
    allowed = {"network_access", "chatgpt_home", "conversation_route", "sentinel_route"}
    probes: list[dict] = []
    raw_probes = value.get("probes")
    if isinstance(raw_probes, list):
        for item in raw_probes[:8]:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "")[:80]
            if name not in allowed:
                continue
            try:
                curl_exit = max(0, min(255, int(item.get("curl_exit") or 0)))
            except (TypeError, ValueError):
                curl_exit = 255
            probes.append({
                "name": name,
                "ok": item.get("ok") is True,
                "http_status": str(item.get("http_status") or "000")[:8],
                "curl_exit": curl_exit,
                "connect_s": str(item.get("connect_s") or "")[:24],
                "tls_s": str(item.get("tls_s") or "")[:24],
                "total_s": str(item.get("total_s") or "")[:24],
            })
    return {
        "ok": value.get("ok") is True,
        "generation_backend_ready": value.get("generation_backend_ready") is True,
        "http_status": str(value.get("http_status") or "000")[:8],
        "error": str(value.get("error") or "")[:120] or None,
        "failed_probes": [item["name"] for item in probes if item["ok"] is not True],
        "probes": probes,
    }


def _safe_generation_backend_health(value: object) -> dict | None:
    if not isinstance(value, dict) or not isinstance(value.get("ready"), bool):
        return None
    try:
        checked = max(0, int(value.get("checked_at_epoch") or 0))
    except (TypeError, ValueError):
        checked = 0
    try:
        age = max(0, int(value.get("age_seconds") or 0))
    except (TypeError, ValueError):
        age = 0
    allowed = {"network_access", "chatgpt_home", "conversation_route", "sentinel_route"}
    probes: list[dict] = []
    raw_probes = value.get("probes")
    if isinstance(raw_probes, list):
        for item in raw_probes[:8]:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "")[:80]
            if name not in allowed:
                continue
            try:
                curl_exit = max(0, min(255, int(item.get("curl_exit") or 0)))
            except (TypeError, ValueError):
                curl_exit = 255
            probes.append({
                "name": name,
                "ok": item.get("ok") is True,
                "http_status": str(item.get("http_status") or "000")[:8],
                "curl_exit": curl_exit,
                "connect_s": str(item.get("connect_s") or "")[:24],
                "tls_s": str(item.get("tls_s") or "")[:24],
                "total_s": str(item.get("total_s") or "")[:24],
            })
    return {
        "ready": value.get("ready") is True,
        "checked_at_epoch": checked,
        "age_seconds": age,
        "fresh": value.get("fresh") is True,
        "source": str(value.get("source") or "")[:120],
        "failed_probes": [item["name"] for item in probes if item["ok"] is not True],
        "probes": probes,
    }


def _safe_extension_metadata(metadata: dict) -> dict:
    prefixes = (
        "extension_control_",
        "extension_runtime_",
        "reserve_window_",
        "network_probe_",
        "network_country_",
        "chatgpt_login_",
        "linux_worker_",
    )
    exact = {
        "extension_version",
        "account_type",
        "platform",
        "arch",
        "status",
        "device_id",
        "extension_id",
        "worker_id",
    }
    safe = {
        str(key): value
        for key, value in metadata.items()
        if str(key) in exact or str(key).startswith(prefixes)
    }
    # The observer already records window creation/removal causes and request IDs.
    # Preserve that bounded event history in diagnostics, but never export route
    # keys or screenshot_data_url values from the raw observer records.
    window_manager = _safe_window_manager_diagnostics(metadata.get("window_manager_v90"))
    if window_manager is not None:
        safe["window_manager_v90"] = window_manager
    return safe


def _server_runtime_for_worker(app: FastAPI, worker_id: str, client_id: str) -> str:
    store = getattr(app.state, "runtime_logs", None)
    if store is None:
        return "Server runtime log store is unavailable on this deployment.\n"
    rows = store.query(limit=2000).get("data", [])
    selected: list[dict] = []
    for row in reversed(rows):
        text = json.dumps(row, ensure_ascii=False, default=str)
        if worker_id in text or (client_id and client_id in text):
            selected.append(row)
    if not selected:
        return "No matching server runtime entries for this Worker in the current log buffer.\n"
    return _redact_diagnostic_text("\n".join(json.dumps(row, ensure_ascii=False, default=str) for row in selected) + "\n")


def _pairing_evidence(
    *,
    worker_id: str,
    client_id: str,
    worker: dict,
    extension_state: dict,
    worker_log: str,
    server_runtime: str,
) -> str:
    worker_lines = [
        line
        for line in worker_log.splitlines()
        if "pairing" in line.lower() or "worker-bind" in line.lower()
    ]
    server_tokens = (
        "chatgpt login detected",
        "extension detected",
        "pairing matched",
        "binding completed",
        "pairing_id=",
    )
    server_lines = [
        line
        for line in server_runtime.splitlines()
        if any(token in line.lower() for token in server_tokens)
    ]
    metadata = dict(extension_state.get("metadata") or {})
    current = {
        "worker_id": worker_id,
        "client_id": client_id or None,
        "online": bool(extension_state.get("online")),
        "connection_enabled": bool(extension_state.get("connection_enabled")),
        "worker_extension_client_id": worker.get("extension_client_id") or None,
        "pairing_id": metadata.get("linux_worker_pairing_id") or worker.get("pairing_id") or None,
        "binding_source": metadata.get("linux_worker_binding_source") or None,
        "binding_version": metadata.get("linux_worker_binding_version") or None,
        "chatgpt_login_state": metadata.get("chatgpt_login_state") or None,
        "chatgpt_login_confidence": metadata.get("chatgpt_login_confidence") or None,
        "extension_status": metadata.get("status") or None,
    }

    sections = [
        "[worker-bounded-window]",
        *(worker_lines or ["No pairing/worker-bind lines in the Worker's bounded 90-minute window."]),
        "",
        "[server-current-binding]",
        json.dumps(current, ensure_ascii=False, indent=2, default=str),
        "",
        "[server-runtime-pairing-events]",
        *(server_lines or ["No pairing lifecycle events retained in the current server runtime buffer."]),
        "",
    ]
    return "\n".join(sections)


def install_linux_worker_diagnostics_patch(app: FastAPI) -> FastAPI:
    if getattr(app.state, "linux_worker_diagnostics_patch_installed", False):
        return app
    app.state.linux_worker_diagnostics_patch_installed = True

    def admin(request: Request) -> None:
        sessions = getattr(app.state, "admin_sessions", None)
        if not sessions or not sessions.authenticate(request.cookies.get(SESSION_COOKIE)):
            raise HTTPException(401, "Administrator session required")

    @app.get("/api/admin/linux-worker/{worker_id}/diagnostics/logs")
    async def download_linux_worker_diagnostics(worker_id: str, request: Request) -> Response:
        admin(request)
        logger.info("Worker diagnostics requested worker_id=%s", worker_id, extra={"worker_id": worker_id})
        try:
            workers = app.state.linux_workers
            worker = workers.data.get("workers", {}).get(worker_id) or {}
            client_id = str(worker.get("extension_client_id") or "")
            command = await app.state.send_linux_worker_command(worker_id, "get_logs", {}, wait=True, timeout=50)
            result = command.get("result") if isinstance(command, dict) else None
            if not isinstance(result, dict) or not result.get("ok"):
                raise HTTPException(502, str((result or {}).get("error") or "Worker diagnostics failed")[:320])
            raw = _redact_diagnostic_text(str(result.get("logs") or "")).encode("utf-8")[-MAX_DIAGNOSTICS_BYTES:]
            if not raw:
                raise HTTPException(502, "Worker returned empty diagnostics")

            categories = {
                "worker-runtime.log": ("chat2api-worker-agent",),
                "worker-upgrade-evidence.log": ("upgrade_evidence_",),
                "chrome.log": ("chat2api-chrome",),
                "xvfb.log": ("chat2api-xvfb",),
                "extension-sync.log": ("extension", "bridge"),
                "extension-runtime.log": (
                    "extension service worker runtime",
                    "runtime_before=",
                    "runtime_after=",
                    "runtime_events=",
                    "report_trigger=",
                    "probe_status=",
                    "capacity_control_",
                    "capacity_capability_",
                ),
            }
            text_log = raw.decode("utf-8", errors="replace")
            registry_item = app.state.registry.clients.get(client_id) if client_id else None
            registry_metadata = dict(getattr(registry_item, "metadata", {}) or {}) if registry_item else {}
            worker_metadata = worker.get("metadata") if isinstance(worker.get("metadata"), dict) else {}
            worker_generation_health = _safe_generation_backend_health(
                worker_metadata.get("generation_backend_health")
            )
            live_proxy_probe: dict | None = None
            try:
                # Reuse the existing Agent test_proxy command. This is an
                # on-demand diagnostic only; it does not alter health admission
                # state or restart Xray/Chrome.
                probe_command = await app.state.send_linux_worker_command(
                    worker_id, "test_proxy", {}, wait=True, timeout=40
                )
                probe_result = probe_command.get("result") if isinstance(probe_command, dict) else None
                live_proxy_probe = _safe_live_proxy_probe(probe_result)
                if live_proxy_probe is None:
                    probe_error_text = (
                        str(probe_result.get("error") or "")
                        if isinstance(probe_result, dict) else ""
                    )
                    live_proxy_probe = {
                        "ok": False,
                        "error": probe_error_text[:120] or "proxy_probe_result_unavailable",
                        "probes": [],
                        "failed_probes": [],
                    }
            except Exception as probe_error:
                live_proxy_probe = {
                    "ok": False,
                    "error": str(probe_error)[:120] or "proxy_probe_command_failed",
                    "probes": [],
                    "failed_probes": [],
                }
            extension_state = {
                "worker_id": worker_id,
                "client_id": client_id or None,
                "online": bool(client_id and client_id in app.state.registry.sockets),
                "connection_enabled": bool(getattr(registry_item, "connection_enabled", False)) if registry_item else False,
                "version": getattr(registry_item, "version", None) if registry_item else None,
                "metadata": _safe_extension_metadata(registry_metadata),
                "worker_generation_backend_health": worker_generation_health,
                "worker_generation_backend_live_probe": live_proxy_probe,
            }
            server_runtime = _server_runtime_for_worker(app, worker_id, client_id)
            pairing_evidence = _pairing_evidence(
                worker_id=worker_id,
                client_id=client_id,
                worker=worker,
                extension_state=extension_state,
                worker_log=text_log,
                server_runtime=server_runtime,
            )

            output = io.BytesIO()
            with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                for filename, needles in categories.items():
                    lines = [line for line in text_log.splitlines() if any(needle in line.lower() for needle in needles)]
                    archive.writestr(filename, "\n".join(lines) + ("\n" if lines else "No matching entries in the bounded diagnostic window.\n"))
                archive.writestr("worker-upgrade-control-plane.json", json.dumps(_upgrade_control_plane_evidence(worker), ensure_ascii=False, indent=2))
                archive.writestr("pairing.log", _redact_diagnostic_text(pairing_evidence))
                archive.writestr("server-extension-state.json", _redact_diagnostic_text(json.dumps(extension_state, ensure_ascii=False, indent=2, default=str)))
                archive.writestr(
                    "worker-generation-proxy-probe.json",
                    json.dumps({
                        "captured_at_epoch": int(time.time()),
                        "source": "on-demand Linux Worker test_proxy command",
                        "cached_health": worker_generation_health,
                        "live_probe": live_proxy_probe,
                    }, ensure_ascii=False, indent=2, default=str),
                )
                archive.writestr("server-runtime.log", server_runtime)
                archive.writestr("diagnostics-full.log", raw)
            payload = output.getvalue()
            logger.info(
                "Worker diagnostics completed worker_id=%s client_id=%s bytes=%d",
                worker_id,
                client_id or "-",
                len(payload),
                extra={"worker_id": worker_id, "client_id": client_id or None},
            )
            return Response(payload, media_type="application/zip", headers={
                "Content-Disposition": f'attachment; filename="chat2api-worker-{worker_id}-diagnostics.zip"',
                "Cache-Control": "no-store",
            })
        except HTTPException:
            logger.warning("Worker diagnostics failed worker_id=%s", worker_id, exc_info=True, extra={"worker_id": worker_id})
            raise
        except Exception as exc:
            logger.exception("Worker diagnostics failed worker_id=%s", worker_id, extra={"worker_id": worker_id})
            raise HTTPException(500, "Unable to collect Worker diagnostics") from exc

    @app.get("/api/admin/linux-devices/{device_id}/diagnostics/logs")
    async def download_linux_device_diagnostics(device_id: str, request: Request) -> Response:
        admin(request)
        installs = app.state.linux_worker_installs.list_admin()
        device_install = next((
            row for row in installs
            if str((row.get("metadata") or {}).get("device_id") or row.get("install_id") or "") == device_id
            and int((row.get("metadata") or {}).get("device_authority_revision") or 0) == 124
            and str((row.get("metadata") or {}).get("install_kind") or "") == "device"
        ), None)
        if not device_install:
            raise HTTPException(404, "Linux 设备不存在")
        primary_id = str(device_install.get("worker_id") or "")
        if not primary_id:
            raise HTTPException(409, "设备尚未完成首次 Worker 注册，当前没有可采集的主 Worker")
        related = []
        for worker in app.state.linux_workers.list_public():
            metadata = worker.get("metadata") if isinstance(worker.get("metadata"), dict) else {}
            worker_id = str(worker.get("worker_id") or "")
            if worker_id == primary_id or (str(metadata.get("device_id_v124") or "") == device_id and str(metadata.get("controller_worker_id") or "") == primary_id and str(metadata.get("device_controller_revision")) in {"127", "130"}):
                if not worker.get("revoked_at"): related.append(dict(worker))
        related.sort(key=lambda row: int(((row.get("metadata") or {}).get("worker_slot") or (1 if row.get("worker_id") == primary_id else 999))))
        if not related: raise HTTPException(404, "设备没有可导出的 Worker 记录")
        logger.info("Linux device diagnostics requested device_id=%s workers=%d", device_id, len(related))
        output = io.BytesIO()
        summary = {"device_id": device_id, "device_name": str((device_install.get("metadata") or {}).get("device_name") or device_install.get("name") or "Linux 设备"), "captured_at_epoch": int(time.time()), "worker_count": len(related), "workers": []}
        total_bytes = 0
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for worker in related:
                worker_id = str(worker.get("worker_id") or "")
                metadata = worker.get("metadata") if isinstance(worker.get("metadata"), dict) else {}
                slot = int(metadata.get("worker_slot") or (1 if worker_id == primary_id else 0))
                prefix = "workers/slot-{0}-{1}".format(slot, worker_id)
                client_id = str(worker.get("extension_client_id") or "")
                registry_item = app.state.registry.clients.get(client_id) if client_id else None
                item = {"worker_id": worker_id, "worker_slot": slot, "status": worker.get("status"), "last_seen_at": worker.get("last_seen_at"), "extension_client_id": client_id or None, "provision_state": metadata.get("provision_state"), "provision_last_error": metadata.get("provision_last_error"), "online": bool(client_id and client_id in app.state.registry.sockets), "extension_version": getattr(registry_item, "version", None) if registry_item else None, "connection_enabled": bool(getattr(registry_item, "connection_enabled", False)) if registry_item else False, "log_status": "not_collected"}
                try:
                    # The primary Agent owns the controller journal and therefore
                    # contains the provision_worker stage markers for every child.
                    # A not-yet-registered child has no command route of its own;
                    # do not wait 35 seconds per pending slot during device export.
                    can_collect = worker_id == primary_id or item["online"]
                    if not can_collect:
                        item["log_status"] = "bridge_offline_or_not_registered"
                    else:
                        command = await app.state.send_linux_worker_command(worker_id, "get_logs", {}, wait=True, timeout=35)
                        result = command.get("result") if isinstance(command, dict) else None
                        if not isinstance(result, dict) or result.get("ok") is not True:
                            item["log_status"] = "command_failed"
                            item["error"] = str((result or {}).get("error") or "Worker diagnostics command failed")[:240] if isinstance(result, dict) else "Worker diagnostics command returned no result"
                        else:
                            raw = _redact_diagnostic_text(str(result.get("logs") or "")).encode("utf-8")
                            remaining = max(0, MAX_DIAGNOSTICS_BYTES - total_bytes)
                            raw = raw[-remaining:] if remaining else b""
                            if raw:
                                archive.writestr(prefix + "/diagnostics-full.log", raw)
                                total_bytes += len(raw)
                                item["log_status"] = "collected"
                                item["log_bytes"] = len(raw)
                            else: item["log_status"] = "empty_or_export_limit_reached"
                    try: archive.writestr(prefix + "/server-runtime.log", _server_runtime_for_worker(app, worker_id, client_id))
                    except Exception as runtime_error: archive.writestr(prefix + "/server-runtime-error.txt", str(type(runtime_error).__name__))
                except Exception as exc:
                    item["log_status"] = "collection_error"
                    item["error"] = "{0}: {1}".format(type(exc).__name__, str(exc)[:200])
                summary["workers"].append(item)
                archive.writestr(prefix + "/worker-upgrade-control-plane.json", json.dumps(_upgrade_control_plane_evidence(worker), ensure_ascii=False, indent=2))
                archive.writestr(prefix + "/worker-server-state.json", _redact_diagnostic_text(json.dumps(item, ensure_ascii=False, indent=2)))
            archive.writestr("device-summary.json", _redact_diagnostic_text(json.dumps(summary, ensure_ascii=False, indent=2, default=str)))
            archive.writestr("README.txt", "Per-Worker logs are collected on demand. Missing logs are recorded in device-summary.json; a pending Worker may not yet have an extension connection.")
        payload = output.getvalue()
        logger.info("Linux device diagnostics completed device_id=%s workers=%d bytes=%d", device_id, len(related), len(payload))
        return Response(payload, media_type="application/zip", headers={"Content-Disposition": 'attachment; filename="chat2api-device-{0}-diagnostics.zip"'.format(device_id), "Cache-Control": "no-store"})

    @app.middleware("http")
    async def linux_worker_diagnostics_ui(request: Request, call_next):
        response = await call_next(request)
        path = request.url.path
        if path not in {BOOTSTRAP_PATH, STABLE_TABLE_ASSET}:
            return response

        raw = await _response_bytes(response)
        text = raw.decode("utf-8", errors="replace")
        if path == BOOTSTRAP_PATH:
            text = _patch_bootstrap(text)
            media_type = "text/x-shellscript"
        else:
            text = _patch_stable_table(text)
            media_type = "application/javascript"
        headers = {
            key: value
            for key, value in response.headers.items()
            if key.lower() not in {"content-length", "content-type"}
        }
        headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
        return Response(text, status_code=response.status_code, media_type=media_type, headers=headers)

    return app
