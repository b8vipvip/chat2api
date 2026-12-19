"""Native Responses image/file input must actually reach the Worker, not be dropped."""
from __future__ import annotations

import asyncio
import base64
import io
import json
import time
from collections import OrderedDict
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException, Request
from PIL import Image

from app.api_keys import ApiPrincipal
from app.chat_request_service import ChatRequestService
from app.file_store import FileStore
from app.media_archive_v173 import MediaArchive
from app.responses_multimodal_input_v183 import (
    attachment_specs, needs_multimodal, resolve_responses_attachments, validate_image_file,
)
from app.responses_v108_patch import _dispatch
from app.responses_image_tool_v182 import handle_image_tool


def _png() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (128, 96), (40, 60, 110)).save(buffer, "PNG")
    return buffer.getvalue()


def _request() -> Request:
    return Request({"type": "http", "method": "POST", "path": "/v1/responses",
                    "scheme": "https", "server": ("chat2api.example", 443),
                    "query_string": b"", "headers": [],
                    "chat2api.responses_trace": {"worker_attempt_ids": []}})


def _key(value: str = "key-a") -> ApiPrincipal:
    return ApiPrincipal(key_id=value, name=value, kind="managed", scopes=("chat", "images", "files"))


def _stores(tmp_path: Path):
    return FileStore(tmp_path), MediaArchive(tmp_path, "master")


def test_standard_data_image_is_stored_and_authenticated_and_marked_multimodal(tmp_path: Path):
    files, archive = _stores(tmp_path)
    body = {"model": "gpt-6", "input": [{"role": "user", "content": [
        {"type": "input_text", "text": "描述照片"},
        {"type": "input_image", "image_url": "data:image/png;base64," +
         base64.b64encode(_png()).decode("ascii"), "detail": "high"},
    ]}]}
    assert needs_multimodal(body)
    specs = asyncio.run(resolve_responses_attachments(body, _request(), files, archive, _key()))
    assert len(specs) == 1
    assert specs[0]["mime_type"] == "image/png"
    saved, payload = files.read(specs[0]["file_id"])
    assert saved.owner_key_id == "key-a" and payload == _png()
    with pytest.raises(HTTPException) as denied:
        attachment_specs(files, [specs[0]["file_id"]], _key("key-b"))
    assert denied.value.status_code == 403


def test_file_id_and_file_data_use_same_owner_boundary(tmp_path: Path):
    files, archive = _stores(tmp_path)
    existing = asyncio.run(files.create(
        filename="photo.png", data_base64=base64.b64encode(_png()).decode(),
        mime_type="image/png", owner_key_id="key-a", purpose="vision",
    ))
    data = base64.b64encode(b"%PDF-1.4\nhello").decode()
    body = {"input": [{"role": "user", "content": [
        {"type": "input_image", "file_id": existing.file_id},
        {"type": "input_file", "filename": "notes.pdf", "file_data": data},
    ]}]}
    specs = asyncio.run(resolve_responses_attachments(body, _request(), files, archive, _key()))
    assert specs[0]["file_id"] == existing.file_id
    assert specs[1]["mime_type"] == "application/pdf"
    with pytest.raises(HTTPException) as forbidden:
        asyncio.run(resolve_responses_attachments(body, _request(), files, archive, _key("key-b")))
    assert forbidden.value.status_code == 403


def test_archived_original_is_reusable_as_input_without_fetching_remote_url(tmp_path: Path):
    files, archive = _stores(tmp_path)
    owned = archive.store_image(_png(), "image/png", "key-a", "req_original")
    original = f"https://chat2api.example/api/media/{owned['id']}/{owned['token']}"
    body = {"input": [{"role": "user", "content": [
        {"type": "input_image", "image_url": original},
    ]}]}
    specs = asyncio.run(resolve_responses_attachments(body, _request(), files, archive, _key()))
    assert files.read(specs[0]["file_id"])[1] == _png()
    with pytest.raises(HTTPException) as denied:
        asyncio.run(resolve_responses_attachments(body, _request(), files, archive, _key("key-b")))
    assert denied.value.status_code == 403
    for bad_url in (
        "https://evil.example/x.png",
        "http://127.0.0.1/private",
        original + "?admin=true",
        original.replace(owned["token"], "invalid-token"),
    ):
        with pytest.raises((ValueError, HTTPException)):
            asyncio.run(resolve_responses_attachments(
                {"input": [{"type": "input_image", "image_url": bad_url}]},
                _request(), files, archive, _key(),
            ))


def test_empty_or_excessive_image_part_is_rejected(tmp_path: Path):
    files, archive = _stores(tmp_path)
    bad = {"input": [{"role": "user", "content": [{"type": "input_image", "image_url": "data:image/png;base64,YWJj"}]}]}
    with pytest.raises(ValueError, match="raster image"):
        asyncio.run(resolve_responses_attachments(bad, _request(), files, archive, _key()))
    too_many = {"input": [{"role": "user", "content": [
        {"type": "input_image", "image_url": "data:image/png;base64,YWJj"}
        for _ in range(5)
    ]}]}
    with pytest.raises(ValueError, match="four"):
        asyncio.run(resolve_responses_attachments(too_many, _request(), files, archive, _key()))


def test_responses_dispatch_transfers_canonical_attachments_to_one_worker(tmp_path: Path):
    files, archive = _stores(tmp_path)
    stored = asyncio.run(files.create(filename="image.png",
        data_base64=base64.b64encode(_png()).decode(), mime_type="image/png",
        owner_key_id="key-a", purpose="vision"))
    specs = attachment_specs(files, [stored.file_id], _key())
    events = []
    registry = SimpleNamespace(
        set_routing_key=lambda key: None, resolve_client=lambda requested: "ext_ready",
        busy_clients=set(),
    )
    async def send(client_id, message):
        events.append((client_id, message))
    registry.send = send
    requests = {}
    async def create(request_id, client_id):
        state = SimpleNamespace(
            request_id=request_id,
            client_id=client_id,
            final_future=asyncio.get_running_loop().create_future(),
            timings=lambda: {},
        )
        requests[request_id] = state
        return state
    async def release(request_id):
        requests.pop(request_id, None)
    class FakeTelemetry:
        def __init__(self):
            self.rows = {}
        def get(self, request_id):
            return self.rows.get(request_id)
        async def upsert(self, row, *, merge_diagnostics=False, create_only=False):
            from app.telemetry import DuplicateRequestIdentity
            request_id = row["request_id"]
            previous = self.rows.get(request_id)
            if create_only and previous is not None:
                raise DuplicateRequestIdentity("request_id already exists")
            value = {**(previous or {}), **row}
            self.rows[request_id] = value
            return dict(value)
    telemetry = FakeTelemetry()
    broker = SimpleNamespace(create=create, release=release, requests=requests)
    app = SimpleNamespace(state=SimpleNamespace(
        registry=registry,
        broker=broker,
        chat_request_service=ChatRequestService(registry, broker),
        telemetry=telemetry,
        settings=SimpleNamespace(request_timeout_seconds=600),
        worker_text_model_management_v146_snapshot=lambda: {
            "default_model": "gpt-6-sol",
            "data": [{"id": "gpt-6-sol", "enabled": True, "custom": False}],
        },
    ))
    state, request_id, client, timeout = asyncio.run(_dispatch(
        app, _request(), {"model":"gpt-6"}, _key(), "描述图片", [],
        attachments=specs,
    ))
    assert len(events) == 1
    expected_specs = [{**item, "request_id": request_id} for item in specs]
    assert events[0][1]["attachments"] == expected_specs
    assert all(item["request_id"] == request_id for item in events[0][1]["attachments"])
    options = events[0][1]["options"]
    assert options["model"] == "default"
    assert options["server_requested_model"] == "gpt-6"
    assert options["server_default_model"] == "gpt-6-sol"
    assert options["model_authority"]["routed_model"] == "gpt-6-sol"
    assert options["model_authority"]["transport_model"] == "gpt-6-sol-wm"
    assert options["reasoning_effort"] == "default"
    assert request_id.startswith("resp_req_")
    assert client == "ext_ready"
    assert timeout == 600
    assert registry.busy_clients == {"ext_ready"}


def test_image_generation_tool_passes_image_reference_into_same_existing_executor(tmp_path: Path):
    files, archive = _stores(tmp_path)
    records = []
    async def generate(**kwargs):
        records.append(kwargs)
        return {"data": [{"b64_json": base64.b64encode(_png()).decode()}],
                "chat2api": {"request_id": kwargs["x_chat2api_request_id"], "owned_media": []}}
    app = SimpleNamespace(state=SimpleNamespace(
        file_store=files, media_archive=archive, image_generation_executor=generate,
        responses_v108_store=OrderedDict(),
        responses_v108_owners={},
    ))
    body = {"model": "gpt-6", "input": [{"role":"user","content":[
        {"type":"input_text","text":"以此图片为参考生成插画"},
        {"type":"input_image","image_url":"data:image/png;base64," +
            base64.b64encode(_png()).decode()},
    ]}], "tools":[{"type":"image_generation"}]}
    result = asyncio.run(handle_image_tool(app, _request(), body, _key(), "以此图片为参考生成插画"))
    assert result.status_code == 200
    assert len(records) == 1
    result_body = json.loads(result.body)
    assert app.state.responses_v108_owners[result_body["id"]] == "key-a"
    references = records[0]["body"].attachments
    assert len(references) == 1
    assert files.read(references[0].file_id)[1] == _png()


def test_image_file_id_requires_vision_purpose_and_valid_raster_bytes(tmp_path: Path):
    files, archive = _stores(tmp_path)
    invalid = asyncio.run(files.create(
        filename="invalid.png", data_base64=base64.b64encode(b"not a raster").decode(),
        mime_type="image/png", owner_key_id="key-a", purpose="vision",
    ))
    non_vision = asyncio.run(files.create(
        filename="not-vision.png", data_base64=base64.b64encode(_png()).decode(),
        mime_type="image/png", owner_key_id="key-a", purpose="chat2api",
    ))
    for file_id in (invalid.file_id, non_vision.file_id):
        body = {"input":[{"role":"user","content":[{"type":"input_image","file_id":file_id}]}]}
        with pytest.raises(ValueError):
            asyncio.run(resolve_responses_attachments(body, _request(), files, archive, _key()))

def test_responses_dispatch_failure_terminalizes_request_scoped_attachment_grant(tmp_path: Path) -> None:
    files, _archive = _stores(tmp_path)
    stored = asyncio.run(files.create(
        filename="send-failure.png",
        data_base64=base64.b64encode(_png()).decode(),
        mime_type="image/png",
        owner_key_id="key-a",
    ))
    specs = attachment_specs(files, [stored.file_id], _key())
    class FakeBroker:
        def __init__(self):
            self.requests = {}
        async def create(self, request_id, client_id):
            state = SimpleNamespace(
                request_id=request_id, client_id=client_id, timings=lambda: {},
                completed_mono=None, terminal_event_type=None,
                final_future=asyncio.get_running_loop().create_future(),
            )
            self.requests[request_id] = state
            return state
        async def release(self, request_id):
            self.requests.pop(request_id, None)

    class FakeTelemetry:
        def __init__(self):
            self.rows = {}
        def get(self, request_id):
            return self.rows.get(request_id)
        async def upsert(self, row, *, merge_diagnostics=False, create_only=False):
            from app.telemetry import DuplicateRequestIdentity
            request_id = row["request_id"]
            previous = self.rows.get(request_id)
            if create_only and previous is not None:
                raise DuplicateRequestIdentity("request_id already exists")
            self.rows[request_id] = {**(previous or {}), **row}
            return dict(self.rows[request_id])

    async def fail_send(_client_id, _message):
        raise ConnectionError("simulated Worker socket send failure")

    registry = SimpleNamespace(
        set_routing_key=lambda _key: None,
        resolve_client=lambda _requested: "ext_ready",
        busy_clients=set(),
        send=fail_send,
    )
    broker = FakeBroker()
    telemetry = FakeTelemetry()
    app = SimpleNamespace(state=SimpleNamespace(
        registry=registry,
        broker=broker,
        chat_request_service=ChatRequestService(registry, broker),
        telemetry=telemetry,
        settings=SimpleNamespace(request_timeout_seconds=600),
    ))

    with pytest.raises(ConnectionError, match="socket send failure"):
        asyncio.run(_dispatch(
            app, _request(), {"model": "gpt-6"}, _key(),
            "describe the attached image", [], attachments=specs,
        ))

    assert len(telemetry.rows) == 1
    request_id, row = next(iter(telemetry.rows.items()))
    assert row["status"] == "error"
    assert row["api_key_id"] == "key-a"
    assert row["client_id"] == "ext_ready"
    assert row["input_file_ids"] == [stored.file_id]
    assert row["diagnostics"]["responses_v108_dispatch_error_type"] == "ConnectionError"
    assert request_id not in broker.requests
    assert registry.busy_clients == set()


def test_responses_file_integrity_failure_is_service_unavailable(tmp_path: Path) -> None:
    files, _archive = _stores(tmp_path)
    stored = asyncio.run(files.create(
        filename="corrupt-input.png",
        data_base64=base64.b64encode(_png()).decode(),
        mime_type="image/png",
        owner_key_id="key-a",
        purpose="vision",
    ))
    path = files.root / stored.path
    tampered = b"x" * stored.size
    path.write_bytes(tampered)

    with pytest.raises(HTTPException) as error:
        validate_image_file(files, stored.file_id, _key())

    assert error.value.status_code == 503
    assert error.value.detail == {"code": "stored_file_integrity_unavailable"}


def test_unsupported_audio_and_video_content_types_are_detected_not_ignored():
    from app.responses_multimodal_input_v183 import unsupported_input_content_types

    body = {"input": [{"type": "message", "role": "user", "content": [
        {"type": "input_text", "text": "Summarize this recording"},
        {"type": "input_audio", "input_audio": {"data": "AAAA", "format": "wav"}},
        {"type": "input_video", "video_url": "https://example.invalid/video.mp4"},
    ]}]}
    assert unsupported_input_content_types(body) == ["input_audio", "input_video"]


def test_supported_text_image_and_file_content_types_are_not_rejected():
    from app.responses_multimodal_input_v183 import unsupported_input_content_types

    body = {"input": [{"type": "message", "role": "user", "content": [
        {"type": "input_text", "text": "Describe this"},
        {"type": "input_image", "file_id": "file_image"},
        {"type": "input_file", "file_id": "file_document"},
        {"type": "image_url", "image_url": "data:image/png;base64,AAAA"},
    ]}]}
    assert unsupported_input_content_types(body) == []


def test_missing_or_unknown_content_type_fails_closed():
    from app.responses_multimodal_input_v183 import unsupported_input_content_types

    body = {"input": [{"type": "message", "content": [
        {"text": "not typed"},
        {"type": "vendor_private_payload", "payload": "ignored"},
    ]}]}
    assert unsupported_input_content_types(body) == ["missing_type", "vendor_private_payload"]
