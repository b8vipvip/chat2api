from __future__ import annotations

from pathlib import Path

from scripts import linux_worker_resource_diagnostic as tool
from scripts import linux_worker_resource_tool_control as control
from app.worker_resource_diagnostic_api import monitor_event_deltas


def write(path: Path, value: str | bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(value, bytes):
        path.write_bytes(value)
    else:
        path.write_text(value, encoding="utf-8")


def test_resource_tool_parses_meminfo_and_psi() -> None:
    mem = tool._parse_meminfo(
        "MemTotal:       4194304 kB\n"
        "MemAvailable:    512000 kB\n"
        "SwapTotal:      1048576 kB\n"
        "SwapFree:        262144 kB\n"
    )
    assert mem["MemTotal"] == 4_294_967_296
    assert mem["MemAvailable"] == 524_288_000
    assert mem["SwapTotal"] == 1_073_741_824

    psi = tool._parse_psi(
        "some avg10=12.34 avg60=8.2 avg300=2.0 total=12345\n"
        "full avg10=1.5 avg60=0.5 avg300=0.1 total=123\n"
    )
    assert psi["some"]["avg10"] == 12.34
    assert psi["some"]["total"] == 12345
    assert psi["full"]["avg10"] == 1.5


def test_resource_tool_parses_pss_uss_and_swap_pss() -> None:
    result = tool._parse_smaps_rollup(
        "Rss: 4096 kB\n"
        "Pss: 2048 kB\n"
        "Pss_Anon: 1024 kB\n"
        "Private_Clean: 512 kB\n"
        "Private_Dirty: 256 kB\n"
        "SwapPss: 32 kB\n"
        "VmFlags: rd wr\n"
    )
    assert result["Rss"] == 4 * 1024 * 1024
    assert result["Pss"] == 2 * 1024 * 1024
    assert result["Uss"] == 768 * 1024
    assert result["SwapPss"] == 32 * 1024
    assert "VmFlags" not in result


def test_resource_tool_classifies_chrome_process_types_without_storing_arguments() -> None:
    assert tool._chrome_type("chrome", "/usr/bin/chrome\x00--type=renderer\x00") == "renderer"
    assert tool._chrome_type("chrome", "/usr/bin/chrome\x00--type=gpu-process\x00") == "gpu-process"
    assert tool._chrome_type("chrome", "/usr/bin/chrome\x00") == "browser"
    assert tool._chrome_type("chrome_crashpad", "/usr/bin/chrome_crashpad\x00") == "crashpad"
    assert tool._chrome_type("python3", "/usr/bin/python3\x00") is None


def test_resource_tool_process_snapshot_keeps_chrome_processes_and_attributes_pss(tmp_path: Path) -> None:
    proc = tmp_path / "proc"
    write(
        proc / "101" / "status",
        "Name:\tchrome\nState:\tS (sleeping)\nTgid:\t101\nPid:\t101\nPPid:\t1\n"
        "Uid:\t1000\t1000\t1000\t1000\nVmRSS:\t2048 kB\nThreads:\t12\n",
    )
    write(proc / "101" / "cmdline", b"/usr/bin/google-chrome\x00--type=renderer\x00")
    write(
        proc / "101" / "smaps_rollup",
        "Rss: 2048 kB\nPss: 1024 kB\nPrivate_Clean: 256 kB\n"
        "Private_Dirty: 128 kB\nSwapPss: 0 kB\n",
    )
    write(
        proc / "202" / "status",
        "Name:\tpython3\nState:\tS (sleeping)\nTgid:\t202\nPid:\t202\nPPid:\t1\n"
        "Uid:\t0\t0\t0\t0\nVmRSS:\t1024 kB\nThreads:\t2\n",
    )
    write(proc / "202" / "smaps_rollup", "Rss: 1024 kB\nPss: 900 kB\nPrivate_Clean: 400 kB\nPrivate_Dirty: 300 kB\n")

    result = tool._process_snapshot(proc)
    assert result["process_count_seen"] == 2
    assert result["chrome_process_count"] == 1
    assert result["chrome_processes"][0]["chrome_process_type"] == "renderer"
    assert result["chrome_pss_total_bytes"] == 1024 * 1024
    assert result["chrome_uss_total_bytes"] == 384 * 1024
    assert all("_path" not in row for row in result["processes_top_by_pss"])


def test_resource_tool_cgroup_snapshot_covers_all_device_slots(tmp_path: Path) -> None:
    for unit, current, peak, oom in (
        ("chat2api-chrome.service", 100, 150, 0),
        ("chat2api-chrome-slot2.service", 200, 300, 1),
        ("chat2api-xvfb-slot3.service", 50, 75, 0),
    ):
        directory = tmp_path / "system.slice" / unit
        write(directory / "memory.current", f"{current}\n")
        write(directory / "memory.peak", f"{peak}\n")
        write(directory / "memory.events", f"oom_kill {oom}\nhigh 2\n")
        write(directory / "cpu.stat", "usage_usec 500\nnr_throttled 2\n")
    units = tool._device_service_units(tmp_path)
    assert "chat2api-chrome-slot2.service" in units
    assert "chat2api-xvfb-slot3.service" in units
    snapshot = tool._cgroup_snapshot(1, tmp_path)
    assert snapshot["chat2api-chrome-slot2.service"]["current_bytes"] == 200
    assert snapshot["chat2api-chrome-slot2.service"]["memory_events"]["oom_kill"] == 1
    assert snapshot["chat2api-chrome-slot2.service"]["cpu_stat"]["usage_usec"] == 500
    assert snapshot["chat2api-xvfb-slot3.service"]["peak_bytes"] == 75


def test_resource_tool_kernel_event_filter_covers_oom_hangs_and_io() -> None:
    assert tool.KERNEL_RE.search("Out of memory: Killed process 123 (chrome)")
    assert tool.KERNEL_RE.search("task blocked for more than 120 seconds")
    assert tool.KERNEL_RE.search("nvme0: I/O error, reset controller")
    assert not tool.KERNEL_RE.search("systemd: Started unrelated service")


def test_resource_tool_manifest_and_worker_command_allowlist_are_fixed() -> None:
    root = Path(__file__).resolve().parents[1]
    linux_workers = (root / "app" / "linux_workers.py").read_text(encoding="utf-8")
    controller_source = (root / "scripts" / "linux_worker_device_controller.py").read_text(encoding="utf-8")
    tool_control_source = (root / "scripts" / "linux_worker_resource_tool_control.py").read_text(encoding="utf-8")
    resource_api_source = (root / "app" / "worker_resource_diagnostic_api.py").read_text(encoding="utf-8")
    entry_source = (root / "app" / "entry.py").read_text(encoding="utf-8")
    helper = (root / "scripts" / "linux_worker_device_controller_helper.sh").read_text(encoding="utf-8")
    dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")
    ignore = (root / ".dockerignore").read_text(encoding="utf-8")
    ui_patch = (root / "app" / "worker_probe_ui_patch.py").read_text(encoding="utf-8")
    ui = (root / "app" / "admin_worker_tools_v1.js").read_text(encoding="utf-8")
    api = (root / "app" / "worker_resource_diagnostic_api.py").read_text(encoding="utf-8")

    for command in ("resource_tool_version", "resource_tool_update", "resource_diagnostic_collect", "resource_diagnostic_cancel"):
        assert f'"{command}"' in linux_workers
        assert f'"{command}"' in controller_source
    assert "linux_worker_resource_tool_control.py" in dockerfile
    assert "COPY scripts/linux_worker_resource_diagnostic.py ./scripts/linux_worker_resource_diagnostic.py" in dockerfile
    assert "!scripts/linux_worker_resource_tool_control.py" in ignore
    assert 'resource-diagnostics) resource_diagnostics ;;' in helper
    assert 'resource-diagnostics-cancel) resource_diagnostics_cancel ;;' in helper
    assert '/usr/bin/setsid /usr/bin/python3 "$TOOL"' in helper
    assert 'kill -TERM -- "-$COLLECTOR_PID"' in helper
    assert r"\${" not in helper
    assert "/bootstrap/worker-resource-diagnostic.json" in tool_control_source
    assert "MIN_CONTROLLER_REVISION = 130" in resource_api_source
    assert "MONITOR_STALE_SECONDS = 60" in resource_api_source
    assert 'latest["monitor_event_deltas"] = monitor_event_deltas(samples)' in resource_api_source
    assert "def _device_service_units" in Path(tool.__file__).read_text(encoding="utf-8")
    assert "list(cgroups.items())[:80]" in linux_workers
    assert "list(groups.items())[:80]" in resource_api_source
    assert '"device_controller_revision": 130' in controller_source
    assert "whole-linux-device" in resource_api_source
    assert "monitor_event_deltas" in resource_api_source
    assert "install_worker_resource_diagnostics(app)" in entry_source
    assert 'id="resourceToolPanel"' in ui_patch
    assert 'id="resourceToolWorker"' in ui_patch
    assert 'id="resourceToolToggle"' in ui_patch
    assert 'id="resourceToolStart"' not in ui_patch
    assert 'id="resourceToolStop"' not in ui_patch
    assert 'data-worker-tool-select="resource"' in ui_patch
    assert 'resource_diagnostic_collect' in api
    # Stopping the monitor uses the authenticated API and then collects evidence.
    # The legacy cancel command remains allowlisted in the controller, not dispatched by this API.
    assert 'resource_diagnostic_cancel' not in api
    assert '"stop_requested": True, "stop_reason": "operator_requested"' in api
    assert 'if latest.get("stop_requested"):' in api
    assert '@app.post("/api/admin/worker-tools/resource/jobs/{job_id}/cancel")' in api
    assert 'resource-diagnostics-cancel' in helper
    assert 'resource_diagnostic_cancel' in controller_source
    assert 'if command_name == "resource_diagnostic_cancel"' in controller_source
    assert 'id="resourceToolToggle"' in ui_patch
    assert 'id="resourceToolExport"' in ui_patch
    assert 'resourceToolToggle' in ui and 'resourceToolStopMonitoring' in ui
    assert '停止工具运行' not in ui_patch
    assert 'resourceToolStop")?.addEventListener' not in ui
    assert 'selectWorkerTool("resource",false)' in ui
    assert "Chrome / CDP 不决定监控范围" in ui_patch


def test_resource_tool_never_exports_raw_browser_or_process_secrets() -> None:
    source = Path(tool.__file__).read_text(encoding="utf-8")
    assert '"raw_command_lines": False' in source
    assert '"environment_variables": False' in source
    assert '"browser_titles": False' in source
    assert '"conversation_ids": False' in source
    assert '"cookies_or_profile_files": False' in source
    assert '"network_payloads": False' in source
    assert '"cmdline":' not in source
    assert '"title": target.get("title")' not in source


def test_resource_tool_controller_rejects_unrecognized_worker_and_commands() -> None:
    result = control.execute("resource_diagnostic_collect", {}, "invalid-worker", 1, "https://api.example.com")
    assert result["ok"] is False
    assert result["error"] == "worker_id_invalid"



def test_device_monitor_event_deltas_compare_host_and_all_slot_counters() -> None:
    samples = [
        {
            "vmstat_counters": {"oom_kill": 2, "pswpin": 10, "pswpout": 20, "pgmajfault": 30},
            "cgroups": {
                "chat2api-chrome.service": {"events": {"oom": 1, "oom_kill": 1, "high": 2}},
            },
        },
        {
            "vmstat_counters": {"oom_kill": 3, "pswpin": 13, "pswpout": 24, "pgmajfault": 35},
            "cgroups": {
                "chat2api-chrome.service": {"events": {"oom": 2, "oom_kill": 2, "high": 5}},
                "chat2api-chrome-slot2.service": {"events": {"oom": 0, "oom_kill": 0, "high": 4}},
            },
        },
    ]
    result = monitor_event_deltas(samples)
    assert result["vmstat"]["oom_kill"] == 1
    assert result["vmstat"]["pswpin"] == 3
    assert result["vmstat"]["pswpout"] == 4
    assert result["cgroups"]["chat2api-chrome.service"]["high"] == 3
    assert result["cgroups"]["chat2api-chrome-slot2.service"]["high"] == 4
    assert result["observed_event_count"] == 1


def test_device_job_reservation_spans_collector_rpcs(tmp_path):
    import asyncio
    import hashlib
    from types import SimpleNamespace

    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from app.worker_resource_diagnostic_api import install_worker_resource_diagnostics

    async def scenario(first_command):
        first, other = "wrk_slot001", "wrk_slot002"
        app = FastAPI()
        data_dir = tmp_path / first_command
        app.state.settings = SimpleNamespace(data_dir=data_dir, api_key="test-key")
        app.state.linux_workers = SimpleNamespace(data={"workers": {
            first: {"metadata": {"device_controller_revision": 130, "worker_slot": 1}},
            other: {"metadata": {"controller_worker_id": first, "worker_slot": 2}},
        }})
        app.state.worker_sockets = {first: object()}
        digest = hashlib.sha256(Path(tool.__file__).read_bytes()).hexdigest()
        started, release = asyncio.Event(), asyncio.Event()
        commands = []

        async def send(worker_id, command_name, arguments, **kwargs):
            commands.append(command_name)
            if len(commands) == 1:
                started.set()
                await release.wait()
            return {"result": {"ok": True, "sha256": digest, "version": "1.1.0"}}

        app.state.send_linux_worker_command = send
        install_worker_resource_diagnostics(app)
        base = "/api/admin/worker-tools/resource"
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test",
            headers={"Authorization": "Bearer test-key"},
        ) as client:
            request = (
                client.post(base + "/jobs", json={"worker_id": first})
                if first_command == "resource_tool_version"
                else client.post(f"{base}/workers/{first}/update")
            )
            pending = asyncio.create_task(request)
            try:
                await asyncio.wait_for(started.wait(), timeout=3)
                assert (await client.post(base + "/jobs", json={"worker_id": other})).status_code == 409
                assert (await client.post(f"{base}/workers/{other}/update")).status_code == 409
                assert commands == [first_command]
            finally:
                release.set()
                finished = await pending
            assert finished.status_code == 200
            if first_command == "resource_tool_version":
                assert len(list((data_dir / "worker_resource_diagnostics").glob("*.json"))) == 1
            else:
                assert (await client.post(base + "/jobs", json={"worker_id": other})).status_code == 200

    asyncio.run(scenario("resource_tool_version"))
    asyncio.run(scenario("resource_tool_update"))
