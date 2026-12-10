#!/usr/bin/env python3
"""Low-overhead Linux host resource telemetry for the chat2api Worker."""
from __future__ import annotations

import json
import math
import re
import shutil
import time
from pathlib import Path
from typing import Any


CGROUP_UNITS = (
    "chat2api-chrome.service",
    "chat2api-worker-agent.service",
    "chat2api-xray.service",
    "chat2api-xvfb.service",
)
SYSTEM_EVENT_COUNTERS = frozenset({
    "pswpin", "pswpout", "pgmajfault", "pgscan_kswapd",
    "pgscan_direct", "pgsteal_kswapd", "pgsteal_direct", "oom_kill",
})
_CPU_PREVIOUS: dict[str, tuple[int, int]] = {}


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return ""


def _parse_integer(value: Any) -> int | None:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed >= 0 else None


def _parse_meminfo(text: str) -> dict[str, int]:
    result: dict[str, int] = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, raw = line.split(":", 1)
        parts = raw.strip().split()
        if not parts:
            continue
        try:
            value = int(parts[0])
        except ValueError:
            continue
        if len(parts) > 1 and parts[1].lower() == "kb":
            value *= 1024
        result[key.strip()] = max(0, value)
    return result


def _parse_psi(text: str) -> dict[str, float]:
    result: dict[str, float] = {}
    for line in text.splitlines():
        parts = line.split()
        if not parts or parts[0] not in {"some", "full"}:
            continue
        kind = parts[0]
        for token in parts[1:]:
            if "=" not in token:
                continue
            key, raw = token.split("=", 1)
            if key != "avg10":
                continue
            try:
                value = float(raw)
            except ValueError:
                continue
            if math.isfinite(value) and value >= 0:
                result[f"{kind}_avg10_percent"] = round(value, 2)
    return result


def _parse_key_values(text: str) -> dict[str, int]:
    result: dict[str, int] = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) != 2:
            continue
        value = _parse_integer(parts[1])
        if value is not None:
            result[parts[0]] = value
    return result


def _read_cgroup(cgroup_root: Path, unit: str) -> dict[str, Any] | None:
    directory = cgroup_root / "system.slice" / unit
    current = _parse_integer(_read_text(directory / "memory.current").strip())
    if current is None:
        return None
    raw_max = _read_text(directory / "memory.max").strip()
    maximum = _parse_integer(raw_max) if raw_max and raw_max != "max" else None
    events = _parse_key_values(_read_text(directory / "memory.events"))
    peak = _parse_integer(_read_text(directory / "memory.peak").strip())
    return {
        "current_bytes": current,
        "peak_bytes": peak,
        "max_bytes": maximum,
        "events": events,
    }


def _device_cgroup_units(cgroup_root: Path) -> list[str]:
    """Discover all chat2api slot cgroups, not only the selected Chrome slot."""
    units = set(CGROUP_UNITS)
    root = cgroup_root / "system.slice"
    try:
        for entry in root.iterdir():
            name = entry.name
            if entry.is_dir() and re.fullmatch(
                r"chat2api-(?:chrome(?:-slot[0-9]{1,2})?|xvfb(?:-slot[0-9]{1,2})?|worker-agent|xray)[.]service",
                name,
            ):
                units.add(name)
    except OSError:
        pass
    return sorted(units)


def _cpu_counters(proc_root: Path) -> tuple[int, int] | None:
    lines = _read_text(proc_root / "stat").splitlines()
    if not lines:
        return None
    parts = lines[0].split()
    if not parts or parts[0] != "cpu":
        return None
    try:
        values = [int(value) for value in parts[1:]]
    except ValueError:
        return None
    if len(values) < 4:
        return None
    return sum(values[:8]), values[3] + (values[4] if len(values) > 4 else 0)


def _cpu_utilization_percent(proc_root: Path = Path("/proc")) -> float | None:
    """Calculate host-wide CPU busy percentage from successive /proc/stat samples."""
    key = str(proc_root)
    current = _cpu_counters(proc_root)
    if current is None:
        return None
    previous = _CPU_PREVIOUS.get(key)
    _CPU_PREVIOUS[key] = current
    if previous is None:
        return None
    total_delta = current[0] - previous[0]
    idle_delta = current[1] - previous[1]
    if total_delta <= 0 or idle_delta < 0:
        return None
    return round(max(0.0, min(100.0, (total_delta - idle_delta) * 100.0 / total_delta)), 2)


def _vmstat_counters(proc_root: Path = Path("/proc")) -> dict[str, int]:
    result: dict[str, int] = {}
    for line in _read_text(proc_root / "vmstat").splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] in SYSTEM_EVENT_COUNTERS:
            value = _parse_integer(parts[1])
            if value is not None:
                result[parts[0]] = value
    return result


def _percent(numerator: int | None, denominator: int | None) -> float | None:
    if numerator is None or denominator is None or denominator <= 0:
        return None
    return round(max(0.0, min(100.0, numerator * 100.0 / denominator)), 1)


def collect_host_resources(
    proc_root: Path = Path("/proc"),
    cgroup_root: Path = Path("/sys/fs/cgroup"),
    sampled_at_epoch: int | None = None,
) -> dict[str, Any]:
    """Return a bounded, credential-free snapshot of host and Worker cgroup health."""
    meminfo = _parse_meminfo(_read_text(proc_root / "meminfo"))
    total = meminfo.get("MemTotal")
    available = meminfo.get("MemAvailable")
    available_source = "MemAvailable"
    if available is None:
        available = meminfo.get("MemFree")
        available_source = "MemFree-fallback"

    swap_total = meminfo.get("SwapTotal", 0)
    swap_free = meminfo.get("SwapFree", 0)
    swap_used = max(0, swap_total - swap_free)
    available_percent = _percent(available, total)
    swap_used_percent = _percent(swap_used, swap_total) if swap_total > 0 else None

    load_parts = _read_text(proc_root / "loadavg").split()
    try:
        load_1m = round(float(load_parts[0]), 2) if load_parts else None
    except ValueError:
        load_1m = None

    memory_psi = _parse_psi(_read_text(proc_root / "pressure" / "memory"))
    io_psi = _parse_psi(_read_text(proc_root / "pressure" / "io"))
    cpu_psi = _parse_psi(_read_text(proc_root / "pressure" / "cpu"))
    cgroups: dict[str, Any] = {}
    for unit in _device_cgroup_units(cgroup_root):
        item = _read_cgroup(cgroup_root, unit)
        if item is not None:
            cgroups[unit] = item
    try:
        disk = shutil.disk_usage("/")
        disk_root = {
            "total_bytes": int(disk.total),
            "used_bytes": int(disk.used),
            "free_bytes": int(disk.free),
            "used_percent": round(disk.used * 100.0 / disk.total, 2) if disk.total else None,
        }
    except OSError:
        disk_root = {}

    reasons: list[str] = []
    critical = False
    warning = False
    memory_full = memory_psi.get("full_avg10_percent")
    memory_some = memory_psi.get("some_avg10_percent")

    if available_percent is not None and available_percent <= 5.0:
        critical = True
        reasons.append("memory_available_at_or_below_5_percent")
    if memory_full is not None and memory_full >= 10.0:
        critical = True
        reasons.append("memory_full_pressure_at_or_above_10_percent")
    if (
        swap_used_percent is not None
        and swap_used_percent >= 98.0
        and available_percent is not None
        and available_percent <= 10.0
    ):
        critical = True
        reasons.append("swap_nearly_exhausted_with_low_available_memory")

    if not critical:
        if available_percent is not None and available_percent <= 15.0:
            warning = True
            reasons.append("memory_available_at_or_below_15_percent")
        if swap_used_percent is not None and swap_used_percent >= 80.0:
            warning = True
            reasons.append("swap_used_at_or_above_80_percent")
        if memory_some is not None and memory_some >= 10.0:
            warning = True
            reasons.append("memory_some_pressure_at_or_above_10_percent")
        if memory_full is not None and memory_full >= 1.0:
            warning = True
            reasons.append("memory_full_pressure_at_or_above_1_percent")

    for unit, item in cgroups.items():
        oom_kill = int((item.get("events") or {}).get("oom_kill") or 0)
        if oom_kill > 0:
            warning = True
            reasons.append(f"cgroup_oom_kill_observed:{unit}")

    if total is None or total <= 0:
        health = "unknown"
        reasons.append("host_memory_total_unavailable")
    elif critical:
        health = "critical"
    elif warning:
        health = "warning"
    else:
        health = "normal"

    return {
        "schema_version": 1,
        "sampled_at_epoch": int(sampled_at_epoch if sampled_at_epoch is not None else time.time()),
        "health": health,
        "reasons": reasons[:12],
        "memory_total_bytes": total,
        "memory_available_bytes": available,
        "memory_available_percent": available_percent,
        "memory_available_source": available_source,
        "swap_total_bytes": swap_total,
        "swap_free_bytes": swap_free,
        "swap_used_percent": swap_used_percent,
        "load_average_1m": load_1m,
        "cpu_utilization_percent": _cpu_utilization_percent(proc_root),
        "cpu_psi_some_avg10_percent": cpu_psi.get("some_avg10_percent"),
        "cpu_psi_full_avg10_percent": cpu_psi.get("full_avg10_percent"),
        "memory_psi_some_avg10_percent": memory_some,
        "memory_psi_full_avg10_percent": memory_full,
        "io_psi_some_avg10_percent": io_psi.get("some_avg10_percent"),
        "io_psi_full_avg10_percent": io_psi.get("full_avg10_percent"),
        "disk_root": disk_root,
        "vmstat_counters": _vmstat_counters(proc_root),
        "cgroups": cgroups,
    }


if __name__ == "__main__":
    print(json.dumps(collect_host_resources(), ensure_ascii=False, separators=(",", ":")))
