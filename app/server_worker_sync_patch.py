from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
import uuid
from pathlib import Path
from datetime import datetime, timezone
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request

from .admin_auth import SESSION_COOKIE
from .linux_worker_upgrade_patch import TARGET_AGENT_VERSION
from .linux_workers import iso, utcnow
from .runtime_contract import CHROME_BRIDGE_BUNDLE_VERSION, SERVER_RUNTIME_VERSION
from .same_host_worker_sync_patch import (
    is_shared_host_waiter, shared_host_wait_evidence, unresolved_previous_upgrade_hold_ids,
    is_undispatched_shared_host_waiter,
)


PATCH_ID = "server-worker-auto-sync-v1"
DEPLOYMENT_NAME = "deployment.json"
SERVER_UPDATE_STATUS_NAME = "admin-update-status.json"
SYNC_STATUS_NAME = "linux-worker-auto-sync-status.json"
GITHUB_REPOSITORY = "b8vipvip/chat2api"
GITHUB_COMPARE_API = f"https://api.github.com/repos/{GITHUB_REPOSITORY}/compare"
POLL_SECONDS = 5.0
COMPARE_RETRY_SECONDS = 300.0
WORKER_RETRY_SECONDS = 60.0
STALE_UPGRADE_SECONDS = 900.0
MAX_AUTO_ATTEMPTS_PER_COMMIT = 3
logger = logging.getLogger("chat2api.server_worker_sync")

# Files copied to a Linux Worker, or server-side bootstrap transformers whose
# output becomes part of the Worker installation, require a Worker refresh.
# Pure console/UI/server changes deliberately do not match this list.
_WORKER_PATH_PREFIXES = (
    "chrome_extension/",
    "scripts/linux_worker_",
    "scripts/linux_extension_",
)
_WORKER_PATH_EXACT = frozenset(
    {
        "scripts/bootstrap_linux_worker.sh",
        "scripts/native_page_diagnostic_v1.py",
        "scripts/native_page_tool_control.py",
        "app/linux_worker_patch.py",
        "app/linux_worker_install_patch.py",
        "app/linux_worker_xray_patch.py",
        "app/linux_worker_initialize_patch.py",
        "app/linux_worker_upgrade_patch.py",
        "app/linux_worker_diagnostics_patch.py",
        "app/linux_worker_repair_command_patch.py",
    }
)
_UNSUPPORTED_UPGRADE_ERRORS = frozenset(
    {
        "command_not_allowed",
        "not_implemented",
        "upgrade_helper_missing",
        "upgrade_schedule_failed",
        "upgrade_schedule_timeout",
        "upgrade_helper_launch_failed",
    }
)


def worker_update_path(path: str) -> bool:
    value = str(path or "").strip().replace("\\", "/")
    if not value:
        return False
    if value in _WORKER_PATH_EXACT:
        return True
    return any(value.startswith(prefix) for prefix in _WORKER_PATH_PREFIXES)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _safe_paths(paths: list[str], limit: int = 80) -> list[str]:
    return [str(item)[:300] for item in paths[:limit]]


def _schedule_receipt(command: dict[str, Any], target_commit: str, attempts: int) -> dict[str, Any]:
    """Control-plane acknowledgement only; never proof of physical start/exit."""
    result = command.get("result")
    result = result if isinstance(result, dict) else {}
    request_id = command.get("request_id")
    unit = result.get("unit")
    kind = "unit-unavailable"
    if result.get("scheduled") is True:
        if unit == "existing" and (result.get("already_running") is True or result.get("already_running") is None):
            kind = "existing-unit-unidentified"
        elif (result.get("already_running") is False or result.get("already_running") is None) and isinstance(unit, str) and re.fullmatch(
            r"chat2api-worker-upgrade-[0-9]{1,12}-[0-9]{1,12}", unit
        ):
            kind = "new-unit-acknowledged"
    return {
        "target_commit": target_commit,
        "attempt": attempts,
        "request_id": request_id if isinstance(request_id, str) and re.fullmatch(r"cmd_[0-9a-f]{32}", request_id) else "",
        "unit": unit if kind == "new-unit-acknowledged" else "",
        "kind": kind,
        "accepted_at": iso(utcnow()),
        "evidence": "control-plane-acknowledgement-only",
    }


def _public_schedule_receipt(sync: dict[str, Any]) -> dict[str, Any] | None:
    """Project only known bounded diagnostic fields, bound to the exact attempt."""
    receipt = sync.get("schedule_receipt")
    if not isinstance(receipt, dict):
        return None
    commit = receipt.get("target_commit")
    attempt = receipt.get("attempt")
    if (not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit)
            or commit != sync.get("target_commit") or commit != sync.get("scheduled_commit")
            or type(attempt) is not int or attempt < 1 or attempt != sync.get("attempts")):
        return None
    request_id = receipt.get("request_id")
    unit = receipt.get("unit")
    kind = receipt.get("kind")
    accepted_at = receipt.get("accepted_at")
    if not isinstance(kind, str) or kind not in {"unit-unavailable", "existing-unit-unidentified", "new-unit-acknowledged"}:
        return None
    if kind == "new-unit-acknowledged" and (not isinstance(unit, str) or not re.fullmatch(
        r"chat2api-worker-upgrade-[0-9]{1,12}-[0-9]{1,12}", unit
    )):
        return None
    if not isinstance(accepted_at, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})", accepted_at
    ):
        return None
    return {
        "target_commit": commit,
        "attempt": attempt,
        "request_id": request_id if isinstance(request_id, str) and re.fullmatch(r"cmd_[0-9a-f]{32}", request_id) else "",
        "unit": unit if kind == "new-unit-acknowledged" else "",
        "kind": kind,
        "accepted_at": accepted_at,
        "evidence": "control-plane-acknowledgement-only",
    }


class ServerWorkerSyncCoordinator:
    def __init__(self, app: FastAPI) -> None:
        self.app = app
        self.store = app.state.linux_workers
        self.data_dir = Path(app.state.settings.data_dir)
        self.active_workers: set[str] = set()
        self.scan_lock = asyncio.Lock()

    @property
    def status_path(self) -> Path:
        return self.data_dir / SYNC_STATUS_NAME

    def status(self) -> dict[str, Any]:
        payload = _read_json(self.status_path)
        if not payload:
            return {
                "patch": PATCH_ID,
                "state": "idle",
                "server_runtime": SERVER_RUNTIME_VERSION,
                "target_agent_version": TARGET_AGENT_VERSION,
                "target_worker_bundle_version": CHROME_BRIDGE_BUNDLE_VERSION,
            }
        payload.setdefault("patch", PATCH_ID)
        # These values describe the current running Server contract, not the
        # historical deployment recorded in the durable scheduling receipt.
        payload["server_runtime"] = SERVER_RUNTIME_VERSION
        payload["target_agent_version"] = TARGET_AGENT_VERSION
        payload["target_worker_bundle_version"] = CHROME_BRIDGE_BUNDLE_VERSION
        return payload

    def _save_status(self, **changes: Any) -> dict[str, Any]:
        current = self.status()
        current.update(changes)
        current["updated_at"] = iso(utcnow())
        _write_json_atomic(self.status_path, current)
        return current

    def _server_update_running(self) -> bool:
        value = _read_json(self.data_dir / SERVER_UPDATE_STATUS_NAME)
        return str(value.get("status") or "") in {"queued", "running"}

    def _deployment(self) -> dict[str, Any]:
        return _read_json(self.data_dir / DEPLOYMENT_NAME)

    async def _compare_decision(self, previous: str, target: str) -> dict[str, Any]:
        if not previous or not target or previous == target:
            return {
                "known": True,
                "required": False,
                "changed_paths": [],
                "worker_changed_paths": [],
                "compare_error": "",
                "truncated": False,
            }

        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "chat2api-server-worker-sync",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        token = str(os.getenv("CHAT2API_GITHUB_TOKEN") or "").strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        url = f"{GITHUB_COMPARE_API}/{previous}...{target}"
        try:
            async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client:
                response = await client.get(url, headers=headers)
                response.raise_for_status()
                payload = response.json()
            files = payload.get("files") if isinstance(payload, dict) else []
            files = files if isinstance(files, list) else []
            changed = [str(item.get("filename") or "") for item in files if isinstance(item, dict)]
            worker_changed = [path for path in changed if worker_update_path(path)]
            # GitHub Compare can cap the file list. If the response is at the cap
            # and none of the visible paths matched, prefer one harmless Worker
            # refresh over silently missing a Worker payload change.
            truncated = len(changed) >= 300
            return {
                "known": True,
                "required": bool(worker_changed) or truncated,
                "changed_paths": _safe_paths(changed),
                "worker_changed_paths": _safe_paths(worker_changed),
                "compare_error": "",
                "truncated": truncated,
            }
        except Exception as exc:
            return {
                "known": False,
                "required": False,
                "changed_paths": [],
                "worker_changed_paths": [],
                "compare_error": str(exc)[:500],
                "truncated": False,
            }

    async def _decision(self, deployment: dict[str, Any]) -> dict[str, Any]:
        target = str(deployment.get("commit") or "")
        previous = str(deployment.get("previous_commit") or "")
        current = self.status()
        same = (
            str(current.get("decision_commit") or "") == target
            and str(current.get("decision_previous_commit") or "") == previous
        )
        if same and current.get("decision_known") is True:
            return {
                "known": True,
                "required": bool(current.get("worker_update_required")),
                "changed_paths": list(current.get("changed_paths") or []),
                "worker_changed_paths": list(current.get("worker_changed_paths") or []),
                "compare_error": "",
                "truncated": bool(current.get("compare_truncated")),
            }
        if same and current.get("decision_known") is False:
            checked_epoch = float(current.get("decision_checked_epoch") or 0.0)
            if time.time() - checked_epoch < COMPARE_RETRY_SECONDS:
                return {
                    "known": False,
                    "required": False,
                    "changed_paths": [],
                    "worker_changed_paths": [],
                    "compare_error": str(current.get("compare_error") or ""),
                    "truncated": False,
                }

        decision = await self._compare_decision(previous, target)
        self._save_status(
            decision_commit=target,
            decision_previous_commit=previous,
            decision_known=bool(decision.get("known")),
            decision_checked_epoch=time.time(),
            worker_update_required=bool(decision.get("required")),
            changed_paths=list(decision.get("changed_paths") or []),
            worker_changed_paths=list(decision.get("worker_changed_paths") or []),
            compare_error=str(decision.get("compare_error") or ""),
            compare_truncated=bool(decision.get("truncated")),
        )
        return decision

    @staticmethod
    def _metadata(worker: dict[str, Any]) -> dict[str, Any]:
        return dict(worker.get("metadata") or {}) if isinstance(worker.get("metadata"), dict) else {}

    @classmethod
    def _controller_worker_id(cls, worker_id: str, worker: dict[str, Any]) -> str:
        # A logical Worker slot can share a Linux device controlled by a
        # different, physical controller Worker. Commands are routed through
        # that controller by send_linux_worker_command; availability checks
        # must use the same authoritative route or child slots stay offline
        # forever even while their Bridge heartbeat is fresh.
        metadata = cls._metadata(worker)
        controller_id = str(metadata.get("controller_worker_id") or "").strip()
        return controller_id or worker_id

    def _worker_online(self, worker_id: str, worker: dict[str, Any]) -> bool:
        controller_id = self._controller_worker_id(worker_id, worker)
        return controller_id in self.app.state.worker_sockets

    @classmethod
    def _worker_bundle_version(cls, worker: dict[str, Any]) -> str:
        direct = str(worker.get("chrome_bridge_version") or "").strip()
        if direct:
            return direct
        bridge = cls._metadata(worker).get("bridge")
        if isinstance(bridge, dict):
            return str(bridge.get("extension_version") or "").strip()
        return ""

    @classmethod
    def _versions_current(cls, worker: dict[str, Any]) -> bool:
        return (
            str(worker.get("agent_version") or "").strip() == TARGET_AGENT_VERSION
            and cls._worker_bundle_version(worker) == CHROME_BRIDGE_BUNDLE_VERSION
        )

    @classmethod
    def _sync_meta(cls, worker: dict[str, Any]) -> dict[str, Any]:
        value = cls._metadata(worker).get("server_update_sync")
        return dict(value) if isinstance(value, dict) else {}

    @classmethod
    def _upgrade_meta(cls, worker: dict[str, Any]) -> dict[str, Any]:
        value = cls._metadata(worker).get("worker_upgrade")
        return dict(value) if isinstance(value, dict) else {}

    def _update_worker_meta(self, worker_id: str, **changes: Any) -> dict[str, Any]:
        with self.store._lock:
            worker = self.store.data["workers"].get(worker_id)
            if not worker:
                return {}
            metadata = dict(worker.get("metadata") or {}) if isinstance(worker.get("metadata"), dict) else {}
            sync = dict(metadata.get("server_update_sync") or {}) if isinstance(metadata.get("server_update_sync"), dict) else {}
            target_commit = str(changes.get("target_commit") or sync.get("target_commit") or "")
            if target_commit and target_commit != str(sync.get("target_commit") or ""):
                sync = {
                    "target_commit": target_commit,
                    "attempts": 0,
                    "last_synced_commit": str(sync.get("last_synced_commit") or ""),
                }
            sync.update(changes)
            sync["updated_at"] = iso(utcnow())
            metadata["server_update_sync"] = sync
            worker["metadata"] = metadata
            self.store._save()
            return dict(sync)

    def _write_upgrade_state(
        self,
        worker_id: str,
        *,
        state: str,
        stage: str,
        message: str,
        percent: int,
        reset: bool,
    ) -> dict[str, Any] | None:
        now = iso(utcnow())
        with self.store._lock:
            worker = self.store.data["workers"].get(worker_id)
            if not worker:
                return
            metadata = dict(worker.get("metadata") or {}) if isinstance(worker.get("metadata"), dict) else {}
            previous = metadata.get("worker_upgrade") if isinstance(metadata.get("worker_upgrade"), dict) else {}
            history = [] if reset else list(previous.get("history") or [])[-79:]
            history.append(
                {
                    "at": now,
                    "state": state,
                    "stage": stage,
                    "percent": max(0, min(int(percent), 100)),
                    "message": message[:700],
                }
            )
            metadata["worker_upgrade"] = {
                "state": state,
                "stage": stage,
                "percent": max(0, min(int(percent), 100)),
                "message": message[:700],
                "started_at": now if reset or not previous.get("started_at") else str(previous.get("started_at")),
                "updated_at": now,
                "completed_at": now if state in {"succeeded", "failed", "unsupported"} else "",
                "target_server_runtime": SERVER_RUNTIME_VERSION,
                "target_agent_version": TARGET_AGENT_VERSION,
                "target_chrome_bridge_version": CHROME_BRIDGE_BUNDLE_VERSION,
                "history": history[-80:],
            }
            worker["metadata"] = metadata
            self.store._save()
            return dict(metadata["worker_upgrade"])

    def _refresh_completed_sync(self, worker_id: str, worker: dict[str, Any], target_commit: str, force: bool) -> dict[str, Any]:
        sync = self._sync_meta(worker)
        if str(sync.get("target_commit") or "") != target_commit:
            return sync
        scheduled_at = str(sync.get("attempt_started_at") or "")
        upgrade = self._upgrade_meta(worker)
        if is_shared_host_waiter(sync, upgrade, target_commit):
            # A shared child is not itself running an installer. Its primary
            # completion and fresh heartbeat are reconciled by the host patch.
            return sync
        upgrade_started = str(upgrade.get("started_at") or "")
        terminal_for_attempt = bool(scheduled_at and upgrade_started and upgrade_started >= scheduled_at)
        versions_current = self._versions_current(worker)

        if versions_current and not force:
            return self._update_worker_meta(
                worker_id,
                target_commit=target_commit,
                state="synced",
                last_synced_commit=target_commit,
                last_error="",
            )
        if versions_current and terminal_for_attempt and str(upgrade.get("state") or "") == "succeeded":
            return self._update_worker_meta(
                worker_id,
                target_commit=target_commit,
                state="synced",
                last_synced_commit=target_commit,
                last_error="",
            )
        if terminal_for_attempt and str(upgrade.get("state") or "") in {"failed", "unsupported"}:
            error = str(upgrade.get("message") or upgrade.get("stage") or "Worker upgrade failed")[:500]
            return self._update_worker_meta(
                worker_id,
                target_commit=target_commit,
                state="failed",
                last_error=error,
            )
        return sync

    def _needs_sync(self, worker: dict[str, Any], target_commit: str, force: bool) -> tuple[bool, str]:
        sync = self._sync_meta(worker)
        if is_shared_host_waiter(sync, self._upgrade_meta(worker), target_commit):
            return True, "shared-host-waiting"
        if not self._versions_current(worker):
            return True, "version-mismatch"
        if force and str(sync.get("last_synced_commit") or "") != target_commit:
            return True, "worker-payload-changed"
        return False, "up-to-date"

    @staticmethod
    def _upgrade_in_progress_is_stale(upgrade: dict[str, Any]) -> bool:
        if str(upgrade.get("state") or "") not in {"queued", "running"}:
            return False
        raw = str(upgrade.get("updated_at") or upgrade.get("started_at") or "").strip()
        if not raw:
            return True
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            age = time.time() - parsed.timestamp()
        except (TypeError, ValueError, OverflowError):
            return True
        return age > STALE_UPGRADE_SECONDS

    def _retry_allowed(self, sync: dict[str, Any], target_commit: str) -> bool:
        if str(sync.get("target_commit") or "") != target_commit:
            return True
        state = str(sync.get("state") or "")
        if state in {"scheduled", "running", "queued", "manual-repair-required"}:
            return False
        attempts = int(sync.get("attempts") or 0)
        if attempts >= MAX_AUTO_ATTEMPTS_PER_COMMIT:
            return False
        last_epoch = float(sync.get("last_attempt_epoch") or 0.0)
        return not last_epoch or time.time() - last_epoch >= WORKER_RETRY_SECONDS

    async def _schedule_worker(self, worker_id: str, target_commit: str, reason: str) -> None:
        if worker_id in self.active_workers:
            return
        self.active_workers.add(worker_id)
        try:
            with self.store._lock:
                worker = self.store.data["workers"].get(worker_id)
                if not worker or worker.get("revoked_at"):
                    return
                if worker_id in unresolved_previous_upgrade_hold_ids(
                    self, self.store.data["workers"], target_commit
                ):
                    return
                prior = self._sync_meta(worker)
                prior_upgrade = self._upgrade_meta(worker)
                # _update_worker_meta resets metadata on a new target, but
                # this explicit count must not carry the previous budget back in.
                attempts = (int(prior.get("attempts") or 0)
                            if str(prior.get("target_commit") or "") == target_commit else 0) + 1
                actual_agent_version = str(worker.get("agent_version") or "").strip()
                actual_bundle_version = self._worker_bundle_version(worker)

            logger.warning(
                "Worker auto-sync scheduling upgrade worker_id=%s reason=%s "
                "actual_agent_version=%s target_agent_version=%s "
                "actual_bridge_version=%s target_bridge_version=%s target_commit=%s",
                worker_id, reason, actual_agent_version, TARGET_AGENT_VERSION,
                actual_bundle_version, CHROME_BRIDGE_BUNDLE_VERSION, target_commit,
            )
            started_at = iso(utcnow())
            self._update_worker_meta(
                worker_id,
                target_commit=target_commit,
                state="queued",
                reason=reason,
                attempts=attempts,
                attempt_started_at=started_at,
                schedule_receipt=None,
                last_attempt_at=started_at,
                last_attempt_epoch=time.time(),
                target_agent_version=TARGET_AGENT_VERSION,
                target_worker_bundle_version=CHROME_BRIDGE_BUNDLE_VERSION,
                last_error="",
            )
            queued_upgrade = self._write_upgrade_state(
                worker_id,
                state="queued",
                stage="server-update-sync",
                message="服务端更新协调器已排队 Linux Worker 在线更新",
                percent=1,
                reset=True,
            )
            try:
                command = await self.app.state.send_linux_worker_command(
                    worker_id,
                    "upgrade_worker",
                    {},
                    wait=True,
                    timeout=20,
                )
            except HTTPException as exc:
                detail = str(exc.detail)[:500]
                state = "pending-offline" if exc.status_code == 409 else "failed"
                self._update_worker_meta(
                    worker_id,
                    target_commit=target_commit,
                    state=state,
                    last_error=detail,
                )
                self._write_upgrade_state(
                    worker_id,
                    state="failed",
                    stage="server-update-sync",
                    message=detail,
                    percent=1,
                    reset=False,
                )
                return

            result = command.get("result") if isinstance(command, dict) else None
            # The drain wrapper can suppress duplicate admission without ever
            # sending a Worker command. It is not physical scheduling evidence.
            if (isinstance(command, dict) and command.get("worker_upgrade_drain_deduplicated") is True
                    and command.get("accepted") is True and command.get("request_id") is None
                    and isinstance(result, dict) and result.get("ok") is True
                    and result.get("scheduled") is True and result.get("already_scheduled") is True
                    and result.get("unit") == "existing"):
                same_target = str(prior.get("target_commit") or "") == target_commit
                self._update_worker_meta(
                    worker_id,
                    target_commit=target_commit,
                    state="busy",
                    attempts=attempts - 1,
                    attempt_started_at=prior.get("attempt_started_at") if same_target else "",
                    schedule_receipt=prior.get("schedule_receipt") if same_target else None,
                    last_error="同一设备维护排空中，本轮未向 Worker 派发升级命令",
                )
                # Undo only our exact local queued projection. Never replace
                # physical progress that arrived while admission was checked.
                if queued_upgrade is not None:
                    with self.store._lock:
                        current = self.store.data["workers"].get(worker_id)
                        if current and not current.get("revoked_at"):
                            metadata = dict(current.get("metadata") or {})
                            if metadata.get("worker_upgrade") == queued_upgrade:
                                if prior_upgrade:
                                    metadata["worker_upgrade"] = prior_upgrade
                                else:
                                    metadata.pop("worker_upgrade", None)
                                current["metadata"] = metadata
                                self.store._save()
                return
            if isinstance(result, dict) and result.get("ok"):
                self._update_worker_meta(
                    worker_id,
                    target_commit=target_commit,
                    state="scheduled",
                    scheduled_commit=target_commit,
                    scheduled_at=iso(utcnow()),
                    schedule_receipt=_schedule_receipt(command, target_commit, attempts),
                    last_error="",
                )
                self._write_upgrade_state(
                    worker_id,
                    state="running",
                    stage="scheduled",
                    message="Worker 已接受服务端更新后的自动在线更新任务",
                    percent=2,
                    reset=False,
                )
                return

            error = str((result or {}).get("error") or "unknown_error") if isinstance(result, dict) else "unknown_error"
            detail = str((result or {}).get("detail") or "") if isinstance(result, dict) else ""
            diagnostic = error + (f" · {detail}" if detail else "")
            if error == "worker_active_requests_drain_timeout":
                message = "Worker 仍有正在执行的 API 请求，本轮更新已安全延期；请求完成后会自动重试"
                self._update_worker_meta(
                    worker_id,
                    target_commit=target_commit,
                    state="busy",
                    last_error=message,
                )
                self._write_upgrade_state(
                    worker_id,
                    state="queued",
                    stage="drain-deferred",
                    message=message,
                    percent=1,
                    reset=False,
                )
                return
            if error in _UNSUPPORTED_UPGRADE_ERRORS:
                state = "manual-repair-required"
                upgrade_state = "unsupported"
                message = f"当前 Worker 缺少安全在线更新能力，需要执行一次幂等 bootstrap 修复：{diagnostic}"
            else:
                state = "failed"
                upgrade_state = "failed"
                message = f"Worker 自动在线更新启动失败：{diagnostic}"
            self._update_worker_meta(
                worker_id,
                target_commit=target_commit,
                state=state,
                last_error=message[:500],
            )
            self._write_upgrade_state(
                worker_id,
                state=upgrade_state,
                stage="server-update-sync",
                message=message,
                percent=1,
                reset=False,
            )
        finally:
            self.active_workers.discard(worker_id)

    def _summary(self, target_commit: str, force: bool, decision: dict[str, Any]) -> dict[str, Any]:
        counts = {
            "total": 0,
            "up_to_date": 0,
            "scheduled": 0,
            "pending_offline": 0,
            "busy": 0,
            "retry_wait": 0,
            "manual_repair_required": 0,
            "failed": 0,
        }
        rows: list[dict[str, Any]] = []
        with self.store._lock:
            items = [(worker_id, dict(worker)) for worker_id, worker in self.store.data["workers"].items()]
        by_id = dict(items)
        held_previous = unresolved_previous_upgrade_hold_ids(self, by_id, target_commit)
        # Additive presentation counters; the legacy scheduled bucket includes
        # logical waits. Never use these observations to release or dispatch.
        shared_host_waiting = 0
        shared_host_result_unverified = 0
        shared_host_disabled_leader_bridge_pending = 0
        scheduled_non_waiters = 0
        for worker_id, worker in items:
            if worker.get("revoked_at"):
                continue
            counts["total"] += 1
            sync = self._sync_meta(worker)
            needs, reason = self._needs_sync(worker, target_commit, force)
            state = str(sync.get("state") or "")
            online = self._worker_online(worker_id, worker)
            if worker_id in held_previous:
                # An old server timeout is not a device terminal receipt.
                # Presentation only: keep the original durable evidence intact.
                needs, reason = True, "previous-upgrade-result-unknown"
                bucket = "manual_repair_required"
            elif not needs:
                bucket = "up_to_date"
            elif state == "manual-repair-required":
                bucket = "manual_repair_required"
            elif not online and is_shared_host_waiter(sync, self._upgrade_meta(worker), target_commit):
                bucket = "pending_offline"
            elif state in {"scheduled", "running", "queued", "shared-host-waiting"}:
                bucket = "scheduled"
            elif state == "busy":
                bucket = "busy"
            elif not online:
                bucket = "pending_offline"
            elif state == "failed" and int(sync.get("attempts") or 0) >= MAX_AUTO_ATTEMPTS_PER_COMMIT:
                bucket = "failed"
            elif state == "failed":
                bucket = "retry_wait"
            else:
                bucket = "busy" if worker_id in self.active_workers else "retry_wait"
            counts[bucket] += 1
            wait_evidence = shared_host_wait_evidence(self, worker_id, worker, by_id, target_commit)
            if wait_evidence is not None:
                shared_host_waiting += 1
                if wait_evidence not in {"leader-progress-reported", "leader-completion-verified-child-pending"}:
                    shared_host_result_unverified += 1
                if wait_evidence == "leader-disabled-bridge-stale-child-current":
                    shared_host_disabled_leader_bridge_pending += 1
            elif bucket == "scheduled":
                scheduled_non_waiters += 1
            rows.append(
                {
                    "worker_id": worker_id,
                    "name": str(worker.get("name") or worker.get("hostname") or worker_id)[:120],
                    "online": online,
                    "agent_version": str(worker.get("agent_version") or ""),
                    "worker_bundle_version": self._worker_bundle_version(worker),
                    "needs_sync": needs,
                    "reason": reason,
                    "state": state or ("up-to-date" if not needs else "pending"),
                    "attempts": int(sync.get("attempts") or 0),
                    "last_error": str(sync.get("last_error") or "")[:300],
                    "shared_host_wait_evidence": wait_evidence,
                    "schedule_receipt": _public_schedule_receipt(sync),
                    "held_previous_upgrade": worker_id in held_previous,
                }
            )
        return {
            **counts,
            "held_previous_upgrade": len(held_previous),
            "shared_host_waiting": shared_host_waiting,
            "shared_host_result_unverified": shared_host_result_unverified,
            "shared_host_disabled_leader_bridge_pending": shared_host_disabled_leader_bridge_pending,
            "scheduled_non_waiters": scheduled_non_waiters,
            "workers": rows[:200],
            "worker_update_required_by_commit": force,
            "decision_known": bool(decision.get("known")),
            "compare_error": str(decision.get("compare_error") or ""),
        }

    async def run_once(self) -> dict[str, Any]:
        async with self.scan_lock:
            deployment = self._deployment()
            target_commit = str(deployment.get("commit") or "")
            if not target_commit:
                return self._save_status(state="idle", message="尚无已确认的服务端 deployment，不执行 Worker 自动更新")
            if self._server_update_running():
                return self._save_status(
                    state="waiting-server",
                    target_commit=target_commit,
                    message="服务端更新尚未通过健康检查，暂不更新 Linux Worker",
                )

            decision = await self._decision(deployment)
            force = bool(decision.get("known") and decision.get("required"))
            reconcile = getattr(self, "reconcile_shared_host_waiters", None)
            if callable(reconcile):
                reconcile(target_commit)

            with self.store._lock:
                items = [(worker_id, dict(worker)) for worker_id, worker in self.store.data["workers"].items()]

            held_previous = unresolved_previous_upgrade_hold_ids(self, dict(items), target_commit)
            schedule: list[asyncio.Task[None]] = []
            for worker_id, worker in items:
                if worker.get("revoked_at") or worker_id in held_previous:
                    continue
                sync = self._refresh_completed_sync(worker_id, worker, target_commit, force)
                with self.store._lock:
                    live = self.store.data["workers"].get(worker_id)
                    worker = dict(live) if live else worker
                needs, reason = self._needs_sync(worker, target_commit, force)
                if not needs:
                    continue

                if not self._worker_online(worker_id, worker):
                    if is_shared_host_waiter(sync, self._upgrade_meta(worker), target_commit):
                        continue
                    self._update_worker_meta(
                        worker_id,
                        target_commit=target_commit,
                        state="pending-offline",
                        reason=reason,
                        target_agent_version=TARGET_AGENT_VERSION,
                        target_worker_bundle_version=CHROME_BRIDGE_BUNDLE_VERSION,
                    )
                    continue

                upgrade = self._upgrade_meta(worker)
                upgrade_state = str(upgrade.get("state") or "")
                upgrade_stage = str(upgrade.get("stage") or "")
                if upgrade_state in {"queued", "running"} and not (
                    upgrade_state == "queued" and upgrade_stage == "drain-deferred"
                ):
                    # A shared child is a logical waiter, not a physical
                    # installer. Its wait timestamp cannot be interpreted as
                    # a device result or consume another scheduling attempt.
                    if is_undispatched_shared_host_waiter(worker_id, worker, sync, upgrade, target_commit):
                        continue
                    if not self._upgrade_in_progress_is_stale(upgrade):
                        if is_shared_host_waiter(sync, upgrade, target_commit):
                            continue
                        self._update_worker_meta(
                            worker_id,
                            target_commit=target_commit,
                            state="running",
                            reason=reason,
                        )
                        continue

                    stale_message = (
                        "Worker 升级任务超过 15 分钟没有进度回执，已将过期状态转为可重试；"
                        "不会删除 Chrome Profile 或重置 Worker 凭据"
                    )
                    logger.warning(
                        "Worker auto-sync recovered stale upgrade worker_id=%s stage=%s updated_at=%s target_commit=%s",
                        worker_id, upgrade_stage, str(upgrade.get("updated_at") or ""), target_commit,
                    )
                    self._write_upgrade_state(
                        worker_id,
                        state="failed",
                        stage="stale-timeout",
                        message=stale_message,
                        percent=int(upgrade.get("percent") or 1),
                        reset=False,
                    )
                    sync = self._update_worker_meta(
                        worker_id,
                        target_commit=target_commit,
                        state="failed",
                        last_error=stale_message,
                    )

                if not self._retry_allowed(sync, target_commit):
                    continue
                schedule.append(asyncio.create_task(self._schedule_worker(worker_id, target_commit, reason)))

            if schedule:
                await asyncio.gather(*schedule, return_exceptions=True)

            summary = self._summary(target_commit, force, decision)
            outstanding = (
                summary["scheduled"]
                + summary["pending_offline"]
                + summary["busy"]
                + summary["retry_wait"]
                + summary["manual_repair_required"]
                + summary["failed"]
            )
            if summary["manual_repair_required"] or summary["failed"]:
                state = "attention-required"
            elif outstanding:
                state = "syncing"
            else:
                state = "completed"
            return self._save_status(
                state=state,
                target_commit=target_commit,
                previous_commit=str(deployment.get("previous_commit") or ""),
                message=(
                    "Linux Worker 自动同步已完成"
                    if state == "completed"
                    else "先前 Worker 升级的设备结果尚未核实，已保留原状态并暂停相关主机自动更新"
                    if summary["held_previous_upgrade"]
                    else "同机主机升级已报告完成，子槽目标版本已上线；禁用主槽 Bridge 仍未核验，保留同步待确认状态"
                    if state == "syncing" and summary["shared_host_disabled_leader_bridge_pending"]
                    else "正在自动同步需要更新的 Linux Worker；离线 Worker 会在重新上线后继续"
                ),
                **summary,
            )

    async def loop(self) -> None:
        while True:
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("server worker auto-sync iteration failed")
                self._save_status(state="error", message="Linux Worker 自动同步协调器发生异常，请查看运行日志")
            await asyncio.sleep(POLL_SECONDS)


def install_server_worker_sync_patch(app: FastAPI) -> FastAPI:
    if getattr(app.state, "server_worker_sync_patch_installed", False):
        return app
    if not getattr(app.state, "linux_worker_upgrade_patch_installed", False):
        raise RuntimeError("linux worker upgrade patch must be installed before server worker sync")

    app.state.server_worker_sync_patch_installed = True
    coordinator = ServerWorkerSyncCoordinator(app)
    app.state.server_worker_sync = coordinator
    app.state.server_worker_sync_task = None

    def admin(request: Request) -> None:
        sessions = getattr(app.state, "admin_sessions", None)
        if not sessions or not sessions.authenticate(request.cookies.get(SESSION_COOKIE)):
            raise HTTPException(401, "Administrator session required")

    @app.get("/api/admin/server-worker-sync")
    async def server_worker_sync_status(request: Request) -> dict[str, Any]:
        admin(request)
        return coordinator.status()

    @app.post("/api/admin/server-worker-sync/run")
    async def server_worker_sync_run(request: Request) -> dict[str, Any]:
        admin(request)
        return await coordinator.run_once()

    async def startup() -> None:
        task = getattr(app.state, "server_worker_sync_task", None)
        if task is None or task.done():
            app.state.server_worker_sync_task = asyncio.create_task(
                coordinator.loop(),
                name="chat2api-server-worker-auto-sync",
            )

    async def shutdown() -> None:
        task = getattr(app.state, "server_worker_sync_task", None)
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        app.state.server_worker_sync_task = None

    app.add_event_handler("startup", startup)
    app.add_event_handler("shutdown", shutdown)
    return app
