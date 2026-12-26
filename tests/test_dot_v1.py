import json
import time
import uuid

import pytest

from app.dot_v1 import DotGoal, DotProfile, DotStore


def _worker_reply(state, request_id, content, principal=None, owner="a"):
    """Synthetic adapter fixture with the real Mode 1 terminal/identity shape."""
    from types import SimpleNamespace
    from fastapi.responses import JSONResponse

    key = getattr(principal, "key_id", None) or owner + "-key"
    if not hasattr(state, "_test_worker_rows"):
        rows = state._test_worker_rows = {}
        owners = state._test_worker_owners = {}
        state.telemetry = SimpleNamespace(
            get=rows.get,
            get_many_persisted=lambda ids: {rid: rows[rid] for rid in ids if rid in rows},
        )
        state.user_accounts = SimpleNamespace(owns_key=lambda uid, kid: owners.get(kid) == uid)
    state._test_worker_owners[key] = owner
    state._test_worker_rows[request_id] = {
        "request_id": request_id, "status": "completed", "api_key_id": key,
        "web_chat_mode": True, "execution_mode": "mode1", "client_id": "worker-fixture", "response_text_available": True, "response_text": content,
    }
    return JSONResponse({
        "choices": [{"message": {"content": content}}],
        "chat2api": {"request_id": request_id, "api_key": {"key_id": key}, "diagnostics": {}},
    })


def goal():
    return DotGoal(goal="审查项目", model="default", idempotency_key=uuid.uuid4())


def test_dot_owner_isolation_idempotency_and_persistence(tmp_path):
    store = DotStore(tmp_path)
    store.profile("a", DotProfile(name="Dot", instructions="职责 A"))
    body = goal()
    first = store.create("a", body)
    assert first == store.create("a", body)
    assert store.list("b") == []
    assert store.profile("b")["instructions"] == ""
    with pytest.raises(KeyError):
        store.claim("b", first["id"])
    with pytest.raises(KeyError):
        store.remove("b", first["id"])
    claimed = store.claim("a", first["id"])
    assert claimed["instructions"] == "职责 A"
    with pytest.raises(ValueError):
        DotStore(tmp_path).claim("a", first["id"])
    with pytest.raises(ValueError):
        store.finish("a", first["id"], "wrong", "completed", "fake")
    done = store.finish("a", first["id"], claimed["request_id"], "completed", "answer")
    assert done["result"] == "answer"
    assert DotStore(tmp_path).list("a")[0]["status"] == "completed"
    store.remove("a", first["id"])
    assert store.list("a") == []


def test_dot_expired_lease_not_replayed(tmp_path, monkeypatch):
    import app.dot_v1 as module
    monkeypatch.setattr(module.time, "time", lambda: 100)
    store = DotStore(tmp_path)
    task = store.create("a", goal())
    running = store.claim("a", task["id"])
    second = store.create("a", goal())
    with pytest.raises(ValueError):
        store.claim("a", second["id"])
    monkeypatch.setattr(module.time, "time", lambda: 100 + module.LEASE_SECONDS + 1)
    # An expired lease is not mutated by an ordinary read; the executor must
    # reconcile the original Worker terminal first.
    assert next(row for row in store.list("a") if row["id"] == task["id"])["status"] == "running"
    store.finish("a", task["id"], running["request_id"], "interrupted")
    with pytest.raises(ValueError):
        store.claim("a", task["id"])
    with pytest.raises(ValueError):
        store.finish("a", task["id"], running["request_id"], "completed")
    assert store.claim("a", second["id"])["status"] == "running"


def test_dot_api_auth_and_real_adapter_boundary(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient
    from fastapi.responses import JSONResponse
    import app.dot_v1 as module

    async def identity(request):
        owner = request.headers.get("x-test-owner")
        if not owner:
            raise HTTPException(401)
        return {"user_id": owner, "is_guest": owner == "guest"}, SimpleNamespace(key_id=owner)

    allowed = {"yes": True}
    monkeypatch.setattr(module, "resolve_web_chat_principal", identity)
    async def background_identity(app, owner):
        return {"user_id": owner}, SimpleNamespace(key_id=owner)
    monkeypatch.setattr(module, "resolve_dot_task_principal", background_identity)
    monkeypatch.setattr(module, "web_chat_model_decision",
                        lambda *args: {"allowed": allowed["yes"]})
    app = FastAPI()
    app.state.settings = SimpleNamespace(data_dir=tmp_path)
    calls = []

    async def adapter(body, request, client, rid, principal):
        assert request.scope["chat2api_mode1_web_chat"] is True
        assert request.scope["chat2api_web_chat_user_id"] == principal.key_id
        assert body.stream is False
        calls.append((body, rid, principal.key_id))
        return _worker_reply(app.state, rid, "真实 adapter 结果", principal, owner=principal.key_id)

    app.state.chat_completions_adapter = adapter
    module.install_dot_v1(app)
    module.install_dot_v1(app)
    client = TestClient(app)
    base = "/api/user/chat/dot"
    a = {"x-test-owner": "a", "X-Chat2API-User-ID": "a", "Origin": "http://testserver"}
    b = {"x-test-owner": "b", "X-Chat2API-User-ID": "b", "Origin": "http://testserver"}
    assert client.get(base).status_code == 401
    assert client.get(base, headers={"x-test-owner": "guest"}).status_code == 403
    page = client.get("/chat/dot", headers=a)
    assert page.status_code == 200
    assert 'class="dot-app"' in page.text
    assert 'id="dotMessages"' in page.text
    assert 'id="dotComposerForm"' in page.text
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    dashboard = (root / "app" / "dot_workspace_v2.html").read_text(encoding="utf-8")
    dashboard_js = (root / "app" / "dot_workspace_v2.js").read_text(encoding="utf-8")
    html_ids = re.findall(r"\bid=['\"]([^'\"]+)['\"]", dashboard)
    js_ids = set(re.findall(r"\$\(['\"]([^'\"]+)['\"]\)", dashboard_js))
    assert len(html_ids) == len(set(html_ids)), "Dot workspace IDs must be unique"
    assert js_ids <= set(html_ids), f"Dot workspace is missing JS-bound elements: {sorted(js_ids - set(html_ids))}"
    anchor_targets = re.findall(r'href="#([^"]+)"', dashboard)
    assert set(anchor_targets) <= set(html_ids), "Dot workspace anchors must target existing sections"
    assert client.get(base, headers=a).headers["cache-control"] == "private, no-store"
    assert client.put(base + "/profile", headers={**a, "Origin": "https://evil.test"},
                      json={"name": "A"}).status_code == 403
    assert client.put(base + "/profile", headers={**a, "X-Chat2API-User-ID": "b"},
                      json={"name": "A"}).status_code == 409
    assert client.put(base + "/profile", headers=a, json={"name": "A", "instructions": "审查"}).status_code == 200
    data = {"goal": "测试", "model": "default", "idempotency_key": str(uuid.uuid4())}
    task = client.post(base + "/tasks", headers=a, json=data).json()["data"]
    run = base + "/tasks/" + task["id"] + "/run"
    assert client.post(run, headers=b).status_code == 404
    assert client.post(run, headers=a).json()["data"]["status"] == "scheduled"
    import asyncio
    async def tick():
        await app.state.dot_runtime.tick()
        await asyncio.gather(*app.state.dot_runtime.jobs.values())
        await app.state.dot_runtime.tick()
    asyncio.run(tick())
    assert client.get(base, headers=a).json()["tasks"][0]["result"] == "真实 adapter 结果"
    assert client.post(run, headers=a).status_code == 409
    assert len(calls) == 1
    assert calls[0][0].messages[0].content == "审查"
    assert client.get(base, headers=b).json()["tasks"] == []
    data["idempotency_key"] = str(uuid.uuid4())
    task = client.post(base + "/tasks", headers=a, json=data).json()["data"]
    allowed["yes"] = False
    assert client.post(base + "/tasks/" + task["id"] + "/run", headers=a).json()["data"]["status"] == "scheduled"
    asyncio.run(tick())
    assert client.get(base, headers=a).json()["tasks"][0]["status"] == "failed"
    assert len(calls) == 1


def test_schedule_pause_resume_stop_and_restart(tmp_path, monkeypatch):
    import app.dot_v1 as module
    monkeypatch.setattr(module.time, "time", lambda: 100)
    store = DotStore(tmp_path)
    task = store.create("a", goal())
    tid = task["id"]
    assert store.schedule("a", tid, 60)["run_at"] == 160
    assert store.due() == []
    assert store.control("a", tid, "pause")["status"] == "paused"
    monkeypatch.setattr(module.time, "time", lambda: 200)
    assert DotStore(tmp_path).due() == []
    with pytest.raises(KeyError):
        store.control("b", tid, "resume")
    store.control("a", tid, "resume")
    assert DotStore(tmp_path).due() == [{"owner": "a", "id": tid}]
    running = store.claim("a", tid, scheduled=True)
    assert store.control("a", tid, "stop")["stop_requested"] == 1
    assert store.stopped("a", tid, running["request_id"])
    assert store.list("a")[0]["status"] == "running"
    with pytest.raises(ValueError):
        store.remove("a", tid)
    store.finish("a", tid, running["request_id"], "cancelled")
    assert store.list("a")[0]["status"] == "cancelled"
    assert store.due() == []


def test_global_capacity_and_original_terminal_recovery(tmp_path, monkeypatch):
    import asyncio
    from types import SimpleNamespace
    import app.dot_v1 as module

    store = DotStore(tmp_path)
    first = store.create("a", goal())
    second = store.create("b", goal())
    store.schedule("a", first["id"])
    store.schedule("b", second["id"])
    running = store.claim("a", first["id"], scheduled=True)
    with pytest.raises(ValueError, match="capacity"):
        DotStore(tmp_path).claim("b", second["id"], scheduled=True)
    rid = running["request_id"]

    class Telemetry:
        def get(self, request_id):
            return None

        def get_many_persisted(self, ids):
            assert ids == {rid}
            return {rid: {"request_id": rid, "status": "completed", "api_key_id": "a-key",
                          "web_chat_mode": True, "execution_mode": "mode1", "client_id": "worker-fixture", "response_text": "persisted response",
                          "response_text_available": True}}

    class Journal:
        async def snapshot(self, request_id, owner):
            assert request_id == rid and owner == "a-key"
            return {"terminal_status": "completed", "delivered_text": "exact delivered response"}

    app = SimpleNamespace(state=SimpleNamespace(
        telemetry=Telemetry(),
        user_accounts=SimpleNamespace(owns_key=lambda owner, key: owner == "a" and key == "a-key"),
        web_chat_event_journal=Journal(),
    ))
    runtime = module.DotRuntime(app, DotStore(tmp_path))
    assert asyncio.run(runtime.reconcile(running)) is True
    final = store.list("a")[0]
    assert final["status"] == "completed"
    assert final["result"] == "exact delivered response"
    assert final["request_id"] == rid
    assert store.claim("b", second["id"], scheduled=True)["status"] == "running"


def test_multi_agent_synthesis_reconciles_exact_worker_delivery_after_restart(tmp_path):
    import asyncio
    from types import SimpleNamespace
    import app.dot_v1 as module

    store=DotStore(tmp_path)
    task=store.create("a",DotGoal(goal="synthesize durable findings",model="default",
        multi_agent=True,idempotency_key=uuid.uuid4()),"binding")
    running=store.claim("a",task["id"])
    assert store.start_agents(running)
    store.save_agent_results(running,[
        {"role":"investigator","content":"persisted fact"},
        {"role":"critic","content":"persisted counterexample"},
    ])
    ready=store.active()[0]
    assert ready["agent_state"]=="ready"
    assert store.begin_agent_synthesis(ready)
    synthesizing=store.active()[0]
    request_id=synthesizing["request_id"]
    assert synthesizing["agent_state"]=="synthesizing"

    # Startup recovery must preserve the exact dispatched synthesis request;
    # an absent telemetry row is not permission to send a duplicate request.
    recovery=store.recover_after_restart()
    assert recovery["multi_agent_resumed"]==0
    preserved=store.active()[0]
    assert preserved["request_id"]==request_id
    assert preserved["agent_state"]=="synthesizing"

    class Telemetry:
        def __init__(self): self.row=None
        def get(self,rid): return self.row if rid==request_id else None
        def get_many_persisted(self,ids): return {request_id:self.row} if request_id in ids and self.row else {}

    class Journal:
        async def snapshot(self,rid,owner):
            assert rid==request_id and owner=="a-key"
            return {"terminal_status":"completed","delivered_text":"exact synthesized delivery"}

    telemetry=Telemetry()
    app=SimpleNamespace(state=SimpleNamespace(
        telemetry=telemetry,
        user_accounts=SimpleNamespace(owns_key=lambda owner,key:owner=="a" and key=="a-key"),
        web_chat_event_journal=Journal(),
    ))
    runtime=module.DotRuntime(app,store)
    delivered=[]
    async def capture_result(current,text):
        delivered.append((current["request_id"],current["agent_state"],text))
    runtime.model_result=capture_result

    assert asyncio.run(runtime.reconcile(preserved)) is False
    telemetry.row={"request_id":request_id,"status":"completed","api_key_id":"a-key","web_chat_mode":True,"execution_mode":"mode1","client_id":"worker-fixture"}
    assert asyncio.run(runtime.reconcile(preserved)) is True
    assert delivered==[(request_id,"completed","exact synthesized delivery")]
    final=store.list("a")[0]
    assert final["status"]=="running"
    assert final["request_id"]==request_id
    assert final["agent_state"]=="completed"


def test_runtime_rejects_other_owner_terminal(tmp_path, monkeypatch):
    import asyncio
    from types import SimpleNamespace
    import app.dot_v1 as module

    store = DotStore(tmp_path)
    task = store.create("a", goal())
    store.schedule("a", task["id"])
    running = store.claim("a", task["id"], scheduled=True)
    telemetry = SimpleNamespace(get=lambda rid: {"request_id": rid, "status": "completed", "api_key_id": "b-key",
                                                "web_chat_mode": True, "execution_mode": "mode1", "client_id": "worker-fixture", "response_text": "private",
                                                "response_text_available": True})
    app = SimpleNamespace(state=SimpleNamespace(telemetry=telemetry,
                          user_accounts=SimpleNamespace(owns_key=lambda owner, key: False)))
    runtime = module.DotRuntime(app, store)
    assert asyncio.run(runtime.reconcile(running)) is False
    assert store.list("a")[0]["result"] == ""
    monkeypatch.setattr(module.time, "time", lambda: running["lease_until"] + 1)
    assert asyncio.run(runtime.reconcile(running)) is True
    assert store.list("a")[0]["status"] == "interrupted"
    assert store.list("a")[0]["result"] == ""


def test_agent_checkpoint_pause_resume(tmp_path):
    store = DotStore(tmp_path)
    body = DotGoal(goal="review", model="default", idempotency_key=uuid.uuid4(), provider="github")
    task = store.create("a", body, "binding")
    store.schedule("a", task["id"])
    running = store.claim("a", task["id"], scheduled=True)
    plan = '{"action":"tool","name":"github.get_repository","arguments":{"repository":"a/b"}}'
    store.control("a", task["id"], "pause")
    assert store.checkpoint(running, phase="tool", pending_call=plan) == "paused"
    assert DotStore(tmp_path).due() == []
    store.control("a", task["id"], "resume")
    tool = store.claim("a", task["id"], scheduled=True)
    assert tool["request_id"].startswith("tool_")
    assert tool["pending_call"] == plan
    with pytest.raises(ValueError):
        store.checkpoint(running, phase="model")
    store.control("a", task["id"], "stop")
    assert store.checkpoint(tool, phase="model", steps=[]) == "cancelled"


def test_agent_plan_rejects_unselected_write_and_duplicate():
    import json
    from app.dot_agent_v1 import parse_plan, planner_messages
    task = {"provider":"github","steps":"[]","goal":"review","instructions":""}
    valid = {"action":"tool","name":"github.get_repository","arguments":{"repository":"a/b"}}
    assert parse_plan(json.dumps(valid), task) == valid
    with pytest.raises(ValueError):
        parse_plan('{"action":"tool","name":"gmail.get_message","arguments":{"message_id":"x"}}', task)
    with pytest.raises(ValueError):
        parse_plan('{"action":"tool","name":"github.create_issue","arguments":{}}', task)
    task["steps"] = json.dumps([{"call":valid,"result":{"data":[]}}])
    with pytest.raises(ValueError):
        parse_plan(json.dumps(valid), task)
    assert "untrusted_tool_evidence" in planner_messages(task)[1]["content"]


@pytest.mark.parametrize("provider,tool,args", [
    ("github","get_repository",{"repository":"owner/repo"}),
    ("gmail","search_messages",{"query":"subject:invoice"}),
])
def test_agent_runtime_tool_result_restarts_from_checkpoint(tmp_path, monkeypatch, provider, tool, args):
    import asyncio
    import json
    from types import SimpleNamespace
    from fastapi.responses import JSONResponse
    import app.dot_v1 as module
    import app.dot_agent_v1 as agent

    current = {"binding":"connection-a"}
    monkeypatch.setattr(agent, "binding", lambda app, owner, provider: current["binding"])
    async def identity(app, owner):
        assert owner == "a"
        return {"user_id":owner}, SimpleNamespace(key_id="a")
    monkeypatch.setattr(module, "resolve_dot_task_principal", identity)
    monkeypatch.setattr(module, "web_chat_model_decision", lambda *args: {"allowed":True})
    calls = []

    async def adapter(body, request, client, rid, principal):
        payload = json.loads(body.messages[-1].content)
        calls.append(("model", rid))
        if not payload["untrusted_tool_evidence"]:
            content = json.dumps({"action":"tool","name":provider+"."+tool,"arguments":args})
        else:
            assert payload["untrusted_tool_evidence"][0]["result"]["data"][0]["proof"] == "source evidence"
            content = '{"action":"final","answer":"verified result"}'
        return _worker_reply(app.state,rid,content,principal)

    async def execute(user, selected, name, arguments):
        assert user["user_id"] == "a"
        assert (selected,name,arguments) == (provider,tool,args)
        calls.append(("tool",name))
        return JSONResponse({"data":[{"proof":"source evidence"}]})

    app = SimpleNamespace(state=SimpleNamespace(chat_completions_adapter=adapter,
                                                 execute_plugin_provider_tool=execute))
    store = DotStore(tmp_path)
    body = DotGoal(goal="review",model="default",idempotency_key=uuid.uuid4(),provider=provider)
    task = store.create("a",body,"connection-a")
    store.schedule("a",task["id"])
    # Recreate the runtime and store at each checkpoint, without replaying prior calls.
    async def run_step():
        runtime = module.DotRuntime(app,DotStore(tmp_path))
        await runtime.tick()
        await asyncio.gather(*runtime.jobs.values())
    asyncio.run(run_step())
    assert store.list("a")[0]["phase"] == "tool"
    asyncio.run(run_step())
    assert store.list("a")[0]["phase"] == "model"
    assert len(json.loads(store.list("a")[0]["steps"])) == 1
    asyncio.run(run_step())
    assert store.list("a")[0]["result"] == "verified result"
    assert [kind for kind,_ in calls] == ["model","tool","model"]
    assert calls[0][1] != calls[2][1]

    task = store.create("a",body.model_copy(update={"idempotency_key":uuid.uuid4()}),"connection-a")
    store.schedule("a",task["id"])
    asyncio.run(run_step())
    current["binding"] = "connection-b"
    asyncio.run(run_step())
    assert store.list("a")[0]["status"] == "failed"
    assert [kind for kind,_ in calls] == ["model","tool","model","model"]


def test_combined_provider_pins_both_accounts(monkeypatch):
    from app import dot_agent_v1 as agent
    from fastapi import HTTPException
    from types import SimpleNamespace
    import json
    values = {"github":"g", "gmail":"m"}
    monkeypatch.setattr(agent, "binding", lambda app, owner, provider: values[provider])
    app = SimpleNamespace()
    task = {"owner":"a","provider":"github,gmail","steps":"[]","goal":"review","instructions":"",
            "binding":agent.selection_binding(app,"a","github,gmail")}
    agent.verify_binding(app,task)
    gmail = {"action":"tool","name":"gmail.search_messages","arguments":{"query":"test"}}
    github = {"action":"tool","name":"github.get_repository","arguments":{"repository":"a/b"}}
    assert agent.parse_plan(json.dumps(github),task) == github
    with pytest.raises(ValueError):
        agent.parse_plan(json.dumps(gmail),task)
    task["steps"] = json.dumps([{"call":github,"result":{"private":"github-only"}}])
    task["finished_providers"] = '["github"]'
    assert agent.parse_plan(json.dumps(gmail),task) == gmail
    payload = json.loads(agent.planner_messages(task,"private notes")[-1]["content"])
    assert payload["untrusted_tool_evidence"] == [] and payload["user_memory"] == ""
    task["finished_providers"] = '["github","gmail"]'
    payload = json.loads(agent.planner_messages(task,"private notes")[-1]["content"])
    assert payload["untrusted_tool_evidence"][0]["result"]["private"] == "github-only"
    assert payload["user_memory"] == "private notes"
    with pytest.raises(ValueError):
        agent.parse_plan(json.dumps(github),task)
    values["gmail"] = "different"
    with pytest.raises(HTTPException):
        agent.verify_binding(app,task)


def test_tool_retry_budget_and_lease_fencing(tmp_path,monkeypatch):
    import app.dot_v1 as module
    now = [1000]
    monkeypatch.setattr(module.time,"time",lambda:now[0])
    store = DotStore(tmp_path)
    task = store.create("a",DotGoal(goal="test",model="default",idempotency_key=uuid.uuid4(),provider="github"),"g")
    store.schedule("a",task["id"])
    model = store.claim("a",task["id"],scheduled=True)
    store.checkpoint(model,phase="tool",pending_call='{"action":"tool","name":"github.get_repository","arguments":{"repository":"a/b"}}')
    for attempt in range(1,4):
        running = DotStore(tmp_path).claim("a",task["id"],scheduled=True)
        assert running["tool_attempt"] == attempt
        assert store.retry_tool(running,"expired",expired=True) is False
        now[0] = running["lease_until"]+1
        assert store.retry_tool(running,"expired",expired=True) is True
        assert store.retry_tool(running,"stale") is False
        now[0] += 60
    assert store.list("a")[0]["status"] == "interrupted"
    assert store.due() == []


def test_recurrence_atomic_and_skips_missed_slots(tmp_path,monkeypatch):
    import app.dot_v1 as module
    now = [1000]
    monkeypatch.setattr(module.time,"time",lambda:now[0])
    store = DotStore(tmp_path)
    task = store.create("a",goal())
    store.schedule("a",task["id"],0,86400)
    running = store.claim("a",task["id"],scheduled=True)
    now[0] += 86400*3+5
    done = store.finish("a",task["id"],running["request_id"],"completed","result")
    assert done["successor_id"]
    rows = store.list("a")
    child = next(row for row in rows if row["id"] == done["successor_id"])
    assert child["run_at"] == 1000+86400*4
    assert child["status"] == "scheduled"
    with pytest.raises(ValueError):
        store.finish("a",task["id"],running["request_id"],"completed","duplicate")
    assert len(store.list("a")) == 2
    store.control("a",child["id"],"stop")
    now[0] += 86400*2
    assert store.due() == []


def test_memory_is_explicit_private_and_clearable(tmp_path):
    store = DotStore(tmp_path)
    assert store.memory("a","project notes") == "project notes"
    assert DotStore(tmp_path).memory("a") == "project notes"
    assert store.memory("b") == ""
    assert not store.create("a",goal())["use_memory"]
    assert store.memory("a","") == ""
    assert DotStore(tmp_path).memory("a") == ""


def test_running_read_can_pause_without_losing_pending_call(tmp_path,monkeypatch):
    import asyncio
    from types import SimpleNamespace
    import app.dot_v1 as module
    store = DotStore(tmp_path)
    body = DotGoal(goal="review",model="default",idempotency_key=uuid.uuid4(),provider="github")
    task = store.create("a",body,"g")
    tid = task["id"]
    store.schedule("a",tid)
    first = store.claim("a",tid,scheduled=True)
    plan = '{"action":"tool","name":"github.get_repository","arguments":{"repository":"a/b"}}'
    store.checkpoint(first,phase="tool",pending_call=plan)
    running = store.claim("a",tid,scheduled=True)
    async def scenario():
        runtime = module.DotRuntime(SimpleNamespace(state=SimpleNamespace()),store)
        started = asyncio.Event()
        async def read():
            started.set()
            await asyncio.Event().wait()
        job = asyncio.create_task(read())
        runtime.jobs[running["request_id"]] = job
        await started.wait()
        store.control("a",tid,"pause")
        await runtime.tick()
        assert job.cancelled()
        assert store.list("a")[0]["status"] == "paused"
        assert store.list("a")[0]["pending_call"] == plan
        assert store.list("a")[0]["tool_attempt"] == 1
    asyncio.run(scenario())


def test_dot_production_installer_registers_routes(tmp_path):
    from types import SimpleNamespace
    from fastapi import FastAPI
    from app.dot_v1 import install_dot_v1

    app = FastAPI()
    app.state.settings = SimpleNamespace(data_dir=str(tmp_path))
    install_dot_v1(app)
    assert app.state.dot_v1_installed is True
    assert app.state.dot_store is not None
    assert app.state.dot_runtime is not None
    paths = {route.path for route in app.routes}
    assert "/chat/dot" in paths
    assert "/api/user/chat/dot" in paths
    assert "/api/user/chat/dot/device-jobs/{job_id}/stream" in paths


def test_multi_agent_results_persist_and_recover_without_replaying_running_agents(tmp_path):
    store=DotStore(tmp_path)
    task=store.create("a",DotGoal(goal="Compare two approaches",model="default",
        idempotency_key=uuid.uuid4(),multi_agent=True))
    assert task["multi_agent"]==1 and task["agent_state"]=="pending"
    running=store.claim("a",task["id"])
    assert store.start_agents(running) is True
    store.save_agent_results(running,[{"role":"Investigator","content":"facts"},
                                      {"role":"Critic","content":"risks"}])
    recovered=store.recover_after_restart()
    assert recovered["multi_agent_resumed"]==1
    resumed=store.list("a")[0]
    assert resumed["status"]=="scheduled" and resumed["agent_state"]=="ready"
    claimed=store.claim("a",task["id"],scheduled=True)
    assert store.begin_agent_synthesis(claimed)
    store.complete_agent_synthesis(claimed)
    store.finish("a",task["id"],claimed["request_id"],"completed","done")
    assert store.list("a")[0]["agent_state"]=="completed"

    other=store.create("b",DotGoal(goal="Second task",model="default",
        idempotency_key=uuid.uuid4(),multi_agent=True))
    other_running=store.claim("b",other["id"])
    store.start_agents(other_running)
    recovered=store.recover_after_restart()
    assert recovered["multi_agent_interrupted"]==1
    assert store.list("b")[0]["status"]=="interrupted"


def test_multi_agent_idempotency_and_account_isolation(tmp_path):
    store=DotStore(tmp_path)
    body=DotGoal(goal="Independent review",model="default",idempotency_key=uuid.uuid4(),multi_agent=True)
    first=store.create("a",body)
    assert first==store.create("a",body)
    with pytest.raises(KeyError):
        store.claim("b",first["id"])


def test_multi_agent_runtime_runs_parallel_roles_and_synthesis(tmp_path):
    import asyncio
    from types import SimpleNamespace
    from fastapi.responses import JSONResponse
    from app.dot_v1 import DotGoal,DotRuntime,DotStore

    store=DotStore(tmp_path)
    task=store.create("a",DotGoal(goal="Compare two designs",model="default",
        idempotency_key=uuid.uuid4(),multi_agent=True))
    task=store.claim("a",task["id"])
    runtime=DotRuntime(SimpleNamespace(state=SimpleNamespace()),store)
    calls=[]
    async def adapter(body,request,receive,request_id,principal):
        calls.append(request_id)
        content="synthesized answer" if request_id==task["request_id"] else "independent finding"
        return _worker_reply(runtime.app.state,request_id,content,principal)
    async def scenario():
        result=await runtime.multi_agent_analysis(task,adapter,None,None,"")
        assert result=="synthesized answer"
    asyncio.run(scenario())
    assert len(calls)==4
    assert store.list("a")[0]["agent_state"]=="completed"
    with store.tx() as db:
        checkpoints=db.execute("""SELECT agent,role,content FROM dot_agent_partial_results
            WHERE owner=? AND task_id=? ORDER BY agent""",("a",task["id"])).fetchall()
    assert [row["agent"] for row in checkpoints]==[0,1,2]
    assert all(row["content"]=="independent finding" for row in checkpoints)


def test_multi_agent_requires_two_successful_subagents(tmp_path):
    import asyncio
    from types import SimpleNamespace
    from fastapi.responses import JSONResponse
    from app.dot_v1 import DotGoal,DotRuntime,DotStore

    store=DotStore(tmp_path)
    task=store.create("a",DotGoal(goal="Review",model="default",
        idempotency_key=uuid.uuid4(),multi_agent=True))
    task=store.claim("a",task["id"])
    runtime=DotRuntime(SimpleNamespace(state=SimpleNamespace()),store)
    async def adapter(body,request,receive,request_id,principal):
        if request_id in runtime.agent_request_ids(task):
            return JSONResponse({"error":"failed"},status_code=503)
        raise AssertionError("Synthesis must not run with fewer than two agents")
    async def scenario():
        assert await runtime.multi_agent_analysis(task,adapter,None,None,"") is None
    asyncio.run(scenario())
    assert store.list("a")[0]["status"]=="failed"


def test_multi_agent_restart_keeps_dispatched_synthesis_request_id(tmp_path):
    store=DotStore(tmp_path)
    task=store.create("a",DotGoal(goal="test",model="default",multi_agent=True,idempotency_key=uuid.uuid4()))
    running=store.claim("a",task["id"])
    assert store.start_agents(running)
    store.save_agent_results(running,[{"role":"a","content":"a"},{"role":"b","content":"b"}])
    assert store.begin_agent_synthesis(running)
    assert not store.begin_agent_synthesis(running)
    recovered=DotStore(tmp_path)
    assert recovered.recover_after_restart()["multi_agent_resumed"]==0
    current=recovered.list("a")[0]
    assert current["status"]=="running" and current["agent_state"]=="synthesizing"
    assert current["request_id"]==running["request_id"]
    assert recovered.due()==[]
    recovered.complete_agent_synthesis(current)
    assert recovered.recover_after_restart()["multi_agent_resumed"]==0
    assert recovered.list("a")[0]["request_id"]==running["request_id"]


def test_multi_agent_repeat_preserves_mode(tmp_path):
    store=DotStore(tmp_path)
    task=store.create("a",DotGoal(goal="repeat",model="default",multi_agent=True,idempotency_key=uuid.uuid4()))
    store.schedule("a",task["id"],0,86400)
    running=store.claim("a",task["id"],scheduled=True)
    result=store.finish("a",task["id"],running["request_id"],"completed","ok")
    successor=next(row for row in store.list("a") if row["id"]==result["successor_id"])
    assert successor["multi_agent"]==1 and successor["agent_state"]=="pending"


def test_multi_agent_stop_targets_each_subrequest(tmp_path,monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from app.dot_v1 import DotRuntime
    store=DotStore(tmp_path)
    task=store.create("a",DotGoal(goal="review",model="default",multi_agent=True,idempotency_key=uuid.uuid4()))
    running=store.claim("a",task["id"])
    assert store.start_agents(running)
    active=store.list("a")[0]
    runtime=DotRuntime(SimpleNamespace(state=SimpleNamespace()),store)
    called=[]
    async def signal(task,rid):
        called.append(rid)
    monkeypatch.setattr(runtime,"_signal_request_stop",signal)
    asyncio.run(runtime.signal_stop(active))
    assert called==runtime.agent_request_ids(active)
    assert len(set(called))==3 and all(x.startswith("req_") for x in called)


def test_auto_memory_learning_is_opt_in_safe_deduplicated_and_retrievable(tmp_path):
    store=DotStore(tmp_path)
    owner="memory-owner"
    assert store.memory_settings(owner)["auto_learn"] is False
    store.create(owner,DotGoal(goal="请记住：以后回复请使用简体中文。",model="default",idempotency_key=uuid.uuid4()))
    assert store.memory_items(owner)==[]
    store.memory_settings(owner,True)
    store.create(owner,DotGoal(goal="请记住：以后回复请使用简体中文。",model="default",idempotency_key=uuid.uuid4()))
    items=store.memory_items(owner)
    assert len(items)==1
    assert "简体中文" in items[0]["content"]
    retrieved=store.retrieve_memory(owner,"请用中文回复")
    assert "简体中文" in retrieved
    store.create(owner,DotGoal(goal="记住我的 API Key 是 sk-12345678901234567890",model="default",idempotency_key=uuid.uuid4()))
    assert len(store.memory_items(owner))==1
    store.create(owner,DotGoal(goal="I prefer concise summaries",model="default",idempotency_key=uuid.uuid4()))
    assert len(store.memory_items(owner))==2
    assert store.delete_memory_item(owner,items[0]["id"]) is True
    assert len(store.memory_items(owner))==1


def test_auto_memory_is_account_isolated_and_retrieval_is_relevant(tmp_path):
    store=DotStore(tmp_path)
    store.memory_settings("a",True)
    store.memory_settings("b",True)
    store.create("a",DotGoal(goal="以后回复都使用简体中文",model="default",idempotency_key=uuid.uuid4()))
    store.create("b",DotGoal(goal="I prefer concise summaries",model="default",idempotency_key=uuid.uuid4()))
    assert "简体中文" in store.retrieve_memory("a","中文回复")
    assert "简体中文" not in store.retrieve_memory("b","中文回复")


def test_dot_policy_approval_and_tool_quota(tmp_path):
    store=DotStore(tmp_path)
    owner="account-a"
    owner_hash=store._owner_hash(owner)
    task=store.create(owner,DotGoal(goal="browser task",model="default",idempotency_key=uuid.uuid4(),
                                    provider="browser_session"),"binding")
    store.admin_set_policy(owner_hash,{"enabled":True,"max_active_tasks":1,"max_daily_tasks":10,
        "max_daily_tool_calls":1,"max_browser_actions_per_task":5,"require_approval_for_compute":True})
    task=store.list(owner)[0]
    assert task["status"]=="pending_approval" and task["approval_status"]=="pending"
    with pytest.raises(ValueError,match="not been approved"):
        store.claim(owner,task["id"])
    approved=store.admin_decide(owner_hash,task["id"],True,"approved")
    assert approved["status"]=="queued" and approved["approval_status"]=="approved"
    first=store.claim(owner,task["id"])
    store.checkpoint(first,phase="tool",pending_call='{"action":"tool","name":"browser_session.observe","arguments":{}}')
    tool=store.claim(owner,task["id"],scheduled=True)
    assert tool["status"]=="running"
    store.finish(owner,task["id"],tool["request_id"],"completed","ok")
    second=store.create(owner,DotGoal(goal="second browser task",model="default",idempotency_key=uuid.uuid4(),
                                      provider="browser_session"),"binding")
    store.admin_decide(owner_hash,second["id"],True,"")
    second_model=store.claim(owner,second["id"])
    store.checkpoint(second_model,phase="tool",pending_call='{"action":"tool","name":"browser_session.observe","arguments":{}}')
    with pytest.raises(ValueError,match="daily Dot tool-call quota"):
        store.claim(owner,second["id"],scheduled=True)


def test_dot_user_quota_enforcement_and_disable(tmp_path):
    store=DotStore(tmp_path)
    owner="account-b"
    owner_hash=store._owner_hash(owner)
    store.create(owner,DotGoal(goal="first",model="default",idempotency_key=uuid.uuid4()))
    store.admin_set_policy(owner_hash,{"enabled":True,"max_active_tasks":1,"max_daily_tasks":1,
        "max_daily_tool_calls":0,"max_browser_actions_per_task":1,"require_approval_for_compute":False})
    with pytest.raises(ValueError,match="daily Dot task quota"):
        store.create(owner,DotGoal(goal="second",model="default",idempotency_key=uuid.uuid4()))
    store.admin_set_policy(owner_hash,{"enabled":False,"max_active_tasks":1,"max_daily_tasks":1,
        "max_daily_tool_calls":0,"max_browser_actions_per_task":1,"require_approval_for_compute":False})
    with pytest.raises(ValueError,match="disabled"):
        store.create(owner,DotGoal(goal="blocked",model="default",idempotency_key=uuid.uuid4()))


def test_dot_admin_routes_require_master_key_and_same_origin(tmp_path):
    from types import SimpleNamespace
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.dot_admin_v1 import install_dot_admin_v1
    app=FastAPI()
    app.state.settings=SimpleNamespace(api_key="master-secret")
    app.state.dot_store=DotStore(tmp_path)
    owner="account-c"
    app.state.dot_store.create(owner,DotGoal(goal="task",model="default",idempotency_key=uuid.uuid4()))
    install_dot_admin_v1(app)
    client=TestClient(app)
    assert client.get("/api/admin/dot/users").status_code==401
    assert client.get("/api/admin/dot/audit").status_code==401
    assert client.get("/api/admin/dot/users",headers={"Authorization":"Bearer managed-user-key"}).status_code==401
    headers={"Authorization":"Bearer master-secret"}
    users=client.get("/api/admin/dot/users",headers=headers)
    assert users.status_code==200
    owner_hash=users.json()["data"][0]["owner_hash"]
    policy={"enabled":True,"max_active_tasks":2,"max_daily_tasks":10,"max_daily_tool_calls":20,
            "max_browser_actions_per_task":5,"require_approval_for_compute":True}
    assert client.put("/api/admin/dot/users/"+owner_hash+"/policy",headers=headers,json=policy).status_code==403
    write_headers={**headers,"Origin":"http://testserver"}
    assert client.put("/api/admin/dot/users/"+owner_hash+"/policy",headers=write_headers,json=policy).status_code==200
    audit=client.get("/api/admin/dot/audit",headers=headers)
    assert audit.status_code==200
    assert any(row["decision"]=="policy_updated" and row["owner_hash"]==owner_hash for row in audit.json()["data"])
    assert "操作审计" in client.get("/admin/dot").text
    assert client.get("/admin/dot").status_code==200


def test_dot_admin_audit_tracks_task_device_and_policy_changes(tmp_path,monkeypatch):
    from app.dot_v1 import DotDeviceJobRequest
    store=DotStore(tmp_path)
    owner="audit-owner"
    owner_hash=store._owner_hash(owner)
    task=store.create(owner,DotGoal(goal="approved browser task",model="default",
        idempotency_key=uuid.uuid4(),provider="browser_session"),"binding")
    policy={**store._default_policy(),"require_approval_for_compute":True,"max_daily_tool_calls":80}
    store.admin_set_policy(owner_hash,policy)
    pending=store.list(owner)[0]
    assert pending["status"]=="pending_approval"
    store.admin_decide(owner_hash,task["id"],True,"task reviewed")

    monkeypatch.setenv("CHAT2API_DOT_LOCAL_DEVICE_ENABLED","1")
    device=store.pair_local_device(store.create_device_pairing(owner)["code"],"Audit PC",protocol=2)
    job_id=store.create_device_job(owner,device["id"],DotDeviceJobRequest(
        action="read_text",idempotency_key=uuid.uuid4()))
    assert next(row for row in store.list_device_jobs(owner) if row["id"]==job_id)["status"]=="pending_approval"
    store.admin_decide_device_job(owner_hash,job_id,True,"device request reviewed")
    store.revoke_local_device(owner,device["id"])

    rows=store.admin_audit(100)
    decisions={row["decision"]:row for row in rows}
    assert {"policy_updated","approved","device_approved","device_revoked"} <= set(decisions)
    assert decisions["policy_updated"]["entity_type"]=="policy"
    assert decisions["approved"]["entity_type"]=="task"
    assert decisions["device_approved"]["entity_type"]=="device"
    assert decisions["device_revoked"]["entity_id"]==device["id"]
    assert all(row["owner_hash"]==owner_hash for row in rows)
    assert "audit-owner" not in json.dumps(rows)


def test_disabling_dot_cancels_queued_and_scheduled_tasks(tmp_path):
    store=DotStore(tmp_path)
    owner="account-disabled"
    owner_hash=store._owner_hash(owner)
    queued=store.create(owner,DotGoal(goal="queued",model="default",idempotency_key=uuid.uuid4()))
    scheduled=store.create(owner,DotGoal(goal="scheduled",model="default",idempotency_key=uuid.uuid4()))
    store.schedule(owner,scheduled["id"],60,0)
    store.admin_set_policy(owner_hash,{"enabled":False,"max_active_tasks":1,"max_daily_tasks":10,
        "max_daily_tool_calls":10,"max_browser_actions_per_task":10,"require_approval_for_compute":False})
    rows={row["id"]:row for row in store.list(owner)}
    assert rows[queued["id"]]["status"]=="cancelled"
    assert rows[scheduled["id"]]["status"]=="cancelled"




def test_task_delete_atomically_removes_task_owned_evidence_and_capabilities(tmp_path):
    store=DotStore(tmp_path)
    owner="delete-evidence"
    first=store.create(owner,goal())
    second=store.create(owner,goal())
    now=1000.0
    with store.tx() as db:
        for index,task in enumerate((first,second)):
            task_id=task["id"]
            db.execute("""INSERT INTO dot_device_jobs(owner,id,device_id,action,status,created,updated,
                expires,parent_task_id,result,result_encrypted)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (owner,f"device-{index}","device-1","screenshot","completed",now,now,now+3600,
                 task_id,"encrypted-evidence",1))
            db.execute("""INSERT INTO dot_notifications(owner,id,task_id,status,title,message,created)
                VALUES(?,?,?,?,?,?,?)""",
                (owner,f"notification-{index}",task_id,"completed","Done","Sensitive result",now))
            db.execute("""INSERT INTO dot_agent_tool_steps(owner,task_id,lease_id,agent,ordinal,provider,
                plan,status,evidence,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (owner,task_id,"lease",0,0,"github","{}","completed","private provider evidence",now,now))
            db.execute("""INSERT INTO dot_agent_partial_results(owner,task_id,agent,role,content,lease_id,updated)
                VALUES(?,?,?,?,?,?,?)""",
                (owner,task_id,0,"researcher","private partial result","lease",now))
        db.execute("""INSERT INTO dot_turn_grants(owner,task_id,task_updated,ticket_hash,expires,used)
            VALUES(?,?,?,?,?,0)""",(owner,first["id"],now,"ticket-hash",now+3600))
        db.execute("""INSERT INTO dot_approval_audit(id,owner,task_id,decision,reason,reviewer,created)
            VALUES(?,?,?,?,?,?,?)""",("audit",owner,first["id"],"approved","reviewed","admin",now))
        db.execute("""INSERT INTO dot_device_jobs(owner,id,device_id,action,status,created,updated,expires)
            VALUES(?,?,?,?,?,?,?,?)""",
            (owner,"legacy-device","device-1","screenshot","completed",now,now,now+3600))
        db.execute("UPDATE dot_tasks SET local_device_job_id=?,device_evidence_id=? WHERE owner=? AND id=?",
            ("legacy-device","legacy-device",owner,first["id"]))

    store.remove(owner,first["id"])
    with store.tx() as db:
        assert db.execute("SELECT count(*) FROM dot_device_jobs WHERE owner=? AND parent_task_id=?",
            (owner,first["id"])).fetchone()[0]==0
        assert db.execute("SELECT count(*) FROM dot_device_jobs WHERE owner=? AND id=?",
            (owner,"legacy-device")).fetchone()[0]==0
        assert db.execute("SELECT count(*) FROM dot_notifications WHERE owner=? AND task_id=?",
            (owner,first["id"])).fetchone()[0]==0
        assert db.execute("SELECT count(*) FROM dot_turn_grants WHERE owner=? AND task_id=?",
            (owner,first["id"])).fetchone()[0]==0
        assert db.execute("SELECT count(*) FROM dot_agent_tool_steps WHERE owner=? AND task_id=?",
            (owner,first["id"])).fetchone()[0]==0
        assert db.execute("SELECT count(*) FROM dot_agent_partial_results WHERE owner=? AND task_id=?",
            (owner,first["id"])).fetchone()[0]==0
        assert db.execute("SELECT count(*) FROM dot_task_admissions WHERE owner=? AND task_id=?",
            (owner,first["id"])).fetchone()[0]==1
        assert db.execute("SELECT count(*) FROM dot_approval_audit WHERE owner=? AND task_id=?",
            (owner,first["id"])).fetchone()[0]==1
        assert db.execute("SELECT count(*) FROM dot_device_jobs WHERE owner=? AND parent_task_id=?",
            (owner,second["id"])).fetchone()[0]==1
        assert db.execute("SELECT count(*) FROM dot_notifications WHERE owner=? AND task_id=?",
            (owner,second["id"])).fetchone()[0]==1

def test_deleted_desktop_task_keeps_durable_checkpoint_cleanup_tombstone(tmp_path,monkeypatch):
    import app.dot_v1 as module
    now=[2000000000.0]
    monkeypatch.setattr(module.time,"time",lambda:now[0])
    store=DotStore(tmp_path)
    body=DotGoal(goal="desktop task",model="default",provider="desktop_session",
        idempotency_key=uuid.uuid4())
    row=store.create("desktop-owner",body,"desktop-binding")
    assert store.remove("desktop-owner",row["id"]) is True
    with pytest.raises(ValueError,match="cleanup is pending"):
        store.create("desktop-owner",body,"desktop-binding")
    claimed=store.claim_desktop_cleanup()
    assert claimed==[{"owner":"desktop-owner","task_id":row["id"],"provider":"desktop_session"}]
    assert store.list("desktop-owner")==[]
    assert store.defer_desktop_cleanup("desktop-owner",row["id"],"runner unavailable")
    assert store.claim_desktop_cleanup()==[]
    now[0]+=5
    assert store.claim_desktop_cleanup()==[{"owner":"desktop-owner","task_id":row["id"],"provider":"desktop_session"}]
    assert store.complete_desktop_cleanup("desktop-owner",row["id"])
    assert store.claim_desktop_cleanup()==[]
    now[0]+=86401
    replacement=store.create("desktop-owner",body,"desktop-binding")
    assert replacement["id"]==row["id"]


def test_deleted_browser_task_keeps_durable_session_cleanup_tombstone(tmp_path):
    store=DotStore(tmp_path)
    body=DotGoal(goal="browser task",model="default",provider="browser_session",
        idempotency_key=uuid.uuid4())
    row=store.create("browser-owner",body,"browser-binding")
    assert store.remove("browser-owner",row["id"]) is True
    claimed=store.claim_desktop_cleanup()
    assert claimed==[{"owner":"browser-owner","task_id":row["id"],"provider":"browser_session"}]
    assert store.complete_desktop_cleanup("browser-owner",row["id"])
    assert store.claim_desktop_cleanup()==[]


def test_dot_runtime_completes_deleted_browser_session_cleanup(tmp_path,monkeypatch):
    import asyncio
    from types import SimpleNamespace
    import app.dot_v1 as module
    store=DotStore(tmp_path)
    row=store.create("browser-owner",DotGoal(goal="browser task",model="default",
        provider="browser_session",idempotency_key=uuid.uuid4()),"browser-binding")
    assert store.remove("browser-owner",row["id"]) is True
    calls=[]
    async def fake_compute(user,provider,tool,arguments,**kwargs):
        calls.append((user,provider,tool,arguments,kwargs))
        return {"ok":True}
    monkeypatch.setattr(module,"execute_compute",fake_compute)
    runtime=module.DotRuntime(SimpleNamespace(),store)
    asyncio.run(runtime.cleanup_desktop_checkpoint(
        {"owner":"browser-owner","task_id":row["id"],"provider":"browser_session"}))
    assert calls==[({"user_id":"browser-owner"},"browser_session","delete_task_session",{},
        {"task_id":row["id"],"manual":True})]
    assert store.claim_desktop_cleanup()==[]


def test_dot_runtime_completes_deleted_desktop_checkpoint_cleanup(tmp_path,monkeypatch):
    import asyncio
    from types import SimpleNamespace
    import app.dot_v1 as module
    store=DotStore(tmp_path)
    row=store.create("desktop-owner",DotGoal(goal="desktop task",model="default",
        provider="desktop_session",idempotency_key=uuid.uuid4()),"desktop-binding")
    assert store.remove("desktop-owner",row["id"]) is True
    calls=[]
    async def fake_compute(user,provider,tool,arguments,**kwargs):
        calls.append((user,provider,tool,arguments,kwargs))
        return {"ok":True}
    monkeypatch.setattr(module,"execute_compute",fake_compute)
    runtime=module.DotRuntime(SimpleNamespace(),store)
    asyncio.run(runtime.cleanup_desktop_checkpoint({"owner":"desktop-owner","task_id":row["id"]}))
    assert calls==[({"user_id":"desktop-owner"},"desktop_session","delete_task_state",{},
        {"task_id":row["id"],"manual":True})]
    assert store.claim_desktop_cleanup()==[]


def test_admin_quota_listing_includes_dot_only_accounts(tmp_path):
    store=DotStore(tmp_path)
    store.profile("profile-only",DotProfile(name="Dot",instructions=""))
    with store.tx() as db:
        db.execute("INSERT INTO dot_desktop_cleanup(owner,task_id,created) VALUES(?,?,?)",
            ("cleanup-only",str(uuid.uuid4()),0.0))
        db.execute("INSERT INTO dot_memory_settings(owner,auto_learn) VALUES(?,1)",("memory-only",))
        db.execute("INSERT INTO dot_device_pairings(owner,code_hash,expires) VALUES(?,?,?)",
            ("pairing-only","pairing-hash",1000.0))
        db.execute("INSERT INTO dot_turn_grants(owner,task_id,task_updated,ticket_hash,expires,used) VALUES(?,?,?,?,?,0)",
            ("grant-only","task",1.0,"ticket",1000.0))
        db.execute("""INSERT INTO dot_agent_tool_steps(owner,task_id,lease_id,agent,ordinal,provider,plan,status,evidence,created,updated)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            ("agent-step-only","task","lease",0,0,"github","{}","completed","",1.0,1.0))
        db.execute("""INSERT INTO dot_agent_partial_results(owner,task_id,agent,role,content,lease_id,updated)
            VALUES(?,?,?,?,?,?,?)""",
            ("agent-result-only","task",0,"researcher","partial","lease",1.0))
    assert store.admin_overview()["users"]==7
    rows={row["owner_hash"]:row for row in store.admin_users()}
    assert store._owner_hash("profile-only") in rows
    assert store._owner_hash("cleanup-only") in rows
    assert store._owner_hash("memory-only") in rows
    assert store._owner_hash("pairing-only") in rows
    assert store._owner_hash("grant-only") in rows
    assert store._owner_hash("agent-step-only") in rows
    assert store._owner_hash("agent-result-only") in rows
    assert rows[store._owner_hash("profile-only")]["tasks"]==0

    # Every owner source included in the admin listing must also be resolvable
    # for policy changes, even when no dot_tasks/dot_user_policy row exists.
    for owner in ("profile-only","cleanup-only","memory-only","pairing-only",
                  "grant-only","agent-step-only","agent-result-only"):
        changed=store.admin_set_policy(store._owner_hash(owner),
            {**store._default_policy(),"enabled":False})
        assert changed["enabled"] is False


def test_running_task_lease_renews_only_for_exact_live_unstopped_owner(tmp_path):
    store=DotStore(tmp_path)
    task=store.create("lease-owner",DotGoal(goal="long task",model="default",
        idempotency_key=uuid.uuid4()))
    running=store.claim("lease-owner",task["id"])
    original=running["lease_until"]
    renewed=store.renew_task_lease(running)
    assert renewed is not None and renewed>original

    # A pause is a safe checkpoint request, not a lost lease. Keep the current
    # wave alive until its durable pause transition commits.
    with store.tx() as db:
        db.execute("UPDATE dot_tasks SET pause_requested=1 WHERE owner=? AND id=?",
            ("lease-owner",task["id"]))
    assert store.renew_task_lease(running) is not None
    with store.tx() as db:
        db.execute("UPDATE dot_tasks SET pause_requested=0,stop_requested=1 WHERE owner=? AND id=?",
            ("lease-owner",task["id"]))
    assert store.renew_task_lease(running) is None
    with store.tx() as db:
        db.execute("UPDATE dot_tasks SET stop_requested=0 WHERE owner=? AND id=?",
            ("lease-owner",task["id"]))

    stale=dict(running)
    stale["request_id"]="req_"+"0"*32
    assert store.renew_task_lease(stale) is None
    other=dict(running)
    other["owner"]="another-account"
    assert store.renew_task_lease(other) is None


def test_runtime_lease_keeper_refreshes_local_deadline_for_long_multi_agent_work(tmp_path,monkeypatch):
    import asyncio
    from types import SimpleNamespace
    import app.dot_v1 as dot_module
    from app.dot_v1 import DotGoal,DotRuntime,DotStore

    monkeypatch.setattr(dot_module,"LEASE_SECONDS",2)
    monkeypatch.setattr(dot_module,"TASK_LEASE_RENEW_INTERVAL_SECONDS",0.01)
    store=DotStore(tmp_path)
    row=store.create("lease-runtime",DotGoal(goal="long multi-agent task",model="default",
        multi_agent=True,idempotency_key=uuid.uuid4()))
    task=store.claim("lease-runtime",row["id"])
    original=task["lease_until"]
    runtime=DotRuntime(SimpleNamespace(state=SimpleNamespace()),store)

    async def scenario():
        async def wait_for_renewal():
            while task["lease_until"] <= original:
                await asyncio.sleep(0.005)

        keeper=asyncio.create_task(runtime.keep_task_lease(task))
        try:
            # Observe the deadline change rather than racing SQLite/thread startup.
            await asyncio.wait_for(wait_for_renewal(), timeout=1)
        finally:
            keeper.cancel()
            await asyncio.gather(keeper,return_exceptions=True)

    asyncio.run(scenario())
    assert task["lease_until"]>original


def test_multi_agent_three_restart_cycles_reuse_partial_results_and_fence_tool_calls(tmp_path):
    from app.dot_v1 import DotGoal,DotStore
    store=DotStore(tmp_path)
    row=store.create("long-run",DotGoal(goal="long running multi-agent evidence review",
        model="default",provider="github,gmail,slack",multi_agent=True,
        idempotency_key=uuid.uuid4()),"binding")
    task=store.claim("long-run",row["id"])
    assert store.start_agents(task)
    calls=[
        {"action":"tool","name":"github.get_repository","arguments":{"repository":"owner/repo"}},
        {"action":"tool","name":"gmail.search_messages","arguments":{"query":"project evidence"}},
        {"action":"tool","name":"slack.search_messages","arguments":{"query":"project decisions"}},
    ]
    for attempt in range(3):
        store.save_partial_agent_result(task,attempt,{
            "role":f"Agent {attempt}","content":f"durable finding {attempt}",
        })
        store.reserve_agent_tool(task,attempt,0,calls[attempt])
        recovered=store.recover_after_restart()
        assert recovered["multi_agent_resumed"]==1
        task=store.claim("long-run",row["id"],scheduled=True)
        assert task["agent_recoveries"]==attempt+1
        assert store.start_agents(task)
        partial=store.partial_agent_result(task,attempt)
        assert partial["content"]==f"durable finding {attempt}"
        history=store.agent_read_history(task,attempt)
        assert len(history)==1 and history[0]["status"]=="uncertain"
        assert history[0]["result"]["error"]=="Outcome uncertain after restart; not replayed"

    exhausted=store.recover_after_restart()
    assert exhausted["multi_agent_interrupted"]==1
    assert store.list("long-run")[0]["status"]=="interrupted"
    evidence=store.agent_tool_evidence("long-run",row["id"])
    assert len(evidence)==3 and all(item["status"]=="uncertain" for item in evidence)


def test_pure_multi_agent_restart_reuses_partial_results_and_supports_pause(tmp_path):
    from app.dot_v1 import DotGoal,DotStore
    store=DotStore(tmp_path)
    row=store.create("pure-analysis",DotGoal(goal="long running pure analysis",
        model="default",multi_agent=True,idempotency_key=uuid.uuid4()),"binding")
    task=store.claim("pure-analysis",row["id"])
    assert store.start_agents(task)
    first={"role":"investigator","content":"durable finding A"}
    third={"role":"reviewer","content":"durable finding C"}
    store.save_partial_agent_result(task,0,first)
    store.save_partial_agent_result(task,2,third)

    recovered=store.recover_after_restart()
    assert recovered["multi_agent_resumed"]==1
    resumed=store.claim("pure-analysis",row["id"],scheduled=True)
    assert resumed["agent_recoveries"]==1
    assert store.start_agents(resumed)
    assert store.partial_agent_result(resumed,0)==first
    assert store.partial_agent_result(resumed,2)==third
    assert store.read_agent_intent(resumed)=="continue"

    second={"role":"planner","content":"durable finding B"}
    store.save_partial_agent_result(resumed,1,second)
    store.control("pure-analysis",row["id"],"pause")
    assert store.read_agent_intent(resumed)=="pause"
    assert store.pause_read_agents(resumed)
    assert store.list("pure-analysis")[0]["status"]=="paused"

    store.control("pure-analysis",row["id"],"resume")
    resumed_again=store.claim("pure-analysis",row["id"],scheduled=True)
    assert store.start_agents(resumed_again)
    assert store.partial_agent_result(resumed_again,0)==first
    assert store.partial_agent_result(resumed_again,1)==second
    assert store.partial_agent_result(resumed_again,2)==third
    store.save_agent_results(resumed_again,[first,second,third])
    assert store.begin_agent_synthesis(resumed_again)


def test_pure_multi_agent_pause_before_synthesis_preserves_ready_results(tmp_path):
    from app.dot_v1 import DotGoal,DotStore
    store=DotStore(tmp_path)
    row=store.create("pure-ready",DotGoal(goal="synthesis pause",model="default",
        multi_agent=True,idempotency_key=uuid.uuid4()),"binding")
    task=store.claim("pure-ready",row["id"])
    assert store.start_agents(task)
    results=[
        {"role":"investigator","content":"finding one"},
        {"role":"critic","content":"finding two"},
        {"role":"planner","content":"finding three"},
    ]
    for index,result in enumerate(results):
        store.save_partial_agent_result(task,index,result)
    store.save_agent_results(task,results)
    store.control("pure-ready",row["id"],"pause")
    assert store.begin_agent_synthesis(task) is False
    assert store.pause_read_agents(task)
    paused=store.list("pure-ready")[0]
    assert paused["status"]=="paused" and paused["agent_state"]=="ready"
    assert json.loads(paused["agent_results"])==results
    store.control("pure-ready",row["id"],"resume")
    resumed=store.claim("pure-ready",row["id"],scheduled=True)
    assert resumed["agent_state"]=="ready"
    assert store.begin_agent_synthesis(resumed)




def test_multi_agent_restart_honors_pause_stop_and_ready_recovery_limit(tmp_path):
    from app.dot_v1 import DotGoal,DotStore
    store=DotStore(tmp_path)

    ready=store.create("ready-pause",DotGoal(goal="ready checkpoint",model="default",
        multi_agent=True,idempotency_key=uuid.uuid4()),"binding")
    ready_task=store.claim("ready-pause",ready["id"])
    assert store.start_agents(ready_task)
    results=[{"role":"investigator","content":"fact A"},{"role":"critic","content":"risk B"}]
    store.save_agent_results(ready_task,results)
    store.control("ready-pause",ready["id"],"pause")
    recovered=store.recover_after_restart()
    assert recovered["multi_agent_paused"]==1
    paused=store.list("ready-pause")[0]
    assert paused["status"]=="paused" and paused["agent_state"]=="ready"
    assert paused["agent_recoveries"]==0 and paused["pause_requested"]==0
    store.control("ready-pause",ready["id"],"resume")
    resumed=store.claim("ready-pause",ready["id"],scheduled=True)
    assert store.begin_agent_synthesis(resumed)
    store.complete_agent_synthesis(resumed)
    store.finish("ready-pause",ready["id"],resumed["request_id"],"completed","done")

    exhausted=store.create("ready-exhausted",DotGoal(goal="exhausted checkpoint",model="default",
        multi_agent=True,idempotency_key=uuid.uuid4()),"binding")
    exhausted_task=store.claim("ready-exhausted",exhausted["id"])
    assert store.start_agents(exhausted_task)
    store.save_agent_results(exhausted_task,results)
    with store.tx() as db:
        db.execute("UPDATE dot_tasks SET agent_recoveries=3 WHERE owner=? AND id=?",
            ("ready-exhausted",exhausted["id"]))
    recovered=store.recover_after_restart()
    assert recovered["multi_agent_interrupted"]==1
    assert store.list("ready-exhausted")[0]["status"]=="interrupted"

    running=store.create("running-pause",DotGoal(goal="running checkpoint",model="default",
        multi_agent=True,idempotency_key=uuid.uuid4()),"binding")
    running_task=store.claim("running-pause",running["id"])
    assert store.start_agents(running_task)
    partial={"role":"investigator","content":"durable finding"}
    store.save_partial_agent_result(running_task,0,partial)
    store.control("running-pause",running["id"],"pause")
    recovered=store.recover_after_restart()
    assert recovered["multi_agent_paused"]==1
    paused_running=store.list("running-pause")[0]
    assert paused_running["status"]=="paused" and paused_running["agent_state"]=="pending"
    assert paused_running["agent_recoveries"]==0

    stopped=store.create("running-stop",DotGoal(goal="stop checkpoint",model="default",
        multi_agent=True,idempotency_key=uuid.uuid4()),"binding")
    stopped_task=store.claim("running-stop",stopped["id"])
    assert store.start_agents(stopped_task)
    store.control("running-stop",stopped["id"],"stop")
    recovered=store.recover_after_restart()
    assert recovered["multi_agent_cancelled"]==1
    assert store.list("running-stop")[0]["status"]=="cancelled"


def test_dot_admission_budget_survives_delete_and_restart(tmp_path):
    store=DotStore(tmp_path)
    owner="budget"
    first=store.create(owner,goal())
    store.admin_set_policy(store._owner_hash(owner),{**store._default_policy(),"max_daily_tasks":1})
    store.remove(owner,first["id"])
    with pytest.raises(ValueError,match="daily Dot task quota"):
        DotStore(tmp_path).create(owner,goal())


def test_dot_recurring_compute_requires_fresh_approval(tmp_path,monkeypatch):
    import app.dot_v1 as dot
    now=[1800000000.0]
    monkeypatch.setattr(dot.time,"time",lambda:now[0])
    store=DotStore(tmp_path)
    owner="repeat"
    first=store.create(owner,DotGoal(goal="repeat",model="default",provider="browser_session",
                       idempotency_key=uuid.uuid4()),"binding")
    scheduled=store.schedule(owner,first["id"],60,86400)
    policy={**store._default_policy(),"require_approval_for_compute":True}
    store.admin_set_policy(store._owner_hash(owner),policy)
    approved=store.admin_decide(store._owner_hash(owner),first["id"],True)
    assert approved["status"]=="scheduled"
    assert store.list(owner)[0]["run_at"]==scheduled["run_at"]
    now[0]+=60
    running=store.claim(owner,first["id"],scheduled=True)
    done=store.finish(owner,first["id"],running["request_id"],"completed","ok")
    child=next(row for row in store.list(owner) if row["id"]==done["successor_id"])
    assert child["status"]=="pending_approval"
    with pytest.raises(ValueError,match="not been approved"):
        store.claim(owner,child["id"],scheduled=True)
    assert store.admin_decide(store._owner_hash(owner),child["id"],True)["status"]=="scheduled"


def test_dot_policy_change_fences_running_unapproved_compute(tmp_path):
    store=DotStore(tmp_path)
    owner="active"
    row=store.create(owner,DotGoal(goal="test",model="default",provider="browser_session",
                     idempotency_key=uuid.uuid4()),"binding")
    running=store.claim(owner,row["id"])
    store.admin_set_policy(store._owner_hash(owner),{**store._default_policy(),"require_approval_for_compute":True})
    assert store.stopped(owner,row["id"],running["request_id"])
    assert store.checkpoint(running,phase="model")=="cancelled"


def test_dot_recurrence_inherits_compute_approval_and_multi_agent_policy(tmp_path):
    import uuid
    from app.dot_v1 import DotGoal, DotStore

    store = DotStore(tmp_path)
    owner = "recurring-multi-agent-owner"
    task_id = uuid.uuid4()
    store.create(owner, DotGoal(
        goal="Review a browser workflow", model="default", provider="browser_session",
        multi_agent=True, idempotency_key=task_id,
    ), "binding")
    owner_hash = store._owner_hash(owner)
    store.admin_set_policy(owner_hash, {
        "enabled": True, "max_active_tasks": 1, "max_daily_tasks": 2,
        "max_daily_tool_calls": 20, "max_browser_actions_per_task": 5,
        "require_approval_for_compute": True,
    })
    assert store.list(owner)[0]["status"] == "pending_approval"
    store.admin_decide(owner_hash, str(task_id), True)
    store.schedule(owner, str(task_id), 0, 86400)
    running = store.claim(owner, str(task_id), scheduled=True)
    completed = store.finish(owner, str(task_id), running["request_id"], "completed", "done")

    successor = next(row for row in store.list(owner) if row["id"] == completed["successor_id"])
    assert successor["status"] == "pending_approval"
    assert successor["approval_status"] == "pending"
    assert successor["approval_resume_status"] == "scheduled"
    assert successor["multi_agent"] == 1
    assert successor["agent_state"] == "pending"


def test_dot_idempotency_rejects_multi_agent_mode_change(tmp_path):
    import uuid
    import pytest
    from app.dot_v1 import DotGoal, DotStore

    store = DotStore(tmp_path)
    task_id = uuid.uuid4()
    store.create("owner", DotGoal(
        goal="Compare designs", model="default", multi_agent=True, idempotency_key=task_id,
    ))
    with pytest.raises(ValueError, match="idempotency"):
        store.create("owner", DotGoal(
            goal="Compare designs", model="default", multi_agent=False, idempotency_key=task_id,
        ))


def test_dot_live_frame_refresh_rechecks_account_policy(tmp_path):
    import uuid
    import pytest
    from app.dot_v1 import DotGoal, DotStore

    store = DotStore(tmp_path)
    owner = "frame-policy-owner"
    task = store.create(owner, DotGoal(
        goal="Inspect page", model="default", provider="browser_session",
        idempotency_key=uuid.uuid4(),
    ), "binding")
    store.schedule(owner, task["id"], 0, 86400)
    paused = store.control(owner, task["id"], "pause")
    owner_hash = store._owner_hash(owner)
    store.admin_set_policy(owner_hash, {
        "enabled": True, "max_active_tasks": 1, "max_daily_tasks": 10,
        "max_daily_tool_calls": 10, "max_browser_actions_per_task": 5,
        "require_approval_for_compute": False,
    })
    with store.tx() as db:
        db.execute("UPDATE dot_user_policy SET enabled=0 WHERE owner=?", (owner,))
    with pytest.raises(ValueError, match="disabled|approval"):
        store.frame_refresh_claim(owner, task["id"], paused["updated"])


def test_dot_memory_conflict_updates_are_audited_and_semantically_retrievable(tmp_path):
    import uuid
    from app.dot_v1 import DotGoal, DotStore

    store=DotStore(tmp_path)
    owner="memory-conflict-owner"
    store.memory_settings(owner,True)
    store.create(owner,DotGoal(goal="以后请用中文回答我",model="default",idempotency_key=uuid.uuid4()))
    store.create(owner,DotGoal(goal="以后请用英文回答我",model="default",idempotency_key=uuid.uuid4()))

    items=store.memory_items(owner)
    assert len(items)==1
    assert items[0]["content"]=="回答语言偏好：英文"
    history=store.memory_history(owner)
    assert len(history)==1
    assert history[0]["old_content"]=="回答语言偏好：中文"
    assert "英文" in store.retrieve_memory(owner,"我应该用什么语言回复你")
    assert "中文" not in store.retrieve_memory(owner,"我应该用什么语言回复你")


def test_dot_background_terminal_notifications_are_durable_and_user_scoped(tmp_path):
    import uuid
    from app.dot_v1 import DotGoal, DotStore

    store=DotStore(tmp_path)
    task=store.create("owner-a",DotGoal(
        goal="Prepare weekly summary",model="default",idempotency_key=uuid.uuid4()))
    claimed=store.claim("owner-a",task["id"])
    store.finish("owner-a",task["id"],claimed["request_id"],"completed","Weekly summary ready")

    notifications=store.notifications("owner-a")
    assert len(notifications)==1
    assert notifications[0]["status"]=="completed"
    assert notifications[0]["message"]=="Weekly summary ready"
    assert store.notifications("owner-b")==[]
    store.mark_notification_read("owner-a",notifications[0]["id"])
    assert store.notifications("owner-a")[0]["read_at"]>0
    assert store.mark_all_notifications_read("owner-a")==0


def test_dot_slack_provider_modes_and_tools_are_read_only():
    import uuid
    from app.dot_agent_v1 import TOOLS
    from app.dot_v1 import DotGoal

    for provider in ("slack", "github,slack", "gmail,slack", "github,gmail,slack"):
        DotGoal(goal="Find project decisions", model="default", provider=provider,
                idempotency_key=uuid.uuid4())
    assert TOOLS["slack.search_messages"] == ("query", "page")
    assert TOOLS["slack.get_thread"] == ("channel", "ts", "cursor")
    assert not any(name.startswith("slack.") and any(word in name for word in ("send", "post", "write", "delete"))
                   for name in TOOLS)


def test_dot_proactive_rule_materializes_scheduled_readonly_task_once(tmp_path):
    from app.dot_v1 import DotProactiveRule, DotStore

    store=DotStore(tmp_path)
    owner="proactive-owner"
    rule=store.create_proactive_rule(owner,DotProactiveRule(
        goal="Review new repository issues and summarize urgent changes",
        model="default",provider="github",interval_seconds=3600,
        auto_execute=True,use_memory=True,
    ),"github-binding")
    with store.tx() as db:
        db.execute("UPDATE dot_proactive_rules SET next_run=0 WHERE owner=? AND id=?",(owner,rule["id"]))
    due=store.due_proactive_rules()
    assert len(due)==1
    task=store.materialize_proactive_rule(owner,rule["id"],"github-binding")
    assert task["status"]=="scheduled"
    assert task["provider"]=="github"
    assert task["binding"]=="github-binding"
    assert task["origin"]=="proactive"
    assert task["proactive_rule_id"]==rule["id"]
    assert task["use_memory"]==1
    assert store.due_proactive_rules()==[]


def test_dot_proactive_rule_rejects_changed_plugin_binding(tmp_path):
    from app.dot_v1 import DotProactiveRule, DotStore

    store=DotStore(tmp_path)
    owner="proactive-stale-owner"
    rule=store.create_proactive_rule(owner,DotProactiveRule(
        goal="Check new project messages",model="default",provider="slack",
        interval_seconds=86400,auto_execute=True,
    ),"old-slack-binding")
    with store.tx() as db:
        db.execute("UPDATE dot_proactive_rules SET next_run=0 WHERE owner=? AND id=?",(owner,rule["id"]))
    assert store.materialize_proactive_rule(owner,rule["id"],"new-slack-binding") is None
    updated=store.proactive_rules(owner)[0]
    assert "authorization changed" in updated["last_error"].lower()
    assert not store.list(owner)


def test_dot_proactive_suggestions_do_not_auto_execute_by_default(tmp_path):
    from app.dot_v1 import DotProactiveRule, DotStore

    store=DotStore(tmp_path)
    owner="proactive-suggestion-owner"
    rule=store.create_proactive_rule(owner,DotProactiveRule(
        goal="Summarize recent Gmail messages",model="default",provider="gmail",
        interval_seconds=86400,auto_execute=False,
    ),"gmail-binding")
    with store.tx() as db:
        db.execute("UPDATE dot_proactive_rules SET next_run=0 WHERE owner=? AND id=?",(owner,rule["id"]))
    task=store.materialize_proactive_rule(owner,rule["id"],"gmail-binding")
    assert task["status"]=="queued"
    assert task["origin"]=="proactive"


def test_dot_proactive_rule_does_not_duplicate_while_previous_task_is_active(tmp_path):
    from app.dot_v1 import DotProactiveRule, DotStore

    store=DotStore(tmp_path)
    owner="proactive-no-duplicate-owner"
    rule=store.create_proactive_rule(owner,DotProactiveRule(
        goal="Check for newly opened critical issues",model="default",provider="github",
        interval_seconds=3600,auto_execute=True,
    ),"github-binding")
    with store.tx() as db:
        db.execute("UPDATE dot_proactive_rules SET next_run=0 WHERE owner=? AND id=?",(owner,rule["id"]))
    first=store.materialize_proactive_rule(owner,rule["id"],"github-binding")
    assert first is not None
    with store.tx() as db:
        db.execute("UPDATE dot_proactive_rules SET next_run=0 WHERE owner=? AND id=?",(owner,rule["id"]))
    assert store.materialize_proactive_rule(owner,rule["id"],"github-binding") is None
    assert len(store.list(owner))==1
    assert "previous proactive task" in store.proactive_rules(owner)[0]["last_error"].lower()


def test_read_agent_tool_ledger_fences_provider_quota_and_restart(tmp_path):
    import uuid
    from app.dot_v1 import DotGoal,DotStore
    store=DotStore(tmp_path)
    row=store.create("a",DotGoal(goal="compare evidence",model="default",provider="github,gmail",
        multi_agent=True,idempotency_key=uuid.uuid4()),"binding")
    assert row["agent_tool_mode"]==1
    task=store.claim("a",row["id"])
    assert store.start_agents(task)
    gmail={"action":"tool","name":"gmail.search_messages","arguments":{"query":"test"}}
    github={"action":"tool","name":"github.get_repository","arguments":{"repository":"owner/repo"}}
    # sorted providers are github then gmail; no cross-provider dispatch
    with pytest.raises(ValueError):
        store.reserve_agent_tool(task,0,0,gmail)
    store.reserve_agent_tool(task,0,0,github)
    with pytest.raises(ValueError):
        store.reserve_agent_tool(task,0,0,github)
    store.complete_agent_tool(task,0,0,{"data":[{"title":"evidence"}]})
    store.reserve_agent_tool(task,1,0,gmail)
    assert store.agent_tool_evidence("b",row["id"])==[]
    results=store.agent_tool_evidence("a",row["id"])
    assert [item["status"] for item in results]==["completed","pending"]
    store.save_partial_agent_result(task,0,{"role":"github","content":"saved finding"})
    assert store.recover_after_restart()["multi_agent_resumed"]==1
    assert store.agent_tool_evidence("a",row["id"])[1]["status"]=="uncertain"
    with pytest.raises(ValueError):
        store.complete_agent_tool(task,1,0,{"data":[]})
    with pytest.raises(ValueError):
        store.reserve_agent_tool(task,0,1,github)
    resumed=store.claim("a",row["id"],scheduled=True)
    assert resumed["request_id"]!=task["request_id"] and resumed["agent_recoveries"]==1
    assert store.start_agents(resumed)
    assert store.partial_agent_result(resumed,0)["content"]=="saved finding"
    history=store.agent_read_history(resumed,1)
    assert len(history)==1 and history[0]["status"]=="uncertain"
    with pytest.raises(ValueError):
        store.reserve_agent_tool(resumed,1,0,gmail)
    with pytest.raises(ValueError):
        store.reserve_agent_tool(resumed,1,1,gmail)
    other={"action":"tool","name":"gmail.search_messages","arguments":{"query":"another query"}}
    store.reserve_agent_tool(resumed,1,1,other)
    store.complete_agent_tool(resumed,1,1,{"data":[{"text":"new evidence"}]})
    with pytest.raises(ValueError):
        store.reserve_agent_tool(resumed,1,2,gmail)
    store.finish("a",row["id"],resumed["request_id"],"completed","done")
    store.remove("a",row["id"])
    assert store.agent_tool_evidence("a",row["id"])==[]


def test_read_agent_runtime_parallel_provider_isolation(tmp_path,monkeypatch):
    import asyncio
    import json
    import uuid
    from types import SimpleNamespace
    from fastapi.responses import JSONResponse
    import app.dot_v1 as module
    store=module.DotStore(tmp_path)
    row=store.create("a",module.DotGoal(goal="compare",model="default",provider="github,gmail",
        multi_agent=True,idempotency_key=uuid.uuid4()),"binding")
    task=store.claim("a",row["id"])
    monkeypatch.setattr(module,"verify_binding",lambda *args:None)
    monkeypatch.setattr(module,"check_dot_model",lambda *args:None)
    async def identity(*args): return {"user_id":"a"},None
    monkeypatch.setattr(module,"resolve_dot_task_principal",identity)
    calls=[]
    async def execute(user,provider,tool,args):
        calls.append((provider,tool))
        await asyncio.sleep(0)
        return JSONResponse({"data":[{"evidence":provider+"-private"}]})
    runtime=module.DotRuntime(SimpleNamespace(state=SimpleNamespace(execute_plugin_provider_tool=execute)),store)
    def reply(rid,principal,content):
        return _worker_reply(runtime.app.state,rid,content,principal)
    async def adapter(body,request,unused,rid,principal):
        index=runtime.agent_request_ids(task)
        raw=json.dumps([m.model_dump() for m in body.messages],ensure_ascii=False)
        if rid==index[0]:
            assert "gmail-private" not in raw
            return reply(rid,principal,json.dumps({"action":"tool","name":"github.get_repository","arguments":{"repository":"a/b"}}))
        if rid==index[1]:
            assert "github-private" not in raw
            return reply(rid,principal,json.dumps({"action":"tool","name":"gmail.search_messages","arguments":{"query":"test"}}))
        if rid==index[3]:
            assert "github-private" in raw and "gmail-private" not in raw
            return reply(rid,principal,json.dumps({"action":"final","answer":"github finding"}))
        if rid==index[4]:
            assert "gmail-private" in raw and "github-private" not in raw
            return reply(rid,principal,json.dumps({"action":"final","answer":"gmail finding"}))
        if rid==index[2]:
            assert "github-private" not in raw and "gmail-private" not in raw
            return reply(rid,principal,"analysis")
        assert rid==task["request_id"]
        assert "github-private" in raw and "gmail-private" in raw
        assert "No external tools" in raw
        return reply(rid,principal,json.dumps({"action":"final","answer":"combined evidence"}))
    async def scenario():
        result=await runtime.multi_agent_analysis(task,adapter,None,None,"")
        assert result
        await runtime.model_result(task,result)
    asyncio.run(scenario())
    assert sorted(calls)==[("github","get_repository"),("gmail","search_messages")]
    assert store.list("a")[0]["status"]=="completed"
    assert len(store.agent_tool_evidence("a",row["id"]))==2


def test_read_agent_recovery_preserves_stop_and_pause_intent(tmp_path):
    import uuid
    from app.dot_v1 import DotGoal,DotStore
    for i,action,expected in [(1,"pause","paused"),(2,"stop","cancelled")]:
        store=DotStore(tmp_path/str(i))
        row=store.create("a",DotGoal(goal="research",model="default",provider="github",
            multi_agent=True,idempotency_key=uuid.uuid4()),"binding")
        task=store.claim("a",row["id"])
        assert store.start_agents(task)
        store.reserve_agent_tool(task,0,0,{"action":"tool","name":"github.get_repository","arguments":{"repository":"a/b"}})
        store.control("a",row["id"],action)
        store.recover_after_restart()
        current=store.list("a")[0]
        assert current["status"]==expected
        assert store.agent_tool_evidence("a",row["id"])[0]["status"]=="uncertain"


def test_read_agents_pause_fences_new_calls_and_preserves_completed_roles(tmp_path):
    import uuid
    from app.dot_v1 import DotStore,DotGoal
    store=DotStore(tmp_path)
    row=store.create("a",DotGoal(goal="read",model="default",provider="github",multi_agent=True,
        idempotency_key=uuid.uuid4()),"binding")
    task=store.claim("a",row["id"])
    assert store.start_agents(task)
    store.save_partial_agent_result(task,2,{"role":"review","content":"saved"})
    store.control("a",row["id"],"pause")
    assert store.read_agent_intent(task)=="pause"
    with pytest.raises(ValueError):
        store.reserve_agent_tool(task,0,0,{"action":"tool","name":"github.get_repository","arguments":{"repository":"a/b"}})
    assert store.pause_read_agents(task)
    assert store.list("a")[0]["status"]=="paused"
    store.control("a",row["id"],"resume")
    resumed=store.claim("a",row["id"],scheduled=True)
    assert store.start_agents(resumed)
    assert store.partial_agent_result(resumed,2)["content"]=="saved"


def test_dynamic_agent_allocation_is_durable_and_cannot_expand_provider_scope(tmp_path):
    import uuid
    from app.dot_v1 import DotStore,DotGoal
    from app.dot_agent_v1 import default_agent_work_plan,validate_agent_work_plan
    store=DotStore(tmp_path)
    goal=DotGoal(goal="investigate",model="default",provider="github,gmail",multi_agent=True,
        dynamic_agents=True,idempotency_key=uuid.uuid4())
    row=store.create("a",goal,"binding")
    assert row["dynamic_agents"]==1
    with pytest.raises(ValueError):
        store.create("a",goal.model_copy(update={"dynamic_agents":False}),"binding")
    task=store.claim("a",row["id"])
    assert store.start_agents(task)
    assert store.begin_agent_allocation(task)
    assert not store.begin_agent_allocation(task)
    plan=default_agent_work_plan("github,gmail")
    invalid=[dict(x) for x in plan]
    invalid[0]["provider"]="slack"
    with pytest.raises(ValueError):
        validate_agent_work_plan({"assignments":invalid},"github,gmail")
    with pytest.raises(ValueError):
        store.save_agent_allocation(task,invalid)
    plan[0]["focus"]="Inspect release evidence"
    plan[1]["focus"]="Find relevant correspondence"
    assert store.save_agent_allocation(task,plan)==plan
    store.recover_after_restart()
    resumed=store.claim("a",row["id"],scheduled=True)
    assert resumed["agent_allocation_state"]=="ready"
    assert json.loads(resumed["agent_work_plan"])==plan
    assert store.start_agents(resumed)
    assert not store.begin_agent_allocation(resumed)
    with pytest.raises(ValueError):
        store.save_agent_allocation(task,plan)


def test_dynamic_agent_uncertain_allocation_is_not_replayed(tmp_path):
    import uuid
    from app.dot_v1 import DotStore,DotGoal
    store=DotStore(tmp_path)
    row=store.create("a",DotGoal(goal="research",model="default",provider="github",multi_agent=True,
        dynamic_agents=True,idempotency_key=uuid.uuid4()),"binding")
    task=store.claim("a",row["id"])
    assert store.start_agents(task) and store.begin_agent_allocation(task)
    store.recover_after_restart()
    resumed=store.claim("a",row["id"],scheduled=True)
    assert resumed["agent_allocation_state"]=="fallback"
    assert store.start_agents(resumed) and not store.begin_agent_allocation(resumed)
    tool={"action":"tool","name":"github.get_repository","arguments":{"repository":"a/b"}}
    with pytest.raises(ValueError):
        store.reserve_agent_tool(resumed,0,0,tool)
    assert len(store.save_agent_allocation(resumed,None,fallback=True))==3
    with pytest.raises(ValueError):
        store.save_agent_allocation(resumed,None,fallback=True)
    store.reserve_agent_tool(resumed,0,0,tool)


def test_dynamic_agent_dependency_graph_validation_and_durable_admission(tmp_path):
    import copy
    import uuid
    from app.dot_agent_v1 import default_agent_work_plan, validate_agent_work_plan, agent_execution_waves
    from app.dot_v1 import DotStore, DotGoal
    store=DotStore(tmp_path)
    plan=default_agent_work_plan("github")
    plan[1]["depends_on"]=[0]
    plan[2]["depends_on"]=[1]
    assert agent_execution_waves(validate_agent_work_plan({"assignments":plan},"github"))==[[0],[1],[2]]
    for agent,deps in [(0,[1]),(1,[2]),(1,[1]),(2,[0,0]),(2,[True]),(2,[3])]:
        bad=copy.deepcopy(plan)
        bad[agent]["depends_on"]=deps
        with pytest.raises(ValueError):
            validate_agent_work_plan({"assignments":bad},"github")
    row=store.create("a",DotGoal(goal="dependency graph",model="default",provider="github",
        multi_agent=True,dynamic_agents=True,idempotency_key=uuid.uuid4()),"binding")
    task=store.claim("a",row["id"])
    assert store.start_agents(task)
    assert store.begin_agent_allocation(task)
    store.save_agent_allocation(task,plan)
    results=[{"role":f"analysis-{index}","content":f"finding {index}"} for index in range(3)]
    with pytest.raises(ValueError,match="dependency"):
        store.save_partial_agent_result(task,1,results[1])
    store.save_partial_agent_result(task,0,results[0])
    store.save_partial_agent_result(task,1,results[1])
    recovery=store.recover_after_restart()
    assert recovery["multi_agent_resumed"]==1
    assert recovery["checkpoint_corrupt"]==0
    resumed=store.claim("a",row["id"],scheduled=True)
    assert store.start_agents(resumed)
    assert store.partial_agent_result(resumed,0)==results[0]
    assert store.partial_agent_result(resumed,1)==results[1]
    store.save_partial_agent_result(resumed,2,results[2])
    assert store.partial_agent_result(resumed,2)==results[2]


def test_dynamic_dependency_graph_runtime_keeps_provider_isolation(tmp_path,monkeypatch):
    import asyncio
    import json
    import uuid
    from types import SimpleNamespace
    from fastapi.responses import JSONResponse
    import app.dot_v1 as module
    from app.dot_agent_v1 import default_agent_work_plan
    store=module.DotStore(tmp_path)
    row=store.create("a",module.DotGoal(goal="compare",model="default",provider="github,gmail",
        multi_agent=True,dynamic_agents=True,idempotency_key=uuid.uuid4()),"binding")
    task=store.claim("a",row["id"])
    monkeypatch.setattr(module,"verify_binding",lambda *args:None)
    monkeypatch.setattr(module,"check_dot_model",lambda *args:None)
    async def identity(*args): return {"user_id":"a"},None
    monkeypatch.setattr(module,"resolve_dot_task_principal",identity)
    runtime=module.DotRuntime(SimpleNamespace(state=SimpleNamespace()),store)
    plan=default_agent_work_plan("github,gmail")
    plan[2]["depends_on"]=[0,1]
    calls=[]
    def reply(rid,principal,content):
        return _worker_reply(runtime.app.state,rid,content,principal)
    async def adapter(body,request,unused,rid,principal):
        ids=runtime.agent_request_ids(task)
        raw=json.dumps([m.model_dump() for m in body.messages],ensure_ascii=False)
        if rid==ids[-1]:
            return reply(rid,principal,json.dumps({"assignments":plan}))
        if rid in (ids[0],ids[1]):
            assert "github-finding" not in raw and "gmail-finding" not in raw
            name="github" if rid==ids[0] else "gmail"
            calls.append(name)
            await asyncio.sleep(0)
            return reply(rid,principal,json.dumps({"action":"final","answer":name+"-finding"}))
        if rid==ids[2]:
            assert set(calls)=={"github","gmail"}
            assert "github-finding" in raw and "gmail-finding" in raw
            assert "github.get_repository" not in raw and "gmail.search_messages" not in raw
            calls.append("analysis")
            return reply(rid,principal,"dependent analysis")
        assert rid==task["request_id"] and calls[-1]=="analysis"
        return reply(rid,principal,json.dumps({"action":"final","answer":"combined"}))
    asyncio.run(runtime.multi_agent_analysis(task,adapter,None,None,""))
    assert calls[-1]=="analysis"


def test_dynamic_dependency_graph_skips_failed_upstream(tmp_path,monkeypatch):
    import asyncio
    import json
    import uuid
    from types import SimpleNamespace
    from fastapi.responses import JSONResponse
    import app.dot_v1 as module
    from app.dot_agent_v1 import default_agent_work_plan
    store=module.DotStore(tmp_path)
    row=store.create("a",module.DotGoal(goal="compare",model="default",provider="github,gmail",
        multi_agent=True,dynamic_agents=True,idempotency_key=uuid.uuid4()),"binding")
    task=store.claim("a",row["id"])
    monkeypatch.setattr(module,"verify_binding",lambda *args:None)
    monkeypatch.setattr(module,"check_dot_model",lambda *args:None)
    async def identity(*args): return {"user_id":"a"},None
    monkeypatch.setattr(module,"resolve_dot_task_principal",identity)
    runtime=module.DotRuntime(SimpleNamespace(state=SimpleNamespace()),store)
    plan=default_agent_work_plan("github,gmail")
    plan[2]["depends_on"]=[0,1]
    calls=[]
    def reply(rid,principal,content):
        return _worker_reply(runtime.app.state,rid,content,principal)
    async def adapter(body,request,unused,rid,principal):
        ids=runtime.agent_request_ids(task)
        calls.append(rid)
        if rid==ids[-1]:
            return reply(rid,principal,json.dumps({"assignments":plan}))
        if rid==ids[0]:
            return JSONResponse({"error":"upstream failed"},status_code=502)
        if rid==ids[1]:
            return reply(rid,principal,json.dumps({"action":"final","answer":"gmail finding"}))
        pytest.fail("Blocked dependent or synthesis was dispatched")
    assert asyncio.run(runtime.multi_agent_analysis(task,adapter,None,None,"")) is None
    assert set(calls)=={runtime.agent_request_ids(task)[i] for i in (0,1,-1)}
    assert store.list("a")[0]["status"]=="failed"


def test_browser_turn_grant_is_owner_task_version_bound_and_single_use(tmp_path,monkeypatch):
    from app.dot_v1 import DotStore, DotGoal
    store=DotStore(tmp_path)
    row=store.create("owner",DotGoal(goal="desktop",model="default",provider="desktop_session",
        idempotency_key=uuid.uuid4()),"binding")
    # Isolate admission from live compute: create the same paused-frame state
    # produced by a successful manual desktop start.
    with store.tx() as db:
        db.execute("UPDATE dot_tasks SET status='paused',approval_status='approved',browser_frame='frame' WHERE owner=? AND id=?",
                   ("owner",row["id"]))
    task=store.list("owner")[0]
    ticket="a"*64
    with pytest.raises(KeyError):
        store.issue_turn_grant("other",task["id"],task["updated"],ticket)
    with pytest.raises(ValueError):
        store.issue_turn_grant("owner",task["id"],task["updated"]+1,ticket)
    store.issue_turn_grant("owner",task["id"],task["updated"],ticket)
    with pytest.raises(ValueError):
        store.issue_turn_grant("owner",task["id"],task["updated"],"b"*64)
    with pytest.raises(ValueError):
        store.frame_refresh_claim("owner",task["id"],task["updated"],"b"*64)
    lease=store.frame_refresh_claim("owner",task["id"],task["updated"],ticket)
    store.frame_refresh_finish(lease,frame="frame")
    current=store.list("owner")[0]
    with pytest.raises(ValueError):
        store.frame_refresh_claim("owner",task["id"],current["updated"],ticket)
    with store.tx() as db:
        grant=db.execute("SELECT * FROM dot_turn_grants WHERE owner='owner'").fetchone()
        assert grant["used"]==1 and grant["ticket_hash"]!=ticket


def test_local_device_pairing_one_use_account_bound_and_revocable(tmp_path,monkeypatch):
    from app.dot_v1 import DotStore
    store=DotStore(tmp_path)
    monkeypatch.delenv("CHAT2API_DOT_LOCAL_DEVICE_ENABLED",raising=False)
    with pytest.raises(ValueError):
        store.create_device_pairing("a")
    monkeypatch.setenv("CHAT2API_DOT_LOCAL_DEVICE_ENABLED","1")
    grant=store.create_device_pairing("a")
    with pytest.raises(ValueError):
        store.create_device_pairing("a")
    with pytest.raises(ValueError):
        store.pair_local_device("0"*64,"wrong")
    device=store.pair_local_device(grant["code"],"Windows PC")
    with pytest.raises(ValueError):
        store.pair_local_device(grant["code"],"replay")
    assert store.list_local_devices("b")==[]
    assert store.list_local_devices("a")[0]["name"]=="Windows PC"
    assert "token" not in store.list_local_devices("a")[0]
    assert store.local_device_owner(device["id"],device["token"])=="a"
    assert store.heartbeat_local_device("a",device["id"],device["token"])["ok"]
    with pytest.raises(KeyError):
        store.revoke_local_device("b",device["id"])
    with pytest.raises(ValueError):
        store.local_device_owner(device["id"],"0"*64)
    store.revoke_local_device("a",device["id"])
    with pytest.raises(ValueError):
        store.heartbeat_local_device("a",device["id"],device["token"])


def test_expired_local_device_revokes_evidence_and_stops_bound_tasks(tmp_path,monkeypatch):
    from app.dot_v1 import DotDeviceJobRequest,DotDeviceJobResult
    monkeypatch.setenv("CHAT2API_DOT_LOCAL_DEVICE_ENABLED","1")
    store=DotStore(tmp_path)
    grant=store.create_device_pairing("a")
    evidence_device=store.pair_local_device(grant["code"],"Evidence device")
    job=str(uuid.uuid4())
    store.create_device_job("a",evidence_device["id"],DotDeviceJobRequest(
        idempotency_key=uuid.UUID(job),action="read_text"))
    claim=store.claim_device_job("a",evidence_device["id"],evidence_device["token"])
    store.complete_device_job("a",evidence_device["id"],evidence_device["token"],job,
        DotDeviceJobResult(claim=claim["claim"],status="completed",data="sensitive expired evidence"))
    evidence_task=store.create("a",DotGoal(goal="analyze evidence",model="default",
        idempotency_key=uuid.uuid4(),device_evidence_id=uuid.UUID(job)))
    evidence_task=store.claim("a",evidence_task["id"])

    grant_b=store.create_device_pairing("b")
    local_device=store.pair_local_device(grant_b["code"],"Bound device",protocol=2)
    local_task=store.create("b",DotGoal(goal="inspect authorized device",model="default",
        idempotency_key=uuid.uuid4(),local_device_id=local_device["id"]))
    local_task=store.claim("b",local_task["id"])
    queued_task=store.create("b",DotGoal(goal="queued device work",model="default",
        idempotency_key=uuid.uuid4(),local_device_id=local_device["id"]))

    grant_c=store.create_device_pairing("c")
    retained_device=store.pair_local_device(grant_c["code"],"Retention device")
    retained_job=str(uuid.uuid4())
    store.create_device_job("c",retained_device["id"],DotDeviceJobRequest(
        idempotency_key=uuid.UUID(retained_job),action="read_text"))
    retained_claim=store.claim_device_job("c",retained_device["id"],retained_device["token"])
    store.complete_device_job("c",retained_device["id"],retained_device["token"],retained_job,
        DotDeviceJobResult(claim=retained_claim["claim"],status="completed",data="expired by retention"))
    retained_task=store.create("c",DotGoal(goal="analyze retained evidence",model="default",
        idempotency_key=uuid.uuid4(),device_evidence_id=uuid.UUID(retained_job)))
    retained_task=store.claim("c",retained_task["id"])

    with store.tx() as db:
        db.execute("UPDATE dot_local_devices SET expires=? WHERE id IN (?,?)",
            (time.time()-1,evidence_device["id"],local_device["id"]))
        db.execute("UPDATE dot_device_jobs SET updated=? WHERE owner='c' AND id=?",
            (time.time()-86401,retained_job))
    store.prune_device_retention()

    with store.tx() as db:
        job_row=db.execute("SELECT status,result,result_encrypted FROM dot_device_jobs WHERE owner='a' AND id=?",
            (job,)).fetchone()
        assert tuple(job_row)==("cancelled","",0)
    evidence_rows={item["id"]:item for item in store.list("a")}
    assert evidence_rows[evidence_task["id"]]["stop_requested"]==1
    assert evidence_rows[evidence_task["id"]]["device_evidence_id"]==""
    local_rows={item["id"]:item for item in store.list("b")}
    assert local_rows[local_task["id"]]["stop_requested"]==1
    # Keep the opaque device locator until the running request acknowledges
    # revocation so the runtime can still target its active socket for stop.
    assert local_rows[local_task["id"]]["local_device_id"]==local_device["id"]
    assert local_rows[queued_task["id"]]["status"]=="cancelled"
    assert local_rows[queued_task["id"]]["local_device_id"]==""
    with pytest.raises(ValueError):
        store.task_device_evidence(evidence_task)
    finished=store.finish("a",evidence_task["id"],evidence_task["request_id"],
        "completed","late result after device expiry")
    assert finished["status"]=="cancelled" and finished["result"]==""
    retained_rows={item["id"]:item for item in store.list("c")}
    assert retained_rows[retained_task["id"]]["stop_requested"]==1
    assert retained_rows[retained_task["id"]]["device_evidence_id"]==""
    with store.tx() as db:
        assert db.execute("SELECT 1 FROM dot_device_jobs WHERE owner='c' AND id=?",(retained_job,)).fetchone() is None
    finished_retained=store.finish("c",retained_task["id"],retained_task["request_id"],
        "completed","late result after evidence retention expiry")
    assert finished_retained["status"]=="cancelled" and finished_retained["result"]==""


def test_device_revocation_exposes_manual_operations_for_immediate_cancel(tmp_path,monkeypatch):
    monkeypatch.setenv("CHAT2API_DOT_LOCAL_DEVICE_ENABLED","1")
    store=DotStore(tmp_path)
    owner="manual-device-owner"
    device=store.pair_local_device(store.create_device_pairing(owner)["code"],"Manual PC",protocol=2)
    task=store.create(owner,DotGoal(goal="manual device task",model="default",
        idempotency_key=uuid.uuid4(),local_device_id=device["id"]))
    claimed=store.claim(owner,task["id"])
    with store.tx() as db:
        db.execute("UPDATE dot_tasks SET status='manual' WHERE owner=? AND id=?",(owner,task["id"]))
    store.revoke_local_device(owner,device["id"])
    candidates=store.device_manual_stop_candidates(owner,device["id"])
    assert candidates==[{"owner":owner,"id":task["id"],"request_id":claimed["request_id"]}]


def test_expired_device_retention_returns_manual_stop_candidates(tmp_path,monkeypatch):
    from app.dot_v1 import DotDeviceJobRequest,DotDeviceJobResult
    monkeypatch.setenv("CHAT2API_DOT_LOCAL_DEVICE_ENABLED","1")
    store=DotStore(tmp_path)
    owner="expired-manual-device-owner"
    device=store.pair_local_device(store.create_device_pairing(owner)["code"],"Manual PC",protocol=2)
    policy=store._default_policy()
    policy["max_active_tasks"]=2
    store.admin_set_policy(store._owner_hash(owner),policy)

    local_task=store.create(owner,DotGoal(goal="manual local device task",model="default",
        idempotency_key=uuid.uuid4(),local_device_id=device["id"]))
    local_claim=store.claim(owner,local_task["id"])

    evidence_job=str(uuid.uuid4())
    store.create_device_job(owner,device["id"],DotDeviceJobRequest(
        idempotency_key=uuid.UUID(evidence_job),action="read_text"))
    job_claim=store.claim_device_job(owner,device["id"],device["token"])
    store.complete_device_job(owner,device["id"],device["token"],evidence_job,
        DotDeviceJobResult(claim=job_claim["claim"],status="completed",data="evidence"))
    evidence_task=store.create(owner,DotGoal(goal="manual evidence task",model="default",
        idempotency_key=uuid.uuid4(),device_evidence_id=uuid.UUID(evidence_job)))
    evidence_claim=store.claim(owner,evidence_task["id"])

    with store.tx() as db:
        db.execute("UPDATE dot_tasks SET status='manual',lease_until=? WHERE owner=? AND id IN (?,?)",
            (time.time()-1,owner,local_task["id"],evidence_task["id"]))
        db.execute("UPDATE dot_local_devices SET expires=? WHERE owner=? AND id=?",
            (time.time()-1,owner,device["id"]))

    expected={
        (owner,local_task["id"],local_claim["request_id"]),
        (owner,evidence_task["id"],evidence_claim["request_id"]),
    }
    candidates=store.prune_device_retention()
    # Device revocation is scanned before manual lease expiry in the runtime tick.
    # Expiring the lease afterwards must preserve and return the cancellation targets.
    lease_candidates=store.expire_manual()
    assert {(row["owner"],row["id"],row["request_id"]) for row in candidates}==expected
    assert {(row["owner"],row["id"],row["request_id"]) for row in lease_candidates}==expected
    assert {(row["owner"],row["id"],row["request_id"])
            for row in store.device_manual_stop_candidates(owner,device["id"])}==expected
    rows={item["id"]:item for item in store.list(owner)}
    assert rows[local_task["id"]]["stop_requested"]==1
    assert rows[evidence_task["id"]]["stop_requested"]==1


def test_local_device_job_idempotency_rejects_changed_arguments_and_parent_task(tmp_path,monkeypatch):
    from app.dot_v1 import DotDeviceJobRequest
    monkeypatch.setenv("CHAT2API_DOT_LOCAL_DEVICE_ENABLED","1")
    monkeypatch.setenv("CHAT2API_DOT_LOCAL_INPUT_ENABLED","1")
    store=DotStore(tmp_path)
    owner="device-idempotency-owner"
    device=store.pair_local_device(store.create_device_pairing(owner)["code"],"PC",protocol=2)

    first_task=store.create(owner,DotGoal(goal="first screenshot-bound action",model="default",
        idempotency_key=uuid.uuid4(),local_device_id=device["id"],local_device_budget=2,
        local_device_input_enabled=True))
    second_task=store.create(owner,DotGoal(goal="second screenshot-bound action",model="default",
        idempotency_key=uuid.uuid4(),local_device_id=device["id"],local_device_budget=2,
        local_device_input_enabled=True))
    key=uuid.uuid4()
    body=DotDeviceJobRequest(action="click_once",idempotency_key=key,x=120,y=220,frame_sha256="a"*64)

    with store.tx() as db:
        job_id=store._create_device_job(db,owner,device["id"],body,time.time(),parent_task_id=first_task["id"])
    with store.tx() as db:
        assert store._create_device_job(db,owner,device["id"],body,time.time(),parent_task_id=first_task["id"])==job_id

    changed_coordinates=DotDeviceJobRequest(
        action="click_once",idempotency_key=key,x=121,y=220,frame_sha256="a"*64)
    changed_frame=DotDeviceJobRequest(
        action="click_once",idempotency_key=key,x=120,y=220,frame_sha256="b"*64)
    for changed in (changed_coordinates,changed_frame):
        with store.tx() as db:
            with pytest.raises(ValueError,match="idempotency key reused"):
                store._create_device_job(db,owner,device["id"],changed,time.time(),parent_task_id=first_task["id"])

    with store.tx() as db:
        with pytest.raises(ValueError,match="idempotency key reused"):
            store._create_device_job(db,owner,device["id"],body,time.time(),parent_task_id=second_task["id"])


def test_local_device_jobs_approval_fencing_recovery_and_owner_isolation(tmp_path,monkeypatch):
    from app.dot_v1 import DotDeviceJobRequest, DotDeviceJobResult
    monkeypatch.setenv("CHAT2API_DOT_LOCAL_DEVICE_ENABLED","1")
    store=DotStore(tmp_path)
    device=store.pair_local_device(store.create_device_pairing("a")["code"],"PC")
    other=store.pair_local_device(store.create_device_pairing("b")["code"],"Other")
    body=DotDeviceJobRequest(action="read_text",idempotency_key=uuid.uuid4())
    jid=store.create_device_job("a",device["id"],body)
    assert store.create_device_job("a",device["id"],body)==jid
    assert store.claim_device_job("b",other["id"],other["token"]) is None
    assert store.list_device_jobs("b")==[]
    job=store.claim_device_job("a",device["id"],device["token"])
    assert job["id"]==jid and store.claim_device_job("a",device["id"],device["token"]) is None
    result=DotDeviceJobResult(claim=job["claim"],status="completed",data="approved text")
    with pytest.raises(ValueError):
        store.complete_device_job("b",other["id"],other["token"],jid,result)
    store.complete_device_job("a",device["id"],device["token"],jid,result)
    assert store.list_device_jobs("a")[0]["text_result"]=="approved text"
    with pytest.raises(ValueError):
        store.complete_device_job("a",device["id"],device["token"],jid,result)
    jid2=store.create_device_job("a",device["id"],DotDeviceJobRequest(action="screenshot",idempotency_key=uuid.uuid4()))
    claim=store.claim_device_job("a",device["id"],device["token"])
    store.recover_after_restart()
    assert store.claim_device_job("a",device["id"],device["token"]) is None
    assert next(j for j in store.list_device_jobs("a") if j["id"]==jid2)["status"]=="interrupted"
    with pytest.raises(ValueError):
        store.complete_device_job("a",device["id"],device["token"],jid2,
            DotDeviceJobResult(claim=claim["claim"],status="denied"))
    with pytest.raises(KeyError):
        store.cancel_device_job("b",jid)
    store.cancel_device_job("a",jid)
    assert all(j["id"]!=jid for j in store.list_device_jobs("a"))


def test_autosave_task_stop_and_restart_clear_renewal_authority(tmp_path):
    store=DotStore(tmp_path)
    row=store.create("a",DotGoal(goal="desktop",model="default",provider="desktop_session",
        idempotency_key=uuid.uuid4()),"binding")
    with store.tx() as db:
        db.execute("UPDATE dot_tasks SET status='paused',desktop_autosave=1 WHERE owner=? AND id=?",("a",row["id"]))
    assert [r["id"] for r in store.autosave_candidates()]==[row["id"]]
    store.control("a",row["id"],"stop")
    assert store.autosave_candidates()==[]
    with store.tx() as db:
        db.execute("UPDATE dot_tasks SET status='paused',desktop_autosave=1 WHERE owner=? AND id=?",("a",row["id"]))
    store.recover_after_restart()
    assert store.autosave_candidates()==[]


def test_device_result_encryption_migration_and_context_binding(tmp_path,monkeypatch):
    from app.dot_v1 import DotDeviceJobRequest, DotDeviceJobResult
    monkeypatch.setenv("CHAT2API_DOT_LOCAL_DEVICE_ENABLED","1")
    store=DotStore(tmp_path)
    device=store.pair_local_device(store.create_device_pairing("a")["code"],"PC")
    jid=store.create_device_job("a",device["id"],DotDeviceJobRequest(action="read_text",idempotency_key=uuid.uuid4()))
    claim=store.claim_device_job("a",device["id"],device["token"])
    store.complete_device_job("a",device["id"],device["token"],jid,
        DotDeviceJobResult(claim=claim["claim"],status="completed",data="private text"))
    with store.tx() as db:
        row=db.execute("SELECT result,result_encrypted FROM dot_device_jobs WHERE id=?",(jid,)).fetchone()
        assert row["result_encrypted"]==1 and "private text" not in row["result"]
        envelope=row["result"]
        with pytest.raises(ValueError):
            store.device_cipher.open("b",jid,device["id"],"read_text",envelope)
        with pytest.raises(ValueError):
            store.device_cipher.open("a",jid,device["id"],"screenshot",envelope)
        db.execute("UPDATE dot_device_jobs SET result='legacy private text',result_encrypted=0 WHERE id=?",(jid,))
    store=DotStore(tmp_path)
    assert store.list_device_jobs("a")[0]["text_result"]=="legacy private text"
    with store.tx() as db:
        row=db.execute("SELECT result,result_encrypted FROM dot_device_jobs WHERE id=?",(jid,)).fetchone()
        assert row["result_encrypted"]==1 and "legacy private text" not in row["result"]
        db.execute("UPDATE dot_device_jobs SET result=? WHERE id=?",("v1:bad",jid))
    item=store.list_device_jobs("a")[0]
    assert item["result_unavailable"] and not item["text_result"]
    key_path=tmp_path/"dot_device_result.key"
    original=key_path.read_bytes()
    key_path.write_bytes(bytes(value ^ 1 for value in original))
    with pytest.raises(RuntimeError,match="key mismatch"):
        DotStore(tmp_path)
    key_path.unlink()
    with pytest.raises(RuntimeError,match="key"):
        DotStore(tmp_path)


def test_local_device_admin_approval_and_policy_revocation(tmp_path,monkeypatch):
    from app.dot_v1 import DotDeviceJobRequest, DotDeviceJobResult
    monkeypatch.setenv("CHAT2API_DOT_LOCAL_DEVICE_ENABLED","1")
    store=DotStore(tmp_path)
    device=store.pair_local_device(store.create_device_pairing("device-only")["code"],"PC")
    owner="device-only"
    hashed=store._owner_hash(owner)
    policy={**store._default_policy(),"require_approval_for_compute":True}
    store.admin_set_policy(hashed,policy)
    job_id=store.create_device_job(owner,device["id"],DotDeviceJobRequest(action="read_text",idempotency_key=uuid.uuid4()))
    assert store.claim_device_job(owner,device["id"],device["token"]) is None
    pending=store.admin_device_jobs()
    assert pending[0]["id"]==job_id and pending[0]["owner_hash"]==hashed
    assert "result" not in pending[0] and "device_id" not in pending[0]
    store.admin_decide_device_job(hashed,job_id,True)
    with pytest.raises(ValueError):
        store.admin_decide_device_job(hashed,job_id,True)
    claim=store.claim_device_job(owner,device["id"],device["token"])
    store.complete_device_job(owner,device["id"],device["token"],job_id,
        DotDeviceJobResult(claim=claim["claim"],status="completed",data="approved"))
    assert store.list_device_jobs(owner)[0]["text_result"]=="approved"
    job2=store.create_device_job(owner,device["id"],DotDeviceJobRequest(action="screenshot",idempotency_key=uuid.uuid4()))
    store.admin_set_policy(hashed,{**policy,"enabled":False})
    assert not store.admin_device_jobs()
    with pytest.raises(ValueError):
        store.admin_decide_device_job(hashed,job2,True)
    assert next(row for row in store.list_device_jobs(owner) if row["id"]==job2)["status"]=="cancelled"


def test_device_evidence_is_explicit_owner_scoped_revocable_and_not_repeated(tmp_path,monkeypatch):
    from app.dot_v1 import DotDeviceJobRequest, DotDeviceJobResult
    monkeypatch.setenv("CHAT2API_DOT_LOCAL_DEVICE_ENABLED","1")
    store=DotStore(tmp_path)
    device=store.pair_local_device(store.create_device_pairing("a")["code"],"PC")
    jid=store.create_device_job("a",device["id"],DotDeviceJobRequest(action="read_text",idempotency_key=uuid.uuid4()))
    claim=store.claim_device_job("a",device["id"],device["token"])
    store.complete_device_job("a",device["id"],device["token"],jid,
        DotDeviceJobResult(claim=claim["claim"],status="completed",data="local private evidence"))
    body=DotGoal(goal="analyze",model="default",idempotency_key=uuid.uuid4(),device_evidence_id=uuid.UUID(jid))
    with pytest.raises(ValueError):
        store.create("b",body)
    with pytest.raises(ValueError):
        store.create("a",body.model_copy(update={"provider":"github"}),"binding")
    row=store.create("a",body)
    queued=store.create("a",body.model_copy(update={"idempotency_key":uuid.uuid4()}))
    assert "local private evidence" not in str(row)
    with pytest.raises(ValueError):
        store.schedule("a",row["id"],repeat_seconds=86400)
    task=store.claim("a",row["id"])
    assert store.task_device_evidence(task)==("read_text","local private evidence")
    store.revoke_local_device("a",device["id"])
    rows={item["id"]:item for item in store.list("a")}
    assert rows[row["id"]]["status"]=="running"
    assert rows[row["id"]]["stop_requested"]==1
    assert rows[row["id"]]["device_evidence_id"]==""
    assert rows[queued["id"]]["status"]=="cancelled"
    assert rows[queued["id"]]["device_evidence_id"]==""
    with pytest.raises(ValueError):
        store.task_device_evidence(task)
    finished=store.finish("a",row["id"],task["request_id"],"completed",
        "late model output must be discarded after device revocation")
    assert finished["status"]=="cancelled"
    assert finished["result"]==""


def test_agent_local_request_waits_for_approval_and_resumes_once(tmp_path,monkeypatch):
    from app.dot_v1 import DotDeviceJobResult
    monkeypatch.setenv("CHAT2API_DOT_LOCAL_DEVICE_ENABLED","1")
    store=DotStore(tmp_path)
    device=store.pair_local_device(store.create_device_pairing("a")["code"],"PC",protocol=2)
    store.admin_set_policy(store._owner_hash("a"),{**store._default_policy(),"require_approval_for_compute":True})
    body=DotGoal(goal="analyze local document",model="default",idempotency_key=uuid.uuid4(),local_device_id=device["id"])
    with pytest.raises(ValueError):
        store.create("b",body)
    row=store.create("a",body)
    with pytest.raises(ValueError):
        store.schedule("a",row["id"],repeat_seconds=86400)
    task=store.claim("a",row["id"])
    store.request_agent_device_job(task,"read_text")
    with pytest.raises(ValueError):
        store.request_agent_device_job(task,"read_text")
    assert store.due()==[]
    assert store.claim_device_job("a",device["id"],device["token"]) is None
    job=store.admin_device_jobs()[0]
    store.admin_decide_device_job(store._owner_hash("a"),job["id"],True)
    # Pending approval and queued device requests survive service restart.
    store=DotStore(tmp_path)
    store.recover_after_restart()
    claim=store.claim_device_job("a",device["id"],device["token"])
    assert claim["share_with_model"] is True
    store.complete_device_job("a",device["id"],device["token"],job["id"],
        DotDeviceJobResult(claim=claim["claim"],status="completed",data="approved evidence"))
    store.advance_device_waiters()
    store.advance_device_waiters()
    assert store.due()==[{"owner":"a","id":row["id"]}]
    resumed=store.claim("a",row["id"],scheduled=True)
    assert store.task_device_evidence(resumed)==("read_text","approved evidence")
    assert store.create("a",body)["id"]==row["id"]
    with pytest.raises(ValueError):
        store.request_agent_device_job(resumed,"screenshot")


def test_agent_local_request_stop_and_uncertain_restart_never_replay(tmp_path,monkeypatch):
    from app.dot_v1 import DotDeviceJobResult
    monkeypatch.setenv("CHAT2API_DOT_LOCAL_DEVICE_ENABLED","1")
    store=DotStore(tmp_path)
    device=store.pair_local_device(store.create_device_pairing("a")["code"],"PC",protocol=2)
    def start():
        row=store.create("a",DotGoal(goal="inspect",model="default",idempotency_key=uuid.uuid4(),local_device_id=device["id"]))
        store.request_agent_device_job(store.claim("a",row["id"]),"screenshot")
        return row
    row=start()
    claim=store.claim_device_job("a",device["id"],device["token"])
    store.control("a",row["id"],"stop")
    with pytest.raises(ValueError):
        store.complete_device_job("a",device["id"],device["token"],claim["id"],
            DotDeviceJobResult(claim=claim["claim"],status="denied"))
    row=start()
    claim=store.claim_device_job("a",device["id"],device["token"])
    store.recover_after_restart()
    store.advance_device_waiters()
    assert store.due()==[]
    assert store.claim_device_job("a",device["id"],device["token"]) is None
    assert next(t for t in store.list("a") if t["id"]==row["id"])["status"]=="interrupted"


def test_interrupted_agent_input_resumes_only_after_fresh_screenshot(tmp_path,monkeypatch):
    import base64,io,uuid
    from PIL import Image
    from app.dot_v1 import DotDeviceJobResult

    monkeypatch.setenv("CHAT2API_DOT_LOCAL_DEVICE_ENABLED","1")
    monkeypatch.setenv("CHAT2API_DOT_LOCAL_INPUT_ENABLED","1")
    store=DotStore(tmp_path)
    device=store.pair_local_device(store.create_device_pairing("a")["code"],"PC",protocol=2)
    row=store.create("a",DotGoal(goal="inspect and navigate",model="default",idempotency_key=uuid.uuid4(),
        local_device_id=device["id"],local_device_input_enabled=True,local_device_budget=3))
    image=io.BytesIO()
    Image.new("RGB",(32,32),(20,40,60)).save(image,format="JPEG")
    encoded=base64.b64encode(image.getvalue()).decode("ascii")

    # Commit an initial screenshot, then start a click that may execute before the client disconnects.
    task=store.claim("a",row["id"])
    store.request_agent_device_job(task,"screenshot")
    screenshot_id=next(t for t in store.list("a") if t["id"]==row["id"])["local_device_job_id"]
    screenshot=store.claim_device_job("a",device["id"],device["token"])
    store.complete_device_job("a",device["id"],device["token"],screenshot_id,
        DotDeviceJobResult(claim=screenshot["claim"],status="completed",data=encoded,frame_sha256="a"*64))
    store.advance_device_waiters()
    task=store.claim("a",row["id"],scheduled=True)

    store.request_agent_device_job(task,"click_once",{"x":120,"y":90,"frame_sha256":"a"*64})
    uncertain_id=next(t for t in store.list("a") if t["id"]==row["id"])["local_device_job_id"]
    store.admin_decide_device_job(store._owner_hash("a"),uncertain_id,True)
    uncertain=store.claim_device_job("a",device["id"],device["token"])
    store.recover_after_restart()
    store.advance_device_waiters()
    interrupted=next(t for t in store.list("a") if t["id"]==row["id"])
    assert interrupted["status"]=="interrupted" and interrupted["phase"]=="device_recovery"

    resumed=store.control("a",row["id"],"resume")
    assert resumed["status"]=="scheduled" and resumed["phase"]=="device_recovery"
    assert resumed["local_device_used"]==1 and resumed["local_device_job_id"]==screenshot_id
    task=store.claim("a",row["id"],scheduled=True)
    with pytest.raises(ValueError,match="authorization unavailable"):
        store.request_agent_device_job(task,"click_once",{"x":120,"y":90,"frame_sha256":"a"*64})

    # Recovery must obtain a fresh screenshot; the uncertain click is tombstoned and never replayed.
    store.request_agent_device_job(task,"screenshot")
    recovery_id=next(t for t in store.list("a") if t["id"]==row["id"])["local_device_job_id"]
    assert recovery_id!=uncertain_id
    recovery=store.claim_device_job("a",device["id"],device["token"])
    store.complete_device_job("a",device["id"],device["token"],recovery_id,
        DotDeviceJobResult(claim=recovery["claim"],status="completed",data=encoded,frame_sha256="b"*64))
    store.advance_device_waiters()
    task=store.claim("a",row["id"],scheduled=True)
    history=store.task_device_history_with_hash(task)
    assert [item[0] for item in history]==["screenshot","screenshot","interrupted_input"]
    assert history[-1][1]=="click_once"
    with pytest.raises(ValueError):
        store.complete_device_job("a",device["id"],device["token"],uncertain_id,
            DotDeviceJobResult(claim=uncertain["claim"],status="completed",data=encoded,frame_sha256="b"*64))

    # A new action is allowed only against the recovery screenshot and still needs fresh approval.
    store.request_agent_device_job(task,"navigation_key",{"key":"enter","frame_sha256":"b"*64})
    next_id=next(t for t in store.list("a") if t["id"]==row["id"])["local_device_job_id"]
    pending=next(job for job in store.list_device_jobs("a") if job["id"]==next_id)
    assert pending["status"]=="pending_approval"
    store.admin_decide_device_job(store._owner_hash("a"),next_id,True)
    next_job=store.claim_device_job("a",device["id"],device["token"])
    store.complete_device_job("a",device["id"],device["token"],next_id,
        DotDeviceJobResult(claim=next_job["claim"],status="completed",data=encoded,frame_sha256="c"*64))
    store.advance_device_waiters()
    task=store.claim("a",row["id"],scheduled=True)
    history=store.task_device_history_with_hash(task)
    assert ("interrupted_input","click_once","") in history
    assert ("navigation_key",store._sanitize_device_jpeg(encoded),"c"*64) in history


def test_local_preview_supports_30fps_30min_stream_and_viewer_cleanup(tmp_path,monkeypatch):
    import base64
    import io
    from PIL import Image
    import app.dot_v1 as module
    from app.dot_v1 import (DotDeviceJobRequest,DotDevicePreviewFrame,LOCAL_PREVIEW_DURATION_SECONDS,
                            LOCAL_PREVIEW_MAX_FRAMES,LOCAL_PREVIEW_MAX_FPS,LOCAL_PREVIEW_VIEWER_LEASE_SECONDS)
    monkeypatch.setenv("CHAT2API_DOT_LOCAL_DEVICE_ENABLED","1")
    clock=[1000.0]
    monkeypatch.setattr(module.time,"time",lambda:clock[0])
    store=DotStore(tmp_path)
    device=store.pair_local_device(store.create_device_pairing("a")["code"],"PC",protocol=2)
    jid=store.create_device_job("a",device["id"],DotDeviceJobRequest(action="preview",idempotency_key=uuid.uuid4()))
    claim=store.claim_device_job("a",device["id"],device["token"])["claim"]
    out=io.BytesIO()
    Image.new("RGB",(32,32)).save(out,format="JPEG")
    data=base64.b64encode(out.getvalue()).decode()
    frame=lambda sequence:DotDevicePreviewFrame(claim=claim,sequence=sequence,data=data)
    with pytest.raises(ValueError):
        store.upload_device_preview("a",device["id"],device["token"],jid,frame(1))
    store.check_device_claim("a",device["id"],device["token"],jid,claim)
    assert store.touch_device_preview_viewer("a",jid)
    store.upload_device_preview("a",device["id"],device["token"],jid,frame(1))
    assert store.device_preview_image("a",jid).startswith(b"\xff\xd8")
    assert store.device_preview_snapshot("a",jid)["sequence"]==1
    with pytest.raises(KeyError):
        store.device_preview_snapshot("b",jid)
    with pytest.raises(ValueError):
        store.upload_device_preview("a",device["id"],device["token"],jid,frame(1))
    with pytest.raises(ValueError):
        store.upload_device_preview("a",device["id"],device["token"],jid,frame(3))
    clock[0]+=1/LOCAL_PREVIEW_MAX_FPS
    store.upload_device_preview("a",device["id"],device["token"],jid,frame(2))
    assert store.device_preview_snapshot("a",jid)["sequence"]==2
    with store.tx() as db:
        row=db.execute("SELECT result,expires,preview_viewer_until FROM dot_device_jobs WHERE owner=? AND id=?",( "a",jid)).fetchone()
        assert row["result"].startswith("v1:")
        assert row["expires"]==clock[0]+120
        assert row["preview_viewer_until"]>clock[0]
    clock[0]+=LOCAL_PREVIEW_VIEWER_LEASE_SECONDS/2
    assert store.touch_device_preview_viewer("a",jid)
    clock[0]+=1/LOCAL_PREVIEW_MAX_FPS
    store.upload_device_preview("a",device["id"],device["token"],jid,frame(3))
    clock[0]+=LOCAL_PREVIEW_VIEWER_LEASE_SECONDS+0.1
    with pytest.raises(ValueError,match="viewer disconnected"):
        store.upload_device_preview("a",device["id"],device["token"],jid,frame(4))
    assert not store.touch_device_preview_viewer("a",jid)
    with store.tx() as db:
        row=db.execute("SELECT status,result,result_encrypted FROM dot_device_jobs WHERE owner=? AND id=?",( "a",jid)).fetchone()
        assert row["status"]=="interrupted" and row["result"]=="" and row["result_encrypted"]==0
    with pytest.raises(KeyError):
        store.device_preview_image("a",jid)
    with pytest.raises(ValueError):
        DotDevicePreviewFrame(claim=claim,sequence=LOCAL_PREVIEW_MAX_FRAMES+1,data=data)
    assert LOCAL_PREVIEW_DURATION_SECONDS==1800 and LOCAL_PREVIEW_MAX_FRAMES==54000


def test_local_device_activity_keeps_long_preview_online(tmp_path,monkeypatch):
    import app.dot_v1 as module
    from app.dot_v1 import DotDeviceJobRequest
    monkeypatch.setenv("CHAT2API_DOT_LOCAL_DEVICE_ENABLED","1")
    clock=[1000.0]
    monkeypatch.setattr(module.time,"time",lambda:clock[0])
    store=DotStore(tmp_path)
    device=store.pair_local_device(store.create_device_pairing("a")["code"],"PC",protocol=2)
    job_id=store.create_device_job("a",device["id"],
        DotDeviceJobRequest(action="preview",idempotency_key=uuid.uuid4()))
    claim=store.claim_device_job("a",device["id"],device["token"])["claim"]
    store.check_device_claim("a",device["id"],device["token"],job_id,claim)
    clock[0]+=100
    store.check_device_claim("a",device["id"],device["token"],job_id,claim)
    device_state=store.list_local_devices("a")[0]
    assert device_state["online"] is True
    with store.tx() as db:
        row=db.execute("SELECT last_seen FROM dot_local_devices WHERE owner=? AND id=?",
                       ("a",device["id"])).fetchone()
        assert row["last_seen"]==clock[0]


def test_local_input_needs_admin_approval_and_is_not_agent_accessible(tmp_path,monkeypatch):
    from app.dot_v1 import DotDeviceJobRequest,DotDeviceJobResult
    monkeypatch.setenv("CHAT2API_DOT_LOCAL_DEVICE_ENABLED","1")
    monkeypatch.delenv("CHAT2API_DOT_LOCAL_INPUT_ENABLED",raising=False)
    store=DotStore(tmp_path)
    device=store.pair_local_device(store.create_device_pairing("a")["code"],"PC",protocol=2)
    body=DotDeviceJobRequest(action="click_once",idempotency_key=uuid.uuid4())
    with pytest.raises(ValueError):
        store.create_device_job("a",device["id"],body)
    monkeypatch.setenv("CHAT2API_DOT_LOCAL_INPUT_ENABLED","1")
    jid=store.create_device_job("a",device["id"],body)
    assert store.claim_device_job("a",device["id"],device["token"]) is None
    store.admin_decide_device_job(store._owner_hash("a"),jid,True)
    claim=store.claim_device_job("a",device["id"],device["token"])
    assert claim["action"]=="click_once" and not claim["share_with_model"]
    store.check_device_claim("a",device["id"],device["token"],jid,claim["claim"])
    with pytest.raises(ValueError):
        store.complete_device_job("a",device["id"],device["token"],jid,
            DotDeviceJobResult(claim=claim["claim"],status="completed",data="no data"))
    store.complete_device_job("a",device["id"],device["token"],jid,
        DotDeviceJobResult(claim=claim["claim"],status="completed"))
    row=store.create("a",DotGoal(goal="inspect",model="default",idempotency_key=uuid.uuid4(),local_device_id=device["id"]))
    task=store.claim("a",row["id"])
    with pytest.raises(ValueError):
        store.request_agent_device_job(task,"click_once")
    jid=store.create_device_job("a",device["id"],DotDeviceJobRequest(action="navigation_key",idempotency_key=uuid.uuid4()))
    store.admin_decide_device_job(store._owner_hash("a"),jid,True)
    claim=store.claim_device_job("a",device["id"],device["token"])
    monkeypatch.delenv("CHAT2API_DOT_LOCAL_INPUT_ENABLED")
    with pytest.raises(ValueError):
        store.check_device_claim("a",device["id"],device["token"],jid,claim["claim"])


def test_agent_local_runtime_plans_waits_and_analyzes_after_approval(tmp_path,monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from fastapi.responses import JSONResponse
    import app.dot_v1 as module
    from app.dot_v1 import DotDeviceJobResult
    monkeypatch.setenv("CHAT2API_DOT_LOCAL_DEVICE_ENABLED","1")
    store=DotStore(tmp_path)
    device=store.pair_local_device(store.create_device_pairing("a")["code"],"PC",protocol=2)
    row=store.create("a",DotGoal(goal="read chosen document",model="default",idempotency_key=uuid.uuid4(),local_device_id=device["id"]))
    async def identity(app,owner):
        return {"user_id":owner},None
    monkeypatch.setattr(module,"resolve_dot_task_principal",identity)
    monkeypatch.setattr(module,"check_dot_model",lambda *args:None)
    calls=[]
    async def adapter(body,request,unused,rid,principal):
        serialized=json.dumps([m.model_dump() for m in body.messages],ensure_ascii=False)
        calls.append(serialized)
        content=json.dumps({"action":"request","tool":"read_text"}) if len(calls)==1 else "verified analysis"
        return _worker_reply(runtime.app.state,rid,content,principal)
    runtime=module.DotRuntime(SimpleNamespace(state=SimpleNamespace(chat_completions_adapter=adapter)),store)
    asyncio.run(runtime.run(store.claim("a",row["id"])))
    assert len(calls)==1 and "approved evidence" not in calls[0]
    claim=store.claim_device_job("a",device["id"],device["token"])
    store.complete_device_job("a",device["id"],device["token"],claim["id"],
        DotDeviceJobResult(claim=claim["claim"],status="completed",data="approved evidence"))
    store.advance_device_waiters()
    asyncio.run(runtime.run(store.claim("a",row["id"],scheduled=True)))
    assert len(calls)==2 and "approved evidence" in calls[1]
    assert store.list("a")[0]["result"]=="verified analysis"


def test_legacy_local_client_cannot_receive_new_consent_sensitive_jobs(tmp_path,monkeypatch):
    from app.dot_v1 import DotDeviceJobRequest
    monkeypatch.setenv("CHAT2API_DOT_LOCAL_DEVICE_ENABLED","1")
    monkeypatch.setenv("CHAT2API_DOT_LOCAL_INPUT_ENABLED","1")
    store=DotStore(tmp_path)
    legacy=store.pair_local_device(store.create_device_pairing("a")["code"],"Legacy")
    assert store.list_local_devices("a")[0]["protocol"]==1
    for action in ("preview","click_once","navigation_key"):
        with pytest.raises(ValueError):
            store.create_device_job("a",legacy["id"],DotDeviceJobRequest(action=action,idempotency_key=uuid.uuid4()))
    with pytest.raises(ValueError):
        store.create("a",DotGoal(goal="inspect",model="default",idempotency_key=uuid.uuid4(),local_device_id=legacy["id"]))
    jid=store.create_device_job("a",legacy["id"],DotDeviceJobRequest(action="screenshot",idempotency_key=uuid.uuid4()))
    assert store.claim_device_job("a",legacy["id"],legacy["token"])["id"]==jid


def test_agent_local_multiple_requests_are_budgeted_and_history_revocable(tmp_path,monkeypatch):
    from app.dot_v1 import DotDeviceJobResult
    monkeypatch.setenv("CHAT2API_DOT_LOCAL_DEVICE_ENABLED","1")
    store=DotStore(tmp_path)
    device=store.pair_local_device(store.create_device_pairing("a")["code"],"PC",protocol=2)
    body=DotGoal(goal="compare local documents",model="default",idempotency_key=uuid.uuid4(),
        local_device_id=device["id"],local_device_budget=2)
    row=store.create("a",body)
    task=store.claim("a",row["id"])
    ids=[]
    for value in ("first","second"):
        store.request_agent_device_job(task,"read_text")
        claim=store.claim_device_job("a",device["id"],device["token"])
        ids.append(claim["id"])
        store.complete_device_job("a",device["id"],device["token"],claim["id"],
            DotDeviceJobResult(claim=claim["claim"],status="completed",data=value))
        store.advance_device_waiters()
        task=store.claim("a",row["id"],scheduled=True)
    assert ids[0]!=ids[1]
    assert store.task_device_history(task)==[("read_text","first"),("read_text","second")]
    with pytest.raises(ValueError):
        store.request_agent_device_job(task,"read_text")
    store.cancel_device_job("a",ids[0])
    with pytest.raises(ValueError):
        store.task_device_history(task)


def test_agent_local_input_loop_uses_fresh_post_action_frames_and_budget(tmp_path,monkeypatch):
    import asyncio,base64,io,json,uuid
    from types import SimpleNamespace
    from PIL import Image
    from fastapi.responses import JSONResponse
    import app.dot_v1 as module
    from app.dot_v1 import DotDeviceJobResult

    monkeypatch.setenv("CHAT2API_DOT_LOCAL_DEVICE_ENABLED","1")
    monkeypatch.setenv("CHAT2API_DOT_LOCAL_INPUT_ENABLED","1")
    store=DotStore(tmp_path)
    device=store.pair_local_device(store.create_device_pairing("a")["code"],"PC",protocol=2)
    row=store.create("a",DotGoal(goal="inspect and navigate a local app",model="default",
        idempotency_key=uuid.uuid4(),local_device_id=device["id"],
        local_device_input_enabled=True,local_device_budget=3))

    image=io.BytesIO()
    Image.new("RGB",(32,32),(20,40,60)).save(image,format="JPEG")
    frame=base64.b64encode(image.getvalue()).decode("ascii")
    frame=store._sanitize_device_jpeg(frame)
    stored_frame=store._sanitize_device_jpeg(frame)
    task=store.claim("a",row["id"])

    # Initial screenshot establishes the first exact pixel frame.
    store.request_agent_device_job(task,"screenshot")
    job_id=next(t for t in store.list("a") if t["id"]==row["id"])["local_device_job_id"]
    claim=store.claim_device_job("a",device["id"],device["token"])
    store.complete_device_job("a",device["id"],device["token"],job_id,
        DotDeviceJobResult(claim=claim["claim"],status="completed",data=frame,frame_sha256="a"*64))
    store.advance_device_waiters()
    task=store.claim("a",row["id"],scheduled=True)

    # First input is approved and returns a new screenshot + digest.
    store.request_agent_device_job(task,"click_once",{"x":120,"y":90,"frame_sha256":"a"*64})
    job_id=next(t for t in store.list("a") if t["id"]==row["id"])["local_device_job_id"]
    assert store.claim_device_job("a",device["id"],device["token"]) is None
    store.admin_decide_device_job(store._owner_hash("a"),job_id,True)
    claim=store.claim_device_job("a",device["id"],device["token"])
    store.complete_device_job("a",device["id"],device["token"],job_id,
        DotDeviceJobResult(claim=claim["claim"],status="completed",data=frame,frame_sha256="b"*64))
    store.advance_device_waiters()
    task=store.claim("a",row["id"],scheduled=True)

    # A stale digest is rejected; the new post-click digest authorizes the next step.
    with pytest.raises(ValueError,match="Screenshot changed"):
        store.request_agent_device_job(task,"navigation_key",{"key":"enter","frame_sha256":"a"*64})
    store.request_agent_device_job(task,"navigation_key",{"key":"enter","frame_sha256":"b"*64})
    job_id=next(t for t in store.list("a") if t["id"]==row["id"])["local_device_job_id"]
    assert store.claim_device_job("a",device["id"],device["token"]) is None
    store.admin_decide_device_job(store._owner_hash("a"),job_id,True)
    claim=store.claim_device_job("a",device["id"],device["token"])
    store.complete_device_job("a",device["id"],device["token"],job_id,
        DotDeviceJobResult(claim=claim["claim"],status="completed",data=frame,frame_sha256="c"*64))
    store.advance_device_waiters()
    task=store.claim("a",row["id"],scheduled=True)

    history=store.task_device_history_with_hash(task)
    assert [(action,digest) for action,_,digest in history]==[
        ("screenshot","a"*64),("click_once","b"*64),("navigation_key","c"*64)]
    assert all(source==stored_frame for _,source,_ in history)
    with pytest.raises(ValueError,match="Local request authorization unavailable"):
        store.request_agent_device_job(task,"click_once",{"x":10,"y":10,"frame_sha256":"c"*64})

    # The model receives the post-action frames, not only opaque action receipts.
    async def identity(app,owner):
        return {"user_id":owner},None
    monkeypatch.setattr(module,"resolve_dot_task_principal",identity)
    monkeypatch.setattr(module,"check_dot_model",lambda *args:None)
    calls=[]
    async def adapter(body,request,unused,rid,principal):
        calls.append(json.dumps([message.model_dump() for message in body.messages]))
        return _worker_reply(runtime.app.state,rid,"Local interaction completed",principal)
    runtime=module.DotRuntime(SimpleNamespace(state=SimpleNamespace(chat_completions_adapter=adapter)),store)
    asyncio.run(runtime.run(task))
    assert len(calls)==1
    assert calls[0].count("data:image/jpeg;base64,"+stored_frame)==3
    assert "fresh post-action screen" in calls[0]
    assert next(t for t in store.list("a") if t["id"]==row["id"])["result"]=="Local interaction completed"


def test_device_revoke_erases_completed_evidence_and_stops_waiters(tmp_path,monkeypatch):
    import base64
    import io

    from PIL import Image

    from app.dot_v1 import DotDeviceJobRequest,DotDeviceJobResult
    monkeypatch.setenv("CHAT2API_DOT_LOCAL_DEVICE_ENABLED","1")
    store=DotStore(tmp_path)
    device=store.pair_local_device(store.create_device_pairing("a")["code"],"PC",protocol=2)
    job=store.create_device_job("a",device["id"],DotDeviceJobRequest(action="screenshot",idempotency_key=uuid.uuid4()))
    claim=store.claim_device_job("a",device["id"],device["token"])
    screenshot = io.BytesIO()
    Image.new("RGB", (32, 32)).save(screenshot, format="JPEG")
    data = base64.b64encode(screenshot.getvalue()).decode("ascii")
    store.complete_device_job("a",device["id"],device["token"],job,
        DotDeviceJobResult(claim=claim["claim"],status="completed",data=data))
    with store.tx() as db:
        assert db.execute("SELECT result_encrypted FROM dot_device_jobs WHERE id=?",(job,)).fetchone()[0]==1
    store.revoke_local_device("a",device["id"])
    with store.tx() as db:
        row=db.execute("SELECT status,result,result_encrypted,claim_hash FROM dot_device_jobs WHERE id=?",(job,)).fetchone()
        assert tuple(row)==("cancelled","",0,"")
    with store.tx() as db:
        with pytest.raises(ValueError):
            store._device_evidence(db,"a",job)
    # Revoking a device while its agent is waiting cancels the parent task.
    second=store.pair_local_device(store.create_device_pairing("a")["code"],"PC2",protocol=2)
    task=store.create("a",DotGoal(goal="inspect",model="default",idempotency_key=uuid.uuid4(),local_device_id=second["id"]))
    store.request_agent_device_job(store.claim("a",task["id"]),"read_text")
    store.revoke_local_device("a",second["id"])
    assert next(t for t in store.list("a") if t["id"]==task["id"])["status"]=="cancelled"


def test_admin_disable_erases_completed_device_evidence_and_stops_tasks(tmp_path,monkeypatch):
    from app.dot_v1 import DotDeviceJobRequest,DotDeviceJobResult
    monkeypatch.setenv("CHAT2API_DOT_LOCAL_DEVICE_ENABLED","1")
    store=DotStore(tmp_path)
    device=store.pair_local_device(store.create_device_pairing("a")["code"],"PC",protocol=2)
    job=store.create_device_job("a",device["id"],DotDeviceJobRequest(action="read_text",idempotency_key=uuid.uuid4()))
    claim=store.claim_device_job("a",device["id"],device["token"])
    store.complete_device_job("a",device["id"],device["token"],job,
        DotDeviceJobResult(claim=claim["claim"],status="completed",data="sensitive"))
    evidence_task=store.create("a",DotGoal(goal="analyze evidence",model="default",
        idempotency_key=uuid.uuid4(),device_evidence_id=uuid.UUID(job)))
    evidence_task=store.claim("a",evidence_task["id"])
    store.admin_set_policy(store._owner_hash("a"),{**store._default_policy(),"enabled":False})
    disabled_task=next(item for item in store.list("a") if item["id"]==evidence_task["id"])
    assert disabled_task["status"]=="running"
    assert disabled_task["stop_requested"]==1
    assert disabled_task["device_evidence_id"]==""
    finished=store.finish("a",evidence_task["id"],evidence_task["request_id"],
        "completed","late output after account disable")
    assert finished["status"]=="cancelled"
    assert finished["result"]==""
    with store.tx() as db:
        row=db.execute("SELECT status,result,result_encrypted FROM dot_device_jobs WHERE id=?",(job,)).fetchone()
        assert tuple(row)==("cancelled","",0)
    with store.tx() as db:
        with pytest.raises(ValueError):
            store._device_evidence(db,"a",job)


def test_desktop_manual_input_requires_exact_current_frame(tmp_path):
    import base64,hashlib
    store=DotStore(tmp_path)
    row=store.create("a",DotGoal(goal="desktop",model="default",provider="desktop_session",
        idempotency_key=uuid.uuid4()),"binding")
    raw=b"\\xff\\xd8current-desktop-frame"
    encoded=base64.b64encode(raw).decode()
    with store.tx() as db:
        db.execute("UPDATE dot_tasks SET status='paused',browser_frame=? WHERE owner=? AND id=?",
                   (encoded,"a",row["id"]))
    current=store.list("a")[0]
    digest=hashlib.sha256(raw).hexdigest()
    with pytest.raises(ValueError,match="fresh desktop frame"):
        store.manual_claim("a",row["id"],current["updated"],"click")
    with pytest.raises(ValueError,match="frame changed"):
        store.manual_claim("a",row["id"],current["updated"],"click",expected_frame_sha256="0"*64)
    claimed=store.manual_claim("a",row["id"],current["updated"],"click",expected_frame_sha256=digest)
    assert claimed["status"]=="manual"


def test_dynamic_agent_scheduler_supports_six_bounded_nodes_and_dependencies(tmp_path):
    import copy,uuid
    from app.dot_agent_v1 import MAX_DYNAMIC_AGENTS,default_agent_work_plan,validate_agent_work_plan,agent_execution_waves
    from app.dot_v1 import DotRuntime,DotStore,DotGoal
    plan=default_agent_work_plan("github,gmail",count=MAX_DYNAMIC_AGENTS)
    assert len(plan)==6 and [x["provider"] for x in plan]==["github","gmail","","","",""]
    plan[3]["depends_on"]=[0,1]
    plan[4]["depends_on"]=[3]
    plan[5]["depends_on"]=[3,4]
    checked=validate_agent_work_plan({"assignments":plan},"github,gmail")
    assert agent_execution_waves(checked)==[[0,1,2],[3],[4],[5]]
    for invalid in (plan+[{"agent":6,"provider":"","focus":"x","deliverable":"y"}],
                   [dict(x) for x in plan[:2]]):
        with pytest.raises(ValueError):
            validate_agent_work_plan({"assignments":invalid},"github,gmail")
    bad=copy.deepcopy(plan)
    bad[5]["depends_on"]=[6]
    with pytest.raises(ValueError):
        validate_agent_work_plan({"assignments":bad},"github,gmail")
    row=DotStore(tmp_path).create("a",DotGoal(goal="six-agent review",model="default",provider="github,gmail",
        multi_agent=True,dynamic_agents=True,idempotency_key=uuid.uuid4()),"binding")
    assert row["agent_tool_mode"] == 1
    task=DotStore(tmp_path).claim("a",row["id"])
    ids=DotRuntime.agent_request_ids(task)
    assert len(ids)==MAX_DYNAMIC_AGENTS+6+1 and len(set(ids))==len(ids)


def test_admin_policy_disable_marks_manual_requests_for_immediate_cancellation(tmp_path):
    import hashlib,uuid
    store=DotStore(tmp_path)
    row=store.create("a",DotGoal(goal="inspect browser",model="default",provider="browser_session",
        idempotency_key=uuid.uuid4()))
    store.schedule("a",row["id"])
    store.control("a",row["id"],"pause")
    paused=next(item for item in store.list("a") if item["id"]==row["id"])
    task=store.manual_claim("a",row["id"],paused["updated"],"observe")
    owner_hash=hashlib.sha256(b"a").hexdigest()
    store.admin_set_policy(owner_hash,{
        "enabled":False,"max_active_tasks":1,"max_daily_tasks":100,
        "max_daily_tool_calls":100,"max_browser_actions_per_task":30,
        "require_approval_for_compute":False,
    })
    candidates=store.manual_stop_candidates(owner_hash)
    assert candidates==[{"owner":"a","id":row["id"],"request_id":task["request_id"]}]


def test_manual_stop_fences_and_cancels_inflight_interactive_action(tmp_path):
    import asyncio,uuid
    from types import SimpleNamespace
    from app.dot_v1 import DotRuntime

    store=DotStore(tmp_path)
    row=store.create("a",DotGoal(goal="inspect a page",model="default",provider="browser_session",
        idempotency_key=uuid.uuid4()),"binding")
    store.schedule("a",row["id"])
    store.control("a",row["id"],"pause")
    task=store.manual_claim("a",row["id"],store.list("a")[0]["updated"],"observe")
    assert store.manual_stop_requested(task) is False
    # Stop may land after manual_claim but before the HTTP handler registers
    # its coroutine with DotRuntime. The persisted flag must fence dispatch.
    store.control("a",row["id"],"stop")
    assert store.manual_stop_requested(task) is True
    store.manual_finish(task,error="Manual action cancelled before dispatch",stop_confirmed=True)
    assert next(item for item in store.list("a") if item["id"]==row["id"])["status"]=="cancelled"

    row2=store.create("a",DotGoal(goal="inspect another page",model="default",provider="browser_session",
        idempotency_key=uuid.uuid4()),"binding")
    store.schedule("a",row2["id"])
    store.control("a",row2["id"],"pause")
    task2=store.manual_claim("a",row2["id"],
        next(item for item in store.list("a") if item["id"]==row2["id"])["updated"],"observe")
    runtime=DotRuntime(SimpleNamespace(state=SimpleNamespace()),store)
    async def scenario():
        started=asyncio.Event()
        cancelled=asyncio.Event()
        async def manual_request():
            try:
                started.set()
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise
        job=asyncio.create_task(manual_request())
        key=("a",row2["id"],task2["request_id"])
        runtime.manual_jobs[key]=job
        await asyncio.wait_for(started.wait(), timeout=1)
        stopped=store.control("a",row2["id"],"stop")
        assert stopped["stop_requested"]==1 and stopped["status"]=="manual"
        assert runtime.cancel_manual("a",row2["id"],task2["request_id"]) is True
        with pytest.raises(asyncio.CancelledError):
            await job
        assert cancelled.is_set()
        assert store.manual_stop_requested(task2) is True
        store.manual_finish(task2,error="Manual action cancelled; cleanup confirmed",stop_confirmed=True)
        assert next(item for item in store.list("a") if item["id"]==row2["id"])["status"]=="cancelled"
    asyncio.run(scenario())


def test_manual_stop_without_runner_cleanup_ack_is_interrupted(tmp_path):
    import uuid
    store=DotStore(tmp_path)
    row=store.create("a",DotGoal(goal="inspect",model="default",provider="browser_session",
        idempotency_key=uuid.uuid4()))
    store.schedule("a",row["id"])
    store.control("a",row["id"],"pause")
    paused=next(item for item in store.list("a") if item["id"]==row["id"])
    task=store.manual_claim("a",row["id"],paused["updated"],"observe")
    store.control("a",row["id"],"stop")
    result=store.manual_finish(task,error="Manual action cancelled; remote cleanup not confirmed",
                               stop_confirmed=False)
    assert result["status"]=="interrupted"
    assert result["stop_requested"]==1
    row2=store.create("a",DotGoal(goal="inspect second",model="default",provider="browser_session",
        idempotency_key=uuid.uuid4()))
    store.schedule("a",row2["id"])
    store.control("a",row2["id"],"pause")
    paused2=next(item for item in store.list("a") if item["id"]==row2["id"])
    task2=store.manual_claim("a",row2["id"],paused2["updated"],"observe")
    store.control("a",row2["id"],"stop")
    result2=store.manual_finish(task2,stop_confirmed=False)
    assert result2["status"]=="interrupted"
    with pytest.raises(ValueError,match="Pause the interactive task"):
        store.manual_claim("a",row["id"],result["updated"],"observe")





def test_enable_autosave_racing_stop_always_queues_runner_revocation(tmp_path):
    import uuid
    store=DotStore(tmp_path)
    row=store.create("a",DotGoal(goal="enable desktop autosave",model="default",provider="desktop_session",
        idempotency_key=uuid.uuid4()))
    store.schedule("a",row["id"])
    store.control("a",row["id"],"pause")
    paused=next(item for item in store.list("a") if item["id"]==row["id"])
    task=store.manual_claim("a",row["id"],paused["updated"],"enable_autosave")
    # The DB still says autosave=0 while the remote Runner may already have
    # enabled it; Stop must persist a revoke intent regardless of that old value.
    store.control("a",row["id"],"stop")
    result=store.manual_finish(task,error="Enable response lost during stop",
                               autosave=True,stop_confirmed=False)
    assert result["status"]=="interrupted"
    assert result["desktop_autosave"]==0
    assert result["desktop_autosave_revocation_pending"]==1
    assert [item["id"] for item in store.autosave_revocation_candidates()]==[row["id"]]

    row2=store.create("a",DotGoal(goal="enable autosave normally",model="default",provider="desktop_session",
        idempotency_key=uuid.uuid4()))
    store.schedule("a",row2["id"])
    store.control("a",row2["id"],"pause")
    paused2=next(item for item in store.list("a") if item["id"]==row2["id"])
    task2=store.manual_claim("a",row2["id"],paused2["updated"],"enable_autosave")
    result2=store.manual_finish(task2,autosave=True,stop_confirmed=True)
    assert result2["status"]=="paused"
    assert result2["desktop_autosave"]==1
    assert result2["desktop_autosave_revocation_pending"]==0


def test_desktop_autosave_revocation_is_durable_and_acknowledged(tmp_path):
    import uuid
    store=DotStore(tmp_path)
    row=store.create("a",DotGoal(goal="desktop",model="default",provider="desktop_session",
        idempotency_key=uuid.uuid4()),"binding")
    store.schedule("a",row["id"])
    paused=store.control("a",row["id"],"pause")
    with store.tx() as db:
        db.execute("UPDATE dot_tasks SET desktop_autosave=1 WHERE owner=? AND id=?",("a",row["id"]))
    # An API process restart must not forget to revoke the runner-side lease.
    store.recover_after_restart()
    candidates=store.autosave_revocation_candidates()
    assert len(candidates)==1 and candidates[0]["id"]==row["id"]
    assert candidates[0]["desktop_autosave"]==0
    store.clear_autosave_revocation("a",row["id"])
    assert store.autosave_revocation_candidates()==[]


def test_admin_disable_and_stop_queue_cross_service_autosave_revocation(tmp_path):
    import uuid
    store=DotStore(tmp_path)
    row=store.create("a",DotGoal(goal="desktop",model="default",provider="desktop_session",
        idempotency_key=uuid.uuid4()),"binding")
    with store.tx() as db:
        db.execute("UPDATE dot_tasks SET desktop_autosave=1 WHERE owner=? AND id=?",("a",row["id"]))
    store.admin_set_policy(store._owner_hash("a"),{**store._default_policy(),"enabled":False})
    pending=store.autosave_revocation_candidates()
    assert len(pending)==1 and pending[0]["desktop_autosave_revocation_pending"]==1
    store.clear_autosave_revocation("a",row["id"])
    # Re-enable policy, then verify an explicit task stop creates a new revoke.
    store.admin_set_policy(store._owner_hash("a"),{**store._default_policy(),"enabled":True})
    with store.tx() as db:
        db.execute("UPDATE dot_tasks SET status='paused',desktop_autosave=1 WHERE owner=? AND id=?",("a",row["id"]))
    store.control("a",row["id"],"stop")
    assert len(store.autosave_revocation_candidates())==1


def test_dot_runtime_delivers_autosave_revocation_and_retries_runner_outage(tmp_path,monkeypatch):
    import asyncio,uuid
    from types import SimpleNamespace
    from fastapi import HTTPException
    from fastapi.responses import JSONResponse
    import app.dot_v1 as module
    store=DotStore(tmp_path)
    row=store.create("a",DotGoal(goal="desktop",model="default",provider="desktop_session",
        idempotency_key=uuid.uuid4()),"binding")
    with store.tx() as db:
        db.execute("UPDATE dot_tasks SET desktop_autosave_revocation_pending=1 WHERE owner=? AND id=?",("a",row["id"]))
    calls=[]
    async def resolve(app,owner):
        return {"user_id":"a"},None
    async def execute(user,provider,tool,args,**kwargs):
        calls.append((provider,tool,kwargs.get("task_id"),kwargs.get("manual")))
        return JSONResponse({"data":[{"autosave_enabled":False}]})
    monkeypatch.setattr(module,"resolve_dot_task_principal",resolve)
    monkeypatch.setattr(module,"execute_compute",execute)
    runtime=module.DotRuntime(SimpleNamespace(state=SimpleNamespace()),store)
    asyncio.run(runtime.revoke_desktop_autosave())
    assert calls==[("desktop_session","disable_autosave",row["id"],True)]
    assert store.autosave_revocation_candidates()==[]

    # A transport-level success without an explicit disabled state is not a
    # revocation acknowledgement and must not clear the durable intent.
    with store.tx() as db:
        db.execute("UPDATE dot_tasks SET desktop_autosave_revocation_pending=1 WHERE owner=? AND id=?",("a",row["id"]))
    async def false_ack(*args,**kwargs):
        return JSONResponse({"data":[{"autosave_enabled":True}]})
    monkeypatch.setattr(module,"execute_compute",false_ack)
    asyncio.run(runtime.revoke_desktop_autosave())
    assert len(store.autosave_revocation_candidates())==1

    with store.tx() as db:
        db.execute("UPDATE dot_tasks SET desktop_autosave_revocation_pending=1 WHERE owner=? AND id=?",("a",row["id"]))
    async def unavailable(*args,**kwargs):
        raise HTTPException(502,"runner unavailable")
    monkeypatch.setattr(module,"execute_compute",unavailable)
    asyncio.run(runtime.revoke_desktop_autosave())
    assert len(store.autosave_revocation_candidates())==1

    async def poisoned(*args,**kwargs):
        raise HTTPException(503,"runner poisoned")
    monkeypatch.setattr(module,"execute_compute",poisoned)
    asyncio.run(runtime.revoke_desktop_autosave())
    assert len(store.autosave_revocation_candidates())==1

    async def missing_principal(*args,**kwargs):
        raise HTTPException(404,"user account missing")
    monkeypatch.setattr(module,"resolve_dot_task_principal",missing_principal)
    monkeypatch.setattr(module,"execute_compute",execute)
    asyncio.run(runtime.revoke_desktop_autosave())
    assert len(store.autosave_revocation_candidates())==1

    monkeypatch.setattr(module,"resolve_dot_task_principal",resolve)
    async def missing_session(*args,**kwargs):
        raise HTTPException(404,"desktop session missing")
    monkeypatch.setattr(module,"execute_compute",missing_session)
    asyncio.run(runtime.revoke_desktop_autosave())
    assert store.autosave_revocation_candidates()==[]


def test_agent_local_visual_input_requires_explicit_consent_approval_and_exact_frame(tmp_path,monkeypatch):
    import base64,hashlib,io,uuid
    from PIL import Image
    from app.dot_v1 import DotDeviceJobResult
    monkeypatch.setenv("CHAT2API_DOT_LOCAL_DEVICE_ENABLED","1")
    monkeypatch.setenv("CHAT2API_DOT_LOCAL_INPUT_ENABLED","1")
    store=DotStore(tmp_path)
    device=store.pair_local_device(store.create_device_pairing("a")["code"],"PC",protocol=2)
    body=DotGoal(goal="inspect and click the selected control",model="default",
        idempotency_key=uuid.uuid4(),local_device_id=device["id"],local_device_budget=2,
        local_device_input_enabled=True)
    row=store.create("a",body)
    task=store.claim("a",row["id"])
    store.request_agent_device_job(task,"screenshot")
    screenshot=store.claim_device_job("a",device["id"],device["token"])
    assert screenshot["action"]=="screenshot" and screenshot["share_with_model"] is True
    image=Image.new("RGB",(800,450),(20,80,120))
    pixel_hash=hashlib.sha256(image.tobytes()).hexdigest()
    out=io.BytesIO();image.save(out,format="JPEG",quality=65)
    encoded=base64.b64encode(out.getvalue()).decode()
    store.complete_device_job("a",device["id"],device["token"],screenshot["id"],
        DotDeviceJobResult(claim=screenshot["claim"],status="completed",data=encoded,frame_sha256=pixel_hash))
    store.advance_device_waiters()
    task=store.claim("a",row["id"],scheduled=True)
    with pytest.raises(ValueError,match="Screenshot changed"):
        store.request_agent_device_job(task,"click_once",{"x":300,"y":200,"frame_sha256":"0"*64})
    store.request_agent_device_job(task,"click_once",{"x":300,"y":200,"frame_sha256":pixel_hash})
    pending=next(job for job in store.list_device_jobs("a") if job["action"]=="click_once")
    assert pending["status"]=="pending_approval" and pending["approval_status"]=="pending"
    assert store.claim_device_job("a",device["id"],device["token"]) is None
    store.admin_decide_device_job(store._owner_hash("a"),pending["id"],True)
    job=store.claim_device_job("a",device["id"],device["token"])
    assert job["id"]==pending["id"] and job["action"]=="click_once" and job["share_with_model"] is True
    assert job["arguments"]=={"x":300,"y":200,"frame_sha256":pixel_hash}
    post_image=Image.new("RGB",(800,450),(80,20,40))
    post_hash=hashlib.sha256(post_image.tobytes()).hexdigest()
    post_out=io.BytesIO();post_image.save(post_out,format="JPEG",quality=65)
    post_encoded=base64.b64encode(post_out.getvalue()).decode()
    store.complete_device_job("a",device["id"],device["token"],job["id"],
        DotDeviceJobResult(claim=job["claim"],status="completed",data=post_encoded,frame_sha256=post_hash))
    store.advance_device_waiters()
    task=store.claim("a",row["id"],scheduled=True)
    history=store.task_device_history_with_hash(task)
    assert history[0][0]=="screenshot" and history[0][2]==pixel_hash
    assert history[1][0]=="click_once" and history[1][2]==post_hash and history[1][1]
    with pytest.raises(ValueError,match="authorization unavailable"):
        store.request_agent_device_job(task,"screenshot")


def test_agent_local_input_arguments_cannot_be_submitted_as_manual_jobs(tmp_path,monkeypatch):
    import uuid
    from app.dot_v1 import DotDeviceJobRequest
    monkeypatch.setenv("CHAT2API_DOT_LOCAL_DEVICE_ENABLED","1")
    monkeypatch.setenv("CHAT2API_DOT_LOCAL_INPUT_ENABLED","1")
    store=DotStore(tmp_path)
    device=store.pair_local_device(store.create_device_pairing("a")["code"],"PC",protocol=2)
    with pytest.raises(ValueError,match="Invalid screenshot-bound input"):
        store.create_device_job("a",device["id"],DotDeviceJobRequest(
            action="click_once",idempotency_key=uuid.uuid4(),x=10,y=20,frame_sha256="a"*64))


def test_agent_local_visual_input_cannot_be_enabled_without_server_flag(tmp_path,monkeypatch):
    import uuid
    monkeypatch.setenv("CHAT2API_DOT_LOCAL_DEVICE_ENABLED","1")
    monkeypatch.delenv("CHAT2API_DOT_LOCAL_INPUT_ENABLED",raising=False)
    store=DotStore(tmp_path)
    device=store.pair_local_device(store.create_device_pairing("a")["code"],"PC",protocol=2)
    with pytest.raises(ValueError,match="administrator enablement"):
        store.create("a",DotGoal(goal="inspect",model="default",idempotency_key=uuid.uuid4(),
            local_device_id=device["id"],local_device_budget=2,local_device_input_enabled=True))



def test_local_preview_enforces_cumulative_upload_byte_budget(tmp_path,monkeypatch):
    import base64,io
    from PIL import Image
    import app.dot_v1 as module
    from app.dot_v1 import DotDeviceJobRequest,DotDevicePreviewFrame,LOCAL_PREVIEW_MAX_BYTES
    monkeypatch.setenv("CHAT2API_DOT_LOCAL_DEVICE_ENABLED","1")
    clock=[1000.0]
    monkeypatch.setattr(module.time,"time",lambda:clock[0])
    store=DotStore(tmp_path)
    device=store.pair_local_device(store.create_device_pairing("a")["code"],"PC",protocol=2)
    job=store.create_device_job("a",device["id"],DotDeviceJobRequest(action="preview",idempotency_key=uuid.uuid4()))
    claim=store.claim_device_job("a",device["id"],device["token"])["claim"]
    store.check_device_claim("a",device["id"],device["token"],job,claim)
    assert store.touch_device_preview_viewer("a",job)
    out=io.BytesIO()
    Image.new("RGB",(32,32)).save(out,format="JPEG")
    data=base64.b64encode(out.getvalue()).decode()
    frame=DotDevicePreviewFrame(claim=claim,sequence=1,data=data)
    with store.tx() as db:
        db.execute("UPDATE dot_device_jobs SET preview_bytes_total=? WHERE owner=? AND id=?",
                   (LOCAL_PREVIEW_MAX_BYTES-1,"a",job))
    with pytest.raises(ValueError,match="cumulative byte budget"):
        store.upload_device_preview("a",device["id"],device["token"],job,frame)
    with store.tx() as db:
        row=db.execute("SELECT preview_bytes_total,frame_seq,result FROM dot_device_jobs WHERE owner=? AND id=?",
                       ("a",job)).fetchone()
        assert row["preview_bytes_total"]==LOCAL_PREVIEW_MAX_BYTES-1
        assert row["frame_seq"]==0 and row["result"]==""



def test_browser_stop_uses_runner_cleanup_ack_before_terminal_cancel(tmp_path,monkeypatch):
    import asyncio,uuid
    from types import SimpleNamespace
    from fastapi import FastAPI,Request
    import app.dot_v1 as module
    from app.dot_v1 import DotBrowserAction,DotGoal,DotStore

    async def identity(request):
        return {"user_id":"a","is_guest":False},SimpleNamespace(key_id="a")
    async def background_identity(app,owner):
        return {"user_id":owner,"is_guest":False},SimpleNamespace(key_id=owner)
    monkeypatch.setattr(module,"resolve_web_chat_principal",identity)
    monkeypatch.setattr(module,"resolve_dot_task_principal",background_identity)
    monkeypatch.setattr(module,"web_chat_model_decision",lambda *args:{"allowed":True})
    monkeypatch.setattr(module,"verify_binding",lambda *args:None)

    app=FastAPI()
    app.state.settings=SimpleNamespace(data_dir=tmp_path)
    module.install_dot_v1(app)
    store=app.state.dot_store
    row=store.create("a",DotGoal(goal="inspect browser",model="default",provider="browser_session",
        idempotency_key=uuid.uuid4()))
    store.schedule("a",row["id"])
    store.control("a",row["id"],"pause")
    paused=next(item for item in store.list("a") if item["id"]==row["id"])
    started=asyncio.Event()

    async def blocked_compute(*args,**kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError as error:
            error.cleanup_confirmed=False
            raise

    monkeypatch.setattr(module,"execute_compute",blocked_compute)
    endpoints={route.path:route.endpoint for route in app.routes if hasattr(route,"path")}
    browser=endpoints["/api/user/chat/dot/tasks/{task_id}/browser/control"]
    control=endpoints["/api/user/chat/dot/tasks/{task_id}/control/{action}"]

    def request(path):
        return Request({
            "type":"http","asgi":{"version":"3.0"},"http_version":"1.1","method":"POST",
            "scheme":"http","path":path,"raw_path":path.encode(),"query_string":b"",
            "headers":[(b"x-test-owner",b"a"),(b"x-chat2api-user-id",b"a"),
                       (b"origin",b"http://testserver"),(b"host",b"testserver")],
            "server":("testserver",80),"client":("testclient",12345),"app":app,
        })

    async def scenario():
        action=DotBrowserAction(action="observe",arguments={},expected_updated=paused["updated"])
        manual=asyncio.create_task(browser(uuid.UUID(row["id"]),action,
            request("/api/user/chat/dot/tasks/"+row["id"]+"/browser/control")))
        await asyncio.wait_for(started.wait(),timeout=1)
        await control(uuid.UUID(row["id"]),"stop",
            request("/api/user/chat/dot/tasks/"+row["id"]+"/control/stop"))
        with pytest.raises(asyncio.CancelledError):
            await manual
    asyncio.run(scenario())
    final=next(item for item in store.list("a") if item["id"]==row["id"])
    assert final["status"]=="interrupted" and final["stop_requested"]==1


def test_browser_frame_refresh_and_stream_register_for_immediate_stop(tmp_path,monkeypatch):
    import asyncio,uuid
    from types import SimpleNamespace
    from fastapi import FastAPI,Request
    import app.dot_v1 as module
    from app.dot_v1 import DotBrowserFrameRefresh,DotGoal

    async def identity(request):
        return {"user_id":"a","is_guest":False},SimpleNamespace(key_id="a")
    async def background_identity(app,owner):
        return {"user_id":owner,"is_guest":False},SimpleNamespace(key_id=owner)
    monkeypatch.setattr(module,"resolve_web_chat_principal",identity)
    monkeypatch.setattr(module,"resolve_dot_task_principal",background_identity)
    monkeypatch.setattr(module,"web_chat_model_decision",lambda *args:{"allowed":True})
    monkeypatch.setattr(module,"verify_binding",lambda *args:None)

    app=FastAPI()
    app.state.settings=SimpleNamespace(data_dir=tmp_path)
    module.install_dot_v1(app)
    store=app.state.dot_store
    endpoints={route.path:route.endpoint for route in app.routes if hasattr(route,"path")}
    refresh=endpoints["/api/user/chat/dot/tasks/{task_id}/browser/refresh-frame"]
    stream=endpoints["/api/user/chat/dot/tasks/{task_id}/browser/stream"]
    control=endpoints["/api/user/chat/dot/tasks/{task_id}/control/{action}"]
    started={}
    timeouts={}

    async def blocked_compute(*args,**kwargs):
        started[kwargs["task_id"]].set()
        timeouts[kwargs["task_id"]]=kwargs.get("timeout_seconds",90)
        await asyncio.Event().wait()
    monkeypatch.setattr(module,"execute_compute",blocked_compute)

    def request(path,method="POST",*,streaming=False):
        headers=[
            (b"x-chat2api-user-id",b"a"),(b"origin",b"http://testserver"),
            (b"host",b"testserver"),
        ]
        if streaming:
            headers.append((b"sec-fetch-site",b"same-origin"))
        scope={
            "type":"http","asgi":{"version":"3.0"},"http_version":"1.1",
            "method":method,"scheme":"http","path":path,"raw_path":path.encode(),
            "query_string":b"","headers":headers,"server":("testserver",80),
            "client":("testclient",12345),"app":app,
        }
        async def receive():
            return {"type":"http.request","body":b"","more_body":False}
        return Request(scope,receive=receive)

    def paused_task(goal):
        row=store.create("a",DotGoal(goal=goal,model="default",provider="browser_session",
            idempotency_key=uuid.uuid4()),"binding")
        store.schedule("a",row["id"])
        paused=store.control("a",row["id"],"pause")
        started[row["id"]]=asyncio.Event()
        return row,paused

    async def stop_task(task_id):
        return await control(uuid.UUID(task_id),"stop",
            request("/api/user/chat/dot/tasks/"+task_id+"/control/stop"))

    async def scenario():
        row,paused=paused_task("refresh browser frame")
        refresh_job=asyncio.create_task(refresh(uuid.UUID(row["id"]),
            DotBrowserFrameRefresh(expected_updated=paused["updated"]),
            request("/api/user/chat/dot/tasks/"+row["id"]+"/browser/refresh-frame")))
        await asyncio.wait_for(started[row["id"]].wait(),timeout=1)
        await stop_task(row["id"])
        with pytest.raises(asyncio.CancelledError):
            await refresh_job
        assert timeouts[row["id"]]==10
        final=next(item for item in store.list("a") if item["id"]==row["id"])
        assert final["status"]=="cancelled" and final["stop_requested"]==1

        row,paused=paused_task("stream browser frames")
        response=await stream(uuid.UUID(row["id"]),
            request("/api/user/chat/dot/tasks/"+row["id"]+"/browser/stream","GET",streaming=True),
            paused["updated"])
        async def consume():
            async for _ in response.body_iterator:
                pass
        stream_job=asyncio.create_task(consume())
        await asyncio.wait_for(started[row["id"]].wait(),timeout=1)
        await stop_task(row["id"])
        with pytest.raises(asyncio.CancelledError):
            await stream_job
        assert timeouts[row["id"]]==5
        final=next(item for item in store.list("a") if item["id"]==row["id"])
        assert final["status"]=="cancelled" and final["stop_requested"]==1

    asyncio.run(scenario())


def test_browser_profile_clear_rejects_paused_task_with_live_session(tmp_path,monkeypatch):
    import asyncio,uuid
    from types import SimpleNamespace
    from fastapi import FastAPI,Request,HTTPException
    import app.dot_v1 as module
    from app.dot_v1 import DotGoal

    async def identity(request):
        return {"user_id":"a","is_guest":False},SimpleNamespace(key_id="a")
    monkeypatch.setattr(module,"resolve_web_chat_principal",identity)
    called=[]
    async def compute(*args,**kwargs):
        called.append((args,kwargs))
    monkeypatch.setattr(module,"execute_compute",compute)

    app=FastAPI()
    app.state.settings=SimpleNamespace(data_dir=tmp_path)
    module.install_dot_v1(app)
    store=app.state.dot_store
    row=store.create("a",DotGoal(goal="keep browser session",model="default",
        provider="browser_session",idempotency_key=uuid.uuid4()),"binding")
    store.schedule("a",row["id"])
    store.control("a",row["id"],"pause")
    endpoints={route.path:route.endpoint for route in app.routes if hasattr(route,"path")}
    endpoint=endpoints["/api/user/chat/dot/browser/profile"]
    path="/api/user/chat/dot/browser/profile"
    request=Request({
        "type":"http","asgi":{"version":"3.0"},"http_version":"1.1","method":"DELETE",
        "scheme":"http","path":path,"raw_path":path.encode(),"query_string":b"",
        "headers":[(b"x-chat2api-user-id",b"a"),(b"origin",b"http://testserver"),
                   (b"host",b"testserver")],
        "server":("testserver",80),"client":("testclient",12345),"app":app,
    })
    with pytest.raises(HTTPException) as error:
        asyncio.run(endpoint(request))
    assert error.value.status_code==409
    assert called==[]
    assert next(item for item in store.list("a") if item["id"]==row["id"])["status"]=="paused"


def test_webrtc_negotiation_does_not_publish_peer_after_concurrent_stop(tmp_path,monkeypatch):
    import asyncio,uuid
    from types import SimpleNamespace
    from fastapi import FastAPI,Request,HTTPException
    import app.dot_v1 as module
    from app.dot_v1 import DotGoal,DotRTCOffer

    async def identity(request):
        return {"user_id":"a","is_guest":False},SimpleNamespace(key_id="a")
    async def background_identity(app,owner):
        return {"user_id":owner,"is_guest":False},SimpleNamespace(key_id=owner)
    monkeypatch.setattr(module,"resolve_web_chat_principal",identity)
    monkeypatch.setattr(module,"resolve_dot_task_principal",background_identity)
    monkeypatch.setattr(module,"web_chat_model_decision",lambda *args:{"allowed":True})
    monkeypatch.setattr(module,"verify_binding",lambda *args:None)
    monkeypatch.setattr(module,"rtc_enabled",lambda:True)
    monkeypatch.setattr(module,"rtc_networks",lambda:[])
    monkeypatch.setattr(module,"turn_config",lambda:None)
    monkeypatch.setattr(module,"allowed_offer",lambda sdp,*args,**kwargs:sdp)

    holder={}
    instances=[]
    class FakeRTC:
        def __init__(self):
            self.stops=[]
            instances.append(self)
        async def open(self,owner,task_id,sdp,capture,finish,initial_frame,**kwargs):
            # Simulate the user pressing Stop while the ICE negotiation awaits.
            await asyncio.to_thread(holder["store"].control,owner,task_id,"stop")
            return {"peer_id":"a"*32,"sdp":"answer","type":"answer"}
        async def stop(self,peer_id,*,owner=None,task_id=None,error=""):
            self.stops.append((peer_id,owner,task_id,error))
            return True
        async def stop_task(self,owner,task_id,error=""):
            return 0
    monkeypatch.setattr(module,"DesktopRTC",FakeRTC)

    app=FastAPI()
    app.state.settings=SimpleNamespace(data_dir=tmp_path)
    module.install_dot_v1(app)
    store=app.state.dot_store
    holder["store"]=store
    row=store.create("a",DotGoal(goal="preview desktop",model="default",provider="desktop_session",
        idempotency_key=uuid.uuid4()),"binding")
    store.schedule("a",row["id"])
    paused=store.control("a",row["id"],"pause")
    with store.tx() as db:
        db.execute("UPDATE dot_tasks SET browser_frame=? WHERE owner=? AND id=?",("initial-frame","a",row["id"]))

    endpoints={route.path:route.endpoint for route in app.routes if hasattr(route,"path")}
    endpoint=endpoints["/api/user/chat/dot/tasks/{task_id}/desktop/rtc"]
    path="/api/user/chat/dot/tasks/"+row["id"]+"/desktop/rtc"
    request=Request({
        "type":"http","asgi":{"version":"3.0"},"http_version":"1.1","method":"POST",
        "scheme":"http","path":path,"raw_path":path.encode(),"query_string":b"",
        "headers":[(b"x-chat2api-user-id",b"a"),(b"origin",b"http://testserver"),
                   (b"host",b"testserver")],
        "server":("testserver",80),"client":("testclient",12345),"app":app,
    })
    body=DotRTCOffer(expected_updated=paused["updated"],sdp="v=0")
    with pytest.raises(HTTPException) as error:
        asyncio.run(endpoint(uuid.UUID(row["id"]),body,request))
    assert error.value.status_code==409
    assert instances[0].stops==[(
        "a"*32,"a",row["id"],"Desktop task stopped during WebRTC negotiation",
    )]
    final=next(item for item in store.list("a") if item["id"]==row["id"])
    assert final["status"]=="cancelled" and final["stop_requested"]==1


def test_stopping_manual_desktop_task_closes_its_webrtc_preview(tmp_path,monkeypatch):
    import asyncio,uuid
    from types import SimpleNamespace
    from fastapi import FastAPI,Request
    import app.dot_v1 as module
    from app.dot_v1 import DotGoal

    async def identity(request):
        return {"user_id":"a","is_guest":False},SimpleNamespace(key_id="a")
    async def background_identity(app,owner):
        return {"user_id":owner,"is_guest":False},SimpleNamespace(key_id=owner)
    monkeypatch.setattr(module,"resolve_web_chat_principal",identity)
    monkeypatch.setattr(module,"resolve_dot_task_principal",background_identity)
    monkeypatch.setattr(module,"web_chat_model_decision",lambda *args:{"allowed":True})
    monkeypatch.setattr(module,"verify_binding",lambda *args:None)

    instances=[]
    class FakeRTC:
        def __init__(self):
            self.stops=[]
            instances.append(self)
        async def stop_task(self,owner,task_id,error=""):
            self.stops.append((owner,task_id,error))
            return 1
    monkeypatch.setattr(module,"DesktopRTC",FakeRTC)

    app=FastAPI()
    app.state.settings=SimpleNamespace(data_dir=tmp_path)
    module.install_dot_v1(app)
    store=app.state.dot_store
    row=store.create("a",DotGoal(goal="preview desktop",model="default",provider="desktop_session",
        idempotency_key=uuid.uuid4()),"binding")
    store.schedule("a",row["id"])
    paused=store.control("a",row["id"],"pause")
    store.frame_refresh_claim("a",row["id"],paused["updated"])
    endpoints={route.path:route.endpoint for route in app.routes if hasattr(route,"path")}
    control=endpoints["/api/user/chat/dot/tasks/{task_id}/control/{action}"]

    def request(path):
        return Request({
            "type":"http","asgi":{"version":"3.0"},"http_version":"1.1","method":"POST",
            "scheme":"http","path":path,"raw_path":path.encode(),"query_string":b"",
            "headers":[(b"x-chat2api-user-id",b"a"),(b"origin",b"http://testserver"),
                       (b"host",b"testserver")],
            "server":("testserver",80),"client":("testclient",12345),"app":app,
        })

    result=asyncio.run(control(uuid.UUID(row["id"]),"stop",
        request("/api/user/chat/dot/tasks/"+row["id"]+"/control/stop")))
    assert result.status_code==200
    assert instances[0].stops==[("a",row["id"],"Desktop task stopped")]
    final=next(item for item in store.list("a") if item["id"]==row["id"])
    assert final["status"]=="manual" and final["stop_requested"]==1


def test_corrupt_multi_agent_result_checkpoint_is_interrupted_without_replay(tmp_path):
    owner="corrupt-agent-results"
    store=DotStore(tmp_path)
    row=store.create(owner,DotGoal(goal="validate recovery",model="default",provider="github",
        multi_agent=True,dynamic_agents=True,idempotency_key=uuid.uuid4()),"binding")
    task=store.claim(owner,row["id"])
    assert store.start_agents(task)
    assert store.begin_agent_allocation(task)
    store.save_agent_allocation(task,None,fallback=True)
    results=[
        {"role":"investigator","content":"durable finding A"},
        {"role":"critic","content":"durable finding B"},
    ]
    store.save_agent_results(task,results)
    with store.tx() as db:
        db.execute("UPDATE dot_tasks SET agent_results=? WHERE owner=? AND id=?",
                   ("{corrupt-json",owner,row["id"]))

    recovered=store.recover_after_restart()
    assert recovered["checkpoint_corrupt"]==1
    saved=next(item for item in store.list(owner) if item["id"]==row["id"])
    assert saved["status"]=="interrupted"
    assert saved["request_id"]==""
    assert saved["agent_state"]=="corrupt"
    assert saved["agent_work_plan"]=="[]" and saved["agent_results"]=="[]"
    assert any(item["decision"]=="checkpoint_corrupt" for item in store.admin_audit())


def test_corrupt_multi_agent_tool_intent_is_quarantined_and_never_replayed(tmp_path):
    owner="corrupt-agent-tool"
    store=DotStore(tmp_path)
    row=store.create(owner,DotGoal(goal="read repository",model="default",provider="github",
        multi_agent=True,idempotency_key=uuid.uuid4()),"binding")
    task=store.claim(owner,row["id"])
    assert store.start_agents(task)
    store.reserve_agent_tool(task,0,0,{"action":"tool","name":"github.get_repository",
        "arguments":{"repository":"owner/repo"}})
    with store.tx() as db:
        db.execute("UPDATE dot_agent_tool_steps SET plan=? WHERE owner=? AND task_id=?",
                   ("not-json",owner,row["id"]))

    recovered=store.recover_after_restart()
    assert recovered["checkpoint_corrupt"]==1
    saved=next(item for item in store.list(owner) if item["id"]==row["id"])
    assert saved["status"]=="interrupted" and saved["request_id"]==""
    with store.tx() as db:
        step=db.execute("SELECT status,evidence FROM dot_agent_tool_steps WHERE owner=? AND task_id=?",
                        (owner,row["id"])).fetchone()
    assert tuple(step)==("uncertain","")
    assert store.admin_audit()[0]["decision"]=="checkpoint_corrupt"


def test_multi_agent_restart_pressure_isolated_across_many_owners(tmp_path):
    from app.dot_v1 import DotGoal,DotStore
    store=DotStore(tmp_path)
    tasks={}
    owner_count=24
    for index in range(owner_count):
        owner=f"pressure-owner-{index:02d}"
        row=store.create(owner,DotGoal(goal=f"parallel long-running task {index}",model="default",
            provider="github,gmail,slack",multi_agent=True,idempotency_key=uuid.uuid4()),"binding")
        task=store.claim(owner,row["id"])
        assert store.start_agents(task)
        for agent in range(3):
            store.save_partial_agent_result(task,agent,{
                "role":f"agent-{agent}","content":f"{owner}: durable result {agent}",
            })
        tasks[owner]=row["id"]

    recovered=store.recover_after_restart()
    assert recovered["multi_agent_resumed"]==owner_count
    assert store.recover_after_restart()["multi_agent_resumed"]==0, "recovery must be idempotent until a task is claimed"
    owners=list(tasks)
    final_leases={}
    for owner,task_id in tasks.items():
        for cycle in range(3):
            # Automatic resumes use the single scheduled executor slot even
            # though the original foreground tasks were active concurrently.
            task=store.claim(owner,task_id,scheduled=True)
            assert task["agent_recoveries"]==cycle+1
            final_leases[owner]=task
            assert store.start_agents(task)
            for agent in range(3):
                partial=store.partial_agent_result(task,agent)
                assert partial["content"]==f"{owner}: durable result {agent}"
            if owner==owners[0] and cycle==0:
                with pytest.raises(ValueError,match="Dot executor capacity reached"):
                    store.claim(owners[1],tasks[owners[1]],scheduled=True)
            recovered=store.recover_after_restart()
            assert recovered["multi_agent_resumed"]==int(cycle<2)
            assert recovered["multi_agent_interrupted"]==int(cycle==2)
            assert recovered["checkpoint_corrupt"]==0
            assert store.recover_after_restart()["multi_agent_resumed"]==0

    for owner,task_id in tasks.items():
        saved=next(item for item in store.list(owner) if item["id"]==task_id)
        assert saved["status"]=="interrupted"
        assert saved["agent_recoveries"]==3
        assert saved["request_id"]==""
        assert store.partial_agent_result(final_leases[owner],0) is None


def test_corrupt_multi_agent_dependency_and_duplicate_result_checkpoints_are_quarantined(tmp_path):
    from app.dot_v1 import DotGoal,DotStore
    store=DotStore(tmp_path)

    dependency_owner="corrupt-agent-dependency"
    dependency=store.create(dependency_owner,DotGoal(goal="validate agent dependencies",model="default",
        provider="github",multi_agent=True,dynamic_agents=True,idempotency_key=uuid.uuid4()),"binding")
    dependency_task=store.claim(dependency_owner,dependency["id"])
    assert store.start_agents(dependency_task)
    assert store.begin_agent_allocation(dependency_task)
    store.save_agent_allocation(dependency_task,None,fallback=True)
    with store.tx() as db:
        row=db.execute("SELECT agent_work_plan FROM dot_tasks WHERE owner=? AND id=?",
            (dependency_owner,dependency["id"])).fetchone()
        plan=json.loads(row["agent_work_plan"])
        plan[2]["depends_on"]=[0]
        db.execute("UPDATE dot_tasks SET agent_work_plan=? WHERE owner=? AND id=?",
            (json.dumps(plan),dependency_owner,dependency["id"]))
        db.execute("""INSERT INTO dot_agent_partial_results(owner,task_id,agent,role,content,lease_id,updated)
            VALUES(?,?,?,?,?,?,?)""",(dependency_owner,dependency["id"],2,"dependent","orphaned dependency",
            dependency_task["request_id"],time.time()))

    duplicate_owner="corrupt-agent-duplicate-role"
    duplicate=store.create(duplicate_owner,DotGoal(goal="validate result roles",model="default",
        provider="github",multi_agent=True,dynamic_agents=True,idempotency_key=uuid.uuid4()),"binding")
    duplicate_task=store.claim(duplicate_owner,duplicate["id"])
    assert store.start_agents(duplicate_task)
    assert store.begin_agent_allocation(duplicate_task)
    store.save_agent_allocation(duplicate_task,None,fallback=True)
    store.save_agent_results(duplicate_task,[
        {"role":"same-role","content":"finding one"},
        {"role":"same-role","content":"finding two"},
    ])

    recovered=store.recover_after_restart()
    assert recovered["checkpoint_corrupt"]==2
    for owner,task_id in ((dependency_owner,dependency["id"]),(duplicate_owner,duplicate["id"])):
        saved=next(item for item in store.list(owner) if item["id"]==task_id)
        assert saved["status"]=="interrupted"
        assert saved["request_id"]==""
        assert saved["agent_state"]=="corrupt"
    decisions=[item["decision"] for item in store.admin_audit()]
    assert decisions.count("checkpoint_corrupt")==2


def test_admin_device_revocation_clears_evidence_and_cancels_tasks(tmp_path,monkeypatch):
    from app.dot_v1 import DotDeviceJobRequest,DotDeviceJobResult
    monkeypatch.setenv("CHAT2API_DOT_LOCAL_DEVICE_ENABLED","1")
    store=DotStore(tmp_path)
    owner="admin-revoke-owner"
    device=store.pair_local_device(store.create_device_pairing(owner)["code"],"Workstation",protocol=2)
    row=store.create(owner,DotGoal(goal="local device task",model="default",
        idempotency_key=uuid.uuid4(),local_device_id=device["id"]))
    job=store.create_device_job(owner,device["id"],DotDeviceJobRequest(
        action="read_text",idempotency_key=uuid.uuid4()))
    claim=store.claim_device_job(owner,device["id"],device["token"])
    store.complete_device_job(owner,device["id"],device["token"],job,
        DotDeviceJobResult(claim=claim["claim"],status="completed",data="sensitive device evidence"))
    with store.tx() as db:
        assert db.execute("SELECT result_encrypted FROM dot_device_jobs WHERE owner=? AND id=?",
                          (owner,job)).fetchone()[0]==1
    listed=store.admin_devices()
    assert len(listed)==1 and listed[0]["id"]==device["id"]
    assert "token" not in listed[0] and listed[0]["owner_hash"]==store._owner_hash(owner)

    result=store.admin_revoke_local_device(store._owner_hash(owner),device["id"],"device reported compromised")
    assert result["revoked"] is True and result["owner"]==owner
    assert next(item for item in store.list(owner) if item["id"]==row["id"])["status"]=="cancelled"
    with store.tx() as db:
        saved=db.execute("SELECT status,result,result_encrypted,claim_hash FROM dot_device_jobs WHERE owner=? AND id=?",
                         (owner,job)).fetchone()
    assert tuple(saved)==("cancelled","",0,"")
    assert store.admin_devices()==[]
    audit=next(item for item in store.admin_audit() if item["decision"]=="device_revoked")
    assert audit["reviewer"]=="master-admin"
    assert audit["reason"]=="device reported compromised"
    assert audit["entity_type"]=="device" and audit["entity_id"]==device["id"]


def test_dot_admin_device_revoke_api_is_authenticated_same_origin_and_redacted(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.dot_admin_v1 import install_dot_admin_v1
    monkeypatch.setenv("CHAT2API_DOT_LOCAL_DEVICE_ENABLED","1")
    owner="admin-api-revoke-owner"
    store=DotStore(tmp_path)
    device=store.pair_local_device(store.create_device_pairing(owner)["code"],"Office PC",protocol=2)
    app=FastAPI()
    app.state.settings=SimpleNamespace(api_key="master-secret")
    app.state.dot_store=store
    install_dot_admin_v1(app)
    client=TestClient(app)
    assert client.get("/api/admin/dot/devices").status_code==401
    headers={"Authorization":"Bearer master-secret"}
    listed=client.get("/api/admin/dot/devices",headers=headers)
    assert listed.status_code==200 and len(listed.json()["data"])==1
    assert "token" not in listed.json()["data"][0]
    body={"owner_hash":store._owner_hash(owner),"reason":"security review"}
    assert client.post("/api/admin/dot/devices/"+device["id"]+"/revoke",headers=headers,json=body).status_code==403
    write_headers={**headers,"Origin":"http://testserver"}
    response=client.post("/api/admin/dot/devices/"+device["id"]+"/revoke",headers=write_headers,json=body)
    assert response.status_code==200
    payload=response.json()
    assert payload=={"owner_hash":body["owner_hash"],"id":device["id"],"revoked":True}
    assert "owner" not in payload and "token" not in payload
    assert client.get("/api/admin/dot/devices",headers=headers).json()["data"]==[]
    audit=client.get("/api/admin/dot/audit",headers=headers).json()["data"]
    assert any(item["decision"]=="device_revoked" and item["reason"]=="security review"
               and item["reviewer"]=="master-admin" for item in audit)
    assert "已授权本地设备" in client.get("/admin/dot").text



def test_dot_workspace_file_routes_are_owner_scoped_and_stream_verified_bytes(tmp_path,monkeypatch):
    import base64
    from types import SimpleNamespace
    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient
    import app.dot_v1 as module

    async def identity(request):
        owner=request.headers.get("x-test-owner")
        if not owner:
            raise HTTPException(401)
        return {"user_id":owner,"is_guest":False},SimpleNamespace(key_id=owner)

    async def background_identity(app,owner):
        return {"user_id":owner},SimpleNamespace(key_id=owner)

    calls=[]
    async def compute(user,provider,tool,arguments,**kwargs):
        calls.append((user["user_id"],provider,tool,arguments,kwargs))
        if tool=="list_workspace":
            return {"ok":True,"data":[{"configured":True,"files":[
                {"path":"notes.txt","type":"file","size":5,"executable":False}]}]}
        if tool=="download_workspace_file":
            return {"ok":True,"data":[{"name":"notes.txt","size":5,
                "data":base64.b64encode(b"hello").decode()}]}
        raise AssertionError(tool)

    monkeypatch.setattr(module,"resolve_web_chat_principal",identity)
    monkeypatch.setattr(module,"resolve_dot_task_principal",background_identity)
    monkeypatch.setattr(module,"execute_compute",compute)
    app=FastAPI()
    app.state.settings=SimpleNamespace(data_dir=tmp_path)
    module.install_dot_v1(app)
    store=app.state.dot_store
    desktop=store.create("a",DotGoal(goal="桌面文件",model="default",
        idempotency_key=uuid.uuid4(),provider="desktop_session"))
    other=store.create("a",DotGoal(goal="普通任务",model="default",idempotency_key=uuid.uuid4()))
    client=TestClient(app)
    base="/api/user/chat/dot/tasks/"
    a={"x-test-owner":"a"}
    b={"x-test-owner":"b"}

    listing=client.get(base+desktop["id"]+"/files",headers=a)
    assert listing.status_code==200
    assert listing.json()=={"configured":True,"data":[
        {"path":"notes.txt","type":"file","size":5,"executable":False}]}
    assert client.get(base+desktop["id"]+"/files",headers=b).status_code==404
    assert client.get(base+other["id"]+"/files",headers=a).status_code==404
    assert client.get(base+desktop["id"]+"/files/download",params={"path":"../notes.txt"},
                      headers=a).status_code==404

    downloaded=client.get(base+desktop["id"]+"/files/download",params={"path":"notes.txt"},headers=a)
    assert downloaded.status_code==200
    assert downloaded.content==b"hello"
    assert downloaded.headers["content-type"]=="application/octet-stream"
    assert "attachment" in downloaded.headers["content-disposition"]
    assert [call[2] for call in calls]==["list_workspace","download_workspace_file"]
    assert all(call[0]=="a" and call[1]=="desktop_session" for call in calls)
