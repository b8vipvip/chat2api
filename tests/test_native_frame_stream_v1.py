from __future__ import annotations

import base64
import io
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from PIL import Image

from app.native_frame_stream_v1 import NativeFrameStore, _native_frame_file_lock


def _frame(sequence: int = 1, surface_id: int = 0, color: str = "red",
           request_id: str = "req_native_frame_12345",
           width: int = 64, height: int = 48) -> dict:
    image = Image.new("RGB", (width, height), color)
    output = io.BytesIO()
    image.save(output, "JPEG", quality=85)
    return {
        "type": "chat.native.frame",
        "request_id": request_id,
        "frame_id": f"{sequence:032x}",
        "sequence": sequence,
        "surface_id": surface_id,
        "revision": 2,
        "width": width,
        "height": height,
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


def test_native_frame_store_prunes_oldest_records_and_caps(tmp_path, monkeypatch):
    import app.native_frame_stream_v1 as frame_module

    clock = [1000.0]
    monkeypatch.setattr(frame_module.time, "time", lambda: clock[0])
    monkeypatch.setattr(frame_module, "MAX_FRAME_RECORDS", 2)
    store = NativeFrameStore(tmp_path)
    ids = [
        "req_native_frame_000001",
        "req_native_frame_000002",
        "req_native_frame_000003",
    ]
    store.publish(ids[0], "alice", "worker-a", _frame(request_id=ids[0]))
    store.publish(ids[1], "alice", "worker-a", _frame(request_id=ids[1]))
    clock[0] += 6
    store.publish(ids[2], "alice", "worker-a", _frame(request_id=ids[2]))
    records = list((tmp_path / "native_frames").glob("*.json"))
    assert len(records) == 2
    assert store.get(ids[0], "alice", 0, 1) is None
    assert store.get(ids[1], "alice", 0, 1) is not None
    assert store.get(ids[2], "alice", 0, 1) is not None


def test_native_frame_store_file_lock_blocks_cross_instance_operations(tmp_path):
    store = NativeFrameStore(tmp_path)
    ready = threading.Event()

    def publish():
        ready.set()
        return store.publish(
            "req_native_frame_12345", "alice", "worker-a", _frame()
        )

    with ThreadPoolExecutor(max_workers=1) as pool:
        with _native_frame_file_lock(store.root):
            future = pool.submit(publish)
            assert ready.wait(timeout=2)
            assert not future.done(), "publish must wait for the shared frame lock"
        assert future.result(timeout=2)["sequence"] == 1

    read_started = threading.Event()

    def read():
        read_started.set()
        return store.get("req_native_frame_12345", "alice", 0, 1)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with _native_frame_file_lock(store.root):
            future = pool.submit(read)
            assert read_started.wait(timeout=2)
            assert not future.done(), "get must not observe an in-flight image/metadata replacement"
        assert future.result(timeout=2) is not None


def test_native_frame_store_keeps_previous_generation_if_pointer_commit_fails(tmp_path, monkeypatch):
    store = NativeFrameStore(tmp_path)
    first = store.publish("req_native_frame_12345", "alice", "worker-a", _frame())
    original = NativeFrameStore._atomic_write

    def fail_metadata(path, data):
        if path.suffix == ".json":
            raise OSError("simulated metadata commit failure")
        return original(path, data)

    monkeypatch.setattr(NativeFrameStore, "_atomic_write", staticmethod(fail_metadata))
    with pytest.raises(OSError, match="metadata commit"):
        store.publish("req_native_frame_12345", "alice", "worker-a", _frame(2, color="blue"))
    monkeypatch.setattr(NativeFrameStore, "_atomic_write", staticmethod(original))

    data, metadata = store.get("req_native_frame_12345", "alice", 0, 1)
    assert metadata["sequence"] == first["sequence"] == 1
    assert data[:2] == bytes((255, 216))
    assert store.get("req_native_frame_12345", "alice", 0, 2) is None


def test_native_frame_store_accepts_full_hd_capture(tmp_path):
    store = NativeFrameStore(tmp_path)
    frame = store.publish(
        "req_native_frame_12345", "alice", "worker-a",
        _frame(width=1920, height=1080),
    )
    assert frame["width"] == 1920
    assert frame["height"] == 1080
    assert store.get("req_native_frame_12345", "alice", 0, 1) is not None
