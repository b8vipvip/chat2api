"""Durable Worker reservations. The Agent receives tickets, never reusable codes."""
from __future__ import annotations

import asyncio
import logging
import secrets
import time

from fastapi import FastAPI, HTTPException

from .pairing import ClosedWorkerReservation, PairingCode

logger = logging.getLogger(__name__)


def host_cleanup_receipt_verified(result, worker_id: str, slot: int, *,
                                  previous_worker_id: str = "") -> bool:
    """Validate the controller's independent host-absence/registry receipt.

    A structurally valid identity or successful helper exit is not proof.
    A host-absence retry may omit the helper's slot field only when it
    explicitly reports already_removed; orphan cleanup names both identities.
    """
    if (not isinstance(result, dict) or result.get("ok") is not True
            or result.get("host_cleanup_verified") is not True
            or result.get("worker_id") != worker_id
            or type(result.get("worker_slot")) is not int or result["worker_slot"] != slot):
        return False
    if "slot" in result:
        if type(result["slot"]) is not int or result["slot"] != slot:
            return False
    elif result.get("already_removed") is not True:
        return False
    if previous_worker_id:
        return (type(result.get("slot")) is int and result["slot"] == slot
                and result.get("orphan_owner_removed") is True
                and result.get("previous_worker_id") == previous_worker_id
                and result.get("already_removed") is not True)
    return "orphan_owner_removed" not in result and "previous_worker_id" not in result


class WorkerAuthorizations:
    def __init__(self, app: FastAPI, locks: dict[str, asyncio.Lock], controller_version: str):
        self.controller_version = controller_version
        self.app = app
        self.codes = app.state.pairings
        self.store = app.state.linux_workers
        self.installs = app.state.linux_worker_installs
        self.locks = locks
        self.tasks: dict[str, asyncio.Task] = {}
        self.new_workers: dict[str, set[str]] = {}
        self.retry_at: dict[str, float] = {}

    def assignments(self, key: str) -> dict[int, PairingCode]:
        return {c.worker_slot: c for c in self.codes.items.values() if c.device_key == key}

    async def create_windows(self, name: str) -> dict:
        await self.codes.ensure_loaded()
        key = "windows:win_" + secrets.token_hex(10)
        async with self.codes.lock:
            self.codes.windows_devices[key] = name
            try:
                await self.codes.save()
            except Exception:
                self.codes.windows_devices.pop(key)
                raise
        return {"device_key": key, "device_id": key.split(":")[1], "device_name": name, "system": "Windows"}

    async def windows_name(self, key: str) -> str:
        """Adopt an existing Windows row by exact profile/client identity only."""
        await self.codes.ensure_loaded()
        if key in self.codes.windows_devices:
            return self.codes.windows_devices[key]
        kind, _, identity = key.partition(":")
        clients = [c for c in self.app.state.registry.clients.values()
                   if ((kind == "physical" and (c.device_id or c.metadata.get("device_id")) == identity)
                       or (kind == "client" and c.client_id == identity))]
        if not identity or not clients or any(c.metadata.get("linux_worker_id") for c in clients):
            raise HTTPException(404, "Windows 设备不存在")
        ids = {c.client_id for c in clients}
        codes = [c for c in self.codes.items.values() if c.bound_client_id in ids]
        if any(c.device_key and c.device_key != key for c in codes):
            raise HTTPException(409, "Worker 已关联其他设备")
        name = codes[0].name if codes else clients[0].name
        async with self.codes.lock:
            self.codes.windows_devices[key] = name
            for slot, item in enumerate(codes, 1):
                item.device_key, item.worker_slot = key, slot
            await self.codes.save()
        for client in clients:
            if not any(c.bound_client_id == client.client_id for c in codes):
                slot = len(self.assignments(key)) + 1
                row, _ = await self.codes.create(name, device_key=key, worker_slot=slot)
                await self.codes.bind(row["pairing_id"], client.client_id, client.device_id)
        return name

    async def reserve(self, key: str, request_id: str) -> dict:
        """Called under the device lock. Replaying a request never creates a second slot."""
        await self.codes.ensure_loaded()
        linux = key.startswith("linux:")
        if linux:
            device_id = key.split(":", 1)[1]
            install = self.installs.get(device_id)
            if not install or (install.get("metadata") or {}).get("install_kind") != "device":
                raise HTTPException(404, "Linux 设备不存在")
            uninstall_state = (install.get("metadata") or {}).get("uninstall_state")
            if uninstall_state == "completed":
                raise HTTPException(404, "Linux 设备已完成卸载")
            if uninstall_state in {"scheduling", "scheduled", "schedule_unknown"}:
                raise HTTPException(409, "Linux 设备正在卸载，暂时不能新增 Worker")
            if self.codes.linux_worker_request_closed(key, request_id):
                raise HTTPException(409, "此 Worker 新增请求已关闭，请使用新的请求 ID")
            await self.sync(install)
            name = install["metadata"]["device_name"]
        else:
            name = await self.windows_name(key)
        slots = self.assignments(key)
        previous = next((c for c in slots.values() if request_id and c.request_id == request_id), None)
        if linux and not request_id:
            # The pre-upgrade console did not send an idempotency key.
            # Reconcile its uncertain command instead of creating a second slot.
            previous = next((slots.get(slot) for slot, worker in self.by_slot(device_id).items()
                             if (worker.get("metadata") or {}).get("provision_state")
                             in {"provisioning", "provisioning_unknown"}), None)
        if previous:
            row = previous.public()
        else:
            occupied = set(slots)
            if linux:
                # A verified deletion may still be retiring its extension and
                # authorization. Never reassign the slot before the final save.
                occupied.update(n for n, w in self.by_slot(device_id).items() if w.get("slot_cleanup"))
            slot = next((n for n in range(1, (33 if linux else len(slots) + 2)) if n not in occupied), None)
            if slot is None:
                raise HTTPException(409, "此设备已达到 32 个 Worker 上限")
            try:
                row, _ = await self.codes.create(name, device_key=key, worker_slot=slot, request_id=request_id)
            except ClosedWorkerReservation as exc:
                raise HTTPException(409, "此 Worker 新增请求已关闭，请使用新的请求 ID") from exc
        worker_id = None
        if linux:
            await self.sync(install)
            worker = self.by_slot(device_id).get(row["worker_slot"])
            worker_id = worker and worker["worker_id"]
            if install.get("worker_id"):
                controller_id = install["worker_id"]
                if (not previous and worker_id and worker_id != controller_id
                        and controller_id in self.app.state.worker_sockets):
                    self.new_workers.setdefault(controller_id, set()).add(worker_id)
                self.schedule(controller_id)
        return {"created": not previous, "reused": bool(previous), "worker": row,
                "worker_id": worker_id, "worker_slot": row["worker_slot"], "device_key": key,
                "shared_pairing": False}

    def by_slot(self, device_id: str) -> dict[int, dict]:
        rows = {}
        controller_id = (self.installs.get(device_id) or {}).get("worker_id")
        if not controller_id:
            return rows
        for worker in self.store.data["workers"].values():
            meta = worker.get("metadata") or {}
            if meta.get("device_id_v124") != device_id or worker.get("revoked_at"):
                continue
            if worker["worker_id"] == controller_id:
                rows[1] = worker
            elif meta.get("controller_worker_id") == controller_id:
                try:
                    slot = int(meta.get("worker_slot") or 0)
                except (ValueError, TypeError):
                    continue
                if 2 <= slot <= 32:
                    rows[slot] = worker
        return rows

    async def sync(self, install: dict) -> None:
        """Recover reservations after restart, and split legacy shared authorizations once."""
        from .linux_worker_device_authority_v124_patch import _create_controller_child, _merge_worker_metadata

        device_id, meta = install["install_id"], install.get("metadata") or {}
        key = "linux:" + device_id
        await self.codes.ensure_loaded()
        rows = self.by_slot(device_id)
        primary = rows.get(1)
        if not primary or primary["worker_id"] != install.get("worker_id"):
            return
        name = meta.get("device_name") or install["name"]
        slots = self.assignments(key)
        for slot, worker in rows.items():
            if worker.get("slot_cleanup") or slot in slots or (slot == 1 and meta.get("worker_scoped")):
                continue
            # Preserve each exact binding. A shared reference on a legacy child
            # cannot claim its parent's code just because the names match.
            client_id = worker.get("extension_client_id")
            old = next((c for c in self.codes.items.values()
                        if client_id and c.bound_client_id == client_id and not c.device_key), None)
            if not old and slot == 1:
                old = self.codes.get(meta.get("pairing_id"))
            if old and not old.device_key and (not old.bound_client_id or
                                               old.bound_client_id == worker.get("extension_client_id")):
                async with self.codes.lock:
                    old.device_key, old.worker_slot = key, slot
                    await self.codes.save()
                slots[slot] = old
            else:
                row, _ = await self.codes.create(name, device_key=key, worker_slot=slot)
                slots[slot] = self.codes.get(row["pairing_id"])
        for slot, code in sorted(slots.items()):
            worker = rows.get(slot)
            if worker and worker.get("slot_cleanup"):
                continue
            if not worker:
                if slot == 1:
                    continue
                worker = _create_controller_child(self.store, device={**meta, "device_id": device_id},
                                                  primary=primary, slot=slot)
            wid = worker["worker_id"]
            current = (worker.get("metadata") or {}).get("worker_pairing") or {}
            if current.get("pairing_id") != code.pairing_id or not worker["metadata"].get("worker_scoped"):
                _merge_worker_metadata(self.store, wid, {
                    "worker_scoped": True, "controller_only": False, "shared_device_pairing": False,
                    "device_pairing_id": code.pairing_id, "device_pairing_prefix": code.prefix,
                    "worker_pairing": {"pairing_id": code.pairing_id, "prefix": code.prefix,
                                       "name": name, "status": "pending"},
                })
            if (worker.get("extension_client_id") and code.enabled
                    and (not code.bound_client_id or current.get("status") != "bound")
                    and worker.get("enabled") is not False):
                await self.app.state.reconcile_worker_authorization(wid)

    async def prepare(self, controller_id: str) -> None:
        controller = self.store.data["workers"].get(controller_id) or {}
        device_id = (controller.get("metadata") or {}).get("device_id_v124")
        if not device_id:
            return
        async with self.locks.setdefault(device_id, asyncio.Lock()):
            install = self.installs.get(device_id)
            if install and (install.get("metadata") or {}).get("uninstall_state") in {"scheduling", "scheduled", "schedule_unknown", "completed"}:
                return
            if install and install.get("worker_id") == controller_id:
                await self.sync(install)
                # The durable Worker rows are the recovery queue. A process
                # restart clears in-memory tasks/backoff, so admin reconciliation
                # must also rescan persisted provisioning/provisioning_unknown rows.
                # schedule()
                # is safe here: when called from provision(), the current task
                # is already registered and the duplicate is coalesced.
                if controller_id in self.app.state.worker_sockets:
                    self.schedule(controller_id)

    def schedule(self, controller_id: str) -> None:
        """Run outside the WebSocket receive loop, which must consume the ACK."""
        if controller_id not in self.app.state.worker_sockets:
            return
        if controller_id in self.tasks:
            return
        deferred = self.retry_at.get(controller_id, 0) > time.monotonic()
        fresh = self.new_workers.pop(controller_id, set())
        if deferred and not fresh:
            return
        # During backoff visit only new identities. A sibling's timeout
        # must neither block their first command nor get retried early.
        if not deferred:
            self.retry_at.pop(controller_id, None)
        task = asyncio.create_task(self.provision(controller_id, only=fresh if deferred else None))
        self.tasks[controller_id] = task

        def finished(done):
            self.tasks.pop(controller_id, None)
            if not done.cancelled() and done.exception():
                self.retry_at[controller_id] = time.monotonic() + 60
                logger.error("Worker authorization sync failed for %s: %s", controller_id, type(done.exception()).__name__)
            if done.cancelled() or controller_id not in self.app.state.worker_sockets:
                self.new_workers.pop(controller_id, None)
            elif self.new_workers.get(controller_id):
                self.schedule(controller_id)
        task.add_done_callback(finished)

    def orphan_slot_owner_is_reclaimable(self, owner_id: str, device_id: str, controller_id: str, slot: int) -> bool:
        """Only reclaim a host Slot after the control plane proves its former identity is dead."""
        if (not owner_id.startswith("wrk_") or owner_id == controller_id or not 2 <= slot <= 32
                or self.app.state.worker_sockets.get(owner_id)):
            return False
        owner = self.store.data.get("workers", {}).get(owner_id)
        if owner:
            meta = owner.get("metadata") if isinstance(owner.get("metadata"), dict) else {}
            if not owner.get("revoked_at"):
                return False
            if (str(meta.get("device_id_v124") or "") != device_id
                    or str(meta.get("controller_worker_id") or "") != controller_id):
                return False
            try:
                if int(meta.get("worker_slot") or 0) != int(slot):
                    return False
            except (TypeError, ValueError):
                return False

        # A Bridge client still associated with the former identity is not an
        # orphan, even if its Worker row has disappeared.
        clients = getattr(getattr(self.app.state, "registry", None), "clients", {})
        for client in getattr(clients, "values", lambda: [])():
            metadata = getattr(client, "metadata", None)
            if isinstance(metadata, dict) and str(metadata.get("linux_worker_id") or "") == owner_id:
                return False
        return True

    def _still_pending(self, device_id, controller_id, slot, child_id, pairing_id) -> bool:
        # Command waits yield to deletion, reassignment and binding handlers.
        # Always read the live row, including when dispatching the next sibling.
        install = self.installs.get(device_id) or {}
        controller = self.store.data["workers"].get(controller_id) or {}
        if (install.get("worker_id") != controller_id or controller.get("revoked_at")
                or (controller.get("metadata") or {}).get("device_id_v124") != device_id
                or (install.get("metadata") or {}).get("uninstall_state") in {
                    "scheduling", "scheduled", "schedule_unknown", "completed"}):
            return False
        current = self.by_slot(device_id).get(slot) or {}
        meta = current.get("metadata") or {}
        code = self.codes.get(pairing_id)
        return bool(current.get("worker_id") == child_id and not current.get("slot_cleanup")
                    and current.get("enabled") is not False and meta.get("worker_scoped")
                    and meta.get("provision_state") in {"provisioning", "provisioning_unknown"}
                    and (meta.get("worker_pairing") or {}).get("pairing_id") == pairing_id
                    and code and code.enabled and code.device_key == "linux:" + device_id
                    and code.worker_slot == slot)

    async def provision(self, controller_id: str, *, only: set[str] | None = None) -> None:
        from .linux_worker_device_authority_v124_patch import _merge_worker_metadata, _provision_failure

        await self.prepare(controller_id)
        controller = self.store.data["workers"].get(controller_id) or {}
        device_id = (controller.get("metadata") or {}).get("device_id_v124")
        if not device_id:
            return
        install = self.installs.get(device_id)
        if install and (install.get("metadata") or {}).get("uninstall_state") in {"scheduling", "scheduled", "schedule_unknown", "completed"}:
            return
        if controller.get("agent_version") != self.controller_version:
            for child in self.by_slot(device_id).values():
                meta = child.get("metadata") if isinstance(child.get("metadata"), dict) else {}
                if meta.get("controller_worker_id") == controller_id and meta.get("provision_state") in {"provisioning", "provisioning_unknown"}:
                    _merge_worker_metadata(self.store, child["worker_id"], {
                        "provision_stage": "agent_update_required",
                        "provision_stage_updated_at": time.time(),
                    })
            self.retry_at[controller_id] = time.monotonic() + 30
            return
        for slot, child in sorted(self.by_slot(device_id).items()):
            if only is not None and child["worker_id"] not in only:
                continue
            meta = child["metadata"]
            if child.get("slot_cleanup"):
                if meta.get("controller_worker_id") == controller_id:
                    try:
                        await self.app.state.resume_worker_cleanup(child["worker_id"], controller_id)
                    except HTTPException as exc:
                        logger.warning("Worker cleanup pending worker_id=%s status=%s", child["worker_id"], exc.status_code)
                        self.retry_at[controller_id] = time.monotonic() + 60
                continue
            if (meta.get("controller_worker_id") != controller_id or child.get("revoked_at")
                    or not meta.get("worker_scoped")
                    or meta.get("provision_state") not in {"provisioning", "provisioning_unknown"}):
                continue
            child_id = child["worker_id"]
            pairing_id = (meta.get("worker_pairing") or {}).get("pairing_id")
            if not self._still_pending(device_id, controller_id, slot, child_id, pairing_id):
                continue
            result = {}
            _merge_worker_metadata(self.store, child_id, {
                "provision_stage": "creating_host_runtime",
                "provision_stage_updated_at": time.time(),
                "provision_last_error": "",
            })
            try:
                reply = await self.app.state.send_linux_worker_command(
                    controller_id, "provision_worker",
                    {"worker_id": child_id, "worker_slot": slot, "device_name": meta["device_name"]},
                    wait=True, timeout=150)
                result = reply["result"] if isinstance(reply.get("result"), dict) else {}

                if not self._still_pending(device_id, controller_id, slot, child_id, pairing_id):
                    continue

                # A prior delete may have removed the control-plane Worker while
                # leaving its Chrome/Xvfb Slot and registry identity on the host.
                # Reclaim only after checking that exact old identity is absent
                # (or revoked for this same device/slot) and has no live Bridge.
                if result.get("ok") is not True and result.get("error") == "worker_slot_already_owned":
                    previous_id = str(result.get("worker_id") or "")
                    if (type(result.get("worker_slot")) is int and result["worker_slot"] == slot
                            and previous_id != child_id
                            and self.orphan_slot_owner_is_reclaimable(previous_id, device_id, controller_id, slot)):
                        _merge_worker_metadata(self.store, child_id, {
                            "provision_stage": "reconciling_orphan_slot",
                            "provision_stage_updated_at": time.time(),
                            "provision_last_error": "正在清理已失效的主机 Slot 身份",
                        })
                        cleanup_reply = await self.app.state.send_linux_worker_command(
                            controller_id, "remove_worker_slot",
                            {"worker_id": child_id, "worker_slot": slot,
                             "expected_previous_worker_id": previous_id},
                            wait=True, timeout=150)
                        cleanup = cleanup_reply["result"] if isinstance(cleanup_reply.get("result"), dict) else {}
                        if not self._still_pending(device_id, controller_id, slot, child_id, pairing_id):
                            continue
                        if not host_cleanup_receipt_verified(
                                cleanup, child_id, slot, previous_worker_id=previous_id):
                            result = cleanup
                            raise ValueError("Host orphan Slot cleanup was not confirmed")
                        _merge_worker_metadata(self.store, child_id, {
                            "provision_stage": "retrying_host_provision",
                            "provision_stage_updated_at": time.time(),
                            "provision_last_error": "",
                        })
                        reply = await self.app.state.send_linux_worker_command(
                            controller_id, "provision_worker",
                            {"worker_id": child_id, "worker_slot": slot, "device_name": meta["device_name"]},
                            wait=True, timeout=150)
                        result = reply["result"] if isinstance(reply.get("result"), dict) else {}

                if (result.get("ok") is not True or result.get("worker_id") != child_id
                        or result.get("worker_slot") != slot):
                    raise ValueError("Inconsistent Agent provisioning acknowledgement")
            except Exception as exc:
                if not self._still_pending(device_id, controller_id, slot, child_id, pairing_id):
                    continue
                # A lost ACK is not evidence of failure. Retry the same profile,
                # authorization and Worker ID on a later authenticated heartbeat.
                self.retry_at[controller_id] = time.monotonic() + 60
                update = {
                    "provision_state": "provisioning_unknown",
                    "provision_stage": "retry_wait",
                    "provision_stage_updated_at": time.time(),
                    "provision_last_error": _provision_failure(result, exc),
                }
            else:
                update = {
                    "provision_state": "provisioned",
                    "provision_stage": "waiting_extension_binding",
                    "provision_stage_updated_at": time.time(),
                    "provision_last_error": "",
                }
            if self._still_pending(device_id, controller_id, slot, child_id, pairing_id):
                _merge_worker_metadata(self.store, child_id, update)
