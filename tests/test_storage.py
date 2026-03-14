from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
import remora.storage as storage_module
from remora.storage import SQLiteStore

from tests._helpers import make_frame


def test_insert_and_query_frames(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    day = date(2026, 1, 1)
    start_utc = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    end_utc = datetime(2026, 1, 2, 0, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(storage_module, "day_bounds_utc", lambda parsed_day: (start_utc, end_utc))

    store = SQLiteStore(tmp_path / "remora.db")

    frame_1 = make_frame(
        captured_at=start_utc + timedelta(hours=1),
        display_id=1,
        is_focused_display=True,
        app_name="Cursor",
        ocr_text="python unit tests",
    )
    frame_2 = make_frame(
        captured_at=start_utc + timedelta(hours=2),
        display_id=2,
        is_focused_display=False,
        app_name=None,
        window_title=None,
        ocr_text="slack channel backlog",
    )
    frame_3 = make_frame(
        captured_at=end_utc + timedelta(hours=1),
        display_id=3,
        app_name="Safari",
        ocr_text="outside selected day",
    )

    id_1 = store.insert_frame(frame_1)
    id_2 = store.insert_frame(frame_2)
    id_3 = store.insert_frame(frame_3)

    assert [id_1, id_2, id_3] == [1, 2, 3]

    latest = store.latest_frame()
    assert latest is not None
    assert latest.id == 3
    assert latest.display_id == 3

    latest_two = store.latest_frames(limit=2)
    assert [frame.id for frame in latest_two] == [3, 2]

    frames = store.frames_for_day(day, limit=10, focused_only=False)
    assert [frame.id for frame in frames] == [1, 2]

    focused_frames = store.frames_for_day(day, limit=10, focused_only=True)
    assert [frame.id for frame in focused_frames] == [1]

    scoped_search = store.search_frames("slack", day=day, limit=10, focused_only=False)
    assert [frame.id for frame in scoped_search] == [2]

    focused_search = store.search_frames("slack", day=day, limit=10, focused_only=True)
    assert focused_search == []

    global_search = store.search_frames("outside", day=None, limit=10, focused_only=False)
    assert [frame.id for frame in global_search] == [3]


def test_insert_and_query_capture_cycles(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    day = date(2026, 1, 1)
    start_utc = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    end_utc = datetime(2026, 1, 2, 0, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(storage_module, "day_bounds_utc", lambda parsed_day: (start_utc, end_utc))

    store = SQLiteStore(tmp_path / "cycles.db")

    store.insert_capture_cycle(
        captured_at=start_utc + timedelta(minutes=1),
        displays_targeted=2,
        keyframes=1,
        deltas=1,
        skipped=0,
        duplicates=0,
        stored=2,
        focused_display_id=1,
        focused_app_name="Cursor",
    )
    store.insert_capture_cycle(
        captured_at=start_utc + timedelta(minutes=2),
        displays_targeted=2,
        keyframes=0,
        deltas=1,
        skipped=1,
        duplicates=1,
        stored=1,
        focused_display_id=2,
        focused_app_name="Slack",
    )
    store.insert_capture_cycle(
        captured_at=end_utc + timedelta(minutes=1),
        displays_targeted=1,
        keyframes=1,
        deltas=0,
        skipped=0,
        duplicates=0,
        stored=1,
        focused_display_id=1,
        focused_app_name="Safari",
    )

    rows = store.capture_cycles_for_day(day)

    assert len(rows) == 2
    assert rows[0]["focused_app_name"] == "Cursor"
    assert rows[1]["duplicates"] == 1


def test_migrations_backfill_focused_fields_from_legacy_columns(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"

    with sqlite3.connect(db_path) as connection:
        connection.execute(
            """
            CREATE TABLE frames (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                captured_at TEXT NOT NULL,
                display_id INTEGER NOT NULL DEFAULT 1,
                is_focused_display INTEGER NOT NULL DEFAULT 1,
                app_name TEXT,
                window_title TEXT,
                ocr_text TEXT NOT NULL,
                text_hash TEXT NOT NULL,
                token_count INTEGER NOT NULL
            )
            """
        )
        connection.execute(
            """
            INSERT INTO frames(
                captured_at,
                display_id,
                is_focused_display,
                app_name,
                window_title,
                ocr_text,
                text_hash,
                token_count
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc).isoformat(),
                1,
                1,
                "Cursor",
                "main.py",
                "legacy row",
                "abc123",
                2,
            ),
        )
        connection.commit()

    store = SQLiteStore(db_path)
    latest = store.latest_frame()

    assert latest is not None
    assert latest.focused_app_name == "Cursor"
    assert latest.focused_window_title == "main.py"
    assert latest.frame_kind == "keyframe"
    assert latest.keyframe_group
