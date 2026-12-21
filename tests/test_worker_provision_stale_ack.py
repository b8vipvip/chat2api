import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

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
