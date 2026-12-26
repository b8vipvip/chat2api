"""Authoritative Git commit of the code running in this process.

The host checkout and deployment.json are NOT proof of the active runtime.
Hotfixes write an in-container stamp; verified image builds bake the exact SHA.
An unproven runtime returns an empty string and must never be version-scoped.
"""
from __future__ import annotations

import os
import re
import stat
from pathlib import Path

_RUNTIME_STAMP = Path("/app/.gptauto-runtime-sha")
_SHA_PATTERN = re.compile(r"[0-9a-f]{40}\Z")


def runtime_code_sha() -> str:
    """Return the current process's effective, verified-format Git SHA or ''."""
    try:
        before = _RUNTIME_STAMP.lstat()
    except FileNotFoundError:
        # A genuinely absent stamp means this may be a pristine image.
        value = os.environ.get("CHAT2API_BUILD_COMMIT", "").strip()
        return value if _SHA_PATTERN.fullmatch(value) else ""
    except OSError:
        return ""

    try:
        # The updater writes a small regular file atomically. Do not follow a
        # symlink, open a pipe/device, or accept an unrelated replacement file
        # as evidence for the running process. Bound the read even if the stamp
        # has been corrupted by an interrupted deployment.
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > 128:
            return ""
        flags = (
            os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
        )
        with os.fdopen(os.open(_RUNTIME_STAMP, flags), "rb") as stream:
            opened = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(opened.st_mode)
                or opened.st_nlink != 1
                or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)
                or opened.st_size > 128
            ):
                return ""
            raw = stream.read(129)
            finished = os.fstat(stream.fileno())
        after = _RUNTIME_STAMP.lstat()

        def signature(item: os.stat_result) -> tuple[int, int, int, int, int]:
            return item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns, item.st_nlink

        if (
            not stat.S_ISREG(after.st_mode)
            or signature(before) != signature(opened)
            or signature(opened) != signature(finished)
            or signature(finished) != signature(after)
            or len(raw) != opened.st_size
            or len(raw) > 128
        ):
            return ""
        value = raw.decode("ascii").strip()
        return value if _SHA_PATTERN.fullmatch(value) else ""
    except (OSError, UnicodeError):
        # A present but unverifiable stamp never leases the baked image SHA.
        return ""
