from __future__ import annotations

import base64
import io

import pytest
from PIL import Image

from app.native_frame_stream_v1 import NativeFrameStore


def _frame(sequence: int = 1, surface_id: int = 0, color: str = "red") -> dict:
    image = Image.new("RGB", (64, 48), color)
    output = io.BytesIO()
    image.save(output, "JPEG", quality=85)
    return {
        "type": "chat.native.frame",
        "request_id": "req_native_frame_12345",
        "frame_id": f"{sequence:032x}",
        "sequence": sequence,
        "surface_id": surface_id,
        "revision": 2,
        "width": 64,
        "height": 48,
        "mime_type": "image/jpeg",
        "data": base64.b64encode(output.getvalue()).decode("ascii"),
    }


def test_native_frame_store_owner_scope_atomic_latest_and_sequence(tmp_path):
    store = NativeFrameStore(tmp_path)
    first = store.publish("req_native_frame_12345", "alice", "worker-a", _frame())
    assert first["sequence"] == 1
    data, metadata = store.get("req_native_frame_12345", "alice", 0, 1)
    assert metadata["sequence"] == 1
    assert data.startswith(b"\xff\xd8")
    assert store.get("req_native_frame_12345", "bob", 0, 1) is None
    assert store.get("req_native_frame_12345", "alice", 1, 1) is None
    assert store.publish("req_native_frame_12345", "alice", "worker-a", _frame())["sequence"] == 1
    with pytest.raises(ValueError, match="conflicting"):
        store.publish("req_native_frame_12345", "alice", "worker-a", _frame(1, color="blue"))
    second = store.publish("req_native_frame_12345", "alice", "worker-a", _frame(2, color="blue"))
    assert second["sequence"] == 2
    with pytest.raises(ValueError, match="stale"):
        store.publish("req_native_frame_12345", "alice", "worker-a", _frame(1))
    assert store.get("req_native_frame_12345", "alice", 0, 1) is None
    assert store.get("req_native_frame_12345", "alice", 0, 2) is not None
    assert store.is_recent("req_native_frame_12345", "alice")
    reopened = NativeFrameStore(tmp_path)
    assert reopened.get("req_native_frame_12345", "alice", 0, 2) is not None
    assert reopened.list("req_native_frame_12345", "alice")[0]["sequence"] == 2


def test_native_frame_store_rejects_bad_metadata_bytes_and_cross_client(tmp_path):
    store = NativeFrameStore(tmp_path)
    bad = _frame()
    bad["width"] = 999
    with pytest.raises(ValueError):
        store.publish("req_native_frame_12345", "alice", "worker-a", bad)
    bad = _frame()
    bad["data"] = "not-base64"
    with pytest.raises(ValueError):
        store.publish("req_native_frame_12345", "alice", "worker-a", bad)
    bad = _frame()
    bad["width"] = 2048
    bad["height"] = 2048
    with pytest.raises(ValueError):
        store.publish("req_native_frame_12345", "alice", "worker-a", bad)
    store.publish("req_native_frame_12345", "alice", "worker-a", _frame())
    with pytest.raises(ValueError, match="owner changed"):
        store.publish("req_native_frame_12345", "alice", "worker-b", _frame(2))
    with pytest.raises(ValueError):
        store.publish("req_native_frame_12345", "alice", "worker-a", {
            **_frame(), "surface_id": 4,
        })
    with pytest.raises(ValueError, match="envelope"):
        store.publish("req_native_frame_12345", "alice", "worker-a", {
            **_frame(), "request_id": "req_other_frame_12345",
        })
