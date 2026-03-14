from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Iterator

from remora.models import ActivityFrame
from remora.timeutil import day_bounds_utc

FRAME_COLUMNS = """
id,
captured_at,
frame_kind,
keyframe_group,
change_ratio,
ocr_scope,
changed_regions_json,
display_id,
display_name,
is_primary_display,
is_focused_display,
focused_app_name,
focused_window_title,
app_name,
window_title,
ocr_text,
text_hash,
token_count,
terminal_context_json
"""


SCHEMA = """
CREATE TABLE IF NOT EXISTS frames (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    captured_at TEXT NOT NULL,
    frame_kind TEXT NOT NULL DEFAULT 'keyframe',
    keyframe_group TEXT NOT NULL DEFAULT 'legacy',
    change_ratio REAL NOT NULL DEFAULT 1.0,
    ocr_scope TEXT NOT NULL DEFAULT 'full',
    changed_regions_json TEXT,
    display_id INTEGER NOT NULL DEFAULT 1,
    display_name TEXT,
    is_primary_display INTEGER NOT NULL DEFAULT 1,
    is_focused_display INTEGER NOT NULL DEFAULT 1,
    focused_app_name TEXT,
    focused_window_title TEXT,
    app_name TEXT,
    window_title TEXT,
    ocr_text TEXT NOT NULL,
    text_hash TEXT NOT NULL,
    token_count INTEGER NOT NULL,
    terminal_context_json TEXT
);

CREATE TABLE IF NOT EXISTS capture_cycles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    captured_at TEXT NOT NULL,
    displays_targeted INTEGER NOT NULL,
    keyframes INTEGER NOT NULL,
    deltas INTEGER NOT NULL,
    skipped INTEGER NOT NULL,
    duplicates INTEGER NOT NULL,
    stored INTEGER NOT NULL,
    focused_display_id INTEGER,
    focused_app_name TEXT
);

CREATE INDEX IF NOT EXISTS idx_frames_captured_at ON frames(captured_at);
CREATE INDEX IF NOT EXISTS idx_frames_text_hash ON frames(text_hash);
CREATE INDEX IF NOT EXISTS idx_frames_app_name ON frames(app_name);
CREATE INDEX IF NOT EXISTS idx_frames_display_capture ON frames(display_id, captured_at);
CREATE INDEX IF NOT EXISTS idx_frames_focus_capture ON frames(is_focused_display, captured_at);
CREATE INDEX IF NOT EXISTS idx_capture_cycles_captured_at ON capture_cycles(captured_at);
"""


MIGRATIONS: dict[str, str] = {
    "frame_kind": "ALTER TABLE frames ADD COLUMN frame_kind TEXT NOT NULL DEFAULT 'keyframe'",
    "keyframe_group": "ALTER TABLE frames ADD COLUMN keyframe_group TEXT NOT NULL DEFAULT 'legacy'",
    "change_ratio": "ALTER TABLE frames ADD COLUMN change_ratio REAL NOT NULL DEFAULT 1.0",
    "ocr_scope": "ALTER TABLE frames ADD COLUMN ocr_scope TEXT NOT NULL DEFAULT 'full'",
    "changed_regions_json": "ALTER TABLE frames ADD COLUMN changed_regions_json TEXT",
    "display_id": "ALTER TABLE frames ADD COLUMN display_id INTEGER NOT NULL DEFAULT 1",
    "display_name": "ALTER TABLE frames ADD COLUMN display_name TEXT",
    "is_primary_display": "ALTER TABLE frames ADD COLUMN is_primary_display INTEGER NOT NULL DEFAULT 1",
    "is_focused_display": "ALTER TABLE frames ADD COLUMN is_focused_display INTEGER NOT NULL DEFAULT 1",
    "focused_app_name": "ALTER TABLE frames ADD COLUMN focused_app_name TEXT",
    "focused_window_title": "ALTER TABLE frames ADD COLUMN focused_window_title TEXT",
    "terminal_context_json": "ALTER TABLE frames ADD COLUMN terminal_context_json TEXT",
}


class SQLiteStore:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        try:
            yield connection
        finally:
            connection.close()

    def _init_db(self) -> None:
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode=WAL;")
            connection.execute("PRAGMA synchronous=NORMAL;")
            connection.executescript(SCHEMA)
            self._apply_migrations(connection)
            connection.commit()

    def _apply_migrations(self, connection: sqlite3.Connection) -> None:
        rows = connection.execute("PRAGMA table_info(frames)").fetchall()
        existing_columns = {str(row["name"]) for row in rows}

        for column_name, ddl in MIGRATIONS.items():
            if column_name in existing_columns:
                continue
            connection.execute(ddl)

        connection.execute(
            """
            UPDATE frames
            SET focused_app_name = app_name
            WHERE focused_app_name IS NULL AND app_name IS NOT NULL
            """
        )
        connection.execute(
            """
            UPDATE frames
            SET focused_window_title = window_title
            WHERE focused_window_title IS NULL AND window_title IS NOT NULL
            """
        )
        connection.execute(
            """
            UPDATE frames
            SET keyframe_group = CAST(id AS TEXT)
            WHERE keyframe_group IS NULL OR keyframe_group = ''
            """
        )
        connection.execute("CREATE INDEX IF NOT EXISTS idx_frames_keyframe_group ON frames(keyframe_group)")

    def insert_frame(self, frame: ActivityFrame) -> int:
        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT INTO frames(
                    captured_at,
                    frame_kind,
                    keyframe_group,
                    change_ratio,
                    ocr_scope,
                    changed_regions_json,
                    display_id,
                    display_name,
                    is_primary_display,
                    is_focused_display,
                    focused_app_name,
                    focused_window_title,
                    app_name,
                    window_title,
                    ocr_text,
                    text_hash,
                    token_count,
                    terminal_context_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    frame.captured_at.isoformat(),
                    frame.frame_kind,
                    frame.keyframe_group,
                    frame.change_ratio,
                    frame.ocr_scope,
                    frame.changed_regions_json,
                    frame.display_id,
                    frame.display_name,
                    int(frame.is_primary_display),
                    int(frame.is_focused_display),
                    frame.focused_app_name,
                    frame.focused_window_title,
                    frame.app_name,
                    frame.window_title,
                    frame.ocr_text,
                    frame.text_hash,
                    frame.token_count,
                    frame.terminal_context_json,
                ),
            )
            connection.commit()
            row_id = cursor.lastrowid
            if row_id is None:
                raise RuntimeError("sqlite did not return inserted row id")
            return int(row_id)

    def latest_frame(self) -> ActivityFrame | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT
                    {columns}
                FROM frames
                ORDER BY captured_at DESC
                LIMIT 1
                """.format(columns=FRAME_COLUMNS)
            ).fetchone()
        return _row_to_frame(row) if row else None

    def latest_frames(self, limit: int = 64) -> list[ActivityFrame]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT
                    {columns}
                FROM frames
                ORDER BY captured_at DESC
                LIMIT ?
                """.format(columns=FRAME_COLUMNS),
                (limit,),
            ).fetchall()
        return [_row_to_frame(row) for row in rows]

    def frames_for_day(self, day: date, limit: int = 5000, focused_only: bool = False) -> list[ActivityFrame]:
        start_utc, end_utc = day_bounds_utc(day)
        where_clause = "captured_at >= ? AND captured_at < ?"
        if focused_only:
            where_clause += " AND is_focused_display = 1"

        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT
                    {columns}
                FROM frames
                WHERE {where_clause}
                ORDER BY captured_at ASC
                LIMIT ?
                """.format(columns=FRAME_COLUMNS, where_clause=where_clause),
                (start_utc.isoformat(), end_utc.isoformat(), limit),
            ).fetchall()
        return [_row_to_frame(row) for row in rows]

    def search_frames(
        self,
        query: str,
        day: date | None,
        limit: int = 100,
        focused_only: bool = False,
    ) -> list[ActivityFrame]:
        like_value = f"%{query}%"
        base_filter = "ocr_text LIKE ?"
        if focused_only:
            base_filter += " AND is_focused_display = 1"

        with self._connect() as connection:
            if day is None:
                rows = connection.execute(
                    """
                    SELECT
                        {columns}
                    FROM frames
                    WHERE {base_filter}
                    ORDER BY captured_at DESC
                    LIMIT ?
                    """.format(columns=FRAME_COLUMNS, base_filter=base_filter),
                    (like_value, limit),
                ).fetchall()
            else:
                start_utc, end_utc = day_bounds_utc(day)
                day_filter = "captured_at >= ? AND captured_at < ? AND " + base_filter
                rows = connection.execute(
                    """
                    SELECT
                        {columns}
                    FROM frames
                    WHERE {day_filter}
                    ORDER BY captured_at DESC
                    LIMIT ?
                    """.format(columns=FRAME_COLUMNS, day_filter=day_filter),
                    (start_utc.isoformat(), end_utc.isoformat(), like_value, limit),
                ).fetchall()
        return [_row_to_frame(row) for row in rows]

    def insert_capture_cycle(
        self,
        captured_at: datetime,
        displays_targeted: int,
        keyframes: int,
        deltas: int,
        skipped: int,
        duplicates: int,
        stored: int,
        focused_display_id: int | None,
        focused_app_name: str | None,
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO capture_cycles(
                    captured_at,
                    displays_targeted,
                    keyframes,
                    deltas,
                    skipped,
                    duplicates,
                    stored,
                    focused_display_id,
                    focused_app_name
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    captured_at.isoformat(),
                    displays_targeted,
                    keyframes,
                    deltas,
                    skipped,
                    duplicates,
                    stored,
                    focused_display_id,
                    focused_app_name,
                ),
            )
            connection.commit()

    def capture_cycles_for_day(self, day: date, limit: int = 50000) -> list[dict]:
        start_utc, end_utc = day_bounds_utc(day)
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT
                    captured_at,
                    displays_targeted,
                    keyframes,
                    deltas,
                    skipped,
                    duplicates,
                    stored,
                    focused_display_id,
                    focused_app_name
                FROM capture_cycles
                WHERE captured_at >= ? AND captured_at < ?
                ORDER BY captured_at ASC
                LIMIT ?
                """,
                (start_utc.isoformat(), end_utc.isoformat(), limit),
            ).fetchall()
        return [dict(row) for row in rows]


def _row_to_frame(row: sqlite3.Row) -> ActivityFrame:
    return ActivityFrame(
        id=int(row["id"]),
        captured_at=datetime.fromisoformat(row["captured_at"]),
        frame_kind=str(row["frame_kind"]),
        keyframe_group=str(row["keyframe_group"]),
        change_ratio=float(row["change_ratio"]),
        ocr_scope=str(row["ocr_scope"]),
        changed_regions_json=row["changed_regions_json"],
        display_id=int(row["display_id"]),
        display_name=row["display_name"],
        is_primary_display=bool(int(row["is_primary_display"])),
        is_focused_display=bool(int(row["is_focused_display"])),
        focused_app_name=row["focused_app_name"],
        focused_window_title=row["focused_window_title"],
        app_name=row["app_name"],
        window_title=row["window_title"],
        ocr_text=row["ocr_text"],
        text_hash=row["text_hash"],
        token_count=int(row["token_count"]),
        terminal_context_json=row["terminal_context_json"],
    )
