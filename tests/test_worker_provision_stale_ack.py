import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call, patch

from app.worker_authorization import WorkerAuthorizations


def run_provision(event):
    meta = dict(device_id_v124="d", controller_worker_id="main", worker_slot=2,
                worker_scoped=True, device_name="test", worker_pairing={"pairing_id": "p"},
                provision_state="provisioning")
    workers = {"main": dict(worker_id="main", agent_version="v", metadata={"device_id_v124": "d"}),
               "child": dict(worker_id="child", metadata=meta)}
    code = SimpleNamespace(enabled=True, worker_slot=2, device_key="linux:d")
    state = SimpleNamespace(linux_workers=SimpleNamespace(data={"workers": workers}),
                            linux_worker_installs={"d": {"worker_id": "main"}},
                            pairings={"p": code}, worker_sockets={})
    auth = WorkerAuthorizations(SimpleNamespace(state=state), {}, "v")
    auth.prepare = AsyncMock()
    calls = []

    async def send(controller, command, args, **kwargs):
        calls.append(command)
        if event == "cleanup" and len(calls) == 1:
            return {"result": dict(ok=False, error="worker_slot_already_owned",
                                   worker_slot=2, worker_id="wrk_old")}
        if event in ("cleanup", "late", "timeout"):
            workers["child"] = dict(worker_id="child", slot_cleanup={"pending": True},
                                    metadata=dict(meta, provision_state="deprovisioning"))
        if event == "timeout":
            raise TimeoutError()
        if event == "disabled":
            code.enabled = False
        if event == "reassigned":
            code.worker_slot = 3
        return {"result": dict(ok=True, worker_id="child", worker_slot=2,
                               orphan_owner_removed=True, previous_worker_id="wrk_old")}

    state.send_linux_worker_command = send

    def merge(store, wid, update):
        workers[wid]["metadata"].update(update)

    with patch("app.linux_worker_device_authority_v124_patch._merge_worker_metadata", merge):
        asyncio.run(auth.provision("main"))
    return workers["child"]["metadata"]["provision_state"], calls, auth.retry_at


def test_late_ack_and_timeout_preserve_deletion():
    for event in ("late", "timeout"):
        assert run_provision(event) == ("deprovisioning", ["provision_worker"], {})


def test_delete_during_orphan_cleanup_prevents_recreation():
    assert run_provision("cleanup") == (
        "deprovisioning", ["provision_worker", "remove_worker_slot"], {})


def test_provision_requires_current_authorization():
    for event in ("disabled", "reassigned"):
        assert run_provision(event) == ("provisioning", ["provision_worker"], {})
    assert run_provision("normal") == ("provisioned", ["provision_worker"], {})


def test_new_reservations_drain_during_sibling_backoff_without_duplicate_commands():
    async def scenario():
        install = dict(worker_id="main", metadata=dict(install_kind="device", device_name="test"))
        codes = SimpleNamespace(ensure_loaded=AsyncMock(), create=AsyncMock(),
                                linux_worker_request_closed=Mock(return_value=False))
        state = SimpleNamespace(linux_workers=None, linux_worker_installs={"d": install},
                                pairings=codes, worker_sockets={"main": object()})
        auth = WorkerAuthorizations(SimpleNamespace(state=state), {}, "v")
        auth.sync = AsyncMock()
        auth.assignments = lambda key: {}
        auth.by_slot = lambda device: {2: {"worker_id": "a"}, 3: {"worker_id": "b"}}
        codes.create.side_effect = [({"worker_slot": i}, None) for i in (2, 3)]
        seen = []
        gate = asyncio.Event()

        async def provision(controller_id, *, only=None):
            seen.append(only)
            await gate.wait()

        auth.provision = provision
        auth.retry_at["main"] = float("inf")
        await auth.reserve("linux:d", "first")
        await asyncio.sleep(0)
        assert seen == [{"a"}]
        await auth.reserve("linux:d", "second")
        auth.schedule("main")
        assert seen == [{"a"}]
        gate.set()
        for _ in range(8):
            await asyncio.sleep(0)
        assert seen == [{"a"}, {"b"}]
        assert not auth.tasks and not auth.new_workers
        assert auth.retry_at["main"] == float("inf")
        assert codes.linux_worker_request_closed.call_args_list == [
            call("linux:d", "first"), call("linux:d", "second")]
        auth.schedule("main")
        assert not auth.tasks

    asyncio.run(scenario())
