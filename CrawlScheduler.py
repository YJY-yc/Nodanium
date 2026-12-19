import json
import re
from datetime import datetime, timedelta
from typing import Any, Dict, Optional


def compute_next_run(schedule: Dict[str, Any], now: Optional[datetime] = None) -> Optional[str]:
    now = now or datetime.now()
    kind = schedule.get("kind", "interval")
    if kind == "interval":
        secs = int(schedule.get("interval_secs") or 0)
        if secs <= 0:
            return None
        return (now + timedelta(seconds=secs)).isoformat(timespec="seconds")
    if kind in ("daily", "weekly"):
        return _next_fixed(schedule, now)
    if kind == "cron":
        return _next_cron(str(schedule.get("cron") or ""), now)
    return None


def _parse_hhmm(text: str):
    try:
        h, m = str(text).split(":")
        return int(h), int(m)
    except Exception:
        return 3, 0


def _weekdays(text: str):
    out = set()
    for p in str(text or "1,2,3,4,5,6,7").replace(" ", "").split(","):
        if p.isdigit():
            out.add(int(p) % 7)
    return out or {0, 1, 2, 3, 4, 5, 6}


def _next_fixed(schedule: Dict[str, Any], now: datetime) -> Optional[str]:
    h, m = _parse_hhmm(schedule.get("time_of_day", "03:00"))
    weekdays = _weekdays(schedule.get("weekdays", "1,2,3,4,5,6,7"))
    for offset in range(0, 15):
        day = now + timedelta(days=offset)
        if schedule.get("kind") == "weekly" and (day.isoweekday() % 7) not in weekdays:
            continue
        cand = day.replace(hour=h, minute=m, second=0, microsecond=0)
        if cand > now:
            return cand.isoformat(timespec="seconds")
    return None


def _next_cron(expr: str, now: datetime) -> Optional[str]:
    parts = expr.split()
    if len(parts) < 5:
        return None
    minutes = _cron_field(parts[0], 0, 59)
    hours = _cron_field(parts[1], 0, 23)
    days = _cron_field(parts[2], 1, 31)
    months = _cron_field(parts[3], 1, 12)
    weekdays = _cron_field(parts[4], 0, 6)
    if not (minutes and hours and days and months and weekdays):
        return None
    base = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
    limit = int(60 * 24 * 366)
    cur = base
    for _ in range(limit):
        if cur.month not in months:
            if cur.month == 12:
                cur = cur.replace(year=cur.year + 1, month=1, day=1, hour=0, minute=0)
            else:
                cur = cur.replace(month=cur.month + 1, day=1, hour=0, minute=0)
            continue
        if cur.day not in days or ((cur.weekday() + 1) % 7) not in weekdays:
            cur = (cur + timedelta(days=1)).replace(hour=0, minute=0)
            continue
        if cur.hour not in hours:
            cur = (cur + timedelta(hours=1)).replace(minute=0)
            continue
        if cur.minute not in minutes:
            cur = cur + timedelta(minutes=1)
            continue
        return cur.isoformat(timespec="seconds")
    return None


def _cron_field(field: str, lo: int, hi: int):
    vals = set()
    for part in field.split(","):
        part = part.strip()
        if not part:
            continue
        step = 1
        if "/" in part:
            part, st = part.split("/", 1)
            try:
                step = max(1, int(st))
            except ValueError:
                return set()
        if part == "*":
            start, end = lo, hi
        elif "-" in part:
            try:
                start, end = (int(x) for x in part.split("-", 1))
            except ValueError:
                return set()
        else:
            try:
                start = end = int(part)
            except ValueError:
                return set()
        for v in range(start, end + 1, step):
            if lo <= v <= hi:
                vals.add(v)
    return vals


def due_schedules(schedules):
    now = datetime.now().isoformat(timespec="seconds")
    due = []
    for s in schedules:
        if not s.get("enabled"):
            continue
        nr = s.get("next_run")
        if not nr:
            due.append((s, compute_next_run(s)))
        elif nr <= now:
            due.append((s, compute_next_run(s)))
    return due
