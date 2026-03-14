from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest
import remora.timeutil as timeutil


def test_day_bounds_utc_uses_local_timezone(monkeypatch: pytest.MonkeyPatch) -> None:
    eastern = timezone(timedelta(hours=-5))
    monkeypatch.setattr(timeutil, "local_timezone", lambda: eastern)

    start_utc, end_utc = timeutil.day_bounds_utc(date(2026, 1, 2))

    assert start_utc == datetime(2026, 1, 2, 5, 0, tzinfo=timezone.utc)
    assert end_utc == datetime(2026, 1, 3, 5, 0, tzinfo=timezone.utc)


def test_parse_day_or_today_parses_iso_day() -> None:
    assert timeutil.parse_day_or_today("2026-03-13") == date(2026, 3, 13)


def test_parse_day_or_today_defaults_to_today() -> None:
    before = datetime.now(timeutil.local_timezone()).date()
    parsed = timeutil.parse_day_or_today(None)
    after = datetime.now(timeutil.local_timezone()).date()
    assert before <= parsed <= after


def test_parse_day_or_today_rejects_invalid_string() -> None:
    with pytest.raises(ValueError):
        timeutil.parse_day_or_today("03/13/2026")
