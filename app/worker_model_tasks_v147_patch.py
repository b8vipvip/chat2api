from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timezone, timedelta
import logging
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse, Response
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field

from . import model_capability_routing_patch as routing
from .model_catalog import normalize_concrete_model_id
from .worker_text_model_management_v146_patch import _model_rows, _response_bytes
from .worker_model_library_v145_patch import STATIC_SPECIAL_MODELS, _validated_model_rows
from .model_capability_evidence_v184 import project_capabilities

PATCH_ID = "manual-worker-text-model-tasks-v147"
ASSET = "/assets/chat2api-text-model-tasks-v147.js"
TASK_TIMEOUT_S = 150
SPECIAL = {"gpt-image", "gpt-live", "gpt-live-mini"}
TERMINAL = {"completed", "failed", "offline", "timed_out"}
MAX_TASKS = 100


class ModelSyncSchedule(BaseModel):
    enabled: bool = False
    time: str = Field(default="03:00", pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
    utc_offset_minutes: int = Field(default=480, ge=-720, le=840)


class ModelTaskError(Exception):
    pass


def _observed(metadata: Any) -> list[dict[str, Any]]:
    # A reconnect invalidates the old picker observations. The v145 discovery
    # state is the single freshness authority; v147 must not revive stale
    # candidates through its compatibility catalog or supports_model wrapper.
    meta = metadata if isinstance(metadata, dict) else {}
    try:
        revision = int(meta.get("model_validation_revision") or 0)
    except (TypeError, ValueError):
        return []
    if revision < 145 or meta.get("model_validation_state") not in {"discovered", "validated"}:
        return []
    return _model_rows(meta.get("model_observed_choices"))


def _log_text(task: dict[str, Any], worker_id: str | None = None) -> str:
    lines = [
        f"chat2api Worker model task: {task['id']}",
        f"kind={task['kind']} model={task.get('model') or '-'} created_at={task['created_at']}",
    ]
    for client_id, worker in task["workers"].items():
        if worker_id and worker_id != client_id:
            continue
        lines.append(f"\n[{client_id}] state={worker['state']} progress={worker['progress']}%")
        lines.extend(str(line) for line in worker.get("logs") or [])
        if worker.get("error"):
            lines.append(f"ERROR: {worker['error']}")
    return "\n".join(lines) + "\n"


def install_manual_worker_text_model_tasks_v147_patch(app: FastAPI) -> FastAPI:
    if getattr(app.state, "manual_worker_text_model_tasks_v147_installed", False):
        return app

    registry = app.state.registry
    snapshot = app.state.worker_text_model_management_v146_snapshot
    path = Path(app.state.settings.data_dir) / "worker_text_model_tasks_v147.json"
    saved = {}
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        tasks: list[dict[str, Any]] = list(saved.get("tasks") or [])[-MAX_TASKS:]
    except (OSError, ValueError, TypeError, AttributeError):
        tasks = []
    try:
        schedule = ModelSyncSchedule.model_validate(saved.get("schedule") or {}).model_dump()
        last_scheduled_day = str(saved.get("last_scheduled_day") or "")
    except (ValueError, TypeError, AttributeError):
        schedule = ModelSyncSchedule().model_dump()
        last_scheduled_day = ""
    lock = asyncio.Lock()
    base_touch = registry.touch
    base_supports = registry.supports_model
    base_catalog = registry.model_catalog
    base_client_models = registry.client_models

    async def save() -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
        try:
            tmp.write_text(json.dumps({"tasks": tasks[-MAX_TASKS:], "schedule": schedule, "last_scheduled_day": last_scheduled_day}, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)

    def task_by_id(task_id: str) -> dict[str, Any] | None:
        return next((item for item in tasks if item["id"] == task_id), None)

    def expire_tasks() -> None:
        changed = False
        now = time.time()
        for task in tasks:
            if now - task.get("started_epoch", now) <= TASK_TIMEOUT_S:
                continue
            task_changed = False
            for worker in task["workers"].values():
                if worker["state"] not in TERMINAL:
                    worker.update(state="timed_out", progress=100, error="Worker did not finish the task within 150 seconds")
                    worker["logs"].append("Server timeout: no terminal Worker task report received")
                    task_changed = True
                    changed = True
            if task_changed:
                task["updated_at"] = datetime.now(timezone.utc).isoformat()
        return changed

    async def touch_tasks(
        client_id: str,
        metadata: dict[str, Any] | None = None,
        *,
        websocket: Any | None = None,
    ) -> bool:
        # Preserve the registry's current-socket guard and boolean contract.
        # The extension WebSocket handler relies on this return value to ignore
        # stale sockets; dropping either the keyword or result disconnects every
        # Worker before its first heartbeat can be accepted.
        accepted = await base_touch(client_id, metadata, websocket=websocket)
        if not accepted:
            return False
        if not isinstance(metadata, dict):
            return True
        report = metadata.get("model_task_report_v147")
        if not isinstance(report, dict):
            return True
        task_id = str(report.get("task_id") or "")
        async with lock:
            task = task_by_id(task_id)
            if not task or client_id not in task["workers"]:
                return True
            worker = task["workers"][client_id]
            if worker["state"] in TERMINAL:
                return True
            state = str(report.get("state") or "running")[:24]
            if state not in {"queued", "running", "completed", "failed"}:
                state = "running"
            try:
                progress = min(100, max(0, int(report.get("progress") or 0)))
            except (ValueError, TypeError):
                progress = 0
            # Full Worker-originated task logs are bounded, sanitized for length,
            # and remain scoped to the server-authorized task and Worker.
            worker.update(
                state=state,
                progress=max(worker.get("progress", 0), progress),
                error=str(report.get("error") or "")[:600],
                models=[x for x in (report.get("models") or []) if isinstance(x, str)][:100],
                logs=[str(x)[:350] for x in (report.get("logs") or [])[:80]],
                updated_at=datetime.now(timezone.utc).isoformat(),
            )
            task["updated_at"] = worker["updated_at"]
            await save()
        return True

    registry.touch = touch_tasks

    def supports_model(client_id: str, requested: str) -> bool:
        model = normalize_concrete_model_id(requested)
        if not model:
            return str(requested).strip().lower() == "default" and base_supports(client_id, requested)
        if model in snapshot().get("disabled", []):
            return False
        if base_supports(client_id, requested):
            return True
        if model in SPECIAL:
            return False
        client = registry.clients.get(str(client_id))
        return model in {item["id"] for item in _observed(getattr(client, "metadata", {})) if item["selectable"]}

    def client_models(client_id: str):
        rows = list(base_client_models(client_id))
        ids = {item.get("id") for item in rows}
        client = registry.clients.get(str(client_id))
        for item in _observed(getattr(client, "metadata", {})):
            if item["selectable"] and item["id"] not in ids:
                rows.append({"id": item["id"], "label": item["label"], "validated": False,
                             "source": "worker-picker-observed-unverified", "capabilities": ["text"]})
        return rows

    def model_catalog(online_only: bool = True):
        catalog = {item["id"]: dict(item) for item in base_catalog(online_only=online_only)}
        online = set(registry.online_client_ids())
        disabled = set(snapshot().get("disabled", []))
        for client_id, client in registry.clients.items():
            if online_only and (client_id not in online or not registry.chatgpt_routing_ready(client_id)):
                continue
            for row in _observed(client.metadata):
                model = row["id"]
                if model in disabled or not row["selectable"]:
                    continue
                entry = catalog.setdefault(model, {
                    "id": model, "object": "model", "created": 0, "owned_by": "chat2api",
                    "label": row["label"], "capabilities": ["text"],
                    "clients": [], "validated": False, "source": "worker-picker-observed-unverified",
                })
                clients = entry.setdefault("clients", [])
                if client_id not in clients:
                    clients.append(client_id)
        # v147 may add selectable-but-unverified observed models. Recompute the
        # *same* evidence projection after that existing catalog merge; otherwise
        # the v145-only projection would become stale in the production
        # entrypoint where v147 installs last. This is presentation evidence,
        # not another routing or Worker capability decision.
        candidates = [
            client_id for client_id in registry.clients
            if (not online_only or client_id in online)
            and registry.chatgpt_routing_ready(client_id)
        ]
        validated_by_worker = {
            cid: {str(row["id"]): row for row in _validated_model_rows(registry, cid)}
            for cid in candidates
        }
        management = snapshot()
        managed_rows = {
            str(row.get("id") or ""): row
            for row in management.get("data", [])
            if isinstance(row, dict) and row.get("enabled") is True
            and str(row.get("id") or "") not in {"", "default"}
        }
        # Public /v1/models is an explicit allowlist: only enabled models in
        # Model Management (fresh Worker discovery or administrator custom IDs).
        catalog = {model_id: row for model_id, row in catalog.items() if model_id in managed_rows}
        for model_id, managed in managed_rows.items():
            if model_id not in catalog and (
                managed.get("custom") is True
                or managed.get("observed_by") or managed.get("verified_by")
            ):
                catalog[model_id] = {
                    "id": model_id, "object": "model", "created": 0,
                    "owned_by": "chat2api", "label": managed.get("label") or model_id,
                    "capabilities": ["text"],
                    "clients": list(managed.get("observed_by") or managed.get("verified_by") or []),
                    "validated": bool(managed.get("verified_by")),
                    "source": "admin-custom-model" if managed.get("custom") is True else "worker-model-management",
                }
        for entry in catalog.values():
            entry["capability_evidence"] = project_capabilities(
                registry, entry, validated_by_worker,
                special_model=str(entry.get("id") or "") in STATIC_SPECIAL_MODELS,
            )
        return sorted(catalog.values(), key=lambda item: str(item.get("id") or ""))

    registry.supports_model = supports_model
    registry.client_models = client_models
    registry.model_catalog = model_catalog

    base_compatible = routing._compatible

    # The historical scheduler's closure was bound to strict validation.
    # Use the same single canonical registry capability check instead.
    def compatible(registry_obj: Any, client_id: str, model: str) -> bool:
        supports = getattr(registry_obj, 'supports_model', None)
        if not callable(supports):
            return bool(base_compatible(registry_obj, client_id, model))
        health = getattr(registry_obj, "generation_backend_routable", None)
        return bool(registry_obj.chatgpt_routing_ready(client_id)
                    and supports(client_id, model)
                    and (not callable(health) or health(client_id)))
    routing._compatible = compatible

    overview = next((route for route in app.routes if isinstance(route, APIRoute) and
                     route.path == "/api/admin/overview" and "GET" in (route.methods or set())), None)
    if overview is None:
        raise RuntimeError("Administrator route authentication is required")
    auth = list(overview.dependencies or [])

    async def launch(kind: str, model: str | None = None, *, scheduled_day: str | None = None) -> dict[str, Any]:
        nonlocal last_scheduled_day
        online = list(registry.online_client_ids())
        if kind == "validate":
            online = [cid for cid in online
                      if model in {item["id"] for item in _observed(registry.clients[cid].metadata)}]
        if not online:
            raise HTTPException(409, "No online Worker is eligible for this model task")
        task_id = "mtask_" + uuid.uuid4().hex
        started = datetime.now(timezone.utc).isoformat()
        task: dict[str, Any] = {
            "id": task_id, "kind": kind, "model": model,
            "trigger": "scheduled" if scheduled_day else "manual",
            "created_at": started, "updated_at": started, "started_epoch": time.time(),
            "workers": {cid: {
                "state": "queued", "progress": 0, "error": "", "models": [],
                "logs": [f"{started} Server queued {kind} task for {cid}"], "updated_at": started,
            } for cid in online},
        }
        async with lock:
            expired = expire_tasks()
            if expired:
                await save()
            if scheduled_day and (not schedule["enabled"] or last_scheduled_day >= scheduled_day):
                raise HTTPException(409, "Daily model synchronization already claimed or disabled")
            if kind in {"sync", "discover", "validate"} and any(
                w["state"] not in TERMINAL for t in tasks if t["kind"] in {"sync", "discover", "validate"}
                for w in t["workers"].values()
            ):
                raise HTTPException(409, "A Worker model task is already running")
            old_day, old_tasks = last_scheduled_day, list(tasks)
            tasks.append(task)
            del tasks[:-MAX_TASKS]
            if scheduled_day:
                last_scheduled_day = scheduled_day
            try:
                await save()
            except Exception:
                tasks[:] = old_tasks
                last_scheduled_day = old_day
                raise

        async def dispatch(cid: str) -> None:
            payload = {"type": "model.task.v147", "task_id": task_id, "action": kind, "model": model}
            last_error = "unknown dispatch error"
            for attempt in range(1, 4):
                try:
                    await asyncio.wait_for(registry.send(cid, payload), timeout=15)
                    return
                except Exception as error:
                    last_error = str(error)[:240]
                    async with lock:
                        worker = task["workers"][cid]
                        if worker["state"] not in TERMINAL:
                            worker["logs"].append(f"Dispatch attempt {attempt}/3 failed: {last_error}")
                            worker["logs"] = worker["logs"][-80:]
                    if attempt < 3:
                        await asyncio.sleep(0.4 * attempt)
            async with lock:
                worker = task["workers"][cid]
                if worker["state"] not in TERMINAL:
                    worker.update(state="failed", progress=100, error=f"Dispatch failed after 3 attempts: {last_error}")
                    worker["logs"].append(worker["error"])
                    worker["logs"] = worker["logs"][-80:]
        await asyncio.gather(*(dispatch(cid) for cid in online))
        async with lock:
            await save()
        return task

    @app.post("/api/admin/text-model-tasks/sync", dependencies=auth)
    @app.post("/api/admin/text-model-tasks/discover", dependencies=auth)
    async def start_discover_task():
        return await launch("sync")

    @app.get("/api/admin/text-model-sync-schedule", dependencies=auth)
    async def get_sync_schedule():
        return {**schedule, "last_scheduled_day": last_scheduled_day}

    @app.patch("/api/admin/text-model-sync-schedule", dependencies=auth)
    async def set_sync_schedule(body: ModelSyncSchedule):
        async with lock:
            previous = dict(schedule)
            schedule.update(body.model_dump())
            try:
                await save()
            except Exception:
                schedule.update(previous)
                raise
        return {**schedule, "last_scheduled_day": last_scheduled_day}

    async def sync_schedule_tick(now: datetime | None = None):
        # Task timeouts must converge even when daily scheduling is disabled.
        async with lock:
            if expire_tasks():
                await save()
            enabled = schedule["enabled"]
            scheduled_time = schedule["time"]
            offset_minutes = schedule["utc_offset_minutes"]
            previous_day = last_scheduled_day
        if not enabled:
            return
        local = (now or datetime.now(timezone.utc)).astimezone(
            timezone(timedelta(minutes=offset_minutes))
        )
        day = local.date().isoformat()
        if local.strftime("%H:%M") < scheduled_time or day <= previous_day:
            return
        try:
            await launch("sync", scheduled_day=day)
        except HTTPException as exc:
            if exc.status_code != 409:
                raise
            # Offline or busy: retry on the next tick that day.

    async def schedule_loop():
        while True:
            try:
                await sync_schedule_tick()
            except Exception:
                logging.getLogger(__name__).exception("Daily model synchronization failed")
            await asyncio.sleep(30)

    previous_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def model_sync_lifespan(inner_app: FastAPI):
        async with previous_lifespan(inner_app) as state:
            job = asyncio.create_task(schedule_loop())
            try:
                yield state
            finally:
                job.cancel()
                with suppress(asyncio.CancelledError):
                    await job

    app.router.lifespan_context = model_sync_lifespan
    app.state.model_sync_schedule_tick = sync_schedule_tick
    app.state.model_sync_tasks = tasks

    @app.post("/api/admin/text-models/{model_id}/validate", dependencies=auth)
    async def start_validation_task(model_id: str):
        model = normalize_concrete_model_id(model_id)
        if not model or model in SPECIAL:
            raise HTTPException(400, "Invalid text model")
        return await launch("validate", model)

    @app.get("/api/admin/text-model-tasks", dependencies=auth)
    async def list_model_tasks():
        async with lock:
            if expire_tasks():
                await save()
            latest_sync = next((item for item in reversed(tasks) if item.get("kind") == "sync"), None)
            available: dict[str, dict[str, Any]] = {}
            online_ids = set(registry.online_client_ids())
            if latest_sync is not None:
                for client_id, worker in (latest_sync.get("workers") or {}).items():
                    if not isinstance(worker, dict) or worker.get("state") != "completed":
                        continue
                    for raw_model in worker.get("models") or []:
                        if not isinstance(raw_model, str):
                            continue
                        candidate = raw_model.strip()
                        model_id = "default" if candidate.casefold() == "default" else normalize_concrete_model_id(candidate)
                        if not model_id:
                            continue
                        row = available.setdefault(model_id, {
                            "id": model_id,
                            "label": "默认模型（实际型号不可见）" if model_id == "default" else model_id,
                            "workers": [],
                            "worker_count": 0,
                            "is_default_only": model_id == "default",
                        })
                        if not any(item.get("client_id") == client_id for item in row["workers"]):
                            client = registry.clients.get(client_id)
                            row["workers"].append({
                                "client_id": client_id,
                                "name": str(getattr(client, "name", "") or ""),
                                "online": client_id in online_ids,
                            })
                for row in available.values():
                    row["workers"].sort(key=lambda item: (item["name"], item["client_id"]))
                    row["worker_count"] = len(row["workers"])
            sync_workers = (latest_sync or {}).get("workers") or {}
            sync_states = [str(worker.get("state") or "") for worker in sync_workers.values() if isinstance(worker, dict)]
            completed_workers = sum(state == "completed" for state in sync_states)
            if not latest_sync:
                sync_state = "not_started"
            elif any(state in {"queued", "running"} for state in sync_states):
                sync_state = "running"
            elif sync_states and completed_workers == len(sync_states):
                sync_state = "completed"
            elif completed_workers:
                sync_state = "partial"
            else:
                sync_state = "failed"
            return {
                "data": list(reversed(tasks[-MAX_TASKS:])),
                "revision": 147,
                "schedule": {**schedule, "last_scheduled_day": last_scheduled_day},
                "available_models": sorted(available.values(), key=lambda item: item["id"]),
                "available_models_task": ({
                    "id": latest_sync.get("id"),
                    "created_at": latest_sync.get("created_at"),
                    "state": sync_state,
                    "completed_workers": completed_workers,
                    "total_workers": len(sync_states),
                } if latest_sync else None),
                "available_models_default_mapping": str(snapshot().get("legacy_minimum_model") or ""),
                # A read-only projection of the same final registry catalog:
                # the administrator can inspect current capability evidence
                # without a second model list owner or a duplicate API route.
                "capability_evidence": {
                    str(row["id"]): row.get("capability_evidence") or {}
                    for row in registry.model_catalog()
                },
            }

    @app.get("/api/admin/text-model-tasks/{task_id}/logs", dependencies=auth)
    async def model_task_logs(task_id: str, worker: str | None = None):
        task = task_by_id(task_id)
        if not task:
            raise HTTPException(404, "Unknown model task")
        if worker and worker not in task["workers"]:
            raise HTTPException(404, "Worker does not belong to this task")
        return PlainTextResponse(
            _log_text(task, worker), headers={
                "Content-Disposition": f'attachment; filename="{task_id}-worker-model.log"',
                "Cache-Control": "no-store",
            },
        )

    @app.get(ASSET, include_in_schema=False)
    async def model_task_asset():
        return Response(Path(__file__).with_name("admin_text_model_tasks_v147.js").read_text(encoding="utf-8"),
                        media_type="application/javascript", headers={"Cache-Control": "no-store"})

    @app.middleware("http")
    async def task_console(request: Request, call_next):
        response = await call_next(request)
        if request.url.path not in {"/admin", "/developers"} or "text/html" not in response.headers.get("content-type", ""):
            return response
        html = (await _response_bytes(response)).decode("utf-8", errors="replace")
        tag = f'<script src="{ASSET}?v=147"></script>'
        if tag not in html:
            html = html.replace("</body>", tag + "</body>")
        headers = {k: v for k, v in response.headers.items() if k.lower() not in {"content-length", "content-type"}}
        headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
        return Response(html, media_type="text/html", status_code=response.status_code, headers=headers)

    # Expose the same locked projection to the authenticated Web Chat model
    # catalogue; do not create a second source of available-model truth.
    app.state.worker_model_tasks_v147_snapshot = list_model_tasks
    app.state.manual_worker_text_model_tasks_v147_installed = True
    return app
