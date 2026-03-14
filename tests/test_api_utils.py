from __future__ import annotations

from datetime import date, timezone

import pytest
import remora.api as api_module
from fastapi import HTTPException
from remora.api import _capture_metrics_response, _frame_to_dict, _parse_changed_regions, _parse_day, _parse_json_object

from tests._helpers import make_frame


def test_parse_day_returns_date_for_valid_input() -> None:
    assert _parse_day("2026-03-13") == date(2026, 3, 13)


def test_parse_day_raises_http_400_for_invalid_input() -> None:
    with pytest.raises(HTTPException) as exc_info:
        _parse_day("03/13/2026")

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "invalid day, expected YYYY-MM-DD"


def test_parse_changed_regions_only_accepts_json_list() -> None:
    assert _parse_changed_regions(None) is None
    assert _parse_changed_regions("not-json") is None
    assert _parse_changed_regions('{"x":1}') is None
    assert _parse_changed_regions('[{"x":1,"y":2,"width":3,"height":4}]') == [{"x": 1, "y": 2, "width": 3, "height": 4}]


def test_parse_json_object_only_accepts_json_object() -> None:
    assert _parse_json_object(None) is None
    assert _parse_json_object("not-json") is None
    assert _parse_json_object('[{"x":1}]') is None
    assert _parse_json_object('{"x":1,"name":"pane"}') == {"x": 1, "name": "pane"}


def test_frame_to_dict_includes_parsed_changed_regions() -> None:
    frame = make_frame(
        changed_regions_json='[{"x":1,"y":2,"width":3,"height":4}]',
        terminal_context_json='{"is_tmux":true,"session_name":"work"}',
    )

    payload = _frame_to_dict(frame)

    assert payload["changed_regions"] == [{"x": 1, "y": 2, "width": 3, "height": 4}]
    assert payload["terminal_context"] == {"is_tmux": True, "session_name": "work"}
    assert payload["frame_kind"] == "keyframe"
    assert payload["display_id"] == 1


def test_capture_metrics_response_aggregates_hourly_and_totals(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(api_module, "local_timezone", lambda: timezone.utc)

    rows = [
        {
            "captured_at": "2026-01-01T10:05:00+00:00",
            "displays_targeted": 2,
            "keyframes": 1,
            "deltas": 1,
            "skipped": 0,
            "duplicates": 0,
            "stored": 2,
        },
        {
            "captured_at": "2026-01-01T10:35:00+00:00",
            "displays_targeted": 2,
            "keyframes": 0,
            "deltas": 1,
            "skipped": 1,
            "duplicates": 1,
            "stored": 1,
        },
        {
            "captured_at": "2026-01-01T12:00:00+00:00",
            "displays_targeted": 1,
            "keyframes": 2,
            "deltas": 0,
            "skipped": 0,
            "duplicates": 0,
            "stored": 2,
        },
    ]

    payload = _capture_metrics_response("2026-01-01", rows)

    assert payload["date"] == "2026-01-01"
    assert payload["cycles"] == 3
    assert payload["totals"]["displays_targeted"] == 5
    assert payload["totals"]["keyframes"] == 3
    assert payload["totals"]["deltas"] == 2
    assert payload["totals"]["skipped"] == 1
    assert payload["totals"]["duplicates"] == 1
    assert payload["totals"]["stored"] == 5
    assert payload["totals"]["ratios"] == {
        "keyframe_ratio": 0.5,
        "delta_ratio": 0.3333,
        "skip_ratio": 0.1667,
        "stored_ratio_of_ocr": 1.0,
    }

    hourly = payload["hourly"]
    assert len(hourly) == 2
    assert sum(item["cycles"] for item in hourly) == 3
    assert all("ratios" in item for item in hourly)
