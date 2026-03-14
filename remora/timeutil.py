from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone


def local_timezone():
    return datetime.now().astimezone().tzinfo or timezone.utc


def day_bounds_utc(day: date) -> tuple[datetime, datetime]:
    tz = local_timezone()
    start_local = datetime.combine(day, time.min, tzinfo=tz)
    end_local = start_local + timedelta(days=1)
    return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)


def parse_day_or_today(day_str: str | None) -> date:
    if not day_str:
        return datetime.now(local_timezone()).date()
    return date.fromisoformat(day_str)
