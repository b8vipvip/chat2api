"""Bounded preview-only frame delta codec. No history or cross-owner reuse."""
from __future__ import annotations

import hashlib
import re
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any

from .native_content_v1 import _validate_canvas_raster

MAX_PNG = 699052
_HASH = re.compile(r"[a-f0-9]{64}")
_BASE64 = re.compile(r"[A-Za-z0-9+/]*={0,2}")


def digest_png(png: str) -> str:
    return hashlib.sha256(png.encode("ascii")).hexdigest()


@dataclass
class FrameBase:
    socket: Any
    raw: dict
    canonical: dict
    digest: str
    expires: float

    @property
    def size(self):
        return len(self.raw["png"]) + len(self.canonical["png"])


class FrameBases:
    """One last validated base per owner/request/revision/canvas/socket."""
    def __init__(self, max_bytes=8*1024*1024, max_entries=32, ttl=30):
        self.entries = OrderedDict()
        self.bytes = 0
        self.max_bytes, self.max_entries, self.ttl = max_bytes, max_entries, ttl

    def discard(self, key):
        old = self.entries.pop(key, None)
        if old:
            self.bytes -= old.size

    def get(self, key, socket):
        item = self.entries.get(key)
        if item and (item.socket is not socket or item.expires <= time.monotonic()):
            self.discard(key)
            return None
        if item:
            self.entries.move_to_end(key)
        return item

    def put(self, key, socket, raw, canonical):
        self.discard(key)
        item = FrameBase(socket, raw, canonical, digest_png(raw["png"]), time.monotonic()+self.ttl)
        if item.size > self.max_bytes:
            return
        self.entries[key] = item
        self.bytes += item.size
        while self.bytes > self.max_bytes or len(self.entries) > self.max_entries:
            self.discard(next(iter(self.entries)))


def decode_frame(ack, base):
    """Return raw and validated PNG, accepting legacy full frames as well."""
    mode = ack.get("frame_mode")
    source = ack.get("source_sha256")
    if mode in ("delta", "unchanged"):
        if base is None or ack.get("base_sha256") != base.digest or not isinstance(source, str) or not _HASH.fullmatch(source):
            raise ValueError("missing or incompatible frame base")
        if ack.get("frame") is not None:
            raise ValueError("mixed frame encoding")
        if mode == "unchanged":
            if source != base.digest or ack.get("frame_delta") is not None:
                raise ValueError("invalid unchanged frame")
            return base.raw, base.canonical
        delta = ack.get("frame_delta")
        if not isinstance(delta, dict) or set(delta) != {"prefix", "suffix", "middle"}:
            raise ValueError("invalid frame delta")
        prefix, suffix, middle = delta["prefix"], delta["suffix"], delta["middle"]
        old = base.raw["png"]
        if (type(prefix) is not int or type(suffix) is not int or prefix < 0 or suffix < 0
                or prefix+suffix > len(old) or not isinstance(middle,str)
                or prefix+suffix+len(middle) > MAX_PNG or not _BASE64.fullmatch(middle)):
            raise ValueError("invalid frame delta bounds")
        png = old[:prefix] + middle + (old[-suffix:] if suffix else "")
        raw = {**base.raw, "png": png}
    elif mode in (None, "full"):
        raw = ack.get("frame")
        if ack.get("frame_delta") is not None or not isinstance(raw,dict):
            raise ValueError("invalid full frame")
        png = raw.get("png")
    else:
        raise ValueError("unknown frame encoding")
    if not isinstance(png,str) or len(png)>MAX_PNG or not _BASE64.fullmatch(png):
        raise ValueError("invalid source PNG")
    if (mode is not None or source is not None) and source != digest_png(png):
        raise ValueError("source frame checksum mismatch")
    return raw, _validate_canvas_raster(raw)


def clock_sample(t0, t1, t2, t3):
    """NTP-style offset (remote minus local), with asymmetric-path uncertainty."""
    if any(type(x) not in (int,float) or not 0 <= x < 10**14 for x in (t0,t1,t2,t3)):
        return None
    delay = (t3-t0)-(t2-t1)
    if t2<t1 or t3<t0 or delay < 0 or delay > 10000:
        return None
    return {"offset_ms": ((t1-t0)+(t2-t3))/2, "uncertainty_ms": delay/2}
