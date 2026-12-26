from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient
from app.config import Settings
from app.main import create_app
from app.worker_text_model_management_v146_patch import install_worker_text_model_management_v146_patch

MARKDOWN = '# Example\n\n```python\nprint(1)\n```\n\nFinished.'


def test_authenticated_worker_stale_diagnostics_cannot_regress_server_receipt(tmp_path):
    app = install_worker_text_model_management_v146_patch(create_app(Settings(
        CHAT2API_API_KEY="static-test-admin", CHAT2API_PAIRING_CODE="static-test-pair",
        CHAT2API_DATA_DIR=tmp_path, CHAT2API_REQUEST_TIMEOUT_SECONDS=10,
    )))
    _exercise(app)


def _exercise(app, composed=False):
    master = {"Authorization": "Bearer static-test-admin"}
    origin={"Origin":"https://testserver"}
    with TestClient(app,base_url="https://testserver",headers=origin) as client:
        if composed:
            login=client.post("/api/admin/auth/login",json={"username":"static-admin","password":"static-admin-fixture-password"})
            assert login.status_code==200,login.text
        def pair(name):
            pairing="static-test-pair"
            if composed:
                code=client.post("/api/admin/pairing-codes",headers=master,json={"name":name})
                assert code.status_code==200,code.text
                pairing=code.json()["code"]
            response = client.post("/api/extensions/register", headers={"X-Pairing-Code":pairing},
                json={"name":name,"version":"0.22.425","device_id":name,
                      "metadata":{"platform_os":"win","chatgpt_login_state":"ready","chatgpt_login_composer_ready":True,
                                  "model_validation_state":"discovered",
                                  "model_observed_choices":[{"id":"gpt-6-sol","selectable":True}]}})
            assert response.status_code == 200, response.text
            return response.json()["client_id"],response.json()["token"]
        a, token_a = pair("static-a")
        b, token_b = pair("static-b")
        assert client.patch("/api/admin/text-model-minimum",headers=master,json={"model_id":"gpt-6-sol"}).status_code == 200
        if composed:
            registered=client.post("/api/user/register",headers=origin,json={"email":"static-owner@example.test","password":"static-user-fixture-password"})
            assert registered.status_code==200,registered.text
            owned_key=client.post("/api/user/keys",headers=origin,json={"name":"static-owner"})
            assert owned_key.status_code==200,owned_key.text
            owner=owned_key.json()
        else:
            owner = client.post("/api/admin/keys",headers=master,json={"name":"static-owner"}).json()
        other = client.post("/api/admin/keys",headers=master,json={"name":"static-other"}).json()
        owner_headers={"Authorization":"Bearer "+owner["token"]}
        other_headers={"Authorization":"Bearer "+other["token"]}
        def call():
            return client.post("/v1/chat/completions",headers=owner_headers,
                json={"model":"gpt-6-sol" if composed else "chatgpt-web","client_id":a,"messages":[{"role":"user","content":"synthetic one-line Python"}]})
        with client.websocket_connect(f"/ws/extensions/{a}?token={token_a}") as ws, \
             client.websocket_connect(f"/ws/extensions/{b}?token={token_b}") as foreign, \
             ThreadPoolExecutor(max_workers=1) as pool:
            assert ws.receive_json()["type"]=="server.hello"
            assert foreign.receive_json()["type"]=="server.hello"
            def roundtrip(valid):
                future=pool.submit(call)
                import time
                time.sleep(0.05)
                if future.done():
                    premature=future.result()
                    raise AssertionError(("request rejected before Worker dispatch",premature.status_code,premature.text))
                request=ws.receive_json()
                assert request["type"]=="chat.request"
                rid=request["request_id"]
                snapshot={"version":1,"revision":1,"root":{"tag":"div","children":[
                    {"tag":"h1","text":"Example"},{"tag":"pre","children":[{"tag":"code","text":"print(1)"}]},
                    {"tag":"p","text":"Finished."}
                ]}}
                msg={"type":"chat.native.snapshot","request_id":rid,"snapshot":snapshot}
                foreign.send_json(msg)
                ack=foreign.receive_json()
                assert ack["type"]=="chat.native.ack" and not ack["ok"]
                ws.send_json(msg)
                ack=ws.receive_json()
                assert ack["type"]=="chat.native.ack" and ack["ok"] and ack["committed"] and ack["revision"]==1
                snapshot["revision"]=2
                ws.send_json(msg)
                ack=ws.receive_json()
                assert ack["ok"] and ack["committed"] and ack["revision"]==2
                # A delayed Worker progress snapshot is not the server's receipt.
                # It must not invalidate the revision already committed above.
                stale_fields={
                    "native_snapshot_received_revision":1,
                    "native_snapshot_server_committed":False,
                    "native_snapshot_persisted":False,
                    "native_snapshot_terminal_complete":False,
                }
                for event_type in ("chat.started","chat.diagnostics"):
                    ws.send_json({"type":event_type,"request_id":rid,"diagnostics":{
                        **stale_fields,"native_code_editor_state_candidates":1,
                        "native_code_editor_state_resolved":1,"native_canonical_code_integrated":1,
                    }})
                # A stale snapshot ACK is a socket-order barrier. It cannot
                # replace the latest server receipt; it synchronizes the progress events.
                snapshot["revision"]=1
                ws.send_json(msg)
                stale=ws.receive_json()
                assert not stale["committed"]
                state=client.portal.call(lambda: dict(app.state.broker.requests[rid].diagnostics))
                diag={
                    **stale_fields,"native_capture_revision":2,
                    "native_final_capture_committed":True,"native_chunk_complete":True,
                    "native_reply_scope_verified":True,"native_code_editor_state_candidates":1,
                    "native_code_editor_state_resolved":1 if valid else 0,
                    "native_canonical_code_integrated":1 if valid else 0,
                }
                ws.send_json({"type":"chat.completed","request_id":rid,"text":MARKDOWN,"diagnostics":diag})
                result=future.result(timeout=15)
                assert result.status_code==200,result.text
                assert result.json()["choices"][0]["message"]["content"]==MARKDOWN
                assert state.get("native_snapshot_received_revision")==2
                assert state.get("native_snapshot_server_committed") is True
                assert "native_snapshot_persisted" not in state
                assert "native_snapshot_terminal_complete" not in state
                assert state["native_code_editor_state_resolved"]==1
                archive=app.state.telemetry.get_archived(rid)["diagnostics"]
                assert archive["native_snapshot_received_revision"]==2
                assert archive["native_snapshot_server_committed"] is True
                assert archive["native_snapshot_persisted"] is True
                owned=client.get("/v1/native-content/"+rid,headers=owner_headers)
                assert owned.status_code==(200 if valid else 404),owned.text
                assert client.get("/v1/native-content/"+rid,headers=other_headers).status_code==404
                admin=client.get("/api/admin/requests/"+rid+"/native-content",headers=master)
                assert admin.status_code==200,admin.text
                assert admin.json()["snapshot_finality"]==("verified-final" if valid else "rejected-final")
                return rid
            roundtrip(True)
            roundtrip(False)



def test_composed_entry_preserves_server_receipt_and_editor_finality(tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path
    root=Path(__file__).resolve().parents[1]
    env=dict(os.environ,CHAT2API_DATA_DIR=str(tmp_path/"entry"),CHAT2API_API_KEY="static-test-admin",
             CHAT2API_PAIRING_CODE="static-test-pair",CHAT2API_ADMIN_USERNAME="static-admin",
             CHAT2API_ADMIN_PASSWORD="static-admin-fixture-password",CHAT2API_REQUEST_TIMEOUT_SECONDS="10",
             PYTHONPATH=str(root/"tests")+os.pathsep+str(root))
    for key in ("WEB_CONCURRENCY","UVICORN_WORKERS","GUNICORN_WORKERS"):
        env.pop(key,None)
    result=subprocess.run([sys.executable,"-c","from app.entry import app; from test_native_server_receipt_diagnostics import _exercise; _exercise(app, True); print('composed server receipt and editor finality verified')"],
        cwd=root,env=env,capture_output=True,text=True,timeout=70)
    assert result.returncode==0,result.stdout+result.stderr
    assert "composed server receipt and editor finality verified" in result.stdout
