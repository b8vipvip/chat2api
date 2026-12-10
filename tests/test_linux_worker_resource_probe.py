from __future__ import annotations

from pathlib import Path

from app.linux_workers import LinuxWorkerStore
from scripts.linux_worker_resource_probe import collect_host_resources


ROOT = Path(__file__).resolve().parents[1]


def write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def make_proc_tree(root: Path, *, available_kb: int, swap_free_kb: int = 900_000,
                   memory_some: float = 0.2, memory_full: float = 0.0) -> Path:
    proc = root / "proc"
    write(
        proc / "meminfo",
        "\n".join(
            [
                "MemTotal:       4194304 kB",
                f"MemFree:         {available_kb} kB",
                f"MemAvailable:    {available_kb} kB",
                "Buffers:          10000 kB",
                "Cached:          100000 kB",
                "SReclaimable:     20000 kB",
                "Shmem:             1000 kB",
                "SwapTotal:      1048576 kB",
                f"SwapFree:       {swap_free_kb} kB",
            ]
        ) + "\n",
    )
    write(proc / "loadavg", "0.42 0.31 0.25 1/120 999\n")
    write(proc / "stat", "cpu 100 0 50 850 0 0 0 0\n")
    write(proc / "vmstat", "pswpin 10\npswpout 20\npgmajfault 30\noom_kill 2\n")
    write(proc / "pressure" / "cpu", "some avg10=1.25 avg60=0.5 avg300=0.1 total=100\n")
    write(
        proc / "pressure" / "memory",
        f"some avg10={memory_some} avg60=0.20 avg300=0.10 total=1000\n"
        f"full avg10={memory_full} avg60=0.00 avg300=0.00 total=10\n",
    )
    write(
        proc / "pressure" / "io",
        "some avg10=0.10 avg60=0.10 avg300=0.10 total=100\n"
        "full avg10=0.00 avg60=0.00 avg300=0.00 total=0\n",
    )
    return proc


def test_resource_probe_reports_memavailable_swap_psi_and_chrome_cgroup(tmp_path: Path) -> None:
    proc = make_proc_tree(tmp_path, available_kb=200_000, swap_free_kb=100_000, memory_some=12.0)
    cgroup = tmp_path / "cgroup"
    chrome = cgroup / "system.slice" / "chat2api-chrome.service"
    write(chrome / "memory.current", "123456789\n")
    write(chrome / "memory.max", "2000000000\n")
    write(chrome / "memory.events", "low 0\nhigh 2\nmax 0\noom 0\noom_kill 1\n")
    chrome_slot2 = cgroup / "system.slice" / "chat2api-chrome-slot2.service"
    write(chrome_slot2 / "memory.current", "234567890\n")
    write(chrome_slot2 / "memory.peak", "345678901\n")
    write(chrome_slot2 / "memory.events", "high 3\noom 0\noom_kill 0\n")

    result = collect_host_resources(proc_root=proc, cgroup_root=cgroup, sampled_at_epoch=1234)

    assert result["schema_version"] == 1
    assert result["sampled_at_epoch"] == 1234
    assert result["memory_total_bytes"] == 4_294_967_296
    assert result["memory_available_percent"] < 5
    assert result["swap_used_percent"] > 80
    assert result["memory_psi_some_avg10_percent"] == 12.0
    assert result["cgroups"]["chat2api-chrome.service"]["current_bytes"] == 123456789
    assert result["cgroups"]["chat2api-chrome.service"]["events"]["oom_kill"] == 1
    assert result["cgroups"]["chat2api-chrome-slot2.service"]["current_bytes"] == 234567890
    assert result["cgroups"]["chat2api-chrome-slot2.service"]["peak_bytes"] == 345678901
    assert result["vmstat_counters"]["oom_kill"] == 2
    assert result["vmstat_counters"]["pgmajfault"] == 30
    assert result["cpu_psi_some_avg10_percent"] == 1.25
    assert result["disk_root"]["total_bytes"] > 0
    assert result["health"] == "critical"


def test_resource_probe_marks_swap_pressure_warning_without_false_page_cache_alarm(tmp_path: Path) -> None:
    proc = make_proc_tree(tmp_path, available_kb=900_000, swap_free_kb=100_000, memory_some=0.5)
    result = collect_host_resources(proc_root=proc, cgroup_root=tmp_path / "missing-cgroup", sampled_at_epoch=2000)

    assert result["memory_available_percent"] > 15
    assert result["swap_used_percent"] > 80
    assert result["health"] == "warning"
    assert "swap_used_at_or_above_80_percent" in result["reasons"]


def test_resource_probe_unknown_when_meminfo_is_unavailable(tmp_path: Path) -> None:
    result = collect_host_resources(
        proc_root=tmp_path / "missing-proc",
        cgroup_root=tmp_path / "missing-cgroup",
        sampled_at_epoch=3000,
    )
    assert result["health"] == "unknown"
    assert "host_memory_total_unavailable" in result["reasons"]


def test_critical_resource_heartbeat_degrades_worker_and_keeps_recent_history(tmp_path: Path) -> None:
    store = LinuxWorkerStore(tmp_path)
    enrollment = store.create_enrollment("tx-03a")
    credentials = store.enroll(enrollment["code"], {"platform": "linux", "hostname": "tx-03a"})
    worker_id = credentials["worker_id"]

    critical = {
        "schema_version": 1,
        "sampled_at_epoch": 100,
        "health": "critical",
        "memory_available_percent": 3.0,
        "swap_used_percent": 96.0,
        "load_average_1m": 1.2,
        "memory_psi_some_avg10_percent": 20.0,
        "memory_psi_full_avg10_percent": 0.0,
        "cpu_utilization_percent": 88.5,
        "cpu_psi_some_avg10_percent": 12.0,
        "io_psi_some_avg10_percent": 4.0,
        "disk_root": {"total_bytes": 1000, "used_bytes": 800, "free_bytes": 200, "used_percent": 80.0},
        "vmstat_counters": {"oom_kill": 2, "pswpin": 30, "pswpout": 40},
        "cgroups": {
            "chat2api-chrome.service": {
                "current_bytes": 2_000_000_000,
                "max_bytes": None,
                "events": {"oom_kill": 1},
            },
            "chat2api-chrome-slot2.service": {
                "current_bytes": 500_000_000,
                "peak_bytes": 600_000_000,
                "max_bytes": None,
                "events": {"oom_kill": 0, "high": 3},
            },
        },
    }
    degraded = store.heartbeat(
        worker_id,
        {"status": "ready", "proxy_status": "connected", "metadata": {"host_resources": critical}},
    )
    assert degraded["status"] == "degraded"
    assert degraded["chatgpt_status"] == "resource_pressure"

    normal = dict(critical, sampled_at_epoch=115, health="normal", memory_available_percent=40.0)
    recovered = store.heartbeat(
        worker_id,
        {"status": "ready", "proxy_status": "connected", "metadata": {"host_resources": normal}},
    )
    history = recovered["metadata"]["host_resources_history"]
    assert len(history) == 2
    assert history[0]["health"] == "critical"
    assert history[1]["health"] == "normal"
    assert history[0]["cpu_utilization_percent"] == 88.5
    assert history[0]["disk_root"]["used_percent"] == 80.0
    assert history[0]["vmstat_counters"]["oom_kill"] == 2
    assert history[0]["cgroups"]["chat2api-chrome-slot2.service"]["events"]["high"] == 3
    assert recovered["metadata"]["host_resources"]["health"] == "normal"


def test_device_resource_history_retains_every_slot_cgroup_event_counter(tmp_path: Path) -> None:
    store = LinuxWorkerStore(tmp_path)
    enrollment = store.create_enrollment("tx-03a")
    credentials = store.enroll(enrollment["code"], {"platform": "linux", "hostname": "tx-03a"})
    worker_id = credentials["worker_id"]
    groups = {}
    for slot in range(1, 33):
        chrome_name = "chat2api-chrome.service" if slot == 1 else f"chat2api-chrome-slot{slot}.service"
        xvfb_name = "chat2api-xvfb.service" if slot == 1 else f"chat2api-xvfb-slot{slot}.service"
        groups[chrome_name] = {"current_bytes": slot * 100, "events": {"oom_kill": slot}}
        groups[xvfb_name] = {"current_bytes": slot * 10, "events": {"high": slot}}
    groups["chat2api-worker-agent.service"] = {"current_bytes": 100, "events": {"high": 1}}
    groups["chat2api-xray.service"] = {"current_bytes": 200, "events": {"high": 2}}
    result = store.heartbeat(worker_id, {
        "status": "ready",
        "metadata": {"host_resources": {
            "sampled_at_epoch": 600, "health": "normal",
            "memory_available_percent": 50.0, "swap_used_percent": 1.0,
            "cgroups": groups,
        }},
    })
    history = result["metadata"]["host_resources_history"]
    assert len(history[-1]["cgroups"]) == 66
    assert history[-1]["cgroups"]["chat2api-chrome-slot32.service"]["events"]["oom_kill"] == 32
    assert history[-1]["cgroups"]["chat2api-xvfb-slot32.service"]["events"]["high"] == 32


def test_linux_worker_bundle_and_diagnostics_include_host_resource_evidence() -> None:
    controller = (ROOT / "scripts/linux_worker_device_controller.py").read_text(encoding="utf-8")
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    dockerignore = (ROOT / ".dockerignore").read_text(encoding="utf-8")
    diagnostics = (ROOT / "scripts/linux_worker_diagnostics.sh").read_text(encoding="utf-8")
    watchdog = (ROOT / "scripts/linux_worker_watchdog.sh").read_text(encoding="utf-8")

    assert "from linux_worker_resource_probe import collect_host_resources" in controller
    assert 'metadata["host_resources"] = collect_host_resources()' in controller
    assert "scripts/linux_worker_resource_probe.py" in dockerfile
    assert "!scripts/linux_worker_resource_probe.py" in dockerignore
    assert 'journalctl -b "$boot" -k' in diagnostics
    assert "MemoryCurrent" in diagnostics
    assert "RESOURCE_PROBE" in watchdog
    assert "host resource pressure is critical" in watchdog


def test_linux_worker_systemd_units_enable_accounting_without_hard_memory_caps() -> None:
    paths = (
        "scripts/bootstrap_linux_worker.sh",
        "scripts/install_linux_worker_autostart.sh",
        "scripts/linux_worker_device_controller_helper.sh",
        "scripts/linux_worker_slot_install.sh",
    )
    for path in paths:
        source = (ROOT / path).read_text(encoding="utf-8")
        assert "MemoryAccounting=true" in source
        assert "MemoryMax=" not in source
    bootstrap = (ROOT / "scripts/bootstrap_linux_worker.sh").read_text(encoding="utf-8")
    assert "Storage=persistent" in bootstrap
    assert "SystemMaxUse=100M" in bootstrap
