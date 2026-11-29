"""Wall-clock recurrence with explicit IANA timezone and deterministic DST."""
from datetime import datetime, timedelta, timezone
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

LOCAL = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}")


def parse_calendar(zone, local):
    if (not isinstance(zone,str) or not 1<=len(zone)<=100 or
            not isinstance(local,str) or not LOCAL.fullmatch(local)):
        raise ValueError("Invalid calendar timezone or local datetime")
    try:
        return ZoneInfo(zone),datetime.fromisoformat(local)
    except (ValueError,ZoneInfoNotFoundError) as exc:
        raise ValueError("Invalid calendar timezone or local datetime") from exc


def occurrence(zone, local):
    """Return earliest valid instant on an ambiguous wall clock; skip gaps."""
    valid = []
    for fold in (0,1):
        aware = local.replace(tzinfo=zone,fold=fold)
        stamp = aware.timestamp()
        if datetime.fromtimestamp(stamp,zone).replace(tzinfo=None) == local:
            valid.append(stamp)
    return min(valid) if valid else None


def initial_calendar(zone, local, interval, now):
    if interval not in (86400,604800):
        raise ValueError("Calendar recurrence requires daily or weekly interval")
    tz, wall = parse_calendar(zone,local)
    first = occurrence(tz,wall)
    if first is None:
        raise ValueError("Local time does not exist due to DST")
    if first < now or first > now + 30*86400:
        raise ValueError("First occurrence must be within the next 30 days")
    return first


def next_calendar(zone, local, interval, after):
    tz, anchor = parse_calendar(zone,local)
    days = interval//86400
    if days not in (1,7):
        raise ValueError("Invalid recurrence")
    # Preserve original local date, time and weekday. Skip missed slots, never
    # replay a backlog; DST gaps are skipped, repeated hours run once.
    local_now = datetime.fromtimestamp(after,tz).replace(tzinfo=None)
    offset = max(0,(local_now.date()-anchor.date()).days//days)
    for i in range(offset,offset+4):
        candidate = anchor + timedelta(days=i*days)
        stamp = occurrence(tz,candidate)
        if stamp is not None and stamp > after:
            return stamp
    raise ValueError("No valid calendar occurrence")
