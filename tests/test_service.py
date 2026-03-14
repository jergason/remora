from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from remora.capture import CaptureBatch
from remora.config import Settings
from remora.service import ContextService, _FrameFingerprint

from tests._helpers import make_frame


class FakeStore:
    def __init__(self) -> None:
        self.inserted_frames = []
        self.capture_cycles = []

    def latest_frames(self, limit: int = 128):  # pragma: no cover - only used by service.start
        return []

    def insert_frame(self, frame):
        self.inserted_frames.append(frame)
        return len(self.inserted_frames)

    def insert_capture_cycle(self, **kwargs):
        self.capture_cycles.append(kwargs)


@dataclass
class FakeCapture:
    batch: CaptureBatch

    def collect_batch(self) -> CaptureBatch:
        return self.batch


def test_is_duplicate_requires_matching_recent_delta() -> None:
    settings = Settings(dedupe_window_seconds=30)
    store = FakeStore()
    service = ContextService(settings=settings, store=store, capture=None)

    previous_time = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    service._last_by_display[1] = _FrameFingerprint(
        text_hash="same",
        app_name="Cursor",
        is_focused_display=True,
        frame_kind="delta",
        captured_at=previous_time,
    )

    duplicate = make_frame(
        captured_at=previous_time + timedelta(seconds=10),
        display_id=1,
        frame_kind="delta",
        text_hash="same",
        app_name="Cursor",
        is_focused_display=True,
    )
    not_duplicate = make_frame(
        captured_at=previous_time + timedelta(seconds=40),
        display_id=1,
        frame_kind="delta",
        text_hash="same",
        app_name="Cursor",
        is_focused_display=True,
    )

    assert service._is_duplicate(duplicate) is True
    assert service._is_duplicate(not_duplicate) is False
    assert service._is_duplicate(make_frame(frame_kind="keyframe", text_hash="same", display_id=1)) is False


def test_capture_once_records_empty_cycle_when_no_frames() -> None:
    captured_at = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    batch = CaptureBatch(
        captured_at=captured_at,
        displays_targeted=2,
        focused_display_id=1,
        focused_app_name="Cursor",
        keyframes=0,
        deltas=0,
        skipped=1,
        skipped_low_change=1,
        skipped_low_text=0,
        frames=[],
    )

    store = FakeStore()
    service = ContextService(
        settings=Settings(dedupe_window_seconds=30),
        store=store,
        capture=FakeCapture(batch),
    )

    service._capture_once()

    assert service.stats.captures_total == 1
    assert service.stats.skipped_total == 1
    assert service.stats.last_displays_seen == 2
    assert len(store.inserted_frames) == 0
    assert len(store.capture_cycles) == 1
    assert store.capture_cycles[0]["stored"] == 0
    assert store.capture_cycles[0]["duplicates"] == 0


def test_capture_once_drops_duplicate_and_persists_unique_frame() -> None:
    captured_at = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    duplicate_frame = make_frame(
        captured_at=captured_at,
        display_id=1,
        frame_kind="delta",
        text_hash="same-hash",
        is_focused_display=False,
        app_name="Cursor",
    )
    unique_focused_frame = make_frame(
        captured_at=captured_at,
        display_id=2,
        frame_kind="delta",
        text_hash="different-hash",
        is_focused_display=True,
        app_name="Cursor",
    )
    batch = CaptureBatch(
        captured_at=captured_at,
        displays_targeted=2,
        focused_display_id=2,
        focused_app_name="Cursor",
        keyframes=0,
        deltas=2,
        skipped=0,
        skipped_low_change=0,
        skipped_low_text=0,
        frames=[duplicate_frame, unique_focused_frame],
    )

    store = FakeStore()
    service = ContextService(
        settings=Settings(dedupe_window_seconds=30),
        store=store,
        capture=FakeCapture(batch),
    )
    service._last_by_display[1] = _FrameFingerprint(
        text_hash="same-hash",
        app_name="Cursor",
        is_focused_display=False,
        frame_kind="delta",
        captured_at=captured_at - timedelta(seconds=5),
    )

    service._capture_once()

    assert len(store.inserted_frames) == 1
    assert store.inserted_frames[0].display_id == 2
    assert len(store.capture_cycles) == 1
    assert store.capture_cycles[0]["duplicates"] == 1
    assert store.capture_cycles[0]["stored"] == 1
    assert service.stats.stored_total == 1
    assert service.stats.skipped_total == 1
    assert service.stats.last_focused_display_id == 2
    assert service.stats.last_focused_app_name == "Cursor"
