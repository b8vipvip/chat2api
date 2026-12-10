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
VERSION = re.compile(rb'(?m)^VERSION\s*=\s*"([0-9]+\.[0-9]+\.[0-9]+)"')
TOOL_ID = "worker-resource-diagnostic"
REPOSITORY = "b8vipvip/chat2api"
MAX_TOOL_BYTES = 300_000
MAX_ARCHIVE_BYTES = 20 * 1024 * 1024
MAX_RESULT_BYTES = 450_000
MIN_CONTROLLER_REVISION = 129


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

    def safe_history(rows) -> list[dict]:
        result = []
        if not isinstance(rows, list):
            return result
        allowed_float = (
            "memory_available_percent", "swap_used_percent", "load_average_1m",
            "memory_psi_some_avg10_percent", "memory_psi_full_avg10_percent",
        )
        allowed_int = (
            "sampled_at_epoch", "chrome_cgroup_memory_current_bytes",
            "chrome_cgroup_memory_max_bytes", "chrome_cgroup_oom_kill",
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
            "swap_used_percent", "load_average_1m",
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
        return result

    def controller_revision(metadata: dict) -> int:
        try:
            return max(0, int(metadata.get("device_controller_revision") or 0))
        except (TypeError, ValueError):
            return 0

    def require_controller_compatibility(info: dict) -> int:
        revision = controller_revision(info.get("metadata") or {})
        if revision < MIN_CONTROLLER_REVISION:
            raise HTTPException(409,
                f"Worker 控制器当前为 r{revision}，资源取证需要 r{MIN_CONTROLLER_REVISION}。"
                "请先到「Worker 管理」更新该设备的 Worker 控制器，再回来更新独立诊断工具。")
        return revision

    def worker_rows() -> list[dict]:
        store = app.state.linux_workers
        records = store.data.get("workers", {}) if isinstance(store.data, dict) else {}
        rows = []
        for worker_id, entry in records.items():
            if not isinstance(entry, dict) or entry.get("revoked_at"):
                continue
            if not WORKER_ID.fullmatch(str(worker_id)):
                continue
            metadata = entry.get("metadata") if isinstance(entry.get("metadata"), dict) else {}
            client_id = str(entry.get("extension_client_id") or "")
            controller_id = str(metadata.get("controller_worker_id") or worker_id)
            rows.append({
                "worker_id": client_id if EXT_WORKER_ID.fullmatch(client_id) else worker_id,
                "canonical_worker_id": worker_id,
                "name": str(entry.get("name") or entry.get("hostname") or worker_id)[:80],
                "platform": "linux",
                "online": controller_id in getattr(app.state, "worker_sockets", {}),
                "status": str(entry.get("status") or "unknown")[:24],
                "worker_slot": safe_number(metadata.get("worker_slot"), integer=True) or 1,
                "controller_revision": controller_revision(metadata),
                "host_resources": safe_current(metadata.get("host_resources")),
                "history": safe_history(metadata.get("host_resources_history")),
            })
        rows.sort(key=lambda row: (row["name"].lower(), row["worker_slot"]))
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
        online = controller_id in getattr(app.state, "worker_sockets", {})
        if require_online and not online:
            raise HTTPException(409, "Worker device controller is offline")
        try:
            slot = int(metadata.get("worker_slot") or 1)
        except (TypeError, ValueError):
            slot = 1
        if not 1 <= slot <= 32:
            raise HTTPException(409, "Worker slot metadata is invalid")
        return canonical, display, {"entry": entry, "metadata": metadata, "slot": slot, "online": online}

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

    def public(record: dict) -> dict:
        keys = (
            "job_id", "worker_id", "worker_slot", "status", "stage", "percent",
            "tool_version", "created_at", "updated_at", "elapsed_ms", "size",
            "sha256", "summary", "error", "cancel_requested",
        )
        return {key: record.get(key) for key in keys}

    def heartbeat_history(worker_id: str) -> dict:
        entry = app.state.linux_workers.data.get("workers", {}).get(worker_id) or {}
        metadata = entry.get("metadata") if isinstance(entry.get("metadata"), dict) else {}
        return {
            "source": "server-side Worker heartbeat history",
            "sample_interval_seconds": 15,
            "retained_samples_max": 120,
            "samples": safe_history(metadata.get("host_resources_history")),
            "latest": safe_current(metadata.get("host_resources")),
        }

    def build_archive(record: dict, payload: dict, history: dict) -> tuple[bytes, dict]:
        host = payload.get("host") if isinstance(payload.get("host"), dict) else {}
        process = payload.get("process_memory") if isinstance(payload.get("process_memory"), dict) else {}
        kernel = payload.get("kernel_events") if isinstance(payload.get("kernel_events"), dict) else {}
        files: dict[str, bytes] = {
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
            "worker_slot": record["worker_slot"],
            "tool_id": TOOL_ID,
            "tool_version": record.get("tool_version"),
            "server_heartbeat_samples": len(history.get("samples") or []),
            "files_sha256": checksums,
            "privacy": payload.get("privacy") or {},
        }
        files["manifest.json"] = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
        files["README.txt"] = (
            "chat2api Worker 资源占用取证包\n\n"
            "本包由管理员主动触发的单一资源取证工具生成，不会执行页面诊断或请求探针。\n"
            "主要内容：主机内存/Swap/PSI、进程 RSS/PSS/USS、Chrome 进程分类、"
            "systemd/cgroup 内存、Chrome CDP 标签页计数、当前与上一启动周期的内核 OOM/阻塞事件，"
            "以及服务端保留的最近 Worker 心跳资源采样。\n\n"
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
        summary = {
            "memory_available_percent": host.get("memory_available_percent"),
            "swap_used_percent": host.get("swap_used_percent"),
            "chrome_process_count": process.get("chrome_process_count"),
            "chrome_pss_total_bytes": process.get("chrome_pss_total_bytes"),
            "process_count_seen": process.get("process_count_seen"),
            "kernel_previous_boot_matches": (kernel.get("boot_-1_kernel_events") or {}).get("matched_count_in_window"),
            "kernel_current_boot_matches": (kernel.get("boot_0_kernel_events") or {}).get("matched_count_in_window"),
            "server_heartbeat_samples": len(history.get("samples") or []),
        }
        return result, summary

    async def run_job(job_id: str) -> None:
        record = read_job(job_id)
        worker_id = record["canonical_worker_id"]
        started = time.monotonic()
        try:
            record.update({"stage": "collecting", "percent": 15, "updated_at": int(time.time())})
            write_job(record)
            result = await worker_command(
                worker_id, "resource_diagnostic_collect", {"job_id": job_id}, timeout=100,
            )
            payload = result.get("data")
            if not isinstance(payload, dict) or payload.get("job_id") != job_id:
                raise RuntimeError("resource_diagnostic_payload_invalid")
            encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
            if len(encoded) > MAX_RESULT_BYTES:
                raise RuntimeError("resource_diagnostic_payload_too_large")
            latest = read_job(job_id)
            if latest.get("cancel_requested"):
                record.update(latest)
                record.update({
                    "status": "cancelled", "stage": "cancelled", "percent": 100,
                    "updated_at": int(time.time()),
                    "elapsed_ms": int((time.monotonic() - started) * 1000),
                    "error": "operator_cancelled",
                })
                write_job(record)
                return
            history = heartbeat_history(worker_id)
            record["stage"] = "building_archive"
            record["percent"] = 80
            record["updated_at"] = int(time.time())
            write_job(record)
            archive, summary = build_archive(record, payload, history)
            latest = read_job(job_id)
            if latest.get("cancel_requested"):
                record.update(latest)
                record.update({
                    "status": "cancelled", "stage": "cancelled", "percent": 100,
                    "updated_at": int(time.time()),
                    "elapsed_ms": int((time.monotonic() - started) * 1000),
                    "error": "operator_cancelled",
                })
                write_job(record)
                return
            archive_path = root / (job_id + ".zip")
            write_private_bytes_atomic(archive_path, archive)
            record.update({
                "status": "completed", "stage": "completed", "percent": 100,
                "tool_version": str(payload.get("tool_version") or result.get("tool_version") or "")[:32],
                "updated_at": int(time.time()),
                "elapsed_ms": int((time.monotonic() - started) * 1000),
                "size": len(archive), "sha256": hashlib.sha256(archive).hexdigest(),
                "summary": summary, "error": None,
            })
            write_job(record)
        except HTTPException as exc:
            latest = read_job(job_id)
            if latest.get("cancel_requested") or "resource_diagnostic_cancelled" in str(exc.detail):
                record.update(latest)
                record.update({
                    "status": "cancelled", "stage": "cancelled", "percent": 100,
                    "updated_at": int(time.time()), "elapsed_ms": int((time.monotonic() - started) * 1000),
                    "error": "operator_cancelled",
                })
            else:
                record.update({
                    "status": "failed", "stage": "failed", "percent": 100,
                    "updated_at": int(time.time()), "elapsed_ms": int((time.monotonic() - started) * 1000),
                    "error": str(exc.detail)[:240],
                })
            write_job(record)
        except Exception as exc:
            latest = read_job(job_id)
            if latest.get("cancel_requested"):
                record.update(latest)
                record.update({
                    "status": "cancelled", "stage": "cancelled", "percent": 100,
                    "updated_at": int(time.time()), "elapsed_ms": int((time.monotonic() - started) * 1000),
                    "error": "operator_cancelled",
                })
            else:
                record.update({
                    "status": "failed", "stage": "failed", "percent": 100,
                    "updated_at": int(time.time()), "elapsed_ms": int((time.monotonic() - started) * 1000),
                    "error": type(exc).__name__ + ":" + str(exc)[:180],
                })
            write_job(record)
        finally:
            locks.pop(worker_id, None)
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
        revision = controller_revision(info["metadata"])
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
        if canonical in locks:
            raise HTTPException(409, "该 Worker 正在执行资源取证，请完成后再更新工具")
        _, manifest = tool_source()
        result = await worker_command(canonical, "resource_tool_update", {}, timeout=60)
        if result.get("sha256") != manifest["sha256"]:
            raise HTTPException(409, "worker_resource_tool_sha256_mismatch")
        return {
            "worker_id": display,
            "tool": {key: result.get(key) for key in ("installed", "version", "sha256", "bytes", "updated", "source")},
            "latest": manifest,
        }

    @app.post("/api/admin/worker-tools/resource/jobs")
    async def create_resource_job(request: Request):
        authorize(request)
        body = await request.json()
        canonical, display, info = resolve_worker(str(body.get("worker_id") or ""))
        require_controller_compatibility(info)
        if canonical in locks:
            raise HTTPException(409, "该 Worker 已有资源取证任务正在运行")
        # Verify the independently installed collector before creating a job.
        installed = await worker_command(canonical, "resource_tool_version", {}, timeout=15)
        _, manifest = tool_source()
        if installed.get("sha256") != manifest["sha256"]:
            raise HTTPException(409, "资源诊断工具未安装或不是最新版本，请先点击「更新诊断工具」")
        job_id = os.urandom(16).hex()
        now = int(time.time())
        record = {
            "job_id": job_id, "canonical_worker_id": canonical,
            "worker_id": display, "worker_slot": info["slot"],
            "status": "running", "stage": "queued", "percent": 1,
            "tool_version": installed.get("version"),
            "created_at": now, "updated_at": now,
        }
        write_job(record)
        locks[canonical] = job_id
        tasks[job_id] = asyncio.create_task(run_job(job_id))
        return {"job": public(record)}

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
                if item.get("status") in {"running", "cancelling"} and item.get("job_id") not in tasks:
                    if time.time() - int(item.get("updated_at") or 0) > 120:
                        cancelled = bool(item.get("cancel_requested")) and not bool(item.get("cancel_error"))
                        item.update({
                            "status": "cancelled" if cancelled else "interrupted",
                            "stage": "cancelled" if cancelled else "server-restarted",
                            "percent": 100,
                            "error": "operator_cancelled" if cancelled else "diagnostic_interrupted_by_server_restart",
                            "updated_at": int(time.time()),
                        })
                        write_job(item)
                records.append(public(item))
            except (ValueError, OSError, RuntimeError, KeyError):
                continue
        return {"data": records, "tool_id": TOOL_ID}

    @app.get("/api/admin/worker-tools/resource/jobs/{job_id}")
    async def resource_job_detail(job_id: str, request: Request):
        authorize(request)
        return {"job": public(read_job(job_id))}

    @app.post("/api/admin/worker-tools/resource/jobs/{job_id}/cancel")
    async def cancel_resource_job(job_id: str, request: Request):
        authorize(request)
        record = read_job(job_id)
        if record.get("status") not in {"running", "cancelling"}:
            return {"job": public(record)}
        record.update({
            "status": "cancelling", "stage": "cancelling",
            "cancel_requested": True, "updated_at": int(time.time()),
        })
        write_job(record)
        worker_id = str(record.get("canonical_worker_id") or "")
        try:
            await worker_command(
                worker_id, "resource_diagnostic_cancel", {"job_id": job_id}, timeout=15,
            )
        except HTTPException as exc:
            latest = read_job(job_id)
            latest["cancel_error"] = str(exc.detail)[:180]
            latest["updated_at"] = int(time.time())
            write_job(latest)
        task = tasks.get(job_id)
        if task is not None:
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=12)
            except asyncio.TimeoutError:
                pass
        else:
            latest = read_job(job_id)
            if latest.get("status") == "cancelling" and not latest.get("cancel_error"):
                latest.update({
                    "status": "cancelled", "stage": "cancelled", "percent": 100,
                    "updated_at": int(time.time()), "error": "operator_cancelled",
                })
                write_job(latest)
        return {"job": public(read_job(job_id))}

    @app.get("/api/admin/worker-tools/resource/jobs/{job_id}/download")
    async def download_resource_job(job_id: str, request: Request):
        authorize(request)
        record = read_job(job_id)
        if record.get("status") != "completed":
            raise HTTPException(409, "Resource diagnostic archive is not ready")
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
