"""Independent on-demand Linux Worker resource diagnostics and ZIP export."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import time
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response

from .admin_auth import SESSION_COOKIE
from .private_storage import (
    ensure_private_directory, open_private_regular_file, write_private_bytes_atomic,
)

WORKER_ID = re.compile(r"^wrk_[A-Za-z0-9_-]{6,100}$")
EXT_WORKER_ID = re.compile(r"^ext_[A-Za-z0-9_-]{5,120}$")
JOB_ID = re.compile(r"^[a-f0-9]{32}$")
MONITOR_VMSTAT_COUNTERS = (
    "pswpin", "pswpout", "pgmajfault", "pgscan_kswapd",
    "pgscan_direct", "pgsteal_kswapd", "pgsteal_direct", "oom_kill",
)
MONITOR_CGROUP_EVENTS = ("high", "max", "oom", "oom_kill", "oom_group_kill")
VERSION = re.compile(rb'(?m)^VERSION\s*=\s*"([0-9]+\.[0-9]+\.[0-9]+)"')
TOOL_ID = "worker-resource-diagnostic"
REPOSITORY = "b8vipvip/chat2api"
MAX_TOOL_BYTES = 300_000
MAX_ARCHIVE_BYTES = 20 * 1024 * 1024
MAX_RESULT_BYTES = 450_000
MIN_CONTROLLER_REVISION = 130
MAX_MONITOR_SAMPLES = 720
MAX_MONITOR_SECONDS = 3 * 60 * 60
MONITOR_INTERVAL_SECONDS = 15
MONITOR_STALE_SECONDS = 60


def monitor_event_deltas(samples: list[dict]) -> dict:
    """Compare cumulative host/kernel counters across a device-monitor session."""
    if not isinstance(samples, list) or len(samples) < 2:
        return {"sample_count": len(samples) if isinstance(samples, list) else 0,
                "vmstat": {}, "cgroups": {}, "observed_event_count": 0}
    first, last = samples[0], samples[-1]
    def delta(a, b):
        try:
            start, end = int(a), int(b)
        except (TypeError, ValueError):
            return None
        return end - start if end >= start else None
    vmstat = {}
    for key in MONITOR_VMSTAT_COUNTERS:
        value = delta((first.get("vmstat_counters") or {}).get(key),
                      (last.get("vmstat_counters") or {}).get(key))
        if value is not None:
            vmstat[key] = value
    cgroups = {}
    first_groups = first.get("cgroups") if isinstance(first.get("cgroups"), dict) else {}
    last_groups = last.get("cgroups") if isinstance(last.get("cgroups"), dict) else {}
    for unit in sorted(set(first_groups) | set(last_groups)):
        before = first_groups.get(unit) if isinstance(first_groups.get(unit), dict) else {}
        after = last_groups.get(unit) if isinstance(last_groups.get(unit), dict) else {}
        events = {}
        for key in MONITOR_CGROUP_EVENTS:
            before_events = before.get("events") if isinstance(before.get("events"), dict) else {}
            after_events = after.get("events") if isinstance(after.get("events"), dict) else {}
            value = delta(before_events.get(key, 0), after_events.get(key, 0))
            if value is not None:
                events[key] = value
        if events:
            cgroups[unit] = events
    # Prefer the host kernel OOM counter. Cgroup oom_kill is a corroborating
    # source and must not be added again to the same system-wide event count.
    observed = vmstat.get("oom_kill")
    if observed is None:
        observed = sum(int(events.get("oom_kill") or 0) for events in cgroups.values())
    observed = int(observed or 0)
    return {"sample_count": len(samples), "vmstat": vmstat,
            "cgroups": cgroups, "observed_event_count": observed}


def install_worker_resource_diagnostics(app: FastAPI) -> FastAPI:
    if getattr(app.state, "worker_resource_diagnostics_installed", False):
        return app
    app.state.worker_resource_diagnostics_installed = True
    root = Path(app.state.settings.data_dir) / "worker_resource_diagnostics"
    ensure_private_directory(root)
    tasks: dict[str, asyncio.Task] = {}
    locks: dict[str, str] = {}

    def authorize(request: Request) -> None:
        token = str(request.headers.get("authorization") or "")
        master = str(app.state.settings.api_key or "")
        if master and secrets.compare_digest(token, "Bearer " + master):
            return
        sessions = getattr(app.state, "admin_sessions", None)
        if sessions and sessions.authenticate(request.cookies.get(SESSION_COOKIE)):
            return
        raise HTTPException(401, "Administrator authentication required")

    def tool_source() -> tuple[bytes, dict]:
        path = Path(__file__).parents[1] / "scripts" / "linux_worker_resource_diagnostic.py"
        try:
            data = path.read_bytes()
        except OSError:
            raise HTTPException(503, "Resource diagnostic tool source is unavailable") from None
        if not 0 < len(data) <= MAX_TOOL_BYTES:
            raise HTTPException(503, "Resource diagnostic tool source size is invalid")
        match = VERSION.search(data)
        if not match:
            raise HTTPException(503, "Resource diagnostic tool version is missing")
        try:
            compile(data.decode("utf-8"), str(path), "exec")
        except (SyntaxError, UnicodeError, ValueError):
            raise HTTPException(503, "Resource diagnostic tool source is invalid") from None
        manifest = {
            "tool_id": TOOL_ID,
            "version": match.group(1).decode("ascii"),
            "sha256": hashlib.sha256(data).hexdigest(),
            "bytes": len(data),
            "filename": path.name,
            "source": "chat2api-main-worker-tool",
            "repository": REPOSITORY,
            "branch": "main",
        }
        return data, manifest

    def safe_number(value, integer=False):
        try:
            number = int(value) if integer else float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        if isinstance(number, float):
            if number != number or number in (float("inf"), float("-inf")):
                return None
            return round(number, 2)
        return number if number >= 0 else None

    def safe_nested_resources(row: dict) -> dict:
        result = {}
        vmstat = row.get("vmstat_counters")
        if isinstance(vmstat, dict):
            result["vmstat_counters"] = {
                key: safe_number(value, integer=True)
                for key, value in vmstat.items()
                if key in MONITOR_VMSTAT_COUNTERS and safe_number(value, integer=True) is not None
            }
        disk = row.get("disk_root")
        if isinstance(disk, dict):
            result["disk_root"] = {
                key: safe_number(disk.get(key), integer=key.endswith("_bytes"))
                for key in ("total_bytes", "used_bytes", "free_bytes", "used_percent")
                if safe_number(disk.get(key), integer=key.endswith("_bytes")) is not None
            }
        groups = row.get("cgroups")
        if isinstance(groups, dict):
            safe_groups = {}
            for unit, group in list(groups.items())[:80]:
                if not re.fullmatch(r"chat2api-[A-Za-z0-9_-]{1,80}[.]service", str(unit)) or not isinstance(group, dict):
                    continue
                item = {}
                for key in ("current_bytes", "peak_bytes", "max_bytes"):
                    value = safe_number(group.get(key), integer=True)
                    if value is not None:
                        item[key] = value
                events = group.get("events")
                if isinstance(events, dict):
                    item["events"] = {
                        key: safe_number(value, integer=True)
                        for key, value in events.items()
                        if key in MONITOR_CGROUP_EVENTS + ("low",) and safe_number(value, integer=True) is not None
                    }
                if item:
                    safe_groups[str(unit)] = item
            result["cgroups"] = safe_groups
        return result

    def safe_history(rows) -> list[dict]:
        result = []
        if not isinstance(rows, list):
            return result
        allowed_float = (
            "memory_available_percent", "swap_used_percent", "load_average_1m",
            "cpu_utilization_percent", "cpu_psi_some_avg10_percent", "cpu_psi_full_avg10_percent",
            "memory_psi_some_avg10_percent", "memory_psi_full_avg10_percent",
            "io_psi_some_avg10_percent", "io_psi_full_avg10_percent",
        )
        allowed_int = (
            "sampled_at_epoch", "memory_total_bytes", "memory_available_bytes",
            "swap_total_bytes", "swap_free_bytes",
        )
        for row in rows[-120:]:
            if not isinstance(row, dict):
                continue
            item = {"health": str(row.get("health") or "unknown")[:16]}
            for key in allowed_float:
                value = safe_number(row.get(key))
                if value is not None:
                    item[key] = value
            for key in allowed_int:
                value = safe_number(row.get(key), integer=True)
                if value is not None:
                    item[key] = value
            item.update(safe_nested_resources(row))
            if item.get("sampled_at_epoch"):
                result.append(item)
        return result

    def safe_current(resources) -> dict:
        if not isinstance(resources, dict):
            return {}
        keys = (
            "schema_version", "sampled_at_epoch", "health", "reasons",
            "memory_total_bytes", "memory_available_bytes", "memory_available_percent",
            "memory_available_source", "swap_total_bytes", "swap_free_bytes",
            "swap_used_percent", "load_average_1m", "cpu_utilization_percent",
            "cpu_psi_some_avg10_percent", "cpu_psi_full_avg10_percent",
            "memory_psi_some_avg10_percent", "memory_psi_full_avg10_percent",
            "io_psi_some_avg10_percent", "io_psi_full_avg10_percent",
        )
        result = {}
        for key in keys:
            value = resources.get(key)
            if key == "reasons":
                result[key] = [str(x)[:100] for x in value[:12]] if isinstance(value, list) else []
            elif key == "health":
                result[key] = str(value or "unknown")[:16]
            elif isinstance(value, (int, float, str)) or value is None:
                result[key] = value
        result.update(safe_nested_resources(resources))
        return result

    def controller_revision(metadata: dict) -> int:
        try:
            return max(0, int(metadata.get("device_controller_revision") or 0))
        except (TypeError, ValueError):
            return 0

    def require_controller_compatibility(info: dict) -> int:
        revision = max(
            controller_revision(info.get("metadata") or {}),
            controller_revision(info.get("controller_metadata") or {}),
        )
        if revision < MIN_CONTROLLER_REVISION:
            raise HTTPException(409,
                f"Worker 控制器当前为 r{revision}，资源取证需要 r{MIN_CONTROLLER_REVISION}。"
                "请先到「Worker 管理」更新该设备的 Worker 控制器，再回来更新独立诊断工具。")
        return revision

    def worker_rows() -> list[dict]:
        store = app.state.linux_workers
        records = store.data.get("workers", {}) if isinstance(store.data, dict) else {}
        grouped: dict[str, list[tuple[str, dict, dict]]] = {}
        for worker_id, entry in records.items():
            if not isinstance(entry, dict) or entry.get("revoked_at"):
                continue
            if not WORKER_ID.fullmatch(str(worker_id)):
                continue
            metadata = entry.get("metadata") if isinstance(entry.get("metadata"), dict) else {}
            controller_id = str(metadata.get("controller_worker_id") or worker_id)
            grouped.setdefault(controller_id, []).append((worker_id, entry, metadata))

        rows = []
        for controller_id, members in grouped.items():
            controller_entry = records.get(controller_id)
            if not isinstance(controller_entry, dict) or controller_entry.get("revoked_at"):
                chosen_id, controller_entry, controller_metadata = sorted(
                    members,
                    key=lambda item: int(item[2].get("worker_slot") or 99)
                    if str(item[2].get("worker_slot") or "").isdigit() else 99,
                )[0]
            else:
                chosen_id = controller_id
                controller_metadata = controller_entry.get("metadata") if isinstance(controller_entry.get("metadata"), dict) else {}
            slots = []
            revision = controller_revision(controller_metadata)
            for _, _, metadata in members:
                try:
                    slot = int(metadata.get("worker_slot") or 1)
                except (TypeError, ValueError):
                    slot = 1
                if 1 <= slot <= 32 and slot not in slots:
                    slots.append(slot)
                revision = max(revision, controller_revision(metadata))
            slots.sort()
            resource_metadata = controller_metadata
            if not isinstance(resource_metadata.get("host_resources"), dict):
                for _, _, metadata in members:
                    if isinstance(metadata.get("host_resources"), dict):
                        resource_metadata = metadata
                        break
            rows.append({
                "worker_id": chosen_id,
                "canonical_worker_id": chosen_id,
                "name": str(controller_entry.get("name") or controller_entry.get("hostname") or chosen_id)[:80],
                "platform": "linux",
                "online": controller_id in getattr(app.state, "worker_sockets", {}),
                "status": str(controller_entry.get("status") or "unknown")[:24],
                "worker_slot": 1 if chosen_id == controller_id else int(controller_metadata.get("worker_slot") or 1),
                "slots": slots,
                "controller_revision": revision,
                "host_resources": safe_current(resource_metadata.get("host_resources")),
                "history": safe_history(resource_metadata.get("host_resources_history")),
                "monitor_scope": "whole-linux-device",
            })
        rows.sort(key=lambda row: row["name"].lower())
        return rows

    def resolve_worker(value: str, *, require_online: bool = True) -> tuple[str, str, dict]:
        value = str(value or "").strip()
        if WORKER_ID.fullmatch(value):
            canonical = value
        elif EXT_WORKER_ID.fullmatch(value):
            canonical = ""
            for worker_id, entry in app.state.linux_workers.data.get("workers", {}).items():
                if (isinstance(entry, dict) and not entry.get("revoked_at")
                    and entry.get("extension_client_id") == value):
                    canonical = worker_id
                    break
            if not canonical:
                raise HTTPException(404, "Linux Worker not found")
        else:
            raise HTTPException(422, "Invalid Linux Worker ID")
        entry = app.state.linux_workers.data.get("workers", {}).get(canonical)
        if not isinstance(entry, dict) or entry.get("revoked_at"):
            raise HTTPException(404, "Linux Worker not found")
        metadata = entry.get("metadata") if isinstance(entry.get("metadata"), dict) else {}
        client = str(entry.get("extension_client_id") or "")
        display = client if EXT_WORKER_ID.fullmatch(client) else canonical
        controller_id = str(metadata.get("controller_worker_id") or canonical)
        controller_entry = app.state.linux_workers.data.get("workers", {}).get(controller_id) or {}
        controller_metadata = controller_entry.get("metadata") if isinstance(controller_entry.get("metadata"), dict) else {}
        online = controller_id in getattr(app.state, "worker_sockets", {})
        if require_online and not online:
            raise HTTPException(409, "Worker device controller is offline")
        try:
            slot = int(metadata.get("worker_slot") or 1)
        except (TypeError, ValueError):
            slot = 1
        if not 1 <= slot <= 32:
            raise HTTPException(409, "Worker slot metadata is invalid")
        return canonical, display, {
            "entry": entry, "metadata": metadata, "controller_id": controller_id,
            "controller_metadata": controller_metadata, "slot": slot, "online": online,
        }

    async def worker_command(worker_id: str, command_name: str, arguments: dict, timeout: int):
        try:
            response = await app.state.send_linux_worker_command(
                worker_id, command_name, arguments, wait=True, timeout=timeout,
            )
        except asyncio.TimeoutError:
            raise HTTPException(504, "Worker resource diagnostic command timed out") from None
        item = response.get("result") if isinstance(response, dict) else None
        if not isinstance(item, dict) or item.get("ok") is not True:
            error = str((item or {}).get("error") or "worker_resource_tool_command_failed")[:120]
            detail = str((item or {}).get("detail") or "")[:200]
            raise HTTPException(409, error + (": " + detail if detail else ""))
        return item

    def job_path(job_id: str) -> Path:
        if not JOB_ID.fullmatch(job_id):
            raise HTTPException(400, "Invalid resource diagnostic job ID")
        return root / (job_id + ".json")

    def read_job(job_id: str) -> dict:
        path = job_path(job_id)
        try:
            fd = open_private_regular_file(path, os.O_RDONLY)
        except FileNotFoundError:
            raise HTTPException(404, "Resource diagnostic job not found")
        except (OSError, RuntimeError):
            raise HTTPException(404, "Resource diagnostic job not found")
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            return json.load(handle)

    def write_job(record: dict) -> None:
        payload = json.dumps(record, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
        write_private_bytes_atomic(job_path(record["job_id"]), payload)

    def public(record: dict, *, include_samples: bool = False) -> dict:
        keys = (
            "job_id", "worker_id", "device_name", "worker_slot", "status", "stage", "percent",
            "tool_version", "created_at", "updated_at", "elapsed_ms", "size",
            "sha256", "summary", "error", "cancel_requested", "monitor_scope",
            "monitor_sample_count", "monitor_latest", "monitor_event_deltas",
            "started_at", "stopped_at", "final_diagnostic_status", "stop_reason",
        )
        result = {key: record.get(key) for key in keys}
        if include_samples:
            # The latest row carries all slot cgroup detail; history rows stay compact.
            result["monitor_samples"] = [
                {key: value for key, value in row.items() if key != "cgroups"}
                for row in list(record.get("monitor_samples") or [])[-120:]
            ]
        return result

    def device_resource_metadata(worker_id: str) -> dict:
        records = app.state.linux_workers.data.get("workers", {})
        entry = records.get(worker_id) if isinstance(records, dict) else None
        metadata = entry.get("metadata") if isinstance(entry, dict) and isinstance(entry.get("metadata"), dict) else {}
        controller_id = str(metadata.get("controller_worker_id") or worker_id)
        controller_entry = records.get(controller_id) if isinstance(records, dict) else None
        controller_metadata = controller_entry.get("metadata") if isinstance(controller_entry, dict) and isinstance(controller_entry.get("metadata"), dict) else {}
        return controller_metadata if isinstance(controller_metadata.get("host_resources"), dict) else metadata

    def heartbeat_history(worker_id: str) -> dict:
        metadata = device_resource_metadata(worker_id)
        return {
            "source": "device controller host heartbeat history",
            "scope": "whole-linux-device",
            "sample_interval_seconds": 15,
            "retained_samples_max": 120,
            "samples": safe_history(metadata.get("host_resources_history")),
            "latest": safe_current(metadata.get("host_resources")),
        }

    def build_archive(record: dict, payload: dict, history: dict) -> tuple[bytes, dict]:
        payload = payload if isinstance(payload, dict) else {}
        host = payload.get("host") if isinstance(payload.get("host"), dict) else {}
        process = payload.get("process_memory") if isinstance(payload.get("process_memory"), dict) else {}
        kernel = payload.get("kernel_events") if isinstance(payload.get("kernel_events"), dict) else {}
        monitor_samples = list(record.get("monitor_samples") or [])[-MAX_MONITOR_SAMPLES:]
        event_deltas = monitor_event_deltas(monitor_samples)
        started_at = int(record.get("started_at") or record.get("created_at") or time.time())
        stopped_at = int(record.get("stopped_at") or time.time())
        monitor_document = {
            "schema": "chat2api-device-system-monitor-v1",
            "scope": "whole-linux-device",
            "sampling_source": "Linux Worker controller host heartbeat (/proc and /sys/fs/cgroup), not a browser tab",
            "sample_interval_seconds": MONITOR_INTERVAL_SECONDS,
            "started_at_epoch": started_at,
            "stopped_at_epoch": stopped_at,
            "duration_seconds": max(0, stopped_at - started_at),
            "stop_reason": record.get("stop_reason") or "operator_requested",
            "sample_count": len(monitor_samples),
            "samples": monitor_samples,
            "event_counter_deltas": event_deltas,
            "final_diagnostic_status": record.get("final_diagnostic_status") or "not_collected",
        }
        files: dict[str, bytes] = {
            "device-system-monitor.json": json.dumps(monitor_document, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8"),
            "device-system-events.json": json.dumps({
                "scope": "whole-linux-device",
                "counter_deltas": event_deltas,
                "kernel_events": kernel,
                "systemd_memory": payload.get("systemd_memory") or {},
                "final_diagnostic_status": record.get("final_diagnostic_status") or "not_collected",
                "final_diagnostic_error": record.get("final_diagnostic_error") or "",
            }, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8"),
            "worker-resource-diagnostic.json": json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8"),
            "server-heartbeat-history.json": json.dumps(history, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8"),
            "host-resources.json": json.dumps(host, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8"),
            "process-memory.json": json.dumps({
                "process_count_seen": process.get("process_count_seen"),
                "process_count_detailed": process.get("process_count_detailed"),
                "processes_top_by_pss": process.get("processes_top_by_pss", []),
            }, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8"),
            "chrome-process-memory.json": json.dumps({
                "chrome_process_count": process.get("chrome_process_count"),
                "chrome_pss_total_bytes": process.get("chrome_pss_total_bytes"),
                "chrome_uss_total_bytes": process.get("chrome_uss_total_bytes"),
                "chrome_rss_total_bytes": process.get("chrome_rss_total_bytes"),
                "chrome_summary_by_type": process.get("chrome_summary_by_type", {}),
                "chrome_processes": process.get("chrome_processes", []),
            }, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8"),
            "chrome-targets.json": json.dumps(payload.get("chrome_targets") or {}, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8"),
            "systemd-memory.json": json.dumps(payload.get("systemd_memory") or {}, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8"),
            "kernel-events.json": json.dumps(kernel, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8"),
        }
        checksums = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
        manifest = {
            "schema": "chat2api-worker-resource-diagnostic-archive-v1",
            "generated_at": datetime.fromtimestamp(int(payload.get("generated_at_epoch") or time.time()), timezone.utc).isoformat(),
            "job_id": record["job_id"],
            "worker_id": record["worker_id"],
            "device_name": record.get("device_name") or "",
            "worker_slot": record["worker_slot"],
            "monitor_scope": "whole-linux-device",
            "monitor_started_at_epoch": started_at,
            "monitor_stopped_at_epoch": stopped_at,
            "monitor_sample_count": len(monitor_samples),
            "tool_id": TOOL_ID,
            "tool_version": record.get("tool_version"),
            "server_heartbeat_samples": len(history.get("samples") or []),
            "files_sha256": checksums,
            "privacy": payload.get("privacy") or {
                "raw_command_lines": False, "environment_variables": False,
                "browser_titles": False, "conversation_ids": False,
                "cookies_or_profile_files": False, "network_payloads": False,
            },
        }
        files["manifest.json"] = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
        files["README.txt"] = (
            "chat2api Linux 设备级资源监控与取证包\n\n"
            "本包的主监控范围是整台 Linux 设备，而不是单个 Chrome 标签页或 Worker 浏览器。\n"
            "主要内容：CPU、内存、Swap、CPU/Memory/I/O PSI、磁盘、vmstat 累计事件、"
            "所有 chat2api Chrome/Xvfb slot 与系统服务 cgroup、全设备进程 RSS/PSS/USS，"
            "以及内核 OOM、阻塞任务、磁盘 I/O 错误和 systemd-oomd 事件。\n"
            "Chrome/CDP 数据只用于进程归因，是辅助信息，不是监控范围边界。\n\n"
            "隐私边界：不包含原始进程命令行、环境变量、浏览器标题、会话 ID、Cookie、"
            "浏览器配置目录文件或网络请求正文。\n"
        ).encode("utf-8")
        output = io.BytesIO()
        with ZipFile(output, "w", compression=ZIP_DEFLATED, compresslevel=6) as archive:
            for name, data in files.items():
                archive.writestr(name, data)
        result = output.getvalue()
        if not result or len(result) > MAX_ARCHIVE_BYTES:
            raise RuntimeError("resource_diagnostic_archive_size_invalid")
        available_values = [
            float(row["memory_available_percent"]) for row in monitor_samples
            if row.get("memory_available_percent") is not None
        ]
        summary = {
            "monitor_scope": "whole-linux-device",
            "monitor_sample_count": len(monitor_samples),
            "monitor_duration_seconds": max(0, stopped_at - started_at),
            "memory_available_percent": host.get("memory_available_percent"),
            "memory_available_min_percent": min(available_values) if available_values else None,
            "swap_used_percent": host.get("swap_used_percent"),
            "cpu_utilization_percent": host.get("cpu_utilization_percent"),
            "system_oom_kill_delta": (event_deltas.get("vmstat") or {}).get("oom_kill"),
            "system_event_count": event_deltas.get("observed_event_count", 0),
            "chrome_process_count": process.get("chrome_process_count"),
            "chrome_pss_total_bytes": process.get("chrome_pss_total_bytes"),
            "process_count_seen": process.get("process_count_seen"),
            "kernel_previous_boot_matches": (kernel.get("boot_-1_kernel_events") or {}).get("matched_count_in_window"),
            "kernel_current_boot_matches": (kernel.get("boot_0_kernel_events") or {}).get("matched_count_in_window"),
            "final_diagnostic_status": record.get("final_diagnostic_status") or "not_collected",
            "server_heartbeat_samples": len(history.get("samples") or []),
        }
        return result, summary

    def device_heartbeat_samples(worker_id: str) -> list[dict]:
        metadata = device_resource_metadata(worker_id)
        rows = safe_history(metadata.get("host_resources_history"))
        current = safe_current(metadata.get("host_resources"))
        stamp = current.get("sampled_at_epoch")
        if stamp and not any(row.get("sampled_at_epoch") == stamp for row in rows):
            rows.append(current)
        return sorted(rows, key=lambda row: int(row.get("sampled_at_epoch") or 0))

    def finalize_partial_archive(record: dict, reason: str) -> dict:
        worker_id = str(record.get("canonical_worker_id") or "")
        record["stopped_at"] = int(record.get("stopped_at") or time.time())
        record["final_diagnostic_status"] = "unavailable"
        record["final_diagnostic_error"] = str(reason)[:180]
        archive, summary = build_archive(record, {}, heartbeat_history(worker_id) if worker_id else {})
        write_private_bytes_atomic(root / (record["job_id"] + ".zip"), archive)
        record.update({
            "status": "interrupted", "stage": "interrupted", "percent": 100,
            "updated_at": int(time.time()), "size": len(archive),
            "sha256": hashlib.sha256(archive).hexdigest(), "summary": summary,
            "error": str(reason)[:180],
            "monitor_event_deltas": monitor_event_deltas(record.get("monitor_samples") or []),
        })
        write_job(record)
        return record

    async def run_job(job_id: str) -> None:
        record = read_job(job_id)
        worker_id = record["canonical_worker_id"]
        started = time.monotonic()
        try:
            rows = device_heartbeat_samples(worker_id)
            if rows:
                baseline = dict(rows[-1])
                baseline["sample_role"] = "pre-monitor-baseline"
                record["monitor_samples"] = [baseline]
            record["monitor_sample_count"] = len(record.get("monitor_samples") or [])
            record["monitor_latest"] = (record.get("monitor_samples") or [None])[-1]
            record["stage"] = "monitoring"
            record["updated_at"] = int(time.time())
            write_job(record)

            while True:
                latest = read_job(job_id)
                samples = list(latest.get("monitor_samples") or [])
                last_epoch = max((int(row.get("sampled_at_epoch") or 0) for row in samples), default=0)
                for row in device_heartbeat_samples(worker_id):
                    stamp = int(row.get("sampled_at_epoch") or 0)
                    if stamp > last_epoch:
                        samples.append(row)
                        last_epoch = stamp
                if len(samples) > MAX_MONITOR_SAMPLES:
                    samples = samples[-MAX_MONITOR_SAMPLES:]
                latest["monitor_samples"] = samples
                latest["monitor_sample_count"] = len(samples)
                latest["monitor_latest"] = samples[-1] if samples else None
                now = int(time.time())
                elapsed = now - int(latest.get("started_at") or latest.get("created_at") or now)
                if elapsed >= MAX_MONITOR_SECONDS or len(samples) >= MAX_MONITOR_SAMPLES:
                    latest["stop_requested"] = True
                    latest["stop_reason"] = "maximum_monitor_duration_reached"
                elif last_epoch and now - last_epoch > MONITOR_STALE_SECONDS:
                    latest["stop_requested"] = True
                    latest["stop_reason"] = "device_heartbeat_stale"
                elif not last_epoch and elapsed > MONITOR_STALE_SECONDS:
                    latest["stop_requested"] = True
                    latest["stop_reason"] = "device_heartbeat_unavailable"
                latest["monitor_event_deltas"] = monitor_event_deltas(samples)
                latest["updated_at"] = now
                write_job(latest)
                if latest.get("stop_requested"):
                    record = latest
                    break
                await asyncio.sleep(5)

            record["status"] = "stopping"
            record["stage"] = "final_system_event_capture"
            record["percent"] = 90
            record["stopped_at"] = int(time.time())
            record["updated_at"] = int(time.time())
            write_job(record)

            payload = {}
            try:
                result = await worker_command(
                    worker_id, "resource_diagnostic_collect", {"job_id": job_id}, timeout=100,
                )
                candidate = result.get("data")
                if not isinstance(candidate, dict) or candidate.get("job_id") != job_id:
                    raise RuntimeError("resource_diagnostic_payload_invalid")
                encoded = json.dumps(candidate, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
                if len(encoded) > MAX_RESULT_BYTES:
                    raise RuntimeError("resource_diagnostic_payload_too_large")
                payload = candidate
                record["tool_version"] = str(candidate.get("tool_version") or result.get("tool_version") or "")[:32]
                record["final_diagnostic_status"] = "captured"
                record["final_diagnostic_error"] = ""
            except Exception as exc:
                record["final_diagnostic_status"] = "unavailable"
                record["final_diagnostic_error"] = type(exc).__name__ + ":" + str(exc)[:160]

            history = heartbeat_history(worker_id)
            record["stage"] = "building_archive"
            record["percent"] = 96
            record["updated_at"] = int(time.time())
            write_job(record)
            archive, summary = build_archive(record, payload, history)
            write_private_bytes_atomic(root / (job_id + ".zip"), archive)
            record.update({
                "status": "completed", "stage": "completed", "percent": 100,
                "updated_at": int(time.time()),
                "elapsed_ms": int((time.monotonic() - started) * 1000),
                "size": len(archive), "sha256": hashlib.sha256(archive).hexdigest(),
                "summary": summary, "error": None,
                "monitor_event_deltas": monitor_event_deltas(record.get("monitor_samples") or []),
            })
            write_job(record)
        except Exception as exc:
            latest = read_job(job_id)
            try:
                latest["stopped_at"] = int(latest.get("stopped_at") or time.time())
                latest["final_diagnostic_status"] = "unavailable"
                latest["final_diagnostic_error"] = type(exc).__name__ + ":" + str(exc)[:160]
                history = heartbeat_history(str(latest.get("canonical_worker_id") or worker_id))
                archive, summary = build_archive(latest, {}, history)
                write_private_bytes_atomic(root / (job_id + ".zip"), archive)
                latest.update({
                    "status": "interrupted", "stage": "interrupted", "percent": 100,
                    "updated_at": int(time.time()), "size": len(archive),
                    "sha256": hashlib.sha256(archive).hexdigest(), "summary": summary,
                    "error": latest["final_diagnostic_error"],
                    "monitor_event_deltas": monitor_event_deltas(latest.get("monitor_samples") or []),
                })
            except Exception as archive_exc:
                latest.update({
                    "status": "failed", "stage": "failed", "percent": 100,
                    "updated_at": int(time.time()),
                    "error": type(archive_exc).__name__ + ":" + str(archive_exc)[:160],
                })
            write_job(latest)
        finally:
            lock_key = str(record.get("controller_worker_id") or worker_id)
            if locks.get(lock_key) == job_id:
                locks.pop(lock_key, None)
            tasks.pop(job_id, None)

    @app.get("/bootstrap/worker-resource-diagnostic.json", include_in_schema=False)
    async def resource_tool_bootstrap_manifest():
        _, manifest = tool_source()
        return manifest

    @app.get("/bootstrap/worker-resource-diagnostic.py", include_in_schema=False)
    async def resource_tool_bootstrap_script(sha256: str = ""):
        data, manifest = tool_source()
        if not secrets.compare_digest(str(sha256), manifest["sha256"]):
            raise HTTPException(409, "Resource diagnostic tool digest changed; retry update")
        return Response(data, media_type="text/x-python", headers={
            "Cache-Control": "no-store",
            "X-Content-SHA256": manifest["sha256"],
        })

    @app.get("/api/admin/worker-tools/resource/latest")
    async def resource_tool_latest(request: Request):
        authorize(request)
        _, manifest = tool_source()
        return {"tool": manifest}

    @app.get("/api/admin/worker-tools/resource/workers")
    async def resource_workers(request: Request):
        authorize(request)
        return {"data": worker_rows()}

    @app.get("/api/admin/worker-tools/resource/workers/{worker_id}/version")
    async def resource_tool_version(worker_id: str, request: Request):
        authorize(request)
        canonical, display, info = resolve_worker(worker_id, require_online=False)
        _, manifest = tool_source()
        revision = max(controller_revision(info["metadata"]), controller_revision(info.get("controller_metadata") or {}))
        if revision < MIN_CONTROLLER_REVISION:
            return {"worker_id": display, "online": info["online"],
                    "controller_revision": revision, "controller_compatible": False,
                    "tool": {"installed": False, "version": None, "sha256": None},
                    "latest": manifest}
        if not info["online"]:
            return {"worker_id": display, "online": False,
                    "controller_revision": revision, "controller_compatible": True,
                    "tool": {"installed": False, "version": None, "sha256": None},
                    "latest": manifest}
        try:
            result = await worker_command(canonical, "resource_tool_version", {}, timeout=15)
        except HTTPException as exc:
            if exc.status_code == 409:
                return {"worker_id": display, "online": False,
                        "tool": {"installed": False, "version": None, "sha256": None},
                        "latest": manifest, "latest_error": str(exc.detail)[:160]}
            raise
        return {"worker_id": display, "online": True,
                "controller_revision": revision, "controller_compatible": True,
                "tool": {key: result.get(key) for key in ("installed", "version", "sha256", "bytes")},
                "latest": manifest}

    @app.post("/api/admin/worker-tools/resource/workers/{worker_id}/update")
    async def resource_tool_update(worker_id: str, request: Request):
        authorize(request)
        canonical, display, info = resolve_worker(worker_id)
        require_controller_compatibility(info)
        lock_key = str(info.get("controller_id") or canonical)
        if lock_key in locks:
            raise HTTPException(409, "该设备正在执行资源监控，请停止监控后再更新工具")
        locks[lock_key] = "updating"
        try:
            _, manifest = tool_source()
            result = await worker_command(canonical, "resource_tool_update", {}, timeout=60)
            if result.get("sha256") != manifest["sha256"]:
                raise HTTPException(409, "worker_resource_tool_sha256_mismatch")
            return {
                "worker_id": display,
                "tool": {key: result.get(key) for key in ("installed", "version", "sha256", "bytes", "updated", "source")},
                "latest": manifest,
            }
        finally:
            if locks.get(lock_key) == "updating":
                locks.pop(lock_key, None)

    @app.post("/api/admin/worker-tools/resource/jobs")
    async def create_resource_job(request: Request):
        authorize(request)
        body = await request.json()
        canonical, display, info = resolve_worker(str(body.get("worker_id") or ""))
        require_controller_compatibility(info)
        lock_key = str(info.get("controller_id") or canonical)
        if lock_key in locks:
            raise HTTPException(409, "该设备已有资源监控会话正在运行")
        job_id = os.urandom(16).hex()
        # Reserve the device before waiting for the collector RPC.
        locks[lock_key] = job_id
        try:
            # Verify the independently installed collector before creating a job.
            installed = await worker_command(canonical, "resource_tool_version", {}, timeout=15)
            _, manifest = tool_source()
            if installed.get("sha256") != manifest["sha256"]:
                raise HTTPException(409, "资源诊断工具未安装或不是最新版本，请先点击「更新诊断工具」")
            now = int(time.time())
            record = {
                "job_id": job_id, "canonical_worker_id": canonical,
                "controller_worker_id": lock_key,
                "worker_id": display,
                "device_name": str(info["entry"].get("name") or info["entry"].get("hostname") or display)[:80],
                "worker_slot": info["slot"],
                "status": "running", "stage": "monitoring", "percent": 1,
                "monitor_scope": "whole-linux-device",
                "monitor_samples": [], "monitor_sample_count": 0, "monitor_latest": None,
                "started_at": now, "created_at": now, "updated_at": now,
                "tool_version": installed.get("version"),
            }
            write_job(record)
            tasks[job_id] = asyncio.create_task(run_job(job_id))
            return {"job": public(record)}
        finally:
            if job_id not in tasks and locks.get(lock_key) == job_id:
                locks.pop(lock_key, None)

    @app.get("/api/admin/worker-tools/resource/jobs")
    async def list_resource_jobs(request: Request, limit: int = 40):
        authorize(request)
        candidates = []
        for path in root.glob("*.json"):
            try:
                fd = open_private_regular_file(path, os.O_RDONLY)
            except (OSError, RuntimeError):
                continue
            try:
                modified = os.fstat(fd).st_mtime
            finally:
                os.close(fd)
            candidates.append((modified, path))
        candidates.sort(key=lambda item: item[0], reverse=True)
        records = []
        for _, path in candidates[:min(100, max(1, limit))]:
            try:
                fd = open_private_regular_file(path, os.O_RDONLY)
                with os.fdopen(fd, "r", encoding="utf-8") as handle:
                    item = json.load(handle)
                if item.get("status") in {"running", "stopping", "cancelling"} and item.get("job_id") not in tasks:
                    finalize_partial_archive(item, "device_monitor_interrupted_by_server_restart")
                records.append(public(item, include_samples=item.get("status") in {"running", "stopping"}))
            except (ValueError, OSError, RuntimeError, KeyError):
                continue
        return {"data": records, "tool_id": TOOL_ID}

    @app.get("/api/admin/worker-tools/resource/jobs/{job_id}")
    async def resource_job_detail(job_id: str, request: Request):
        authorize(request)
        return {"job": public(read_job(job_id))}

    @app.post("/api/admin/worker-tools/resource/jobs/{job_id}/cancel")
    async def cancel_resource_job(job_id: str, request: Request):
        """Gracefully stop the device monitor; the same UI toggle starts/stops it."""
        authorize(request)
        record = read_job(job_id)
        if record.get("status") not in {"running", "stopping"}:
            return {"job": public(record)}
        record.update({
            "status": "stopping", "stage": "stopping",
            "stop_requested": True, "stop_reason": "operator_requested",
            "updated_at": int(time.time()),
        })
        write_job(record)
        task = tasks.get(job_id)
        if task is None:
            record = finalize_partial_archive(record, "device_monitor_task_not_running")
        return {"job": public(record, include_samples=True)}

    @app.get("/api/admin/worker-tools/resource/jobs/{job_id}/download")
    async def download_resource_job(job_id: str, request: Request):
        authorize(request)
        record = read_job(job_id)
        if record.get("status") not in {"completed", "interrupted"} or not record.get("size"):
            raise HTTPException(409, "Device resource monitor archive is not ready")
        path = root / (job_id + ".zip")
        try:
            fd = open_private_regular_file(path, os.O_RDONLY)
        except (OSError, RuntimeError):
            raise HTTPException(404, "Resource diagnostic archive not found")
        with os.fdopen(fd, "rb") as handle:
            metadata = os.fstat(handle.fileno())
            if metadata.st_size > MAX_ARCHIVE_BYTES:
                raise HTTPException(409, "Resource diagnostic archive exceeds the size limit")
            payload = handle.read(MAX_ARCHIVE_BYTES + 1)
        if not payload or len(payload) > MAX_ARCHIVE_BYTES:
            raise HTTPException(409, "Resource diagnostic archive is invalid")
        filename = f"chat2api-worker-resource-{record.get('worker_id','worker')}-{job_id[:8]}.zip"
        filename = re.sub(r"[^A-Za-z0-9_.-]", "_", filename)
        return Response(payload, media_type="application/zip", headers={
            "Cache-Control": "no-store",
            "Content-Disposition": f'attachment; filename="{filename}"',
        })

    return app
