"""Regression coverage for total Worker window-count admission and truthful labels."""
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def src(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_configured_window_count_is_the_request_admission_ceiling():
    scheduler = src("app/capacity_scheduler_v58.py")
    assert 'def worker_window_count(client_id: str) -> int:' in scheduler
    assert 'row.get("window_count", row.get("max_concurrency"))' in scheduler
    worker_limit_start = scheduler.index("def worker_limit(client_id: str) -> int:")
    worker_limit_end = scheduler.index("\n    def logical_key()", worker_limit_start)
    worker_limit = scheduler[worker_limit_start:worker_limit_end]
    assert "return worker_window_count(client_id)" in worker_limit
    assert "min(configured, 1)" not in scheduler
    assert '"available_units": max(0, limit - used)' in scheduler
    assert '"current_window_count_includes_active": True' in scheduler
    assert '"reserve_window_target": 0' in scheduler


def test_window_manager_displays_physical_state_without_false_unavailable_standby():
    manager = src("app/admin_window_manager_v88.js")
    backend = src("app/window_manager_v88_patch.py")
    assert "窗口数量 N 是该 Worker 需要保持打开的物理窗口总数" in manager
    assert "空闲窗口可直接接待" in manager
    assert "备用（并发已满，暂不可调用）" not in manager
    assert 'if (value === "ready") return "可接待"' in manager
    assert '"current_window_count": len(cached_active)' in backend
    assert '"standby_window_count": standby_count' in backend
    assert '"in_use_window_count": in_use_count' in backend
    result = subprocess.run(
        ["node", "--check", str(ROOT / "app/admin_window_manager_v88.js")],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr


def test_worker_list_uses_window_count_and_current_window_labels():
    columns = src("app/admin_extension_columns.js")
    worker_settings = src("app/admin_worker_limits_clipboard_v121.js")
    assert '{key: "worker_settings", label: "窗口数量"}' in columns
    assert '{key: "occupancy", label: "请求 / 当前窗口"}' in columns
    assert "Worker 需要保持打开的窗口总数，包含正在执行请求的窗口" in columns
    assert "窗口数量=Worker 需要保持打开的窗口总数，包含正在执行请求的窗口" in worker_settings
    assert "并发设置" not in columns
    assert '{key: "worker_settings", label: "窗口数量"}' in columns
    assert "备用窗口" not in worker_settings
