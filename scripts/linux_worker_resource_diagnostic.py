#!/usr/bin/env python3
"""Read-only Linux Worker resource forensic collector.

The script is installed independently by the authenticated Worker tool updater
and executed by the fixed root-owned controller helper. It never reads browser
profiles, page titles, cookies, environment variables, or raw process arguments.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import time
from typing import Any
from urllib.error import URLError
from urllib.request import urlopen
from urllib.parse import urlsplit

VERSION = "1.1.0"
JOB_RE = re.compile(r"^[a-f0-9]{32}$")
KERNEL_RE = re.compile(
    r"out of memory|oom-kill|oom killer|killed process|memory cgroup out of memory|"
    r"blocked for more than|hung task|I/O error|buffer I/O|ext4.*error|"
    r"nvme.*(?:timeout|reset)|soft lockup|hard lockup|watchdog:|segfault|"
    r"memory pressure|invoked oom-killer",
    re.IGNORECASE,
)
CHROME_NAMES = {"chrome", "chromium", "google-chrome", "chrome_crashpad"}
MAX_PROCESSES = 100
MAX_KERNEL_LINES = 100


def _read(path: Path, limit: int = 2_000_000) -> str:
    try:
        with path.open("rb") as handle:
            raw = handle.read(limit + 1)
        return raw[:limit].decode("utf-8", errors="replace")
    except (OSError, ValueError):
        return ""


def _run(args: list[str], timeout: float = 8.0, limit: int = 180_000) -> dict[str, Any]:
    try:
        result = subprocess.run(
            args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, timeout=timeout, check=False,
            text=True, encoding="utf-8", errors="replace",
        )
        return {
            "returncode": int(result.returncode),
            "stdout": str(result.stdout or "")[:limit],
            "stderr": str(result.stderr or "")[:4000],
        }
    except subprocess.TimeoutExpired:
        return {"returncode": None, "stdout": "", "stderr": "command_timeout"}
    except OSError as exc:
        return {"returncode": None, "stdout": "", "stderr": type(exc).__name__}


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


def _parse_psi(text: str) -> dict[str, dict[str, float | int]]:
    result: dict[str, dict[str, float | int]] = {}
    for line in text.splitlines():
        parts = line.split()
        if not parts or parts[0] not in {"some", "full"}:
            continue
        row: dict[str, float | int] = {}
        for token in parts[1:]:
            if "=" not in token:
                continue
            key, raw = token.split("=", 1)
            try:
                number = float(raw)
            except ValueError:
                continue
            if not math.isfinite(number) or number < 0:
                continue
            row[key] = round(number, 3) if key.startswith("avg") else int(number)
        result[parts[0]] = row
    return result


def _parse_smaps_rollup(text: str) -> dict[str, int]:
    result: dict[str, int] = {}
    allowed = {"Rss", "Pss", "Pss_Anon", "Pss_File", "Pss_Shmem",
               "Private_Clean", "Private_Dirty", "Swap", "SwapPss"}
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, raw = line.split(":", 1)
        if key.strip() not in allowed:
            continue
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
    if "Pss" in result:
        result["Uss"] = result.get("Private_Clean", 0) + result.get("Private_Dirty", 0)
    return result


def _chrome_type(comm: str, cmdline: str) -> str | None:
    name = comm.strip().lower()
    if name not in CHROME_NAMES and "chrome" not in name:
        return None
    if "crashpad" in name:
        return "crashpad"
    match = re.search(r"(?:^|\x00)--type=([a-zA-Z0-9_-]{1,48})(?:\x00|$)", cmdline)
    if match:
        value = match.group(1).lower()
        if value in {"renderer", "gpu-process", "utility", "zygote", "broker",
                     "crashpad-handler", "ppapi", "plugin"}:
            return value
        return "other-child"
    return "browser"


def _parse_ps(text: str) -> dict[int, dict[str, Any]]:
    result: dict[int, dict[str, Any]] = {}
    for line in text.splitlines():
        parts = line.split(None, 3)
        if len(parts) < 4:
            continue
        try:
            pid = int(parts[0])
            cpu = float(parts[1])
            elapsed = int(float(parts[2]))
        except ValueError:
            continue
        if math.isfinite(cpu) and cpu >= 0:
            result[pid] = {"cpu_percent": round(cpu, 2), "elapsed_seconds": max(0, elapsed)}
    return result


def _process_snapshot(proc_root: Path = Path("/proc")) -> dict[str, Any]:
    ps = _run(["ps", "-eo", "pid=,pcpu=,etimes=,comm="], timeout=5, limit=120_000)
    ps_rows = _parse_ps(ps.get("stdout", ""))
    candidates: list[dict[str, Any]] = []
    chrome_rows: list[dict[str, Any]] = []
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        status_text = _read(entry / "status", 24_000)
        if not status_text:
            continue
        fields: dict[str, str] = {}
        for line in status_text.splitlines():
            if ":" in line:
                key, value = line.split(":", 1)
                fields[key] = value.strip()
        try:
            rss_kb = int((fields.get("VmRSS", "0 kB").split() or ["0"])[0])
            ppid = int((fields.get("PPid", "0").split() or ["0"])[0])
            threads = int((fields.get("Threads", "0").split() or ["0"])[0])
        except ValueError:
            continue
        comm = fields.get("Name", "")
        cmdline = ""
        chrome_type = None
        if "chrome" in comm.lower() or comm.lower() in CHROME_NAMES:
            cmdline = _read(entry / "cmdline", 8192).replace("\x00", "\x00")
            chrome_type = _chrome_type(comm, cmdline)
        row = {
            "pid": pid, "ppid": ppid, "name": comm[:80],
            "state": (fields.get("State", "").split() or [""])[0][:24],
            "threads": max(0, threads), "rss_bytes": max(0, rss_kb) * 1024,
            "cpu_percent": ps_rows.get(pid, {}).get("cpu_percent"),
            "elapsed_seconds": ps_rows.get(pid, {}).get("elapsed_seconds"),
            "chrome_process_type": chrome_type,
            "_path": entry,
        }
        candidates.append(row)
        if chrome_type:
            chrome_rows.append(row)
    top_rows = sorted(candidates, key=lambda x: x["rss_bytes"], reverse=True)[:60]
    chrome_sorted = sorted(chrome_rows, key=lambda x: x["rss_bytes"], reverse=True)
    ordered_rows = []
    seen_ids = set()
    for candidate in top_rows + chrome_sorted:
        if candidate["pid"] in seen_ids or len(ordered_rows) >= MAX_PROCESSES:
            continue
        seen_ids.add(candidate["pid"])
        ordered_rows.append(candidate)
    selected: list[dict[str, Any]] = []
    for row in ordered_rows:
        if not row:
            continue
        memory = _parse_smaps_rollup(_read(row["_path"] / "smaps_rollup", 160_000))
        row.update(memory)
        row.pop("_path", None)
        selected.append(row)
    selected.sort(key=lambda x: x.get("Pss", x["rss_bytes"]), reverse=True)
    chrome = [row for row in selected if row.get("chrome_process_type")]
    summary: dict[str, dict[str, int]] = {}
    for row in chrome:
        kind = str(row.get("chrome_process_type") or "unknown")
        group = summary.setdefault(kind, {"processes": 0, "rss_bytes": 0, "pss_bytes": 0, "uss_bytes": 0})
        group["processes"] += 1
        group["rss_bytes"] += int(row.get("Rss", row.get("rss_bytes", 0)))
        group["pss_bytes"] += int(row.get("Pss", 0))
        group["uss_bytes"] += int(row.get("Uss", 0))
    return {
        "sampled_at_epoch": int(time.time()),
        "process_count_seen": len(candidates),
        "process_count_detailed": len(selected),
        "processes_top_by_pss": selected[:60],
        "chrome_process_count": len(chrome_rows),
        "chrome_processes": chrome,
        "chrome_summary_by_type": summary,
        "chrome_pss_total_bytes": sum(int(x.get("Pss", 0)) for x in chrome),
        "chrome_uss_total_bytes": sum(int(x.get("Uss", 0)) for x in chrome),
        "chrome_rss_total_bytes": sum(int(x.get("Rss", x.get("rss_bytes", 0))) for x in chrome),
    }


def _device_service_units(root: Path = Path("/sys/fs/cgroup")) -> list[str]:
    units = {
        "chat2api-worker-agent.service",
        "chat2api-xray.service",
        "chat2api-chrome.service",
        "chat2api-xvfb.service",
    }
    system_slice = root / "system.slice"
    try:
        for entry in system_slice.iterdir():
            if entry.is_dir() and re.fullmatch(
                r"chat2api-(?:chrome|xvfb)-slot(?:[2-9]|[12][0-9]|3[0-2])[.]service",
                entry.name,
            ):
                units.add(entry.name)
    except OSError:
        pass
    return sorted(units)


def _cgroup_snapshot(slot: int, cgroup_root: Path = Path("/sys/fs/cgroup")) -> dict[str, Any]:
    # Keep slot in the CLI signature for compatibility; evidence scope is device-wide.
    result: dict[str, Any] = {}
    for unit in _device_service_units(cgroup_root):
        directory = cgroup_root / "system.slice" / unit
        row: dict[str, Any] = {}
        for filename, key in (("memory.current", "current_bytes"),
                              ("memory.peak", "peak_bytes"),
                              ("memory.max", "max_bytes")):
            raw = _read(directory / filename, 100).strip()
            if raw and raw != "max":
                try:
                    row[key] = max(0, int(raw))
                except ValueError:
                    pass
            elif raw == "max":
                row[key] = None
        events = {}
        for line in _read(directory / "memory.events", 4000).splitlines():
            parts = line.split()
            if len(parts) == 2:
                try:
                    events[parts[0]] = max(0, int(parts[1]))
                except ValueError:
                    pass
        if events:
            row["memory_events"] = events
        cpu_stat = {}
        for line in _read(directory / "cpu.stat", 4000).splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[0] in {
                "usage_usec", "user_usec", "system_usec", "nr_periods",
                "nr_throttled", "throttled_usec",
            }:
                try:
                    cpu_stat[parts[0]] = max(0, int(parts[1]))
                except ValueError:
                    pass
        if cpu_stat:
            row["cpu_stat"] = cpu_stat
        stat = {}
        for line in _read(directory / "memory.stat", 12000).splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[0] in {
                "anon", "file", "kernel", "kernel_stack", "pagetables",
                "percpu", "sock", "shmem", "file_mapped", "file_dirty",
                "slab", "slab_reclaimable", "slab_unreclaimable",
            }:
                try:
                    stat[parts[0]] = max(0, int(parts[1]))
                except ValueError:
                    pass
        if stat:
            row["memory_stat_bytes"] = stat
        if row:
            result[unit] = row
    return result


def _systemd_snapshot(slot: int) -> dict[str, Any]:
    # Keep slot in the CLI signature for compatibility; enumerate all device services.
    units = _device_service_units()
    properties = [
        "ActiveState", "SubState", "MainPID", "ExecMainStatus", "NRestarts",
        "MemoryCurrent", "MemoryPeak", "MemoryHigh", "MemoryMax",
        "TasksCurrent", "CPUUsageNSec", "ActiveEnterTimestamp",
    ]
    result: dict[str, Any] = {}
    for unit in units:
        run = _run(["systemctl", "show", unit, "--no-pager",
                    *[f"--property={name}" for name in properties]], timeout=4, limit=12000)
        values: dict[str, str] = {}
        for line in run.get("stdout", "").splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                values[key] = value[:180]
        result[unit] = {
            "returncode": run.get("returncode"),
            "properties": values,
            "error": run.get("stderr", "")[:300] if run.get("returncode") not in (0, None) else "",
        }
    return result


def _kernel_events() -> dict[str, Any]:
    result: dict[str, Any] = {}
    for boot, count in (("-1", 1200), ("0", 1000)):
        run = _run(["journalctl", "-b", boot, "-k", "--no-pager",
                    "-n", str(count), "-o", "short-iso"], timeout=12, limit=700_000)
        matches = []
        for line in run.get("stdout", "").splitlines():
            if KERNEL_RE.search(line):
                matches.append(line[:650])
        result[f"boot_{boot}_kernel_events"] = {
            "returncode": run.get("returncode"),
            "matched_lines": matches[-MAX_KERNEL_LINES:],
            "matched_count_in_window": len(matches),
            "error": run.get("stderr", "")[:500] if run.get("returncode") not in (0, None) else "",
        }
    boots = _run(["journalctl", "--list-boots", "--no-pager", "-o", "short-iso"], timeout=6, limit=16_000)
    result["boot_history"] = boots.get("stdout", "").splitlines()[-12:]
    oomd = _run(["journalctl", "-u", "systemd-oomd", "--since", "-7 days",
                 "--no-pager", "-n", "300", "-o", "short-iso"], timeout=8, limit=160_000)
    result["systemd_oomd_events"] = [
        line[:650] for line in oomd.get("stdout", "").splitlines()
        if re.search(r"kill|pressure|memory|swap|failed|oom", line, re.IGNORECASE)
    ][-50:]
    return result


def _cdp_snapshot(slot: int) -> dict[str, Any]:
    port = 9221 + int(slot)
    base = f"http://127.0.0.1:{port}"
    result: dict[str, Any] = {"port": port, "reachable": False}
    try:
        with urlopen(base + "/json/version", timeout=2) as response:
            version = json.loads(response.read(32_000).decode("utf-8"))
        result["reachable"] = True
        result["browser"] = {
            "product": str(version.get("Browser") or "")[:100],
            "protocol_version": str(version.get("Protocol-Version") or "")[:40],
        }
    except Exception as exc:
        result["version_error"] = type(exc).__name__
    try:
        with urlopen(base + "/json/list", timeout=3) as response:
            targets = json.loads(response.read(250_000).decode("utf-8"))
        counts: dict[str, int] = {}
        safe_targets = []
        for target in targets if isinstance(targets, list) else []:
            if not isinstance(target, dict):
                continue
            kind = str(target.get("type") or "unknown")[:32]
            counts[kind] = counts.get(kind, 0) + 1
            raw_url = str(target.get("url") or "")
            try:
                parsed = urlsplit(raw_url)
                host = str(parsed.hostname or "")[:100]
                path_class = "conversation" if re.match(r"^/c/[A-Za-z0-9-]{12,90}/?$", parsed.path) else (
                    "root" if parsed.path in {"", "/"} else "other"
                )
            except ValueError:
                host, path_class = "", "invalid"
            safe_targets.append({"type": kind, "host": host, "path_class": path_class})
        result["target_counts"] = counts
        result["targets"] = safe_targets[:80]
    except Exception as exc:
        result["targets_error"] = type(exc).__name__
    return result


def _cpu_utilization(sample_seconds: float = 0.25) -> float | None:
    def counters():
        line = (_read(Path("/proc/stat"), 4000).splitlines() or [""])[0]
        parts = line.split()
        if not parts or parts[0] != "cpu":
            return None
        try:
            values = [int(value) for value in parts[1:]]
        except ValueError:
            return None
        if len(values) < 4:
            return None
        return sum(values), values[3] + (values[4] if len(values) > 4 else 0)
    first = counters()
    if not first:
        return None
    time.sleep(max(0.05, min(0.5, sample_seconds)))
    second = counters()
    if not second:
        return None
    total_delta = second[0] - first[0]
    idle_delta = second[1] - first[1]
    if total_delta <= 0:
        return None
    return round(max(0.0, min(100.0, (total_delta - idle_delta) * 100.0 / total_delta)), 2)


def _vmstat_snapshot() -> dict[str, int]:
    allowed = {"pswpin", "pswpout", "pgmajfault", "pgscan_kswapd", "pgscan_direct",
               "pgsteal_kswapd", "pgsteal_direct", "oom_kill"}
    result = {}
    for line in _read(Path("/proc/vmstat"), 80_000).splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] in allowed:
            try:
                result[parts[0]] = max(0, int(parts[1]))
            except ValueError:
                pass
    return result


def _host_snapshot(slot: int) -> dict[str, Any]:
    mem = _parse_meminfo(_read(Path("/proc/meminfo"), 100_000))
    total = mem.get("MemTotal")
    available = mem.get("MemAvailable")
    swap_total = mem.get("SwapTotal", 0)
    swap_free = mem.get("SwapFree", 0)
    psi = {}
    for name in ("memory", "io", "cpu"):
        psi[name] = _parse_psi(_read(Path("/proc/pressure") / name, 10_000))
    try:
        load = [float(x) for x in _read(Path("/proc/loadavg"), 1000).split()[:3]]
    except ValueError:
        load = []
    try:
        uptime = float((_read(Path("/proc/uptime"), 100).split() or ["0"])[0])
    except ValueError:
        uptime = 0.0
    disk = shutil.disk_usage("/")
    cgroups = _cgroup_snapshot(slot)
    return {
        "sampled_at_epoch": int(time.time()),
        "hostname": socket.gethostname()[:120],
        "kernel": _run(["uname", "-srmo"], timeout=2, limit=1000).get("stdout", "").strip(),
        "boot_id": _read(Path("/proc/sys/kernel/random/boot_id"), 100).strip(),
        "uptime_seconds": max(0, int(uptime)),
        "cpu_count": os.cpu_count() or 0,
        "cpu_utilization_percent_sample": _cpu_utilization(),
        "load_average": load,
        "vmstat_counters": _vmstat_snapshot(),
        "memory_total_bytes": total,
        "memory_available_bytes": available,
        "memory_available_percent": round(available * 100.0 / total, 2) if total else None,
        "memory_free_bytes": mem.get("MemFree"),
        "buffers_bytes": mem.get("Buffers"),
        "cached_bytes": mem.get("Cached"),
        "sreclaimable_bytes": mem.get("SReclaimable"),
        "shmem_bytes": mem.get("Shmem"),
        "swap_total_bytes": swap_total,
        "swap_free_bytes": swap_free,
        "swap_used_bytes": max(0, swap_total - swap_free),
        "swap_used_percent": round((swap_total - swap_free) * 100.0 / swap_total, 2) if swap_total else None,
        "psi": psi,
        "disk_root": {"total_bytes": disk.total, "used_bytes": disk.used,
                      "free_bytes": disk.free,
                      "used_percent": round(disk.used * 100.0 / disk.total, 2) if disk.total else None},
        "cgroups": cgroups,
    }


def collect(slot: int, job_id: str) -> dict[str, Any]:
    if os.geteuid() != 0:
        raise RuntimeError("resource_collector_requires_root")
    if type(slot) is not int or not 1 <= slot <= 32:
        raise ValueError("invalid_worker_slot")
    if not JOB_RE.fullmatch(job_id):
        raise ValueError("invalid_job_id")
    units = _systemd_snapshot(slot)
    return {
        "schema": "chat2api-worker-resource-diagnostic-v1",
        "schema_version": 1,
        "tool_id": "worker-resource-diagnostic",
        "tool_version": VERSION,
        "job_id": job_id,
        "monitor_scope": "whole-linux-device",
        "selected_slot_attribution_only": slot,
        "generated_at_epoch": int(time.time()),
        "worker_slot": slot,
        "host": _host_snapshot(slot),
        "process_memory": _process_snapshot(),
        "systemd_memory": units,
        "chrome_targets": _cdp_snapshot(slot),
        "kernel_events": _kernel_events(),
        "privacy": {
            "raw_command_lines": False,
            "environment_variables": False,
            "browser_titles": False,
            "conversation_ids": False,
            "cookies_or_profile_files": False,
            "network_payloads": False,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--version", action="store_true")
    parser.add_argument("--collect", action="store_true")
    parser.add_argument("--slot", type=int, default=1)
    parser.add_argument("--job-id", default="")
    args = parser.parse_args()
    if args.version:
        print(VERSION)
        return 0
    if not args.collect:
        return 2
    try:
        payload = collect(args.slot, args.job_id)
        print(json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False))
        return 0
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)[:120],
                          "error_type": type(exc).__name__},
                         ensure_ascii=False, separators=(",", ":")))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
