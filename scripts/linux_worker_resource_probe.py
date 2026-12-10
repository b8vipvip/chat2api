#!/usr/bin/env python3
"""Low-overhead Linux host resource telemetry for the chat2api Worker."""
from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Any


CGROUP_UNITS = (
    "chat2api-chrome.service",
    "chat2api-worker-agent.service",
    "chat2api-xray.service",
    "chat2api-xvfb.service",
)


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
    return {
        "current_bytes": current,
        "max_bytes": maximum,
        "events": events,
    }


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
    cgroups: dict[str, Any] = {}
    for unit in CGROUP_UNITS:
        item = _read_cgroup(cgroup_root, unit)
        if item is not None:
            cgroups[unit] = item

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
        "memory_psi_some_avg10_percent": memory_some,
        "memory_psi_full_avg10_percent": memory_full,
        "io_psi_some_avg10_percent": io_psi.get("some_avg10_percent"),
        "io_psi_full_avg10_percent": io_psi.get("full_avg10_percent"),
        "cgroups": cgroups,
    }


if __name__ == "__main__":
    print(json.dumps(collect_host_resources(), ensure_ascii=False, separators=(",", ":")))
