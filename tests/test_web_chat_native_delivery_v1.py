from __future__ import annotations

import asyncio
import shutil
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.control_plane_v1_patch import install_control_plane_v1
from app.main import create_app
from app.web_chat_integration_v1 import _web_chat_native_snapshot_same_origin
from app.user_commerce import USER_SESSION_COOKIE
from app.user_console_v104_patch import install_user_console_v104_patch
from app.web_chat_integration_v1 import install_web_chat_features_v1



def test_web_chat_native_snapshot_rewrites_only_owned_media_routes_to_same_origin() -> None:
    snapshot = {
        "assets": [
            "https://api.example.test/api/media/med_123456/token_123456789012",
            "/api/media/med_abcdef/token_abcdefgh",
            "https://evil.example.test/private/image.png",
            "https://api.example.test/api/media/med_123456/token_123456789012?download=1",
        ],
        "files": [
            {"filename": "game.mp4", "status": "ready",
             "url": "https://api.example.test/api/generated-files/file_123456/token_123456789012"},
            {"filename": "pending.bin", "status": "processing",
             "url": "https://api.example.test/api/generated-files/pending/pgen_0123456789abcdef0123456789abcdef/token_123456789012"},
            {"filename": "external.bin", "status": "ready",
             "url": "https://evil.example.test/download"},
        ],
    }
    result = _web_chat_native_snapshot_same_origin(snapshot)
    assert result is not snapshot
    assert result["assets"] == [
        "/api/media/med_123456/token_123456789012",
        "/api/media/med_abcdef/token_abcdefgh",
        "https://evil.example.test/private/image.png",
        "https://api.example.test/api/media/med_123456/token_123456789012?download=1",
    ]
    assert result["files"][0]["url"] == "/api/generated-files/file_123456/token_123456789012"
    assert result["files"][1]["url"] == "/api/generated-files/pending/pgen_0123456789abcdef0123456789abcdef/token_123456789012"
    assert result["files"][2]["url"] == "https://evil.example.test/download"
    assert snapshot["assets"][0].startswith("https://api.example.test/")


def _install_shared_web_chat(app):
    install_control_plane_v1(app)
    shared_key, _shared_token = asyncio.run(app.state.api_keys.create("Web Chat native delivery test shared"))
    app.state.control_plane.update_client({"api_key_id": shared_key["key_id"]})
    install_user_console_v104_patch(app)
    install_web_chat_features_v1(app)
    return shared_key


def test_native_renderer_rejects_active_nodes_and_untrusted_urls() -> None:
    node = shutil.which("node")
    if node is None:
        return
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [node, "--test", "tests/web_chat_native_renderer_v1.mjs"],
        cwd=root, check=False, capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "native-renderer-validation-passed" in result.stdout



def test_native_interaction_worker_dispatch_uses_original_tab():
    node = shutil.which("node")
    if node is None:
        return
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [node, "tests/native_interaction_dispatch_v1.mjs"],
        cwd=root, check=False, capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "native-interaction-original-worker-tab-dispatch-passed" in result.stdout


def test_user_native_content_adapter_enforces_key_owner_and_preserves_validated_svg(tmp_path: Path) -> None:
    settings = Settings(
        CHAT2API_API_KEY="web-chat-native-test-master-key",
        CHAT2API_DATA_DIR=str(tmp_path),
    )
    app = create_app(settings)
    native_snapshot = {
        "version": 1,
        "revision": 4,
        "root": {
            "tag": "svg",
            "attrs": {"viewBox": "0 0 10 10", "width": "10", "height": "10"},
            "children": [{"tag": "path", "attrs": {"d": "M0 0 L10 10", "stroke": "#123456"}}],
        },
        "assets": [],
        "files": [],
        "finality": "verified-final",
    }

    async def snapshot_loader(request_id, owner, *, watch_pending_archive=False, preserve_native_tree=False):
        if request_id != "req_nativeproof1234" or not owner:
            return None
        result = {**native_snapshot}
        if watch_pending_archive:
            result["_pending_archive_pollable"] = False
        return result

    app.state.native_response_snapshot = snapshot_loader
    shared_key = _install_shared_web_chat(app)

    with TestClient(app) as client:
        first = client.post(
            "/api/user/register",
            headers={"Origin": "http://testserver"},
            json={"email": "native-owner@example.test", "password": "native-owner-password"},
        )
        assert first.status_code == 200, first.text
        owner_cookie = client.cookies.get(USER_SESSION_COOKIE)
        owner_session = client.get("/api/user/chat/session")
        assert owner_session.status_code == 200, owner_session.text
        owner_key_id = owner_session.json()["key_id"]

        client.cookies.clear()
        second = client.post(
            "/api/user/register",
            headers={"Origin": "http://testserver"},
            json={"email": "native-other@example.test", "password": "native-other-password"},
        )
        assert second.status_code == 200, second.text
        other_cookie = client.cookies.get(USER_SESSION_COOKIE)

        asyncio.run(app.state.telemetry.upsert({
            "request_id": "req_nativeproof1234",
            "api_key_id": owner_key_id,
            "shared_api_key_id": shared_key["key_id"],
            "web_chat_mode": True,
            "status": "completed",
            "response_media": [],
            "response_generated_files": [],
        }))

        # Evict the original request from the live cache; its private
        # archive must still authorize the owner and deny other accounts.
        app.state.telemetry.items.clear()
        client.cookies.clear()
        unauthenticated = client.get("/api/user/chat/requests/req_nativeproof1234/native-content")
        assert unauthenticated.status_code == 401
        assert unauthenticated.headers["cache-control"] == "private, no-store"

        client.cookies.set(USER_SESSION_COOKIE, other_cookie)
        hidden = client.get("/api/user/chat/requests/req_nativeproof1234/native-content")
        assert hidden.status_code == 404

        client.cookies.set(USER_SESSION_COOKIE, owner_cookie)
        response = client.get("/api/user/chat/requests/req_nativeproof1234/native-content")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["finality"] == "verified-final"
        assert body["root"]["tag"] == "svg"
        assert body["root"]["attrs"]["viewBox"] == "0 0 10 10"
        assert body["root"]["children"][0]["attrs"]["d"] == "M0 0 L10 10"
        assert response.headers["cache-control"] == "private, no-store"
        assert "cookie" in {value.strip().lower() for value in response.headers["vary"].split(",")}

        events = client.get("/api/user/chat/requests/req_nativeproof1234/native-content/events")
        assert events.status_code == 200, events.text
        assert "event: native.snapshot" in events.text
        assert '"finality":"verified-final"' in events.text
        assert "event: native.end" in events.text
        assert events.headers["cache-control"] == "private, no-store"
        assert "cookie" in {value.strip().lower() for value in events.headers["vary"].split(",")}

        # The owner may keep a preview already received on this exact stream,
        # but a terminal failure never permits a new rich snapshot download.
        partial_id = "req_nativeinterrupted1234"
        partial_row = {
            "request_id": partial_id, "api_key_id": owner_key_id,
            "shared_api_key_id": shared_key["key_id"], "web_chat_mode": True,
            "status": "running",
        }
        asyncio.run(app.state.telemetry.upsert(partial_row))

        async def failing_loader(request_id, owner, *, watch_pending_archive=False, preserve_native_tree=False):
            assert request_id == partial_id and owner == owner_key_id
            if not watch_pending_archive:
                return None
            await app.state.telemetry.upsert({**partial_row, "status": "error"})
            return {**native_snapshot, "finality": "live-provisional"}

        app.state.native_response_snapshot = failing_loader
        endpoint = f"/api/user/chat/requests/{partial_id}/native-content"
        client.cookies.set(USER_SESSION_COOKIE, other_cookie)
        foreign = client.get(endpoint + "/events")
        assert foreign.status_code == 404 and "interrupted_preview" not in foreign.text
        client.cookies.set(USER_SESSION_COOKIE, owner_cookie)
        interrupted = client.get(endpoint + "/events")
        assert interrupted.status_code == 200, interrupted.text
        assert '"finality":"live-provisional"' in interrupted.text
        assert 'event: native.end\ndata: {"interrupted_preview":true}' in interrupted.text
        assert client.get(endpoint).status_code == 404


def test_mode1_chat_ingress_uses_session_and_server_shared_key(tmp_path: Path) -> None:
    settings = Settings(
        CHAT2API_API_KEY="mode1-web-adapter-master-key",
        CHAT2API_DATA_DIR=str(tmp_path),
    )
    app = create_app(settings)
    shared_key = _install_shared_web_chat(app)
    calls = []

    async def shared_adapter(body, request, x_chat2api_client, request_id, principal):
        calls.append({
            "request_id": request_id,
            "api_key_id": principal.key_id,
            "auth_key_id": principal.auth_key_id,
            "principal_kind": principal.kind,
            "mode1": request.scope.get("chat2api_mode1_web_chat") is True,
            "model": body.model,
        })
        from fastapi.responses import JSONResponse
        return JSONResponse({"mode": "mode1", "request_id": request_id, "api_key_id": principal.key_id})

    app.state.chat_completions_adapter = shared_adapter
    with TestClient(app) as client:
        client.headers.update({"Origin": "http://testserver"})
        registered = client.post(
            "/api/user/register",
            headers={"Origin": "http://testserver"},
            json={"email": "mode1-owner@example.test", "password": "mode1-owner-password"},
        )
        assert registered.status_code == 200, registered.text
        owner_cookie = client.cookies.get(USER_SESSION_COOKIE)
        owner_session = client.get("/api/user/chat/session")
        assert owner_session.status_code == 200, owner_session.text
        identity_key_id = owner_session.json()["key_id"]

        client.cookies.clear()
        missing_session = client.post(
            "/api/user/chat/completions",
            headers={"Origin": "http://testserver", "Authorization": "Bearer ignored-without-session", "X-Chat2API-Request-ID": "req_mode1test0001"},
            json={"model": "gpt-5.6-sol", "messages": [{"role": "user", "content": "hello"}], "stream": True},
        )
        assert missing_session.status_code == 401

        client.cookies.set(USER_SESSION_COOKIE, owner_cookie)
        response = client.post(
            "/api/user/chat/completions",
            headers={"Origin": "http://testserver", "X-Chat2API-Request-ID": "req_mode1test0003"},
            json={"model": "gpt-5.6-sol", "messages": [{"role": "user", "content": "hello"}], "stream": True},
        )
        assert response.status_code == 200, response.text
        assert response.json() == {
            "mode": "mode1", "request_id": "req_mode1test0003", "api_key_id": identity_key_id,
        }
        assert response.headers["cache-control"] == "private, no-store"
        assert "cookie" in {value.strip().lower() for value in response.headers["vary"].split(",")}
        assert calls == [{
            "request_id": "req_mode1test0003",
            "api_key_id": identity_key_id,
            "auth_key_id": shared_key["key_id"],
            "principal_kind": "web_chat",
            "mode1": True,
            "model": "gpt-5.6-sol",
        }]

def test_owner_scoped_native_interaction_applies_to_original_worker_and_persists(tmp_path: Path) -> None:
    from types import SimpleNamespace
    import time

    settings = Settings(
        CHAT2API_API_KEY="web-chat-native-action-master-key",
        CHAT2API_DATA_DIR=str(tmp_path),
    )
    app = create_app(settings)

    # Exercise the real terminal finality authority, not a permissive loader.
    shared_key = _install_shared_web_chat(app)

    class AckSocket:
        def __init__(self):
            self.sent = []
            self.recapture = None
            self.media = []

        async def send_json(self, payload):
            self.sent.append(dict(payload))
            if payload.get("type") == "chat.native.interaction":
                import json
                from app.native_dynamic_media_v1 import INTERACTION_MEDIA_CHUNK
                scope={"type":"chat.native.interaction.ack","request_id":payload["request_id"],
                       "action_id":payload["action_id"],"revision":payload["revision"],
                       "interaction_id":payload["interaction_id"]}
                encoded=json.dumps(self.media,separators=(",",":"))
                transport={"media":self.media}
                if len(encoded)>768*1024:
                    parts=[encoded[i:i+INTERACTION_MEDIA_CHUNK] for i in range(0,len(encoded),INTERACTION_MEDIA_CHUNK)]
                    for index,part in enumerate(parts):
                        chunk={**scope,"media_chunk":{"index":index,"count":len(parts),"data":part}}
                        await app.state.native_interaction_ack_receiver(
                            "worker-native-action",object(),{**chunk,"media_chunk":{**chunk["media_chunk"],"data":"wrong"}})
                        await app.state.native_interaction_ack_receiver("worker-native-action",self,chunk)
                    transport={"media_chunk_count":len(parts)}
                await app.state.native_interaction_ack_receiver(
                    "worker-native-action",self,{**scope,"ok":True,
                    **({"recapture_status":"verified","snapshot":self.recapture,**transport}
                       if self.recapture is not None else {})})

    with TestClient(app) as client:
        registered = client.post(
            "/api/user/register",
            headers={"Origin": "http://testserver"},
            json={"email": "native-action-owner@example.test", "password": "native-action-owner-password"},
        )
        assert registered.status_code == 200, registered.text
        owner_cookie = client.cookies.get(USER_SESSION_COOKIE)
        session = client.get("/api/user/chat/session")
        assert session.status_code == 200, session.text
        owner_key = session.json()["key_id"]
        request_id = "req_native_action_12345"

        async def record():
            await app.state.telemetry.upsert({
                "request_id": request_id,
                "api_key_id": owner_key,
                "shared_api_key_id": shared_key["key_id"],
                "web_chat_mode": True,
                "client_id": "worker-native-action",
                "status": "completed",
                "diagnostics": {"native_snapshot_terminal_complete": True,
                                "native_capture_revision": 1, "native_snapshot_received_revision": 1,
                                "native_layout_summary": {"revision": 1, "images": 0, "archived_assets": 0}},
                "response_media": [],
                "response_generated_files": [],
            })
        asyncio.run(record())

        initial = {
            "version": 1,
            "revision": 1,
            "root": {"tag": "div", "children": [
                {"tag": "input", "interaction_id": "nc_1_1",
                 "control": {"kind": "checkbox", "label": "Enable", "disabled": False, "checked": False}},
                {"tag": "input", "interaction_id": "nc_1_2",
                 "control": {"kind": "range", "label": "Opacity", "disabled": False,
                             "min": 0, "max": 100, "step": 5, "value": 25}},
                {"tag": "div", "control": {"kind": "tablist", "group": "tg_1"},
                 "children": [
                     {"tag": "button", "interaction_id": "nc_1_3",
                      "control": {"kind": "tab", "label": "Overview", "disabled": False,
                                  "selected": True, "group": "tg_1"}},
                     {"tag": "button", "interaction_id": "nc_1_4",
                      "control": {"kind": "tab", "label": "Details", "disabled": False,
                                  "selected": False, "group": "tg_1"}},
                 ]},
                {"tag": "button", "interaction_id": "nc_1_5",
                 "control": {"kind": "toggle", "label": "Revenue series",
                             "disabled": False, "pressed": False}},
            ]},
        }
        assert app.state.native_content.publish(request_id, owner_key, initial)
        assert app.state.native_content.persist(request_id, owner_key)

        socket = AckSocket()
        registry = app.state.registry
        registry.clients["worker-native-action"] = SimpleNamespace(connection_enabled=True)
        registry.sockets["worker-native-action"] = socket
        registry.native_interaction_routes[request_id] = {
            "client_id": "worker-native-action",
            "websocket": socket,
            "expires_mono": time.monotonic() + 300,
        }

        headers = {"Origin": "http://testserver"}
        client.cookies.set(USER_SESSION_COOKIE, owner_cookie)
        no_origin = client.post(
            f"/api/user/chat/requests/{request_id}/native-content/interactions",
            json={"revision": 1, "interaction_id": "nc_1_1", "action": "set_checked", "value": True},
        )
        assert no_origin.status_code == 403

        response = client.post(
            f"/api/user/chat/requests/{request_id}/native-content/interactions",
            headers=headers,
            json={"revision": 1, "interaction_id": "nc_1_1", "action": "set_checked", "value": True},
        )
        assert response.status_code == 200, response.text
        assert response.json() == {"ok": True, "revision": 2, "persisted": True}
        assert socket.sent[-1]["type"] == "chat.native.interaction"
        assert socket.sent[-1]["request_id"] == request_id
        assert socket.sent[-1]["revision"] == 1
        updated = app.state.native_content.get(request_id, owner_key)
        assert updated["revision"] == 2
        assert updated["root"]["children"][0]["control"]["checked"] is True

        selected_tab = client.post(
            f"/api/user/chat/requests/{request_id}/native-content/interactions",
            headers=headers,
            json={"revision": 2, "interaction_id": "nc_1_4", "action": "set_selected", "value": True},
        )
        assert selected_tab.status_code == 200, selected_tab.text
        assert selected_tab.json() == {"ok": True, "revision": 3, "persisted": True}
        updated = app.state.native_content.get(request_id, owner_key)
        tabs = updated["root"]["children"][2]["children"]
        assert [tab["control"]["selected"] for tab in tabs] == [False, True]

        pressed_toggle = client.post(
            f"/api/user/chat/requests/{request_id}/native-content/interactions",
            headers=headers,
            json={"revision": 3, "interaction_id": "nc_1_5", "action": "set_pressed", "value": True},
        )
        assert pressed_toggle.status_code == 200, pressed_toggle.text
        assert pressed_toggle.json() == {"ok": True, "revision": 4, "persisted": True}
        updated = app.state.native_content.get(request_id, owner_key)
        assert updated["root"]["children"][3]["control"]["pressed"] is True

        stale = client.post(
            f"/api/user/chat/requests/{request_id}/native-content/interactions",
            headers=headers,
            json={"revision": 1, "interaction_id": "nc_1_2", "action": "set_value", "value": 50},
        )
        assert stale.status_code == 409
        invalid = client.post(
            f"/api/user/chat/requests/{request_id}/native-content/interactions",
            headers=headers,
            json={"revision": 4, "interaction_id": "nc_1_1", "action": "set_value", "value": 50},
        )
        assert invalid.status_code == 422
        assert len(socket.sent) == 3
        socket.recapture = {"version": 1, "revision": 5, "root": {"tag": "div", "children": [
            {"tag": "input", "interaction_id": "nc_5_1",
             "control": {"kind": "range", "label": "Opacity", "disabled": False,
                         "min": 0, "max": 100, "step": 5, "value": 50}},
            {"tag": "p", "text": "Updated dynamic content"},
            {"tag": "button", "interaction_id": "nc_5_3",
             "control": {"kind": "action", "label": "Next month", "disabled": False}},
            {"tag": "button", "interaction_id": "nc_5_4",
             "control": {"kind": "toggle", "label": "Show details", "disabled": False,
                         "pressed": False, "role": "checkbox"}},
        ]}}
        recaptured = client.post(
            f"/api/user/chat/requests/{request_id}/native-content/interactions",
            headers=headers,
            json={"revision": 4, "interaction_id": "nc_1_2", "action": "set_value", "value": 50},
        )
        assert recaptured.status_code == 200, recaptured.text
        assert recaptured.json() == {"ok": True, "revision": 5, "persisted": True, "recaptured": True}
        latest = client.get(f"/api/user/chat/requests/{request_id}/native-content")
        assert latest.status_code == 200, latest.text
        assert latest.json()["root"]["children"][1]["text"] == "Updated dynamic content"
        assert latest.json()["finality"] == "verified-final"
        proof = app.state.telemetry.get(request_id)["native_interaction_proof"]
        assert proof["base_revision"] == 1 and proof["revision"] == 5

        # A generic action button and a custom ARIA checkbox both round-trip
        # through the same owner-scoped revision and ACK protocol.
        socket.recapture = None
        action_response = client.post(
            f"/api/user/chat/requests/{request_id}/native-content/interactions",
            headers=headers,
            json={"revision": 5, "interaction_id": "nc_5_3", "action": "activate", "value": None},
        )
        assert action_response.status_code == 200, action_response.text
        assert action_response.json() == {"ok": True, "revision": 6, "persisted": True}
        aria_toggle = client.post(
            f"/api/user/chat/requests/{request_id}/native-content/interactions",
            headers=headers,
            json={"revision": 6, "interaction_id": "nc_5_4", "action": "set_pressed", "value": True},
        )
        assert aria_toggle.status_code == 200, aria_toggle.text
        assert aria_toggle.json() == {"ok": True, "revision": 7, "persisted": True}
        updated = app.state.native_content.get(request_id, owner_key)
        assert updated["revision"] == 7
        assert updated["root"]["children"][3]["control"]["pressed"] is True
        assert updated["root"]["children"][3]["control"]["role"] == "checkbox"

        # An interaction may reveal a new original image which was not part
        # of the immutable terminal Markdown. Archive its actual bytes before
        # publishing revision 8; a second device can hydrate the same image.
        import base64, hashlib, io
        from PIL import Image
        import random
        image=Image.frombytes("RGB",(600,600),random.Random(124).randbytes(600*600*3))
        buffer=io.BytesIO()
        image.save(buffer,"PNG")
        png=buffer.getvalue()
        assert len(png)>768*1024
        digest=hashlib.sha256(png).hexdigest()
        socket.recapture={"version":1,"revision":8,"root":{"tag":"div","children":[
            {"tag":"input","interaction_id":"nc_8_1",
             "control":{"kind":"range","label":"Opacity","disabled":False,"min":0,"max":100,"step":5,"value":75}},
            {"tag":"img","media_index":0,"source_sha256":digest,"intrinsic_width":600,"intrinsic_height":600},
        ]}}
        socket.media=[{"sha256":digest,"mime":"image/png","base64":base64.b64encode(png).decode()}]
        response=client.post(f"/api/user/chat/requests/{request_id}/native-content/interactions",
            headers=headers,json={"revision":7,"interaction_id":"nc_5_1","action":"set_value","value":75})
        assert response.status_code==200,response.text
        assert response.json()["persisted"]
        new=client.get(f"/api/user/chat/requests/{request_id}/native-content").json()
        assert new["revision"]==8 and new["finality"]=="verified-final"
        assert len(new["assets"])==1
        assert client.get(new["assets"][0]).content==png
        assert app.state.telemetry.get(request_id)["response_media"]==[]
        # A guessed digest or missing original must not replace the last
        # committed image. The original request archive remains readable.
        socket.recapture["revision"]=9
        socket.recapture["root"]["children"][0]["interaction_id"]="nc_9_1"
        socket.recapture["root"]["children"][1]["source_sha256"]="0"*64
        socket.media=[]
        invalid=client.post(f"/api/user/chat/requests/{request_id}/native-content/interactions",
            headers=headers,json={"revision":8,"interaction_id":"nc_8_1","action":"set_value","value":80})
        assert invalid.status_code==409
        assert client.get(f"/api/user/chat/requests/{request_id}/native-content").json()["revision"]==8

        client.cookies.clear()
        other = client.post(
            "/api/user/register",
            headers={"Origin": "http://testserver"},
            json={"email": "native-action-other@example.test", "password": "native-action-other-password"},
        )
        assert other.status_code == 200
        cross_owner = client.post(
            f"/api/user/chat/requests/{request_id}/native-content/interactions",
            headers=headers,
            json={"revision": 4, "interaction_id": "nc_1_2", "action": "set_value", "value": 50},
        )
        assert cross_owner.status_code == 404



def test_native_radio_select_and_disclosure_actions_share_revision_chain(tmp_path: Path) -> None:
    from types import SimpleNamespace
    import time

    settings=Settings(
        CHAT2API_API_KEY="web-chat-native-controls-master-key",
        CHAT2API_DATA_DIR=str(tmp_path),
    )
    app=create_app(settings)
    shared_key=_install_shared_web_chat(app)

    class AckSocket:
        def __init__(self): self.sent=[]
        async def send_json(self,payload):
            self.sent.append(dict(payload))
            if payload.get("type")=="chat.native.interaction":
                await app.state.native_interaction_ack_receiver(
                    "worker-native-controls",self,{
                        "type":"chat.native.interaction.ack",
                        "request_id":payload["request_id"],
                        "action_id":payload["action_id"],
                        "revision":payload["revision"],
                        "interaction_id":payload["interaction_id"],
                        "ok":True,
                    })

    with TestClient(app) as client:
        registered=client.post("/api/user/register",headers={"Origin":"http://testserver"},
            json={"email":"native-controls-owner@example.test","password":"native-controls-owner-password"})
        assert registered.status_code==200,registered.text
        owner_key=client.get("/api/user/chat/session").json()["key_id"]
        owner_cookie=client.cookies.get(USER_SESSION_COOKIE)
        request_id="req_native_controls_1234"
        asyncio.run(app.state.telemetry.upsert({
            "request_id":request_id,"api_key_id":owner_key,
            "shared_api_key_id":shared_key["key_id"],"web_chat_mode":True,
            "client_id":"worker-native-controls","status":"completed",
            "diagnostics":{"native_snapshot_terminal_complete":True,
                "native_capture_revision":1,"native_snapshot_received_revision":1,
                "native_layout_summary":{"revision":1,"images":0,"archived_assets":0}},
            "response_media":[],"response_generated_files":[],
        }))
        snapshot={"version":1,"revision":1,"root":{"tag":"div","children":[
            {"tag":"input","interaction_id":"nc_1_1","control":{
                "kind":"radio","label":"按月统计","disabled":False,"checked":True,"group":"period"}},
            {"tag":"input","interaction_id":"nc_1_2","control":{
                "kind":"radio","label":"按周统计","disabled":False,"checked":False,"group":"period"}},
            {"tag":"select","interaction_id":"nc_1_3","control":{
                "kind":"select","label":"周期","disabled":False,"selected":"monthly"},
             "children":[
                {"tag":"option","text":"每月","control":{
                    "kind":"option","value":"monthly","disabled":False,"selected":True}},
                {"tag":"option","text":"每周","control":{
                    "kind":"option","value":"weekly","disabled":False,"selected":False}},
                {"tag":"option","text":"已禁用","control":{
                    "kind":"option","value":"disabled","disabled":True,"selected":False}},
             ]},
            {"tag":"details","interaction_id":"nc_1_4","control":{
                "kind":"disclosure","open":True},
             "children":[{"tag":"summary","text":"高级设置"},{"tag":"p","text":"说明"}]},
        ]}}
        assert app.state.native_content.publish(request_id,owner_key,snapshot)
        assert app.state.native_content.persist(request_id,owner_key)
        socket=AckSocket()
        registry=app.state.registry
        registry.clients["worker-native-controls"]=SimpleNamespace(connection_enabled=True)
        registry.sockets["worker-native-controls"]=socket
        registry.native_interaction_routes[request_id]={
            "client_id":"worker-native-controls","websocket":socket,
            "expires_mono":time.monotonic()+300,
        }
        headers={"Origin":"http://testserver"}
        client.cookies.set(USER_SESSION_COOKIE,owner_cookie)

        radio=client.post(
            f"/api/user/chat/requests/{request_id}/native-content/interactions",
            headers=headers,json={"revision":1,"interaction_id":"nc_1_2","action":"set_checked","value":True},
        )
        assert radio.status_code==200,radio.text
        assert radio.json()["revision"]==2
        current=app.state.native_content.get(request_id,owner_key)
        assert [node["control"]["checked"] for node in current["root"]["children"][:2]]==[False,True]

        select=client.post(
            f"/api/user/chat/requests/{request_id}/native-content/interactions",
            headers=headers,json={"revision":2,"interaction_id":"nc_1_3","action":"set_value","value":"weekly"},
        )
        assert select.status_code==200,select.text
        assert select.json()["revision"]==3
        current=app.state.native_content.get(request_id,owner_key)
        select_node=current["root"]["children"][2]
        assert select_node["control"]["selected"]=="weekly"
        assert [option["control"]["selected"] for option in select_node["children"]]==[False,True,False]

        disabled=client.post(
            f"/api/user/chat/requests/{request_id}/native-content/interactions",
            headers=headers,json={"revision":3,"interaction_id":"nc_1_3","action":"set_value","value":"disabled"},
        )
        assert disabled.status_code==422
        assert len(socket.sent)==2,"a disabled option must be rejected before Worker dispatch"

        disclosure=client.post(
            f"/api/user/chat/requests/{request_id}/native-content/interactions",
            headers=headers,json={"revision":3,"interaction_id":"nc_1_4","action":"set_open","value":False},
        )
        assert disclosure.status_code==200,disclosure.text
        assert disclosure.json()["revision"]==4
        current=app.state.native_content.get(request_id,owner_key)
        assert current["root"]["children"][3]["control"]["open"] is False
        assert len(socket.sent)==3
        assert [item["revision"] for item in socket.sent]==[1,2,3]


def test_web_chat_native_sse_emits_ready_archive_before_terminal_marker(tmp_path: Path) -> None:
    settings=Settings(
        CHAT2API_API_KEY="web-chat-native-sse-master-key",
        CHAT2API_DATA_DIR=str(tmp_path),
    )
    app=create_app(settings)
    shared_key=_install_shared_web_chat(app)
    request_id="req_native_sse_archive_1234"
    polls=[]

    async def native_snapshot(_request_id,_owner,**_kwargs):
        polls.append(1)
        status="processing" if len(polls)==1 else "ready"
        return {
            "version":1,"revision":4,"finality":"verified-final",
            "assets":[],
            "files":[{"filename":"report.xlsx",
                "url":"https://files.example.test/api/generated-files/pending/pgen_abcdef/token_123456789012",
                "bytes":128,"mime_type":"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                "status":status}],
            "root":{"tag":"p","text":"原生内容已完成，文件归档仍在进行"},
            "_pending_archive_pollable":len(polls)==1,
        }

    app.state.native_response_snapshot=native_snapshot
    with TestClient(app) as client:
        registered=client.post("/api/user/register",headers={"Origin":"http://testserver"},
            json={"email":"native-sse-owner@example.test","password":"native-sse-owner-password"})
        assert registered.status_code==200,registered.text
        owner_key=client.get("/api/user/chat/session").json()["key_id"]
        asyncio.run(app.state.telemetry.upsert({
            "request_id":request_id,"api_key_id":owner_key,
            "shared_api_key_id":shared_key["key_id"],"web_chat_mode":True,
            "status":"completed","client_id":"worker-native-sse",
            "diagnostics":{"native_snapshot_terminal_complete":True,
                "native_capture_revision":4,"native_snapshot_received_revision":4,
                "native_layout_summary":{"revision":4,"images":0,"archived_assets":0}},
            "response_media":[],"response_generated_files":[],
        }))
        response=client.get(f"/api/user/chat/requests/{request_id}/native-content/events")
        assert response.status_code==200,response.text
        assert len(polls)==2
        assert response.text.count("event: native.snapshot")==2
        processing=response.text.index('"status":"processing"')
        ready=response.text.index('"status":"ready"')
        terminal=response.text.index("event: native.end")
        assert processing<ready<terminal
        assert response.text.count("event: native.end")==1


def test_native_canvas_refresh_allows_bounded_live_frame_cadence(tmp_path: Path) -> None:
    import base64
    import io
    import time
    from types import SimpleNamespace
    from PIL import Image

    settings = Settings(
        CHAT2API_API_KEY="web-chat-native-canvas-master-key",
        CHAT2API_DATA_DIR=str(tmp_path),
    )
    app = create_app(settings)
    shared_key = _install_shared_web_chat(app)

    class CanvasAckSocket:
        def __init__(self):
            self.sent = []

        async def send_json(self, payload):
            self.sent.append(dict(payload))
            if payload.get("type") == "chat.native.interaction":
                await app.state.native_interaction_ack_receiver(
                    "worker-native-canvas", self, {
                        "type": "chat.native.interaction.ack",
                        "request_id": payload["request_id"],
                        "action_id": payload["action_id"],
                        "revision": payload["revision"],
                        "interaction_id": payload["interaction_id"],
                        "ok": True,
                        "recapture_status": "unchanged",
                    },
                )

    with TestClient(app) as client:
        registered = client.post(
            "/api/user/register",
            headers={"Origin": "http://testserver"},
            json={"email": "native-canvas-owner@example.test", "password": "native-canvas-owner-password"},
        )
        assert registered.status_code == 200, registered.text
        session = client.get("/api/user/chat/session")
        assert session.status_code == 200, session.text
        owner_key = session.json()["key_id"]
        request_id = "req_canvas_rate_123456"

        async def record():
            await app.state.telemetry.upsert({
                "request_id": request_id,
                "api_key_id": owner_key,
                "shared_api_key_id": shared_key["key_id"],
                "web_chat_mode": True,
                "client_id": "worker-native-canvas",
                "status": "completed",
                "diagnostics": {"native_snapshot_terminal_complete": True,
                                "native_capture_revision": 1, "native_snapshot_received_revision": 1,
                                "native_layout_summary": {"revision": 1, "images": 0, "archived_assets": 0}},
                "response_media": [],
                "response_generated_files": [],
            })
        asyncio.run(record())

        image = Image.new("RGBA", (2, 2), "white")
        image.putpixel((0, 0), (255, 0, 0, 255))
        stream = io.BytesIO()
        image.save(stream, "PNG")
        raster = {"tag": "canvas_raster", "width": 2, "height": 2,
                  "png": base64.b64encode(stream.getvalue()).decode("ascii")}
        initial = {"version": 1, "revision": 1, "root": {"tag": "div", "children": [raster]}}
        assert app.state.native_content.publish(request_id, owner_key, initial)
        assert app.state.native_content.persist(request_id, owner_key)

        socket = CanvasAckSocket()
        registry = app.state.registry
        registry.clients["worker-native-canvas"] = SimpleNamespace(connection_enabled=True)
        registry.sockets["worker-native-canvas"] = socket
        registry.native_interaction_routes[request_id] = {
            "client_id": "worker-native-canvas", "websocket": socket,
            "expires_mono": time.monotonic() + 300,
        }
        headers = {"Origin": "http://testserver"}
        body = {"revision": 1, "interaction_id": "native_refresh",
                "action": "refresh_canvas", "value": None}
        first = client.post(
            f"/api/user/chat/requests/{request_id}/native-content/interactions",
            headers=headers, json=body,
        )
        assert first.status_code == 200, first.text
        assert first.json()["unchanged"] is True

        too_fast = client.post(
            f"/api/user/chat/requests/{request_id}/native-content/interactions",
            headers=headers, json=body,
        )
        assert too_fast.status_code == 429

        # The same request can receive its next live frame after the bounded
        # one-second interval used by the 1.5-second Web Chat refresh loop.
        time.sleep(1.2)
        next_frame = client.post(
            f"/api/user/chat/requests/{request_id}/native-content/interactions",
            headers=headers, json=body,
        )
        assert next_frame.status_code == 200, next_frame.text
        assert next_frame.json()["unchanged"] is True
        assert len(socket.sent) == 2

def test_native_video_api_is_owner_bound_and_relays_verified_worker_frames(tmp_path: Path) -> None:
    from types import SimpleNamespace
    import base64
    import time

    settings=Settings(CHAT2API_API_KEY="web-chat-native-video-master-key",CHAT2API_DATA_DIR=str(tmp_path))
    app=create_app(settings)
    shared_key=_install_shared_web_chat(app)

    class VideoSocket:
        def __init__(self): self.sent=[]
        async def send_json(self,payload):
            self.sent.append(dict(payload))
            if payload.get("type")=="chat.native.video.control" and payload.get("action") in {"start","stop"}:
                now=time.time_ns()//1_000_000
                await app.state.native_video_control_ack_receiver("worker-native-video",self,{
                    "type":"chat.native.video.control.ack","request_id":payload["request_id"],
                    "stream_id":payload["stream_id"],"action":payload["action"],"ok":True,
                    "worker_received_at_ms":now,"worker_sent_at_ms":now+1,
                    "worker_wall_start_ms":now+1,"worker_monotonic_start_ms":1000.0})

    with TestClient(app) as client:
        registered=client.post("/api/user/register",headers={"Origin":"http://testserver"},
            json={"email":"native-video-owner@example.test","password":"native-video-owner-password"})
        assert registered.status_code==200,registered.text
        owner_cookie=client.cookies.get(USER_SESSION_COOKIE)
        session=client.get("/api/user/chat/session")
        owner_key=session.json()["key_id"]
        request_id="req_native_video_api123"
        asyncio.run(app.state.telemetry.upsert({
            "request_id":request_id,"api_key_id":owner_key,"shared_api_key_id":shared_key["key_id"],
            "web_chat_mode":True,"client_id":"worker-native-video","status":"completed",
            "diagnostics":{"native_snapshot_terminal_complete":True,
                "native_capture_revision":1,"native_snapshot_received_revision":1,
                "native_layout_summary":{"revision":1,"images":0,"archived_assets":0}},
            "response_media":[],"response_generated_files":[],
        }))
        png="iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAYAAABytg0kAAAAGElEQVR4nAXBAQEAAAjDIG7/zhMWKafAA0LzBf5cKv1OAAAAAElFTkSuQmCC"
        initial={"version":1,"revision":1,"root":{"tag":"div","children":[
            {"tag":"canvas_raster","width":2,"height":2,"png":png},
            {"tag":"canvas_surface","width":640,"height":360,"surface_id":1}]}}
        assert app.state.native_content.publish(request_id,owner_key,initial)
        assert app.state.native_content.persist(request_id,owner_key)
        socket=VideoSocket()
        registry=app.state.registry
        registry.clients["worker-native-video"]=SimpleNamespace(connection_enabled=True)
        registry.sockets["worker-native-video"]=socket
        registry.native_interaction_routes[request_id]={
            "client_id":"worker-native-video","websocket":socket,
            "expires_mono":time.monotonic()+300,
        }
        client.cookies.set(USER_SESSION_COOKIE,owner_cookie)
        headers={"Origin":"http://testserver"}
        start_url=f"/api/user/chat/requests/{request_id}/native-content/video/start"
        assert client.post(start_url,json={"revision":2,"client_sent_at_ms":100.0},headers=headers).status_code==409
        started=client.post(start_url,json={"revision":1,"client_sent_at_ms":100.0},headers=headers)
        assert started.status_code==200,started.text
        opened=started.json()
        assert opened["codec"]=="vp8" and opened["fps"]==30
        assert opened["timebase"]=="worker-monotonic-us"
        assert opened["server_received_at_ms"]>0 and opened["server_sent_at_ms"]>=opened["server_received_at_ms"]
        assert "worker_clock" in opened
        assert opened["canvases"]==[
            {"index":0,"width":2,"height":2},
            {"index":1,"width":640,"height":360},
        ]
        assert socket.sent[-1]["type"]=="chat.native.video.control"
        assert socket.sent[-1]["action"]=="start"

        heartbeat={"type":"chat.native.video.heartbeat","request_id":request_id,
            "stream_id":opened["stream_id"],"revision":1}
        before = time.monotonic()+2
        registry.native_interaction_routes[request_id]["expires_mono"] = before
        assert asyncio.run(app.state.native_video_heartbeat_receiver(
            "worker-native-video",object(),heartbeat)) is False
        assert registry.native_interaction_routes[request_id]["expires_mono"] == before
        assert asyncio.run(app.state.native_video_heartbeat_receiver(
            "worker-native-video",socket,heartbeat)) is True
        assert registry.native_interaction_routes[request_id]["expires_mono"] > time.monotonic()+1700

        event={"type":"chat.native.video.chunk","request_id":request_id,
            "stream_id":opened["stream_id"],"revision":1,"codec":"vp8",
            "canvas_index":0,"width":2,"height":2,"batch_id":"a"*32,
            "frames":[{"sequence":0,"timestamp_us":1000,"keyframe":True,
                "data":base64.b64encode(b"encoded-vp8").decode("ascii")}]}
        registry.native_interaction_routes[request_id]["expires_mono"] = time.monotonic()+2
        ack=asyncio.run(app.state.native_video_chunk_receiver("worker-native-video",socket,event))
        assert ack["accepted"] is True
        assert registry.native_interaction_routes[request_id]["expires_mono"] > time.monotonic()+1700
        poll_url=f"/api/user/chat/requests/{request_id}/native-content/video/next"
        query={"stream_id":opened["stream_id"],"canvas_index":0,"after":-1}
        next_frame=client.get(poll_url,params=query)
        assert next_frame.status_code==200,next_frame.text
        assert next_frame.json()["frames"][0]["sequence"]==0

        client.cookies.clear()
        other=client.post("/api/user/register",headers={"Origin":"http://testserver"},
            json={"email":"native-video-other@example.test","password":"native-video-other-password"})
        assert other.status_code==200
        hidden=client.get(poll_url,params=query)
        assert hidden.status_code==404
        client.cookies.set(USER_SESSION_COOKIE,owner_cookie)

        keyframe=client.post(f"/api/user/chat/requests/{request_id}/native-content/video/keyframe",
            headers=headers,json={"stream_id":opened["stream_id"],"canvas_index":0})
        assert keyframe.status_code==200,keyframe.text
        after_keyframe=client.get(poll_url,params=query)
        assert after_keyframe.status_code==200
        assert after_keyframe.json()["frames"]==[]
        assert after_keyframe.json()["need_keyframe"] is True
        stopped=client.post(f"/api/user/chat/requests/{request_id}/native-content/video/stop",
            headers=headers,json={"stream_id":opened["stream_id"]})
        assert stopped.status_code==200,stopped.text
        assert stopped.json()["worker_stopped"] is True
        assert not app.state.native_video_streams.sessions
        stale_heartbeat={**heartbeat,"stream_id":"f"*32}
        assert asyncio.run(app.state.native_video_heartbeat_receiver(
            "worker-native-video",socket,stale_heartbeat)) is False
        assert [item.get("action") for item in socket.sent if item.get("type")=="chat.native.video.control"]==[
            "start","keyframe","stop","stop"]

        # The same exact owner/socket/revision protocol also negotiates the
        # bounded independent JPEG fallback; old clients default to VP8.
        assert client.post(start_url, json={"revision":1,"client_sent_at_ms":100,"codec":"invalid"}, headers=headers).status_code == 422
        jpeg = client.post(start_url, json={"revision":1,"client_sent_at_ms":100,"codec":"jpeg"},headers=headers)
        assert jpeg.status_code == 200, jpeg.text
        fallback = jpeg.json()
        assert fallback["codec"] == "jpeg" and fallback["fps"] == 5
        assert socket.sent[-1]["codec"] == "jpeg" and socket.sent[-1]["fps"] == 5
        import io
        from PIL import Image
        out = io.BytesIO()
        Image.new("RGB",(2,2),"red").save(out,format="JPEG")
        jpeg_event={**event,"stream_id":fallback["stream_id"],"codec":"jpeg","batch_id":"b"*32,
            "frames":[{"sequence":0,"timestamp_us":1000,"keyframe":True,
                       "data":base64.b64encode(out.getvalue()).decode("ascii")}]}
        assert asyncio.run(app.state.native_video_chunk_receiver("worker-native-video",socket,jpeg_event))["accepted"]
        fallback_query={**query,"stream_id":fallback["stream_id"]}
        fallback_result=client.get(poll_url,params=fallback_query)
        assert fallback_result.status_code == 200
        assert fallback_result.json()["codec"] == "jpeg"
        assert fallback_result.json()["frames"][0]["data"] == jpeg_event["frames"][0]["data"]
        assert client.post(f"/api/user/chat/requests/{request_id}/native-content/video/stop",
            headers=headers,json={"stream_id":fallback["stream_id"]}).status_code == 200
        expired=time.monotonic()-1
        registry.native_interaction_routes[request_id]["expires_mono"]=expired
        assert asyncio.run(app.state.native_video_heartbeat_receiver(
            "worker-native-video",socket,{**heartbeat,"stream_id":fallback["stream_id"]})) is False
        assert registry.native_interaction_routes[request_id]["expires_mono"] == expired


def test_native_video_cleanup_scheduler_is_owned_by_custom_lifespan(tmp_path: Path) -> None:
    settings = Settings(
        CHAT2API_API_KEY="native-video-cleanup-master-key",
        CHAT2API_DATA_DIR=str(tmp_path),
    )
    app = create_app(settings)
    _install_shared_web_chat(app)

    with TestClient(app):
        task = getattr(app.state, "native_video_cleanup_task", None)
        assert task is not None and not task.done(), (
            "native video cleanup must start from the production custom lifespan"
        )

    assert app.state.native_video_cleanup_task is None


def test_native_code_card_owns_its_margins_and_toolbar_in_chromium():
    from playwright.sync_api import sync_playwright

    root = Path(__file__).resolve().parents[1] / "app"

    def shell(*children):
        return {"tag": "div", "style": {"display": "flex", "flexDirection": "column",
                                        "backgroundColor": "#eeeeee"}, "children": list(children)}

    code = ".container {\n  display: grid;\n}"
    scroll = {"tag": "button", "interaction_id": "nc_1_1",
              "control": {"kind": "action", "label": "Scroll to bottom", "disabled": False}}
    pre = {"tag": "pre", "children": [{"tag": "code", "text": code}]}
    editor = shell(shell(shell(), shell({"tag": "span", "text": "CSS"}), shell(scroll)),
                   shell(shell(shell(pre))))
    snapshot = {"version": 1, "revision": 1, "finality": "verified-final", "assets": [], "files": [],
                "root": {"tag": "div", "children": [
                    {"tag": "p", "text": "Before"}, editor, {"tag": "p", "text": "After"}]}}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            for width in (390, 780):
                page = browser.new_page(viewport={"width": width, "height": 480})
                page.set_content('<div id="example" style="width:90%;margin:16px"></div>')
                page.add_style_tag(path=str(root / "chat_client_v1.css"))
                page.add_script_tag(path=str(root / "chat_native_renderer_v1.js"))
                assert page.evaluate(
                    "(s)=>window.Chat2APINativeRendererV1.renderNativeSnapshot(document.getElementById('example'),s)",
                    snapshot,
                )
                card = page.locator(".native-code-block")
                assert card.count() == 1
                assert card.evaluate("""element => {
                  const rect = element.getBoundingClientRect();
                  if (!rect.width || !rect.height || rect.right > innerWidth) return false;
                  for (let node = element.parentElement; node && !node.classList.contains('native-rich-root');
                       node = node.parentElement) {
                    if (getComputedStyle(node).backgroundColor === 'rgb(238, 238, 238)') return false;
                  }
                  return true;
                }""")
                assert page.get_by_text("Scroll to bottom", exact=True).count() == 0
                assert card.locator("pre").text_content() == code
                assert card.locator(".native-code-copy").count() == 1
                card.locator(".native-code-wrap-toggle").click(timeout=3000)
                assert "native-code-wrap" in card.locator("pre").get_attribute("class")
                page.close()
        finally:
            browser.close()
