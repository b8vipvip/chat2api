#!/usr/bin/env python3
"""Bounded recovery of an exact isolated-slot extension after a drained upgrade.

Never changes Chrome cookies, Local Storage, extension identity or authorization.
Only a confirmed startup error with the exact bound extension and PID can move
the disposable Service Worker directory; the original is retained for rollback.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
from urllib.request import urlopen

EXTENSION_PATH = "/opt/chat2api-worker/chrome_extension"
PROFILE_ROOT = Path("/home/chat2api/.config")
BACKUP_ROOT = Path("/var/lib/chat2api-worker/slot-service-worker-recovery")


@dataclass(frozen=True)
class Runtime:
    unit: str
    slot: int
    pid: int
    profile: Path
    port: int
    extension_id: str


def _systemctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["systemctl", *args], capture_output=True, text=True, timeout=20, check=False)


def _profile_extension_id(profile: Path) -> str | None:
    found = set()
    for name in ("Preferences", "Secure Preferences"):
        p = profile / "Default" / name
        try:
            if p.is_symlink() or p.stat().st_size > 16 * 1024 * 1024:
                continue
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        extensions = data.get("extensions") if isinstance(data, dict) else None
        settings = extensions.get("settings") if isinstance(extensions, dict) else None
        if not isinstance(settings, dict):
            continue
        for ext_id, entry in settings.items():
            if (isinstance(entry, dict) and entry.get("path") == EXTENSION_PATH
                    and isinstance(ext_id, str) and re.fullmatch(r"[a-p]{32}", ext_id)):
                found.add(ext_id)
    return next(iter(found)) if len(found) == 1 else None


def discover(unit: str) -> Runtime | None:
    match = re.fullmatch(r"chat2api-chrome-slot([0-9]{1,2})\.service", unit)
    if not match:
        return None
    slot = int(match.group(1))
    if not 2 <= slot <= 32 or unit != f"chat2api-chrome-slot{slot}.service":
        return None
    profile = PROFILE_ROOT / f"chat2api-chrome-worker-{slot:02d}"
    port = 9221 + slot
    try:
        if profile.resolve() != profile or not profile.is_dir():
            return None
        proc = _systemctl("show", unit, "-p", "MainPID", "--value")
        pid = int(proc.stdout.strip())
        if proc.returncode or pid <= 1:
            return None
        args = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    expected = (
        f"--user-data-dir={profile}".encode(),
        f"--remote-debugging-port={port}".encode(),
        f"--load-extension={EXTENSION_PATH}".encode(),
    )
    if not all(value in args for value in expected):
        return None
    ext_id = _profile_extension_id(profile)
    return Runtime(unit, slot, pid, profile, port, ext_id) if ext_id else None


def target_ready(runtime: Runtime) -> bool | None:
    """None means a failed/invalid diagnostic, not a proven missing worker."""
    try:
        with urlopen(f"http://127.0.0.1:{runtime.port}/json/list", timeout=2) as response:
            data = json.loads(response.read(1_000_001))
        if not isinstance(data, list):
            return None
        origin = f"chrome-extension://{runtime.extension_id}/"
        return any(isinstance(x, dict) and x.get("type") == "service_worker"
                   and str(x.get("url") or "").startswith(origin) for x in data)
    except (OSError, ValueError):
        return None


def wait_ready(runtime: Runtime, seconds: float) -> bool | None:
    deadline = time.monotonic() + max(0, seconds)
    last = None
    while True:
        last = target_ready(runtime)
        if last is True or time.monotonic() >= deadline:
            return last
        time.sleep(min(1.0, max(0, deadline - time.monotonic())))


def startup_failure_proven(runtime: Runtime) -> bool:
    try:
        epoch = _systemctl("show", runtime.unit, "-p", "ExecMainStartTimestampMonotonic", "--value")
        started = int(epoch.stdout.strip())
        if epoch.returncode or started <= 0:
            return False
        result = subprocess.run(
            ["journalctl", "-u", runtime.unit, "--boot=0", "--no-pager", "-o", "json", "-n", "250"],
            capture_output=True, text=True, timeout=8, check=False,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    if result.returncode:
        return False
    # Current service instance + PID + exact unpacked extension + exact
    # observed Chrome startup error. Older logs cannot trigger recovery.
    pat = re.compile(r"^\[" + str(runtime.pid) + r":\d+:[^\]]+\].*\bDidStartWorkerFail "
                     + re.escape(runtime.extension_id) + r": 5(?:\s|$)")
    events = set()
    for line in result.stdout.splitlines():
        try:
            d = json.loads(line)
            stamp = int(d["__MONOTONIC_TIMESTAMP"])
            msg = d["MESSAGE"]
            if stamp >= started and isinstance(msg, str) and pat.search(msg):
                events.add((stamp, msg))
        except (ValueError, KeyError, TypeError):
            continue
    return len(events) >= 2


def profile_in_use(profile: Path) -> bool:
    marker = f"--user-data-dir={profile}".encode()
    for path in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            if marker in path.read_bytes().split(b"\0"):
                return True
        except FileNotFoundError:
            continue
        except OSError:
            # A process disappearing is normal. Permission/other errors cannot
            # prove that the profile is closed on this root-only path.
            if path.exists():
                return True
    return False


def same_identity(left: Runtime, right: Runtime | None) -> bool:
    return bool(right and (left.unit, left.slot, left.profile, left.port, left.extension_id)
                == (right.unit, right.slot, right.profile, right.port, right.extension_id))


def create_backup_directory(runtime: Runtime, sw: Path, backup_root: Path) -> Path | None:
    try:
        backup_root.mkdir(mode=0o700, parents=False, exist_ok=True)
        st = backup_root.stat()
        if (backup_root.resolve() != backup_root or st.st_uid != 0 or st.st_mode & 0o077
                or st.st_dev != sw.stat().st_dev):
            return None
        return Path(tempfile.mkdtemp(prefix=f"slot{runtime.slot}-", dir=backup_root))
    except OSError:
        return None


def wait_new_runtime(old: Runtime, deadline: float) -> Runtime | None:
    while True:
        current = discover(old.unit)
        if current is not None:
            if not same_identity(old, current):
                return None
            if current.pid != old.pid:
                return current
        if time.monotonic() >= deadline:
            return None
        time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))


def recover(unit: str, budget: float = 65.0, backup_root: Path = BACKUP_ROOT) -> str:
    runtime = discover(unit)
    if runtime is None:
        return "scope-unverified"
    deadline = time.monotonic() + max(0.0, min(65.0, budget))
    # Being idle or unreachable does not prove startup failure.
    proof = wait_ready(runtime, min(15.0, max(0.0, deadline - time.monotonic())))
    if proof is True:
        return "already-ready"
    if proof is not False or not startup_failure_proven(runtime) or discover(unit) != runtime:
        return "startup-failure-unverified"
    # Require fresh absent evidence before impacting the exact slot.
    if target_ready(runtime) is not False:
        return "startup-failure-unverified"

    sw = runtime.profile / "Default" / "Service Worker"
    if not sw.is_dir() or sw.is_symlink() or sw.resolve() != sw:
        return "state-scope-unverified"
    backup = create_backup_directory(runtime, sw, backup_root)
    if backup is None:
        return "backup-scope-unverified"

    original = backup / "service-worker-before"
    failed = backup / "service-worker-after-failure"
    stopped = False
    stop_attempted = False
    moved = False
    success = False
    rollback_ok = True
    try:
        # This helper is invoked only inside the existing drained physical
        # upgrade. The caller owns the device lock; never restart another slot.
        stop_attempted = True
        if _systemctl("stop", unit).returncode:
            return "stop-failed"
        stopped = True
        if _systemctl("is-active", "--quiet", unit).returncode == 0 or profile_in_use(runtime.profile):
            return "profile-still-in-use"
        sw.rename(original)
        moved = True
        if _systemctl("start", unit).returncode:
            return "start-failed"
        stopped = False
        changed = wait_new_runtime(runtime, deadline)
        if changed is not None:
            success = wait_ready(changed, max(0.0, deadline - time.monotonic())) is True
        if success:
            return "recovered-original-preserved"
        return "recovery-unverified"
    except (OSError, subprocess.SubprocessError):
        return "recovery-failed"
    finally:
        if not success:
            if moved:
                try:
                    if _systemctl("stop", unit).returncode or profile_in_use(runtime.profile):
                        rollback_ok = False
                    else:
                        if sw.exists() or sw.is_symlink():
                            if sw.is_symlink() or not sw.is_dir():
                                rollback_ok = False
                            else:
                                sw.rename(failed)
                        if rollback_ok:
                            original.rename(sw)
                            stopped = True
                except (OSError, subprocess.SubprocessError):
                    rollback_ok = False
            if stop_attempted or stopped or moved:
                try:
                    if _systemctl("start", unit).returncode:
                        rollback_ok = False
                except (OSError, subprocess.SubprocessError):
                    rollback_ok = False
            if not rollback_ok:
                # Do not overwrite or delete either retained state.
                raise RuntimeError("slot recovery rollback unverified; original retained")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--unit", required=True)
    parser.add_argument("--budget-seconds", type=float, default=65.0)
    args = parser.parse_args()
    if os.geteuid() != 0:
        print("slot_service_worker_recovery=root-required")
        return 1
    try:
        result = recover(args.unit, args.budget_seconds)
    except (OSError, RuntimeError, subprocess.SubprocessError):
        print("slot_service_worker_recovery=rollback-unverified")
        return 1
    print(f"slot_service_worker_recovery={result}")
    return 0 if result in {"already-ready", "recovered-original-preserved"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
