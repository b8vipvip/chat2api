from datetime import datetime, timezone
import uuid
import pytest
from app.dot_calendar_v1 import initial_calendar,next_calendar
from app.dot_v1 import DotStore,DotGoal


def stamp(value):
    return datetime.fromisoformat(value).replace(tzinfo=timezone.utc).timestamp()


def test_daily_dst_keeps_wall_time_and_skips_gap():
    zone="America/Los_Angeles"
    start="2026-03-07T02:30"
    first=initial_calendar(zone,start,86400,stamp("2026-03-07T00:00"))
    assert first==stamp("2026-03-07T10:30")
    assert next_calendar(zone,start,86400,first)==stamp("2026-03-09T09:30")
    with pytest.raises(ValueError,match="does not exist"):
        initial_calendar(zone,"2026-03-08T02:30",86400,first)


def test_fall_back_once_weekly_preserves_weekday():
    zone="America/Los_Angeles"
    start="2026-10-25T01:30"
    first=stamp("2026-10-25T08:30")
    repeated=next_calendar(zone,start,604800,first)
    assert repeated==stamp("2026-11-01T08:30")
    assert next_calendar(zone,start,604800,repeated)==stamp("2026-11-08T09:30")
    with pytest.raises(ValueError):
        initial_calendar("Invalid/Zone",start,604800,first-60)


def test_calendar_persists_and_successor_is_atomic(tmp_path,monkeypatch):
    import app.dot_v1 as dot
    now=[stamp("2026-03-07T00:00")]
    monkeypatch.setattr(dot.time,"time",lambda:now[0])
    store=DotStore(tmp_path)
    task=store.create("a",DotGoal(goal="test",model="default",idempotency_key=uuid.uuid4()))
    scheduled=store.schedule("a",task["id"],0,86400,"America/Los_Angeles","2026-03-07T02:30")
    now[0]=scheduled["run_at"]
    running=DotStore(tmp_path).claim("a",task["id"],scheduled=True)
    done=store.finish("a",task["id"],running["request_id"],"completed","ok")
    child=next(row for row in store.list("a") if row["id"]==done["successor_id"])
    assert child["run_at"]==stamp("2026-03-09T09:30")
    assert child["calendar_zone"]=="America/Los_Angeles"
    assert child["calendar_start"]=="2026-03-07T02:30"
    with pytest.raises(ValueError):
        store.finish("a",task["id"],running["request_id"],"completed","duplicate")
