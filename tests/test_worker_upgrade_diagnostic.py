"""Bounded Worker upgrade journal evidence is diagnostic only."""
from pathlib import Path
from unittest.mock import patch

from scripts import linux_worker_agent as agent


ROOT = Path(__file__).resolve().parents[1]
REQUEST = "cmd_" + "a" * 32
UNIT = "chat2api-worker-upgrade-1798298277-3367827"


def test_upgrade_diagnostic_correlates_only_known_control_plane_phases():
    assert agent._upgrade_diagnostic_line("received", REQUEST) == (
        f"worker-upgrade-diagnostic phase=received request_id={REQUEST}"
    )
    value = agent._upgrade_diagnostic_line(
        "result-ready", REQUEST, {"ok": True, "scheduled": True, "unit": UNIT},
    )
    assert value == (
        f"worker-upgrade-diagnostic phase=result-ready request_id={REQUEST} "
        f"kind=new-unit-acknowledged evidence=agent-schedule-result-only unit={UNIT}"
    )
    assert agent._upgrade_diagnostic_line("result-send-returned", REQUEST) == (
        f"worker-upgrade-diagnostic phase=result-send-returned request_id={REQUEST}"
    )
    assert agent._upgrade_diagnostic_line("succeeded", REQUEST) == ""


def test_upgrade_diagnostic_projects_only_bounded_safe_result_fields():
    hidden = "fixture-private-value"
    for result, kind in [
        ({"ok": False, "error": hidden}, "schedule-not-acknowledged"),
        ({"ok": "true", "scheduled": True, "unit": UNIT}, "schedule-not-acknowledged"),
        ({"ok": True, "scheduled": True, "unit": hidden}, "unit-unavailable"),
        ({"ok": True, "scheduled": True, "unit": "existing", "already_running": True},
         "existing-unit-unidentified"),
        ({"ok": True, "scheduled": True, "unit": UNIT + "\n" + hidden}, "unit-unavailable"),
        ({"ok": True, "scheduled": True, "unit": UNIT, "already_running": True}, "unit-unavailable"),
    ]:
        line = agent._upgrade_diagnostic_line("result-ready", REQUEST, {**result, "raw": hidden, "token": hidden})
        assert line == (
            f"worker-upgrade-diagnostic phase=result-ready request_id={REQUEST} "
            f"kind={kind} evidence=agent-schedule-result-only"
        )
        assert hidden not in line
    for bad in [None, hidden, REQUEST + "\n" + hidden, REQUEST.upper(), "cmd_" + "a" * 33]:
        assert agent._upgrade_diagnostic_line("received", bad) == ""


def test_upgrade_diagnostic_output_failure_cannot_fail_command():
    for error in (OSError("fixture journal unavailable"), ValueError("fixture closed output")):
        with patch("builtins.print", side_effect=error):
            agent._emit_upgrade_diagnostic("received", REQUEST)


def test_actual_agent_loop_records_upgrade_receipt_around_existing_execution_and_transport():
    source = (ROOT / "scripts" / "linux_worker_agent.py").read_text(encoding="utf-8")
    main = source.split("async def main() -> None:", 1)[1]
    receive = 'if command == "upgrade_worker":\n                        _emit_upgrade_diagnostic("received", request_id)'
    ready = 'if command == "upgrade_worker":\n                        _emit_upgrade_diagnostic("result-ready", request_id, result)'
    sent = 'if command == "upgrade_worker":\n                        _emit_upgrade_diagnostic("result-send-returned", request_id)'
    command = main.index("result = await asyncio.to_thread(")
    send = main.index("await ws.send(", command)
    assert main.index(receive) < command < main.index(ready) < send < main.index(sent)
    assert main.count('if command == "upgrade_worker":') == 3
