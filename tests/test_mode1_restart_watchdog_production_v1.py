"""The production user metering wrapper must forward restart-replay fences."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def test_production_entry_expires_persisted_mode1_recovery_without_replay(tmp_path: Path):
    script = r"""
import time
from app.entry import app
from fastapi.testclient import TestClient

rid="req_recovery_watchdog_1210"
protected="req_recovery_protected_1210"
key_id="key_recovery_watchdog_test"
telemetry=app.state.telemetry
journal=app.state.web_chat_event_journal

def recovering(request_id, deadline):
    return {
        "request_id":request_id,
        "response_id":"chatcmpl-"+request_id,
        "api_key_id":key_id,
        "web_chat_mode":True,
        "execution_mode":"mode1",
        "status":"recovering",
        "completion_chars":0,
        "response_text":"",
        "response_text_available":False,
        "diagnostics":{
            "web_chat_request_recovery":"awaiting-worker-terminal-replay",
            "web_chat_last_event_id":0,
            "web_chat_recovery_deadline_at":deadline,
        },
    }

with TestClient(app) as client:
    async def seed():
        await telemetry.upsert(recovering(rid,time.time()-180))
        assert telemetry.get(rid)["status"]=="recovering"
        assert any(row["request_id"]==rid for row in telemetry.recent(20))
    client.portal.call(seed)

    # Exercise the actual app.entry composed lifespan and its one-second
    # watchdog, not a direct call to the undecorated TelemetryStore.
    deadline=time.monotonic()+6
    while time.monotonic()<deadline:
        latest=client.portal.call(lambda:telemetry.get(rid))
        if latest["status"]=="stalled":
            break
        time.sleep(.1)
    assert latest["status"]=="stalled", latest
    assert latest["completion_chars"]==0
    assert latest["response_text"]==""
    assert latest["response_text_available"] is False
    assert latest["diagnostics"]["web_chat_request_recovery"]=="broker-state-lost-after-restart-grace-expired"
    # Journal append follows the terminal archive commit under the real loop.
    marker_deadline=time.monotonic()+3
    while time.monotonic()<marker_deadline:
        snapshot=client.portal.call(journal.snapshot,rid,key_id)
        if snapshot["terminal_status"]=="stalled":
            break
        time.sleep(.1)
    assert snapshot["terminal_status"]=="stalled", snapshot
    archived=telemetry.get_archived(rid)
    assert archived["status"]=="stalled"

    async def verify_fence():
        # The production wrapper may not discard the exact protected request
        # set. A replay finalizer that owns this ID must win the write race.
        row=recovering(protected,time.time()+120)
        await telemetry.upsert(row)
        attempted=await telemetry.upsert({**row,"status":"stalled"},
            protected_request_ids={protected})
        assert attempted["status"]=="recovering"
        assert telemetry.get(protected)["status"]=="recovering"
    client.portal.call(verify_fence)

print("production Mode 1 restart recovery watchdog passed")
"""
    env = os.environ.copy()
    env["CHAT2API_DATA_DIR"] = str(tmp_path / "isolated-watchdog")
    env["CHAT2API_API_KEY"] = "production-watchdog-test-key"
    env["CHAT2API_ADMIN_USERNAME"] = "watchdog-root"
    env["CHAT2API_ADMIN_PASSWORD"] = "watchdog-root-test-password"
    for name in ("WEB_CONCURRENCY", "UVICORN_WORKERS", "GUNICORN_WORKERS"):
        env.pop(name, None)
    result = subprocess.run(
        [sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[1],
        env=env, capture_output=True, text=True, timeout=120, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "production Mode 1 restart recovery watchdog passed" in result.stdout
