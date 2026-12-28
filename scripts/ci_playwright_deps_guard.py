"""Root-side Playwright apt lifecycle guard for ephemeral Ubuntu CI runners.

APT/dpkg use POSIX record locks, not flock. Probe the actual kernel locks
without deleting files, killing their owners, or repairing unrelated packages.
The enclosing privileged GNU timeout covers this wait and the subsequently
exec'd Playwright process tree in one bounded attempt.
"""
from __future__ import annotations

import errno
import fcntl
import os
import sys
import tempfile
import time
from pathlib import Path

APT_LOCKS = (
    Path("/var/lib/dpkg/lock-frontend"),
    Path("/var/lib/dpkg/lock"),
    Path("/var/lib/apt/lists/lock"),
    Path("/var/cache/apt/archives/lock"),
)


def locks_available(paths=APT_LOCKS):
    descriptors = []
    try:
        for path in paths:
            try:
                fd = os.open(path, os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW)
            except FileNotFoundError:
                # No lock file means no current owner; never create or remove it.
                continue
            descriptors.append(fd)
            try:
                fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as error:
                if error.errno in (errno.EACCES, errno.EAGAIN):
                    return False
                raise
        return True
    finally:
        # POSIX locks are released on close; do not retain them while
        # Playwright/apt obtains its own locks.
        for fd in reversed(descriptors):
            os.close(fd)


def wait_for_locks(paths=APT_LOCKS, *, max_wait=30, poll=1,
                   clock=time.monotonic, sleep=time.sleep):
    if max_wait < 0 or poll <= 0:
        raise ValueError("invalid apt lock wait budget")
    deadline = clock() + max_wait
    announced = False
    while True:
        if locks_available(paths):
            if announced:
                print("APT/dpkg locks available; proceeding", flush=True)
            return True
        remaining = deadline - clock()
        if remaining <= 0:
            print("APT/dpkg locks still held; refusing to start another install", file=sys.stderr, flush=True)
            return False
        if not announced:
            print(f"APT/dpkg locks held; waiting up to {max_wait}s without interrupting owner",
                  file=sys.stderr, flush=True)
            announced = True
        sleep(min(poll, remaining))


def ci_apt_environment():
    """Use a private per-attempt APT config; never edit system apt sources.

    Hosted CI does not consume localized package descriptions. Fetch every
    package index and dependency as before, but avoid their Translation
    indices. An explicit caller APT_CONFIG remains authoritative.
    """
    env = os.environ.copy()
    if env.get("APT_CONFIG"):
        return env, None
    fd, path = tempfile.mkstemp(prefix="chat2api-ci-apt-", suffix=".conf", dir="/tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as config:
            config.write('Acquire::Languages "none";\n')
    except BaseException:
        Path(path).unlink(missing_ok=True)
        raise
    env["APT_CONFIG"] = path
    return env, Path(path)


def main():
    if os.geteuid() != 0:
        print("Playwright OS dependency guard requires noninteractive root elevation",
              file=sys.stderr, flush=True)
        return 1
    apt_config = None
    try:
        if not wait_for_locks():
            # Retryable failure; the wrapping shell has a finite attempt budget.
            return 75
        command = [sys.executable, "-I", "-m", "playwright", "install-deps",
                   "chromium", "firefox", "webkit"]
        env, apt_config = ci_apt_environment()
        # Already root, so Playwright does not create another sudo session.
        # exec keeps the same PID/process group controlled by privileged timeout.
        # A successful exec retains one private, tiny config until the hosted
        # runner is discarded. A failed exec removes it in finally.
        os.execve(sys.executable, command, env)
    except (OSError, ValueError) as exc:
        print(f"Playwright apt dependency guard failed: {exc}", file=sys.stderr, flush=True)
        return 1
    finally:
        if apt_config is not None:
            apt_config.unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(main())
