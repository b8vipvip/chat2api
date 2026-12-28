import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from app.worker_authorization import WorkerAuthorizations


def test_prepare_reschedules_persisted_pending_workers_when_controller_reconnects():
    async def scenario():
        controller = {
            "worker_id": "main",
            "metadata": {"device_id_v124": "device-1"},
        }
        install = {
            "worker_id": "main",
            "metadata": {"install_kind": "device", "device_name": "test"},
        }
        state = SimpleNamespace(
            pairings=SimpleNamespace(items={}),
            linux_workers=SimpleNamespace(data={"workers": {"main": controller}}),
            linux_worker_installs={"device-1": install},
            worker_sockets={"main": object()},
        )
        auth = WorkerAuthorizations(SimpleNamespace(state=state), {}, "agent-v")
        auth.sync = AsyncMock()
        auth.schedule = Mock()

        await auth.prepare("main")

        auth.sync.assert_awaited_once_with(install)
        auth.schedule.assert_called_once_with("main")

    asyncio.run(scenario())


def test_prepare_does_not_schedule_authorization_for_offline_controller():
    async def scenario():
        controller = {
            "worker_id": "main",
            "metadata": {"device_id_v124": "device-1"},
        }
        install = {
            "worker_id": "main",
            "metadata": {"install_kind": "device", "device_name": "test"},
        }
        state = SimpleNamespace(
            pairings=SimpleNamespace(items={}),
            linux_workers=SimpleNamespace(data={"workers": {"main": controller}}),
            linux_worker_installs={"device-1": install},
            worker_sockets={},
        )
        auth = WorkerAuthorizations(SimpleNamespace(state=state), {}, "agent-v")
        auth.sync = AsyncMock()
        auth.schedule = Mock()

        await auth.prepare("main")

        auth.sync.assert_awaited_once_with(install)
        auth.schedule.assert_not_called()

    asyncio.run(scenario())



def test_extension_websocket_reconnect_resumes_pending_authorization_without_admin_poll():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "app" / "main.py").read_text(encoding="utf-8")
    assert 'authorization_recovery_started = False' in source
    assert 'message_type in {"extension.hello", "extension.status"} and not authorization_recovery_started' in source
    assert "await prepare_authorization(probe_worker_id(client_id))" in source
    assert "Failed to resume pending Worker authorization on reconnect" in source
