"""An open recovery SSE stream must not confuse display-cache eviction with a lost terminal."""
import os
import subprocess
import sys
from pathlib import Path


def test_composed_web_chat_reconnect_after_terminal_archive_eviction(tmp_path):
    script = r"""
import asyncio
import json
import threading
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from app.entry import app
from fastapi.testclient import TestClient
from app.user_commerce import USER_SESSION_COOKIE

shared,_=asyncio.run(app.state.api_keys.create("replay-eviction-shared"))
app.state.control_plane.update_client({"web_chat_enabled":True,"api_key_id":shared["key_id"]})
app.state.worker_text_model_management_v146_snapshot=lambda:{
    "data":[{"id":"gpt-5.6-sol","enabled":True,"custom":False}],
    "disabled":[],"default_model":"gpt-5.6-sol",
}
telemetry=app.state.telemetry
journal=app.state.web_chat_event_journal
rid="req_replay_evicted_terminal_1210"
partial="Synthetic owned long prefix 中文🙂\n"*2400
final=partial+"Verified final tail."
owner=[]
dispatches=[]
async def dispatch(client_id, **kwargs):
    state=app.state.broker.requests[rid]
    assert state.mode1_owner_key_id==owner[0]
    dispatches.append(client_id)
    for offset in range(0,len(partial),12000):
        delta={"type":"chat.delta","request_id":rid,"delta":partial[offset:offset+12000],
               "worker_event_id":f"{rid}:delta:{offset}"}
        event_id=await journal.append_worker_event(rid,owner[0],delta)
        assert event_id
        assert await app.state.broker.publish(rid,{**delta,"event_id":event_id})
app.state.chat_request_service.dispatch=dispatch

with TestClient(app,base_url="http://testserver") as client:
    app.state.registry.online_client_ids=lambda:["idle-worker"]
    app.state.registry.chatgpt_routing_ready=lambda client_id:True
    app.state.registry.rate_limit_remaining_seconds=lambda client_id:0.
    for email in ("eviction-alice@example.test","eviction-bob@example.test"):
        registered=client.post("/api/user/register",json={"email":email,"password":"synthetic-password-123"})
        assert registered.status_code==200,registered.text
        session=client.get("/api/user/chat/session")
        assert session.status_code==200,session.text
        owner.append(session.json()["key_id"])
        cookie=client.cookies.get(USER_SESSION_COOKIE)
        if len(owner)==1:
            alice_cookie=cookie
            client.cookies.clear()
        else:
            bob_cookie=cookie
    assert owner[0]!=owner[1]
    alice_headers={"Cookie":f"{USER_SESSION_COOKIE}={alice_cookie}"}
    bob_headers={"Cookie":f"{USER_SESSION_COOKIE}={bob_cookie}"}
    path=f"/api/user/chat/requests/{rid}"
    # The actual ASGI HTTP body producer observes a disconnect as soon as the
    # initial role frame is delivered. The synthetic Worker remains alive.
    async def disconnect_post():
        body=json.dumps({"model":"default","messages":[{"role":"user","content":"synthetic long reply"}],"stream":True}).encode()
        scope={"type":"http","asgi":{"version":"3.0","spec_version":"2.3"},"http_version":"1.1",
               "method":"POST","scheme":"http","path":"/api/user/chat/completions",
               "raw_path":b"/api/user/chat/completions","query_string":b"","root_path":"",
               "server":("testserver",80),"client":("127.0.0.1",12345),
               "headers":[(b"host",b"testserver"),(b"origin",b"http://testserver"),(b"sec-fetch-site",b"same-origin"),
                          (b"content-type",b"application/json"),(b"cookie",alice_headers["Cookie"].encode()),
                          (b"x-chat2api-request-id",rid.encode()),(b"x-chat2api-user-key-id",owner[0].encode())]}
        seen=[]
        first=True
        disconnected=asyncio.Event()
        async def receive():
            nonlocal first
            if first:
                first=False
                return {"type":"http.request","body":body,"more_body":False}
            await disconnected.wait()
            return {"type":"http.disconnect"}
        async def send(message):
            seen.append(message)
            if message["type"]=="http.response.body" and message.get("body"):
                disconnected.set()
        await asyncio.wait_for(app(scope,receive,send),10)
        assert any(m.get("status")==200 for m in seen),seen[:2]
        assert not any(b"[DONE]" in m.get("body",b"") for m in seen)
    client.portal.call(disconnect_post)
    assert dispatches==["idle-worker"]
    assert app.state.broker.requests.get(rid) is not None
    assert telemetry.get_archived(rid)["status"]=="running"
    assert client.portal.call(journal.snapshot,rid,owner[0])["worker_partial_text"]==partial
    assert client.get(path+"/recovery",headers=bob_headers).status_code==404
    assert client.get(path+"/events",headers=bob_headers).status_code==404
    # Pause exactly after the first replay page was read. Complete and evict
    # the authoritative row while that page is in flight, never redispatch.
    page_read=threading.Event()
    resume=threading.Event()
    original=journal.events_after
    async def gated_read(request_id,owner_key_id,*args,**kwargs):
        page=await original(request_id,owner_key_id,*args,**kwargs)
        if request_id==rid and not page_read.is_set():
            assert owner_key_id==owner[0]
            page_read.set()
            assert await asyncio.to_thread(resume.wait,15)
        return page
    journal.events_after=gated_read
    async def finish_and_evict():
        terminal={"type":"chat.completed","request_id":rid,"text":final,
                  "worker_event_id":rid+":terminal"}
        assert await journal.append_worker_event(rid,owner[0],terminal)
        assert await app.state.broker.publish(rid,terminal)
        for _ in range(200):
            row=telemetry.get_archived(rid)
            if row["status"]=="completed" and app.state.broker.requests.get(rid) is None:
                break
            await asyncio.sleep(.025)
        else:
            raise AssertionError(("terminal not durably settled",row["status"]))
        assert row["response_text"]==final
        assert (await journal.snapshot(rid,owner[0]))["terminal_status"]=="completed"
        telemetry.items=deque(telemetry.items,maxlen=1)
        await telemetry.upsert({"request_id":"req_other_user_concurrent_1210","api_key_id":owner[1],
                                "status":"completed","response_text":"Private synthetic other content",
                                "response_text_available":True,"web_chat_mode":True})
        assert telemetry.get(rid) is None
        assert telemetry.get_archived(rid)["status"]=="completed"
    with ThreadPoolExecutor(max_workers=1) as pool:
        replay=pool.submit(client.get,path+"/events",headers=alice_headers)
        try:
            assert page_read.wait(10)
            client.portal.call(finish_and_evict)
        finally:
            resume.set()
        result=replay.result(timeout=15)
    assert result.status_code==200,result.text[:200]
    frames=[json.loads(line[6:]) for line in result.text.splitlines() if line.startswith("data: {")]
    assert "event: recovery.stalled" not in result.text
    assert "event: recovery.terminal" in result.text
    assert any(frame.get("status")=="completed" and frame.get("response_text")==final for frame in frames)
    assert "Private synthetic other content" not in result.text
    recovered=client.get(path+"/recovery",headers=alice_headers).json()
    assert recovered["status"]=="completed" and recovered["response_text"]==final
    assert telemetry.get_archived(rid)["response_text"]==final
    assert client.get(path+"/recovery",headers=bob_headers).status_code==404
    assert client.get("/api/user/chat/requests/req_other_user_concurrent_1210/recovery",headers=alice_headers).status_code==404
    assert dispatches==["idle-worker"]
print("composed disconnected long recovery eviction passed")
"""
    env=dict(os.environ,CHAT2API_DATA_DIR=str(tmp_path/"entry"))
    for key in ("WEB_CONCURRENCY","UVICORN_WORKERS","GUNICORN_WORKERS"):
        env.pop(key,None)
    result=subprocess.run([sys.executable,"-c",script],cwd=Path(__file__).resolve().parents[1],
                          env=env,capture_output=True,text=True,timeout=65)
    assert result.returncode==0,result.stdout+result.stderr
    assert "composed disconnected long recovery eviction passed" in result.stdout


def test_reconciliation_does_not_claim_stalled_when_terminal_wins_guarded_write(tmp_path):
    from test_web_chat_request_recovery_v1 import make_app, register
    from fastapi.testclient import TestClient

    app = make_app(tmp_path)
    telemetry = app.state.telemetry
    journal = app.state.web_chat_event_journal
    rid = "req_replay_terminal_during_stall"
    owner = "key_replay_guard"
    final = "Synthetic complete response." * 2500

    with TestClient(app) as client:
        uid = register(client, "replay-guard@example.test")
        app.state.user_accounts.attach_key(uid, owner)

        async def seed():
            await telemetry.upsert({
                "request_id": rid, "api_key_id": owner, "status": "running",
                "web_chat_mode": True, "response_text": "",
                "response_text_available": False,
            })
            await journal.append_worker_event(rid, owner, {"type": "chat.delta", "delta": "Synthetic "})
        client.portal.call(seed)

        original = journal.append_terminal
        intervened = []
        async def finish_before_stall(request_id, key_id, status, message=""):
            if request_id == rid and status == "stalled":
                intervened.append(True)
                # The genuine completion is durable before the competing
                # reconciliation writes. Its journal terminal wins too.
                await journal.append_delivery(rid, owner, final)
                await journal.append_delivery_terminal(rid, owner, len(final))
                await telemetry.upsert({
                    "request_id": rid, "api_key_id": owner, "status": "completed",
                    "response_text": final, "response_text_available": True,
                })
            return await original(request_id, key_id, status, message)
        journal.append_terminal = finish_before_stall

        response = client.get(f"/api/user/chat/requests/{rid}/events")
        assert response.status_code == 200
        assert intervened == [True]
        assert "event: recovery.stalled" not in response.text
        assert "event: recovery.pending" in response.text
        result = client.get(f"/api/user/chat/requests/{rid}/recovery").json()
        assert result["status"] == "completed" and result["response_text"] == final
        assert telemetry.get_archived(rid)["response_text"] == final
        assert client.portal.call(journal.snapshot, rid, owner)["terminal_status"] == "completed"
