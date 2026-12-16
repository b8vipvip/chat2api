"""Worker window_count is the complete physical total, including active windows."""
from pathlib import Path
import json
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def source(path):
    return (ROOT / path).read_text(encoding="utf-8")


def test_window_policy_keeps_total_count_fixed_while_requests_are_busy():
    result = subprocess.run(
        ["node", str(ROOT / "tests/pool_baseline_total_v223.mjs")],
        capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, result.stderr + result.stdout


def test_legacy_max_concurrency_setting_migrates_to_window_count(tmp_path):
    from app.capacity_scheduler_v58 import _load_worker_limits, _save_worker_limits

    config_path = tmp_path / "capacity_v57.json"
    config_path.write_text(json.dumps({
        "version": 58,
        "default_worker_concurrency": 3,
        "workers": {"ext_GwSBmU9MGQTc": {"max_concurrency": 5, "reserve_windows": 0}},
    }), encoding="utf-8")

    config = _load_worker_limits(config_path)
    assert config["default_window_count"] == 3
    assert config["workers"]["ext_GwSBmU9MGQTc"]["window_count"] == 5

    _save_worker_limits(config_path, config)
    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert saved["version"] == 59
    assert saved["workers"]["ext_GwSBmU9MGQTc"]["window_count"] == 5
    assert saved["workers"]["ext_GwSBmU9MGQTc"]["max_concurrency"] == 5


def test_worker_admission_uses_window_count_and_has_no_hidden_focus_cap():
    server = source("app/capacity_scheduler_v58.py")
    assert 'PATCH_ID = "server-single-authority-window-count-v59"' in server
    assert 'def worker_window_count(client_id: str) -> int:' in server
    assert 'return worker_window_count(client_id)' in server
    assert '"window_count": worker_window_count(client_id)' in server
    assert '"current_window_count_includes_active": True' in server
    assert 'body.get("window_count", body.get("max_concurrency"))' in server
    assert 'metadata.get("worker_page_focus_required")' not in server
    assert 'foreground-page-focus-serialization-v1' not in server
    assert 'return min(configured, 1)' not in server
    assert '"standby_admission_permits": 0' in server
    assert 'broker.create = create' in server
    assert 'broker.capacity_snapshot = capacity_snapshot' in server


def test_ready_physical_windows_are_not_marked_as_unavailable_reserves():
    ui = source("app/admin_window_manager_v88.js")
    server = source("app/window_manager_v88_patch.py")
    assert 'if (value === "ready") return "可接待";' in ui
    assert "备用（并发已满，暂不可调用）" not in ui
    assert "worker_capacity_full" not in ui
    assert '"current_window_count": len(cached_active)' in server
    assert '"current_windows": sum(int(row.get("current_window_count") or 0) for row in workers)' in server
    assert "窗口数量 N 是该 Worker 需要保持打开的物理窗口总数" in ui
    assert "实际生成并发上限" in ui
    assert "第 N+1 个窗口" in ui
