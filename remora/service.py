from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone

from remora.capture import CaptureBatch, ScreenCapture
from remora.config import Settings
from remora.models import ActivityFrame
from remora.storage import SQLiteStore

LOGGER = logging.getLogger(__name__)


@dataclass
class ServiceStats:
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    captures_total: int = 0
    stored_total: int = 0
    skipped_total: int = 0
    last_keyframes_seen: int = 0
    last_deltas_seen: int = 0
    last_skipped_seen: int = 0
    last_skipped_low_change_seen: int = 0
    last_skipped_low_text_seen: int = 0
    last_capture_at: datetime | None = None
    last_displays_seen: int = 0
    last_focused_display_id: int | None = None
    last_focused_app_name: str | None = None
    last_error: str | None = None


@dataclass(frozen=True)
class _FrameFingerprint:
    text_hash: str
    app_name: str | None
    is_focused_display: bool
    frame_kind: str
    captured_at: datetime


class ContextService:
    def __init__(self, settings: Settings, store: SQLiteStore, capture: ScreenCapture):
        self.settings = settings
        self.store = store
        self.capture = capture

        self.stats = ServiceStats()

        self._stop_event: asyncio.Event | None = None
        self._task: asyncio.Task | None = None

        self._last_by_display: dict[int, _FrameFingerprint] = {}

    def _trace(self, message: str, *args) -> None:
        if self.settings.capture_debug_logging:
            LOGGER.info(message, *args)
            return
        LOGGER.debug(message, *args)

    async def start(self) -> None:
        if self._task and not self._task.done():
            return

        latest_rows = self.store.latest_frames(limit=128)
        for frame in latest_rows:
            if frame.display_id in self._last_by_display:
                continue
            self._last_by_display[frame.display_id] = _FrameFingerprint(
                text_hash=frame.text_hash,
                app_name=frame.app_name,
                is_focused_display=frame.is_focused_display,
                frame_kind=frame.frame_kind,
                captured_at=frame.captured_at,
            )

        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self._run_loop())
        LOGGER.info("remora service started interval=%ss", self.settings.capture_interval_seconds)

    async def stop(self) -> None:
        if not self._task or not self._stop_event:
            return

        self._stop_event.set()
        await self._task
        LOGGER.info("remora service stopped")

    async def _run_loop(self) -> None:
        assert self._stop_event is not None

        while not self._stop_event.is_set():
            started = asyncio.get_running_loop().time()

            try:
                await asyncio.to_thread(self._capture_once)
            except Exception as exc:
                LOGGER.exception("capture loop failed")
                self.stats.last_error = str(exc)

            elapsed = asyncio.get_running_loop().time() - started
            sleep_seconds = max(0.0, self.settings.capture_interval_seconds - elapsed)

            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=sleep_seconds)
            except TimeoutError:
                pass

    def _capture_once(self) -> None:
        self.stats.captures_total += 1

        batch = self.capture.collect_batch()
        frames = batch.frames

        self._update_cycle_stats(batch)

        duplicates_count = 0
        stored_count = 0

        if not frames:
            self.stats.skipped_total += 1
            self.store.insert_capture_cycle(
                captured_at=batch.captured_at,
                displays_targeted=batch.displays_targeted,
                keyframes=batch.keyframes,
                deltas=batch.deltas,
                skipped=batch.skipped,
                duplicates=0,
                stored=0,
                focused_display_id=batch.focused_display_id,
                focused_app_name=batch.focused_app_name,
            )
            self._trace(
                "capture cycle had no storable frames focused_display=%s keyframes=%d deltas=%d skipped=%d",
                batch.focused_display_id,
                batch.keyframes,
                batch.deltas,
                batch.skipped,
            )
            return

        focused_frame = next((frame for frame in frames if frame.is_focused_display), None)
        if focused_frame is not None:
            self.stats.last_focused_display_id = focused_frame.display_id
            self.stats.last_focused_app_name = focused_frame.app_name

        latest_capture = max(frame.captured_at for frame in frames)

        for frame in frames:
            if self._is_duplicate(frame):
                self.stats.skipped_total += 1
                duplicates_count += 1
                self._trace(
                    "duplicate frame dropped display=%s kind=%s hash=%s",
                    frame.display_id,
                    frame.frame_kind,
                    frame.text_hash[:10],
                )
                continue

            self.store.insert_frame(frame)
            self._last_by_display[frame.display_id] = _FrameFingerprint(
                text_hash=frame.text_hash,
                app_name=frame.app_name,
                is_focused_display=frame.is_focused_display,
                frame_kind=frame.frame_kind,
                captured_at=frame.captured_at,
            )
            stored_count += 1

        self.store.insert_capture_cycle(
            captured_at=batch.captured_at,
            displays_targeted=batch.displays_targeted,
            keyframes=batch.keyframes,
            deltas=batch.deltas,
            skipped=batch.skipped,
            duplicates=duplicates_count,
            stored=stored_count,
            focused_display_id=self.stats.last_focused_display_id,
            focused_app_name=self.stats.last_focused_app_name,
        )

        self.stats.stored_total += stored_count
        self.stats.last_capture_at = latest_capture
        self.stats.last_error = None
        self._trace(
            "capture cycle persisted displays=%d keyframes=%d deltas=%d skipped=%d duplicates=%d stored=%d focused_display=%s",
            batch.displays_targeted,
            batch.keyframes,
            batch.deltas,
            batch.skipped,
            duplicates_count,
            stored_count,
            self.stats.last_focused_display_id,
        )

    def _update_cycle_stats(self, batch: CaptureBatch) -> None:
        self.stats.last_displays_seen = batch.displays_targeted
        self.stats.last_keyframes_seen = batch.keyframes
        self.stats.last_deltas_seen = batch.deltas
        self.stats.last_skipped_seen = batch.skipped
        self.stats.last_skipped_low_change_seen = batch.skipped_low_change
        self.stats.last_skipped_low_text_seen = batch.skipped_low_text
        if batch.focused_display_id is not None:
            self.stats.last_focused_display_id = batch.focused_display_id
        if batch.focused_app_name is not None:
            self.stats.last_focused_app_name = batch.focused_app_name

    def _is_duplicate(self, frame: ActivityFrame) -> bool:
        if frame.frame_kind == "keyframe":
            return False

        previous = self._last_by_display.get(frame.display_id)
        if previous is None:
            return False
        if previous.text_hash != frame.text_hash:
            return False
        if previous.frame_kind != frame.frame_kind:
            return False
        if previous.is_focused_display != frame.is_focused_display:
            return False
        if (previous.app_name or "") != (frame.app_name or ""):
            return False
        delta = (frame.captured_at - previous.captured_at).total_seconds()
        return delta < self.settings.dedupe_window_seconds
