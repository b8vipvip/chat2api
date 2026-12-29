from __future__ import annotations

import asyncio
import re
import time
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from fastapi import FastAPI

from .linux_workers import iso, utcnow
from .linux_worker_upgrade_patch import TARGET_AGENT_VERSION
from .runtime_contract import CHROME_BRIDGE_BUNDLE_VERSION, SERVER_RUNTIME_VERSION


PATCH_ID = "same-host-worker-shared-runtime-sync-v1"
WAIT_STATE = "shared-host-waiting"


def _host_key(worker_id: str, worker: dict[str, Any]) -> tuple[str, ...]:
    """Coalesce only an exact server-owned v124 device/controller relationship.

    Hostnames and enrolled device labels are not globally unique authorities.
    Unknown or legacy records retain independent update handling.
    """
    metadata = worker.get("metadata") if isinstance(worker.get("metadata"), dict) else {}
    device_id = str(metadata.get("device_id_v124") or "").strip()
    parent_id = str(metadata.get("controller_worker_id") or "").strip()
    slot = metadata.get("worker_slot")
    if (str(worker.get("platform") or "").strip().lower() == "linux"
            and device_id and type(slot) is int):
        if slot == 1 and not parent_id:
            return ("v124", device_id, worker_id)
        if 2 <= slot <= 32 and parent_id and parent_id != worker_id:
            return ("v124", device_id, parent_id)
    return ("worker", worker_id)


def is_shared_host_waiter(sync: dict[str, Any], upgrade: dict[str, Any], target_commit: str) -> bool:
    """Include the persisted legacy running state, but not a real installer."""
    return bool(
        target_commit and sync.get("target_commit") == target_commit
        and sync.get("state") in {WAIT_STATE, "running", "pending-offline"}
        and sync.get("shared_runtime_host") is True
        and str(sync.get("shared_runtime_leader") or "")
        and upgrade.get("state") == "running" and upgrade.get("stage") == WAIT_STATE
    )


def is_undispatched_shared_host_waiter(worker_id: str, worker: dict[str, Any],
                                       sync: dict[str, Any], upgrade: dict[str, Any],
                                       target_commit: str) -> bool:
    """A logical controller wait is not an installer attempt or timeout."""
    key = _host_key(worker_id, worker)
    return bool(
        is_shared_host_waiter(sync, upgrade, target_commit)
        and key[0] == "v124" and key[2] != worker_id
        and key[2] == sync.get("shared_runtime_leader")
        and type(sync.get("attempts")) is int and sync["attempts"] == 0
        and sync.get("attempt_started_at") is None
        and sync.get("scheduled_commit") is None
        and sync.get("scheduled_at") is None
        and sync.get("schedule_receipt") is None
    )


def _timestamp(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
        return parsed.astimezone(timezone.utc) if parsed.tzinfo is not None else None
    except (ValueError, TypeError, OverflowError):
        return None


def _heartbeat_after(worker: dict[str, Any], completed: datetime) -> bool:
    seen = _timestamp(worker.get("last_seen_at"))
    now = utcnow()
    return bool(seen and completed <= seen <= now and (now - seen).total_seconds() <= 90)


def _bridge_after(worker: dict[str, Any], completed: datetime) -> bool:
    metadata = worker.get("metadata") if isinstance(worker.get("metadata"), dict) else {}
    bridge = metadata.get("bridge") if isinstance(metadata.get("bridge"), dict) else {}
    seen = _timestamp(bridge.get("heartbeat_at"))
    now = utcnow()
    # The Agent heartbeat does not own chrome_bridge_version. The bound
    # extension heartbeat is separately authenticated and stored by the server.
    client_id = str(worker.get("extension_client_id") or "")
    return bool(client_id and bridge.get("client_id") == client_id and bridge.get("online") is True
                and bridge.get("extension_version") == worker.get("chrome_bridge_version")
                and seen and completed <= seen <= now and (now - seen).total_seconds() <= 90)


def _leader_completion(coordinator: Any, leader: dict[str, Any], target_commit: str) -> datetime | None:
    sync = coordinator._sync_meta(leader)
    upgrade = coordinator._upgrade_meta(leader)
    attempt = _timestamp(sync.get("attempt_started_at"))
    started = _timestamp(upgrade.get("started_at"))
    completed = _timestamp(upgrade.get("completed_at"))
    if (sync.get("target_commit") != target_commit or sync.get("last_synced_commit") != target_commit
            or sync.get("scheduled_commit") != target_commit
            or sync.get("state") != "synced" or upgrade.get("state") != "succeeded"
            or upgrade.get("stage") not in {"complete", "completed"} or upgrade.get("percent") != 100
            or upgrade.get("target_server_runtime") != SERVER_RUNTIME_VERSION
            or upgrade.get("target_agent_version") != TARGET_AGENT_VERSION
            or upgrade.get("target_chrome_bridge_version") != CHROME_BRIDGE_BUNDLE_VERSION
            or not attempt or not started or not completed or not attempt <= started <= completed
            or not coordinator._versions_current(leader)
            or not _heartbeat_after(leader, completed)):
        return None
    return completed


def _disabled_leader_bridge_pending(coordinator: Any, leader: dict[str, Any],
                                    child: dict[str, Any], sync: dict[str, Any],
                                    target_commit: str, attempt: datetime,
                                    completed: datetime) -> bool:
    """Explain an exact logical/physical observation without authorizing sync."""
    receipt = sync.get("schedule_receipt")
    if not isinstance(receipt, dict):
        return False
    accepted = _timestamp(receipt.get("accepted_at"))
    if (receipt.get("target_commit") != target_commit
            or type(receipt.get("attempt")) is not int or receipt.get("attempt") != sync.get("attempts")
            or receipt.get("kind") != "new-unit-acknowledged"
            or receipt.get("evidence") != "control-plane-acknowledgement-only"
            or not re.fullmatch(r"cmd_[0-9a-f]{32}", str(receipt.get("request_id") or ""))
            or not re.fullmatch(r"chat2api-worker-upgrade-[0-9]+-[0-9]+(?:\.service)?", str(receipt.get("unit") or ""))
            or not accepted or not attempt <= accepted <= completed):
        return False
    leader_meta = coordinator._metadata(leader)
    child_meta = coordinator._metadata(child)
    leader_switch = leader_meta.get("admin_master_switch")
    child_switch = child_meta.get("admin_master_switch")
    leader_bridge = leader_meta.get("bridge")
    child_bridge = child_meta.get("bridge")
    return bool(
        isinstance(leader_switch, dict) and leader_switch.get("enabled") is False
        and isinstance(child_switch, dict) and child_switch.get("enabled") is True
        and isinstance(leader_bridge, dict) and leader_bridge.get("online") is False
        and leader_bridge.get("connection_enabled") is False
        and str(leader.get("agent_version") or "") == TARGET_AGENT_VERSION
        and coordinator._worker_bundle_version(leader) not in {"", CHROME_BRIDGE_BUNDLE_VERSION}
        and isinstance(child_bridge, dict) and child_bridge.get("connection_enabled") is True
        and coordinator._versions_current(child)
        and _heartbeat_after(leader, completed)
        and _heartbeat_after(child, completed) and _bridge_after(child, completed)
    )


def shared_host_wait_evidence(coordinator: Any, worker_id: str, worker: dict[str, Any],
                              workers: dict[str, dict[str, Any]], target_commit: str) -> str | None:
    """Read-only summary of a logical wait, never a physical terminal or scheduler input."""
    sync = coordinator._sync_meta(worker)
    if not is_shared_host_waiter(sync, coordinator._upgrade_meta(worker), target_commit):
        return None
    leader_id = str(sync.get("shared_runtime_leader") or "")
    leader = workers.get(leader_id)
    key = _host_key(worker_id, worker)
    if (key[0] != "v124" or key[2] != leader_id or worker_id == leader_id
            or not leader or leader.get("revoked_at") or _host_key(leader_id, leader) != key
            or leader_id not in coordinator.app.state.worker_sockets):
        return "leader-authority-unverified"
    leader_sync = coordinator._sync_meta(leader)
    upgrade = coordinator._upgrade_meta(leader)
    if _leader_completion(coordinator, leader, target_commit):
        # Completing the leader is not evidence of the child's post-update
        # heartbeat/bridge. The existing reconciliation remains the authority.
        return "leader-completion-verified-child-pending"
    attempt = _timestamp(leader_sync.get("attempt_started_at"))
    started = _timestamp(upgrade.get("started_at"))
    same_attempt = bool(leader_sync.get("target_commit") == target_commit
                        and leader_sync.get("scheduled_commit") == target_commit
                        and attempt and started and attempt <= started)
    completed = _timestamp(upgrade.get("completed_at"))
    if (same_attempt and completed and started <= completed
            and leader_sync.get("state") in {"scheduled", "running", "synced"}
            and upgrade.get("state") == "succeeded"
            and upgrade.get("stage") in {"complete", "completed"}
            and upgrade.get("percent") == 100
            and upgrade.get("target_server_runtime") == SERVER_RUNTIME_VERSION
            and upgrade.get("target_agent_version") == TARGET_AGENT_VERSION
            and upgrade.get("target_chrome_bridge_version") == CHROME_BRIDGE_BUNDLE_VERSION):
        # The disabled controller's logical Bridge cannot supply freshness
        # even when its Agent reports completion and the child is current.
        # This is presentation only: both remain in their original states.
        if _disabled_leader_bridge_pending(coordinator, leader, worker, leader_sync,
                                           target_commit, attempt, completed):
            return "leader-disabled-bridge-stale-child-current"
        # A matching terminal report is useful diagnostic evidence, but
        # _leader_completion above still did not verify all synchronization,
        # current-version and fresh heartbeat conditions. Keep this in the
        # unverified bucket; it cannot authorize reconciliation or dispatch.
        return "leader-completion-reported-verification-pending"
    if same_attempt and leader_sync.get("state") == "failed" and upgrade.get("stage") == "stale-timeout":
        # This is a server receipt timeout, not an observed physical exit.
        return "leader-server-timeout-result-unknown"
    if (same_attempt and leader_sync.get("state") in {"scheduled", "running"}
            and upgrade.get("state") == "running"
            and not coordinator._upgrade_in_progress_is_stale(upgrade)):
        return "leader-progress-reported"
    return "leader-result-unverified"


def unresolved_previous_upgrade_hold_ids(coordinator: Any, workers: dict[str, dict[str, Any]],
                                         target_commit: str) -> set[str]:
    """Do not let a new server revision erase an unobserved installer result.

    A stale-timeout is generated by the server, not a device terminal receipt.
    Hold the exact server-owned host (including its logical slots), preserving
    the previous metadata for reconciliation. Unrelated hosts are unaffected.
    """
    held_hosts: set[tuple[str, ...]] = set()
    for worker_id, worker in workers.items():
        if worker.get("revoked_at"):
            continue
        sync = coordinator._sync_meta(worker)
        upgrade = coordinator._upgrade_meta(worker)
        previous = str(sync.get("target_commit") or "")
        if (previous and previous != target_commit
                and sync.get("scheduled_commit") == previous
                and sync.get("state") == "failed"
                and upgrade.get("state") == "failed"
                and upgrade.get("stage") == "stale-timeout"):
            held_hosts.add(_host_key(worker_id, worker))
    return {worker_id for worker_id, worker in workers.items()
            if not worker.get("revoked_at") and _host_key(worker_id, worker) in held_hosts}


def _created_key(item: tuple[str, dict[str, Any]]) -> tuple[str, str]:
    worker_id, worker = item
    return (str(worker.get("created_at") or "9999"), worker_id)


def install_same_host_worker_sync_patch(app: FastAPI) -> FastAPI:
    """Coalesce online upgrades for multiple Worker slots on one Linux host.

    Same-host slots intentionally share /opt/chat2api-worker and its Python venv,
    while keeping Worker identity, Chrome profile, Xray listener, display and CDP
    endpoint isolated. A server deployment must therefore update that shared host
    runtime once, not once per logical Worker. Secondary Workers wait for the
    oldest online peer to complete the host update and are marked synced only
    after their own heartbeat reports the target runtime versions.
    """

    if getattr(app.state, "same_host_worker_sync_patch_installed", False):
        return app
    coordinator = getattr(app.state, "server_worker_sync", None)
    if coordinator is None:
        raise RuntimeError("server worker sync must be installed before same-host coalescing")

    app.state.same_host_worker_sync_patch_installed = True
    locks: defaultdict[tuple[str, ...], asyncio.Lock] = defaultdict(asyncio.Lock)
    base_schedule_worker = coordinator._schedule_worker

    def peers_for(worker_id: str, worker: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
        key = _host_key(worker_id, worker)
        with coordinator.store._lock:
            items = [
                (candidate_id, dict(candidate))
                for candidate_id, candidate in coordinator.store.data["workers"].items()
                if not candidate.get("revoked_at")
                and _host_key(candidate_id, candidate) == key
            ]
        return sorted(items, key=_created_key)

    def online_leader(key: tuple[str, ...], peers: list[tuple[str, dict[str, Any]]]) -> tuple[str, dict[str, Any]] | None:
        if key[0] != "v124":
            return None
        controller_id = key[2]
        return next((item for item in peers if item[0] == controller_id
                     and controller_id in app.state.worker_sockets), None)

    def verified_completion(worker_id: str, worker: dict[str, Any], leader_id: str,
                            leader_worker: dict[str, Any], target_commit: str) -> bool:
        key = _host_key(worker_id, worker)
        if (key[0] != "v124" or key[2] != leader_id or worker_id == leader_id
                or _host_key(leader_id, leader_worker) != key
                or leader_id not in app.state.worker_sockets
                or not coordinator._versions_current(worker)
                or not coordinator._worker_online(worker_id, worker)):
            return False
        completed = _leader_completion(coordinator, leader_worker, target_commit)
        return bool(completed and _heartbeat_after(worker, completed) and _bridge_after(worker, completed))

    def mark_waiting(
        worker_id: str,
        target_commit: str,
        reason: str,
        leader_id: str,
    ) -> None:
        now = iso(utcnow())
        with coordinator.store._lock:
            worker = coordinator.store.data["workers"].get(worker_id)
            if not worker or worker.get("revoked_at"):
                return
            key = _host_key(worker_id, worker)
            upgrade = coordinator._upgrade_meta(worker)
            if (key[0] != "v124" or key[2] != leader_id or worker_id == leader_id
                    or (upgrade.get("state") in {"queued", "running"} and upgrade.get("stage") != WAIT_STATE)):
                return
            previous = coordinator._sync_meta(worker)
            coordinator._update_worker_meta(
                worker_id,
                target_commit=target_commit,
                state=WAIT_STATE,
                reason=reason,
                shared_runtime_leader=leader_id,
                shared_runtime_host=True,
                last_attempt_at=now,
                last_attempt_epoch=time.time(),
                last_error="",
            )
            coordinator._write_upgrade_state(
                worker_id,
                state="running",
                stage=WAIT_STATE,
                message=f"同机 Worker 共用运行时，等待 {leader_id} 完成一次主机级更新",
                percent=2,
                reset=previous.get("target_commit") != target_commit,
            )

    def mark_shared_synced(worker_id: str, target_commit: str, leader_id: str,
                           *, require_waiter: bool = False) -> bool:
        # Revalidate live server-owned identities and both observations under
        # the durable store lock, rather than committing a stale scan snapshot.
        with coordinator.store._lock:
            worker = coordinator.store.data["workers"].get(worker_id)
            leader = coordinator.store.data["workers"].get(leader_id)
            if not worker or not leader or worker.get("revoked_at") or leader.get("revoked_at"):
                return False
            sync = coordinator._sync_meta(worker)
            upgrade = coordinator._upgrade_meta(worker)
            waiter = is_shared_host_waiter(sync, upgrade, target_commit)
            if (require_waiter and not waiter) or (
                upgrade.get("state") in {"queued", "running"} and not waiter
            ):
                return False
            if not verified_completion(worker_id, worker, leader_id, leader, target_commit):
                return False
            now = iso(utcnow())
            coordinator._update_worker_meta(
                worker_id,
                target_commit=target_commit,
                state="synced",
                last_synced_commit=target_commit,
                shared_runtime_leader=leader_id,
                shared_runtime_host=True,
                shared_runtime_synced_at=now,
                last_error="",
            )
            coordinator._write_upgrade_state(
                worker_id,
                state="succeeded",
                stage="shared-host-complete",
                message=f"同机共享运行时已由 {leader_id} 更新，本 Worker 已用目标版本重新上线",
                percent=100,
                reset=False,
            )
            return True

    async def schedule_worker(worker_id: str, target_commit: str, reason: str) -> None:
        with coordinator.store._lock:
            raw = coordinator.store.data["workers"].get(worker_id)
            worker = dict(raw) if raw else None
        if not worker or worker.get("revoked_at"):
            return

        host_key = _host_key(worker_id, worker)
        async with locks[host_key]:
            # Refresh under the lock because another same-host task may already
            # have transitioned the leader while this task was waiting.
            with coordinator.store._lock:
                raw = coordinator.store.data["workers"].get(worker_id)
                worker = dict(raw) if raw else None
            if not worker or worker.get("revoked_at") or _host_key(worker_id, worker) != host_key:
                return
            with coordinator.store._lock:
                if worker_id in unresolved_previous_upgrade_hold_ids(
                    coordinator, coordinator.store.data["workers"], target_commit
                ):
                    return
            peers = peers_for(worker_id, worker)
            if host_key[0] != "v124" or host_key[2] == worker_id:
                await base_schedule_worker(worker_id, target_commit, reason)
                return

            leader = online_leader(host_key, peers)
            if leader is not None and mark_shared_synced(worker_id, target_commit, leader[0]):
                return

            # Only the authority-selected primary can start the shared host
            # installer. A missing/uncertain primary cannot delegate it to a child.
            mark_waiting(worker_id, target_commit, reason, host_key[2])

    def retire_previous_wait(worker_id: str, current_target: str) -> None:
        # A persisted logical wait for another deployment is not a current
        # installer or proof of success. Retire only an exact undispatched
        # child wait, leaving last_synced_commit and its original target intact.
        with coordinator.store._lock:
            worker = coordinator.store.data["workers"].get(worker_id)
            if not worker or worker.get("revoked_at"):
                return
            sync = coordinator._sync_meta(worker)
            upgrade = coordinator._upgrade_meta(worker)
            previous_target = str(sync.get("target_commit") or "")
            key = _host_key(worker_id, worker)
            if (not previous_target or previous_target == current_target
                    or not is_shared_host_waiter(sync, upgrade, previous_target)
                    or key[0] != "v124" or key[2] != sync.get("shared_runtime_leader")
                    or key[2] == worker_id or type(sync.get("attempts")) is not int
                    or sync["attempts"] != 0 or sync.get("attempt_started_at") is not None
                    or sync.get("scheduled_commit") is not None):
                return
            coordinator._update_worker_meta(
                worker_id,
                state="superseded",
                reason="shared-host-wait-superseded",
                shared_runtime_superseded_by=current_target,
                last_error="",
            )
            coordinator._write_upgrade_state(
                worker_id,
                state="superseded",
                stage="shared-host-superseded",
                message="旧部署的同机逻辑等待已被当前部署取代；未确认旧更新完成，将按当前部署重新核对",
                percent=0,
                reset=False,
            )

    def reconcile_waiters(current_target: str) -> None:
        with coordinator.store._lock:
            items = [
                (worker_id, dict(worker))
                for worker_id, worker in coordinator.store.data["workers"].items()
                if not worker.get("revoked_at")
            ]
        held = unresolved_previous_upgrade_hold_ids(coordinator, dict(items), current_target)
        by_host: dict[tuple[str, ...], list[tuple[str, dict[str, Any]]]] = defaultdict(list)
        for worker_id, worker in items:
            if worker_id in held:
                continue
            retire_previous_wait(worker_id, current_target)
            by_host[_host_key(worker_id, worker)].append((worker_id, worker))

        for group in by_host.values():
            if len(group) <= 1:
                continue
            group.sort(key=_created_key)
            for worker_id, worker in group:
                sync = coordinator._sync_meta(worker)
                if not is_shared_host_waiter(sync, coordinator._upgrade_meta(worker), current_target):
                    continue
                leader_id = str(sync.get("shared_runtime_leader") or "")
                leader = next((candidate for candidate in group if candidate[0] == leader_id), None)
                if leader is None or not verified_completion(
                    worker_id, worker, leader_id, leader[1], current_target
                ):
                    continue
                mark_shared_synced(worker_id, current_target, leader_id, require_waiter=True)

    coordinator._schedule_worker = schedule_worker
    coordinator.reconcile_shared_host_waiters = reconcile_waiters
    coordinator.same_host_worker_sync_patch = PATCH_ID
    return app
