"""Bounded, owner-bound, ephemeral WebCodecs video relay for native Canvas previews."""
from __future__ import annotations

import base64
import binascii
import io
import re
import secrets
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

_STREAM_ID = re.compile(r"^[a-f0-9]{32}$")
_BATCH_ID = re.compile(r"^[a-f0-9]{32}$")
_MAX_SESSIONS = 64
_MAX_CHANNELS = 4
_MAX_WIDTH = 4096
_MAX_HEIGHT = 2160
_MAX_TOTAL_PIXELS = 12 * 1024 * 1024
_MAX_FPS = 30
_MAX_PIXEL_RATE = 60 * 1024 * 1024
_MAX_FRAME_BYTES = 512 * 1024
_MAX_BATCH_BYTES = 2 * 1024 * 1024
_MAX_CHANNEL_BYTES = 8 * 1024 * 1024
_MAX_SESSION_BYTES = 16 * 1024 * 1024
_MAX_GLOBAL_BYTES = 64 * 1024 * 1024
_MAX_CHANNEL_FRAMES = 90

def scale_native_video_channels(sources: list[tuple[int, int, int]]) -> list[dict[str, int]]:
    # Negotiated dimensions are repeated by the stream store and Worker so no
    # layer can accidentally allocate beyond the shared aggregate pixel budget.
    """Scale live Canvas surfaces to 4K each and a bounded aggregate 12MP budget."""
    prepared: list[tuple[int, int, int]] = []
    for index, width, height in sources:
        if (not isinstance(index, int) or isinstance(index, bool) or index < 0
                or not isinstance(width, int) or isinstance(width, bool) or width < 2
                or not isinstance(height, int) or isinstance(height, bool) or height < 2):
            raise ValueError("invalid video canvas dimensions")
        scale = min(1.0, _MAX_WIDTH / width, _MAX_HEIGHT / height)
        prepared.append((index, max(2, int(width * scale) // 2 * 2),
                         max(2, int(height * scale) // 2 * 2)))
    total_pixels = sum(width * height for _, width, height in prepared)
    if total_pixels > _MAX_TOTAL_PIXELS:
        aggregate_scale = (_MAX_TOTAL_PIXELS / total_pixels) ** 0.5
        prepared = [
            (index, max(2, int(width * aggregate_scale) // 2 * 2),
             max(2, int(height * aggregate_scale) // 2 * 2))
            for index, width, height in prepared
        ]
    return [{"index": index, "width": width, "height": height}
            for index, width, height in prepared]


_MAX_BATCH_FRAMES = 8
_SESSION_IDLE_SECONDS = 90.0  # tolerate Chrome background-tab timer throttling


@dataclass
class _Frame:
    sequence: int
    timestamp_us: int
    keyframe: bool
    data: str
    size: int


@dataclass
class _Channel:
    width: int
    height: int
    frames: deque = field(default_factory=deque)
    bytes: int = 0
    last_sequence: int = -1
    last_timestamp_us: int = -1
    needs_keyframe: bool = True
    rate_window: deque = field(default_factory=deque)


@dataclass
class _Session:
    stream_id: str
    request_id: str
    owner_key_id: str
    client_id: str
    websocket: Any
    revision: int
    channels: dict[int, _Channel]
    created_mono: float
    last_poll_mono: float
    last_ingest_mono: float
    codec: str = "vp8"
    batch_ids: deque = field(default_factory=deque)
    batch_id_set: set = field(default_factory=set)
    bytes: int = 0
    closed: bool = False


def estimate_ntp_offset(t0: int | float, t1: int | float, t2: int | float, t3: int | float) -> dict[str, float] | None:
    """Estimate remote-minus-local clock offset and path uncertainty (NTP four timestamps)."""
    values = (t0, t1, t2, t3)
    if any(type(value) not in (int, float) or not 0 <= value < 10**14 for value in values):
        return None
    delay = (t3 - t0) - (t2 - t1)
    if t2 < t1 or t3 < t0 or delay < 0 or delay > 10_000:
        return None
    return {"offset_ms": ((t1 - t0) + (t2 - t3)) / 2,
            "uncertainty_ms": delay / 2}


class NativeVideoStreamStore:
    """In-memory latest-frame relay. Video is never persisted to conversation history."""

    def __init__(self, *, clock=time.monotonic):
        self._clock = clock
        self.sessions: dict[str, _Session] = {}
        self.total_bytes = 0
        self.retired_streams: deque[tuple[str, str, str]] = deque(maxlen=256)

    def _clear_channel(self, session: _Session, channel: _Channel) -> None:
        self.total_bytes = max(0, self.total_bytes - channel.bytes)
        session.bytes = max(0, session.bytes - channel.bytes)
        channel.frames.clear()
        channel.bytes = 0
        channel.needs_keyframe = True

    def _release(self, session: _Session, *, notify_worker: bool = False) -> None:
        if notify_worker:
            self.retired_streams.append((session.client_id, session.request_id, session.stream_id))
        self.total_bytes = max(0, self.total_bytes - session.bytes)
        session.bytes = 0
        for channel in session.channels.values():
            channel.frames.clear()
            channel.bytes = 0
        session.closed = True
        self.sessions.pop(session.stream_id, None)

    def cleanup(self) -> None:
        now = self._clock()
        for session in list(self.sessions.values()):
            if (session.closed or now - session.last_poll_mono > _SESSION_IDLE_SECONDS
                    or now - session.last_ingest_mono > _SESSION_IDLE_SECONDS):
                self._release(session, notify_worker=True)

    def take_retired_streams(self) -> list[tuple[str, str, str]]:
        retired = list(self.retired_streams)
        self.retired_streams.clear()
        return retired

    def create(
        self, *, request_id: str, owner_key_id: str, client_id: str,
        websocket: Any, revision: int, canvases: list[dict[str, int]], codec: str = "vp8",
    ) -> dict[str, Any]:
        self.cleanup()
        if (not request_id or not owner_key_id or not client_id or websocket is None
                or type(revision) is not int or revision < 1
                or not isinstance(canvases, list) or not 1 <= len(canvases) <= _MAX_CHANNELS):
            raise ValueError("invalid video stream owner")
        if codec not in ("vp8", "jpeg"):
            raise ValueError("invalid video codec")
        channels: dict[int, _Channel] = {}
        total_pixels = 0
        for item in canvases:
            if not isinstance(item, dict) or set(item) != {"index", "width", "height"}:
                raise ValueError("invalid video channel")
            index, width, height = item["index"], item["width"], item["height"]
            if (type(index) is not int or not 0 <= index < _MAX_CHANNELS or index in channels
                    or type(width) is not int or type(height) is not int
                    or not 2 <= width <= _MAX_WIDTH or not 2 <= height <= _MAX_HEIGHT
                    or width * height > _MAX_TOTAL_PIXELS):
                raise ValueError("invalid video dimensions")
            if codec == "jpeg" and (width > 1280 or height > 720):
                raise ValueError("JPEG fallback dimensions exceeded")
            total_pixels += width * height
            if total_pixels > (_MAX_TOTAL_PIXELS if codec == "vp8" else 2 * 1024 * 1024):
                raise ValueError("video pixel budget exceeded")
            channels[index] = _Channel(width, height)
        # Validate the complete replacement before retiring a working stream.
        # Invalid admission must not disrupt an existing preview or its lease.
        replaced = [old for old in self.sessions.values()
                    if old.request_id == request_id and old.owner_key_id == owner_key_id]
        if len(self.sessions) - len(replaced) >= _MAX_SESSIONS:
            raise ValueError("video stream capacity reached")
        now = self._clock()
        stream_id = secrets.token_hex(16)
        for old in replaced:
            self._release(old, notify_worker=True)
        session = _Session(
            stream_id, request_id, owner_key_id, client_id, websocket, revision,
            channels, now, now, now, codec=codec,
        )
        self.sessions[stream_id] = session
        fps = 5 if codec == "jpeg" else max(5, min(_MAX_FPS, _MAX_PIXEL_RATE // max(1, total_pixels)))
        return {
            "stream_id": stream_id,
            "request_id": request_id,
            "revision": revision,
            "codec": codec,
            "timebase": "worker-monotonic-us",
            "fps": fps,
            "canvases": [
                {"index": index, "width": channel.width, "height": channel.height}
                for index, channel in sorted(channels.items())
            ],
        }

    def close_socket(self, websocket: Any) -> int:
        closed = 0
        for session in list(self.sessions.values()):
            if session.websocket is websocket:
                self._release(session)
                closed += 1
        return closed

    def close(self, *, stream_id: str, owner_key_id: str, request_id: str,
              notify_worker: bool = False) -> bool:
        session = self.sessions.get(stream_id)
        if not session or session.owner_key_id != owner_key_id or session.request_id != request_id:
            return False
        self._release(session, notify_worker=notify_worker)
        return True

    def require_keyframe(self, *, stream_id: str, owner_key_id: str, request_id: str,
                         canvas_index: int) -> int | None:
        session = self._owned(stream_id=stream_id, owner_key_id=owner_key_id, request_id=request_id)
        if not session or type(canvas_index) is not int:
            return None
        channel = session.channels.get(canvas_index)
        if channel is None:
            return None
        session.last_poll_mono = self._clock()
        # Drop deltas already queued at the decoder. Until a fresh keyframe
        # arrives, the relay refuses deltas from any in-flight Worker batch.
        self._clear_channel(session, channel)
        return session.revision

    def _owned(self, *, stream_id: str, owner_key_id: str, request_id: str) -> _Session | None:
        self.cleanup()
        session = self.sessions.get(stream_id)
        if (not session or session.closed or session.owner_key_id != owner_key_id
                or session.request_id != request_id):
            return None
        return session

    def touch(
        self, *, client_id: str, websocket: Any, owner_key_id: str,
        request_id: str, stream_id: str, revision: int,
    ) -> bool:
        session = self._owned(
            stream_id=stream_id, owner_key_id=owner_key_id, request_id=request_id,
        )
        if (not session or session.client_id != client_id or session.websocket is not websocket
                or type(revision) is not int or session.revision != revision):
            return False
        session.last_ingest_mono = self._clock()
        return True

    def ingest(
        self, *, client_id: str, websocket: Any, owner_key_id: str,
        message: dict[str, Any],
    ) -> dict[str, Any]:
        if not isinstance(message, dict):
            return {"accepted": False, "reason": "invalid-envelope"}
        stream_id = message.get("stream_id")
        request_id = message.get("request_id")
        batch_id = message.get("batch_id")
        session = self._owned(
            stream_id=stream_id if isinstance(stream_id, str) else "",
            owner_key_id=owner_key_id,
            request_id=request_id if isinstance(request_id, str) else "",
        )
        if not session or session.client_id != client_id or session.websocket is not websocket:
            return {"accepted": False, "reason": "stream-owner-or-socket-mismatch"}
        if (message.get("type") != "chat.native.video.chunk"
                or type(message.get("revision")) is not int
                or message.get("revision") != session.revision
                or message.get("codec") != session.codec
                or type(message.get("canvas_index")) is not int
                or type(message.get("width")) is not int
                or type(message.get("height")) is not int
                or not isinstance(batch_id, str) or not _BATCH_ID.fullmatch(batch_id)):
            return {"accepted": False, "reason": "invalid-video-envelope"}
        index = message["canvas_index"]
        channel = session.channels.get(index)
        if (channel is None or message["width"] != channel.width
                or message["height"] != channel.height):
            return {"accepted": False, "reason": "video-channel-mismatch"}
        if batch_id in session.batch_id_set:
            return {"accepted": True, "duplicate": True,
                    "last_sequence": channel.last_sequence}
        frames = message.get("frames")
        if (not isinstance(frames, list) or not 1 <= len(frames) <= _MAX_BATCH_FRAMES
                or any(not isinstance(item, dict) or not isinstance(item.get("data"), str) for item in frames)):
            return {"accepted": False, "reason": "invalid-video-batch"}
        if session.codec == "jpeg" and len(frames) != 1:
            return {"accepted": False, "reason": "invalid-video-batch"}
        encoded_total = sum(len(item["data"]) for item in frames)
        if encoded_total > _MAX_BATCH_BYTES:
            return {"accepted": False, "reason": "video-batch-too-large"}
        now = self._clock()
        while channel.rate_window and now - channel.rate_window[0] > 1.0:
            channel.rate_window.popleft()
        if len(channel.rate_window) + len(frames) > (7 if session.codec == "jpeg" else _MAX_FPS + 6):
            self._clear_channel(session, channel)
            return {"accepted": False, "reason": "video-rate-limit",
                    "last_sequence": channel.last_sequence}
        parsed: list[_Frame] = []
        previous_sequence = channel.last_sequence
        previous_timestamp = channel.last_timestamp_us
        needs_keyframe = channel.needs_keyframe
        reset_at_keyframe = False
        batch_bytes = 0
        batch_storage_bytes = 0
        for item in frames:
            if not isinstance(item, dict) or set(item) != {"sequence", "timestamp_us", "keyframe", "data"}:
                return {"accepted": False, "reason": "invalid-video-frame"}
            sequence, timestamp = item["sequence"], item["timestamp_us"]
            keyframe, data = item["keyframe"], item["data"]
            if (type(sequence) is not int or sequence < 0 or sequence <= previous_sequence
                    or type(timestamp) is not int or timestamp < 0 or timestamp <= previous_timestamp
                    or type(keyframe) is not bool or not isinstance(data, str)
                    or not data or len(data) > ((_MAX_FRAME_BYTES + 2) // 3) * 4):
                return {"accepted": False, "reason": "invalid-video-frame-metadata"}
            try:
                decoded = base64.b64decode(data, validate=True)
            except (ValueError, binascii.Error):
                return {"accepted": False, "reason": "invalid-video-frame-base64"}
            if not decoded or len(decoded) > _MAX_FRAME_BYTES:
                return {"accepted": False, "reason": "video-frame-size-limit"}
            if session.codec == "jpeg":
                if not keyframe:
                    return {"accepted": False, "reason": "invalid-video-frame-metadata"}
                try:
                    from PIL import Image
                    with Image.open(io.BytesIO(decoded), formats=["JPEG"]) as image:
                        if image.size != (channel.width, channel.height):
                            raise ValueError("JPEG dimensions mismatch")
                        image.load()
                except Exception:
                    return {"accepted": False, "reason": "invalid-video-frame-metadata"}
            batch_bytes += len(decoded)
            batch_storage_bytes += len(data)
            if batch_bytes > _MAX_BATCH_BYTES:
                return {"accepted": False, "reason": "video-batch-size-limit"}
            if previous_sequence >= 0 and sequence != previous_sequence + 1:
                needs_keyframe = True
            if needs_keyframe and not keyframe:
                self._clear_channel(session, channel)
                channel.last_sequence = sequence
                channel.last_timestamp_us = timestamp
                return {"accepted": False, "reason": "keyframe-required",
                        "last_sequence": channel.last_sequence}
            if keyframe and needs_keyframe:
                reset_at_keyframe = True
                needs_keyframe = False
                # A gap can occur inside a single batch. Retain only the
                # contiguous suffix beginning at its recovery keyframe.
                parsed.clear()
                batch_storage_bytes = len(data)
            parsed.append(_Frame(sequence, timestamp, keyframe, data, len(data)))
            previous_sequence, previous_timestamp = sequence, timestamp
        if session.codec == "jpeg":
            # Every JPEG is independently decodable; retain only the newest frame.
            parsed = parsed[-1:]
            batch_storage_bytes = parsed[0].size
            reset_at_keyframe = True
        if reset_at_keyframe:
            self.total_bytes -= channel.bytes
            session.bytes -= channel.bytes
            channel.frames.clear()
            channel.bytes = 0
            channel.needs_keyframe = False
        if (len(channel.frames) + len(parsed) > _MAX_CHANNEL_FRAMES
                or channel.bytes + batch_storage_bytes > _MAX_CHANNEL_BYTES
                or session.bytes + batch_storage_bytes > _MAX_SESSION_BYTES
                or self.total_bytes + batch_storage_bytes > _MAX_GLOBAL_BYTES):
            if not parsed[0].keyframe:
                self._clear_channel(session, channel)
                return {"accepted": False, "reason": "video-backpressure",
                        "last_sequence": channel.last_sequence}
            # A keyframe can reset this channel, but may not exceed the global
            # budget after other sessions' bytes are accounted for.
            self._clear_channel(session, channel)
            if (session.bytes + batch_storage_bytes > _MAX_SESSION_BYTES
                    or self.total_bytes + batch_storage_bytes > _MAX_GLOBAL_BYTES):
                return {"accepted": False, "reason": "global-video-backpressure",
                        "last_sequence": channel.last_sequence}
            channel.needs_keyframe = False
        for frame in parsed:
            channel.frames.append(frame)
            channel.bytes += frame.size
            session.bytes += frame.size
            self.total_bytes += frame.size
            channel.rate_window.append(now)
        channel.last_sequence = parsed[-1].sequence
        channel.last_timestamp_us = parsed[-1].timestamp_us
        session.last_ingest_mono = now
        session.batch_ids.append(batch_id)
        session.batch_id_set.add(batch_id)
        while len(session.batch_ids) > 64:
            session.batch_id_set.discard(session.batch_ids.popleft())
        return {"accepted": True, "last_sequence": channel.last_sequence}

    def poll(
        self, *, stream_id: str, owner_key_id: str, request_id: str,
        canvas_index: int, after: int, limit: int = 8,
    ) -> dict[str, Any] | None:
        session = self._owned(stream_id=stream_id, owner_key_id=owner_key_id, request_id=request_id)
        if (not session or type(canvas_index) is not int or type(after) is not int
                or after < -1 or type(limit) is not int or not 1 <= limit <= 12):
            return None
        channel = session.channels.get(canvas_index)
        if channel is None:
            return None
        session.last_poll_mono = self._clock()
        frames = list(channel.frames)
        reset_required = False
        if channel.needs_keyframe:
            frames = []
        elif frames and after < frames[0].sequence - 1:
            reset_required = True
            key_index = next((i for i, frame in enumerate(frames) if frame.keyframe), None)
            if key_index is None:
                channel.needs_keyframe = True
                frames = []
            else:
                frames = frames[key_index:]
        else:
            frames = [frame for frame in frames if frame.sequence > after]
        selected = frames[:limit]
        return {
            "stream_id": stream_id,
            "revision": session.revision,
            "canvas_index": canvas_index,
            "codec": session.codec,
            "timebase": "worker-monotonic-us",
            "width": channel.width,
            "height": channel.height,
            "reset_required": reset_required,
            "need_keyframe": channel.needs_keyframe and not any(frame.keyframe for frame in selected),
            "frames": [
                {"sequence": frame.sequence, "timestamp_us": frame.timestamp_us,
                 "keyframe": frame.keyframe, "data": frame.data}
                for frame in selected
            ],
            "next_sequence": selected[-1].sequence if selected else after,
        }
