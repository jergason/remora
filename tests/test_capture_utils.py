from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
import remora.capture as capture
from PIL import Image
from remora.capture import (
    TMUX_FIELD_SEPARATOR,
    DisplayInfo,
    ScreenCapture,
    WindowBounds,
    _capture_focus_snapshot,
    _detect_changed_regions,
    _DisplayCaptureState,
    _focused_display_from_bounds,
    _focused_display_from_text,
    _main_display_id,
    _parse_tmux_panes,
    _pixel_change_ratio,
    _redact_sensitive_text,
    _select_tmux_window,
    _terminal_context_json,
)
from remora.config import Settings


def _display(
    index: int,
    *,
    x: float,
    y: float,
    width: float,
    height: float,
    is_main: bool = False,
    name: str | None = None,
) -> DisplayInfo:
    return DisplayInfo(index=index, name=name, x=x, y=y, width=width, height=height, is_main=is_main)


def test_pixel_change_ratio_is_one_for_first_frame() -> None:
    current = Image.new("L", (10, 10), 0)
    assert _pixel_change_ratio(current, None, intensity_threshold=24) == 1.0


def test_pixel_change_ratio_reflects_changed_pixels() -> None:
    previous = Image.new("L", (10, 10), 0)
    current = Image.new("L", (10, 10), 0)
    current.putpixel((0, 0), 255)

    ratio = _pixel_change_ratio(current, previous, intensity_threshold=24)

    assert ratio == pytest.approx(0.01)


def test_detect_changed_regions_returns_full_frame_when_no_previous() -> None:
    current = Image.new("L", (8, 8), 0)
    regions = _detect_changed_regions(
        current_gray=current,
        previous_gray=None,
        intensity_threshold=24,
        grid_rows=2,
        grid_cols=2,
        tile_change_ratio=0.05,
        max_regions=8,
    )
    assert regions == [(0, 0, 8, 8)]


def test_detect_changed_regions_finds_single_changed_tile() -> None:
    previous = Image.new("L", (8, 8), 0)
    current = Image.new("L", (8, 8), 0)
    for x in range(0, 4):
        for y in range(0, 4):
            current.putpixel((x, y), 255)

    regions = _detect_changed_regions(
        current_gray=current,
        previous_gray=previous,
        intensity_threshold=10,
        grid_rows=2,
        grid_cols=2,
        tile_change_ratio=0.5,
        max_regions=8,
    )

    assert regions == [(0, 0, 4, 4)]


def test_detect_changed_regions_unions_when_above_region_limit() -> None:
    previous = Image.new("L", (8, 8), 0)
    current = Image.new("L", (8, 8), 255)

    regions = _detect_changed_regions(
        current_gray=current,
        previous_gray=previous,
        intensity_threshold=10,
        grid_rows=2,
        grid_cols=2,
        tile_change_ratio=0.05,
        max_regions=2,
    )

    assert regions == [(0, 0, 8, 8)]


def test_focused_display_from_bounds_uses_window_center() -> None:
    displays = [
        _display(1, x=0, y=0, width=100, height=100, is_main=True),
        _display(2, x=100, y=0, width=100, height=100),
    ]
    window = WindowBounds(x=120, y=10, width=20, height=20)

    assert _focused_display_from_bounds(window, displays) == 2
    assert _focused_display_from_bounds(None, displays) is None


def test_focused_display_from_text_prefers_title_matches() -> None:
    matched = _focused_display_from_text(
        focused_window_title="team sync",
        focused_app_name="Slack",
        text_by_display={
            1: "python tests in cursor",
            2: "slack team sync messages",
        },
    )

    assert matched == 2
    assert _focused_display_from_text(None, None, {1: "anything"}) is None


def test_main_display_id_falls_back_to_first_then_one() -> None:
    displays = [
        _display(3, x=0, y=0, width=100, height=100, is_main=False),
        _display(7, x=100, y=0, width=100, height=100, is_main=False),
    ]
    assert _main_display_id(displays) == 3
    assert _main_display_id([]) == 1


def test_redact_sensitive_text_masks_common_pii_patterns() -> None:
    source = "email a@b.com ssn 123-45-6789 call +1 (555) 222-3333"
    redacted = _redact_sensitive_text(source)

    assert "<email>" in redacted
    assert "<ssn>" in redacted
    assert "<phone>" in redacted
    assert "a@b.com" not in redacted
    assert "123-45-6789" not in redacted


def test_classify_frame_kind_thresholds() -> None:
    settings = Settings(
        keyframe_interval_seconds=60,
        keyframe_min_change_ratio=0.2,
        delta_min_change_ratio=0.05,
    )
    screen_capture = ScreenCapture(settings)
    state = _DisplayCaptureState(
        previous_gray=Image.new("L", (1, 1), 0),
        last_keyframe_at=datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc),
        keyframe_group="g0",
    )

    assert (
        screen_capture._classify_frame_kind(
            state=state,
            captured_at=datetime(2026, 1, 1, 12, 0, 10, tzinfo=timezone.utc),
            change_ratio=0.25,
            force_keyframe=False,
        )
        == "keyframe"
    )
    assert (
        screen_capture._classify_frame_kind(
            state=state,
            captured_at=datetime(2026, 1, 1, 12, 0, 10, tzinfo=timezone.utc),
            change_ratio=0.08,
            force_keyframe=False,
        )
        == "delta"
    )
    assert (
        screen_capture._classify_frame_kind(
            state=state,
            captured_at=datetime(2026, 1, 1, 12, 0, 10, tzinfo=timezone.utc),
            change_ratio=0.01,
            force_keyframe=False,
        )
        == "skip"
    )
    assert (
        screen_capture._classify_frame_kind(
            state=state,
            captured_at=datetime(2026, 1, 1, 12, 1, 1, tzinfo=timezone.utc),
            change_ratio=0.0,
            force_keyframe=False,
        )
        == "keyframe"
    )


def test_capture_focus_snapshot_parses_jxa_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = json.dumps(
        {
            "screens": [
                {
                    "index": 1,
                    "name": "Built-in",
                    "x": 0,
                    "y": 0,
                    "width": 1728,
                    "height": 1117,
                    "isMain": True,
                }
            ],
            "focusedAppName": "Cursor",
            "focusedWindowTitle": "main.py",
            "focusedWindow": {"x": 10, "y": 20, "width": 800, "height": 600},
        }
    )
    monkeypatch.setattr(
        capture.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout=payload),
    )

    snapshot = _capture_focus_snapshot()

    assert snapshot.focused_app_name == "Cursor"
    assert snapshot.focused_window_title == "main.py"
    assert snapshot.focused_window_bounds is not None
    assert snapshot.focused_window_bounds.width == 800
    assert len(snapshot.displays) == 1
    assert snapshot.displays[0].index == 1


def test_capture_focus_snapshot_returns_empty_on_invalid_json(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        capture.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout="not-json"),
    )

    snapshot = _capture_focus_snapshot()

    assert snapshot.focused_app_name is None
    assert snapshot.focused_window_title is None
    assert snapshot.focused_window_bounds is None
    assert snapshot.displays == []


def test_parse_tmux_panes_parses_formatted_rows() -> None:
    line = TMUX_FIELD_SEPARATOR.join(
        [
            "work",
            "1",
            "3",
            "editor",
            "@8",
            "1",
            "%12",
            "0",
            "1",
            "4321",
            "nvim",
            "/workspace/remora",
            "vim",
            "1710480000",
        ]
    )
    panes = _parse_tmux_panes(f"{line}\n")

    assert panes == [
        {
            "session_name": "work",
            "session_attached": 1,
            "window_index": 3,
            "window_name": "editor",
            "window_id": "@8",
            "window_active": 1,
            "pane_id": "%12",
            "pane_index": 0,
            "pane_active": 1,
            "pane_pid": 4321,
            "pane_current_command": "nvim",
            "pane_current_path": "/workspace/remora",
            "pane_title": "vim",
            "pane_activity": 1710480000,
        }
    ]


def test_select_tmux_window_prefers_attached_and_active() -> None:
    panes = [
        {
            "session_name": "detached",
            "session_attached": 0,
            "window_index": 1,
            "window_name": "old",
            "window_id": "@1",
            "window_active": 1,
            "pane_id": "%1",
            "pane_index": 0,
            "pane_active": 1,
            "pane_pid": 111,
            "pane_current_command": "bash",
            "pane_current_path": "/tmp",
            "pane_title": "old",
            "pane_activity": 10,
        },
        {
            "session_name": "work",
            "session_attached": 1,
            "window_index": 2,
            "window_name": "build",
            "window_id": "@2",
            "window_active": 1,
            "pane_id": "%2",
            "pane_index": 0,
            "pane_active": 1,
            "pane_pid": 222,
            "pane_current_command": "python",
            "pane_current_path": "/workspace/remora",
            "pane_title": "run",
            "pane_activity": 200,
        },
        {
            "session_name": "work",
            "session_attached": 1,
            "window_index": 2,
            "window_name": "build",
            "window_id": "@2",
            "window_active": 1,
            "pane_id": "%3",
            "pane_index": 1,
            "pane_active": 0,
            "pane_pid": 333,
            "pane_current_command": "node",
            "pane_current_path": "/workspace/drplt",
            "pane_title": "logs",
            "pane_activity": 190,
        },
    ]

    selected = _select_tmux_window(panes)

    assert selected is not None
    assert selected["session_name"] == "work"
    assert selected["window_index"] == 2
    assert selected["active_pane_id"] == "%2"
    assert selected["panes"] == [
        {
            "pane_id": "%2",
            "pane_index": 0,
            "is_active": True,
            "pid": 222,
            "current_command": "python",
            "current_path": "/workspace/remora",
            "title": "run",
        },
        {
            "pane_id": "%3",
            "pane_index": 1,
            "is_active": False,
            "pid": 333,
            "current_command": "node",
            "current_path": "/workspace/drplt",
            "title": "logs",
        },
    ]


def test_terminal_context_json_returns_none_for_non_terminal_app() -> None:
    assert _terminal_context_json("Arc") is None


def test_terminal_context_json_falls_back_when_tmux_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(capture, "_tmux_context_for_current_window", lambda: None)

    payload = _terminal_context_json("ghostty")

    assert payload is not None
    assert json.loads(payload) == {
        "terminal_app": "ghostty",
        "is_tmux": False,
    }
