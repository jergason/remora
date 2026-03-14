from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import pytesseract
from PIL import Image, ImageChops, ImageOps

from remora.config import Settings
from remora.models import ActivityFrame
from remora.textutil import normalize_ocr_text, tokenize

LOGGER = logging.getLogger(__name__)


EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
SSN_LIKE_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
PHONE_RE = re.compile(r"\b\+?\d[\d\s().-]{8,}\d\b")

TERMINAL_APP_NAMES = {
    "alacritty",
    "ghostty",
    "iterm2",
    "kitty",
    "terminal",
    "wezterm",
}

TMUX_FIELD_SEPARATOR = "\x1f"
TMUX_PANES_FORMAT = TMUX_FIELD_SEPARATOR.join(
    [
        "#{session_name}",
        "#{session_attached}",
        "#{window_index}",
        "#{window_name}",
        "#{window_id}",
        "#{window_active}",
        "#{pane_id}",
        "#{pane_index}",
        "#{pane_active}",
        "#{pane_pid}",
        "#{pane_current_command}",
        "#{pane_current_path}",
        "#{pane_title}",
        "#{pane_activity}",
    ]
)


Region = tuple[int, int, int, int]


FOCUS_AND_DISPLAY_JXA = """
ObjC.import("AppKit");

function _safeScreenName(screen) {
  try {
    return ObjC.unwrap(screen.localizedName);
  } catch (error) {
    return "";
  }
}

function run() {
  var payload = { screens: [] };
  var screens = $.NSScreen.screens.js;

  for (var index = 0; index < screens.length; index++) {
    var screen = screens[index];
    var frame = screen.frame;
    payload.screens.push({
      index: index + 1,
      name: _safeScreenName(screen),
      x: Number(frame.origin.x),
      y: Number(frame.origin.y),
      width: Number(frame.size.width),
      height: Number(frame.size.height),
      isMain: Boolean(screen.isEqual($.NSScreen.mainScreen))
    });
  }

  try {
    var systemEvents = Application("System Events");
    var frontProcess = systemEvents.applicationProcesses.whose({ frontmost: true })[0];
    payload.focusedAppName = frontProcess ? frontProcess.name() : "";
    payload.focusedWindowTitle = "";

    if (frontProcess && frontProcess.windows.length > 0) {
      var frontWindow = frontProcess.windows[0];
      payload.focusedWindowTitle = frontWindow.name() || "";
      var position = frontWindow.position();
      var size = frontWindow.size();
      payload.focusedWindow = {
        x: Number(position[0]),
        y: Number(position[1]),
        width: Number(size[0]),
        height: Number(size[1])
      };
    }
  } catch (error) {
    payload.focusedAppName = "";
    payload.focusedWindowTitle = "";
  }

  return JSON.stringify(payload);
}
"""


@dataclass(frozen=True)
class WindowBounds:
    x: float
    y: float
    width: float
    height: float


@dataclass(frozen=True)
class DisplayInfo:
    index: int
    name: str | None
    x: float
    y: float
    width: float
    height: float
    is_main: bool


@dataclass(frozen=True)
class FocusSnapshot:
    focused_app_name: str | None
    focused_window_title: str | None
    focused_window_bounds: WindowBounds | None
    displays: list[DisplayInfo]


@dataclass
class _DisplayCaptureState:
    previous_gray: Image.Image | None = None
    last_keyframe_at: datetime | None = None
    keyframe_group: str | None = None


@dataclass(frozen=True)
class _DisplayCaptureRecord:
    display: DisplayInfo
    frame_kind: str
    keyframe_group: str
    change_ratio: float
    ocr_scope: str
    changed_regions_json: str | None
    normalized_text: str
    text_hash: str
    token_count: int


@dataclass(frozen=True)
class _DisplayCaptureOutcome:
    record: _DisplayCaptureRecord | None
    status: str
    change_ratio: float
    regions_count: int
    ocr_chars: int
    ocr_ms: float


@dataclass(frozen=True)
class CaptureBatch:
    captured_at: datetime
    displays_targeted: int
    focused_display_id: int | None
    focused_app_name: str | None
    keyframes: int
    deltas: int
    skipped: int
    skipped_low_change: int
    skipped_low_text: int
    frames: list[ActivityFrame]


class ScreenCapture:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._state_by_display: dict[int, _DisplayCaptureState] = {}
        self._last_focus_context: tuple[str, str] | None = None
        self._last_focused_display_id: int | None = None

    def _trace_enabled(self) -> bool:
        return self.settings.capture_debug_logging or LOGGER.isEnabledFor(logging.DEBUG)

    def _trace(self, message: str, *args) -> None:
        if self.settings.capture_debug_logging:
            LOGGER.info(message, *args)
            return
        LOGGER.debug(message, *args)

    def collect_frames(self) -> list[ActivityFrame]:
        return self.collect_batch().frames

    def collect_batch(self) -> CaptureBatch:
        captured_at = datetime.now(timezone.utc)
        snapshot = _capture_focus_snapshot()
        app_name = snapshot.focused_app_name

        if self._trace_enabled():
            self._trace(
                "capture cycle start app=%s window=%s displays=%d open_fds=%s",
                snapshot.focused_app_name,
                snapshot.focused_window_title,
                len(snapshot.displays),
                _open_fd_count(),
            )

        if app_name and app_name in self.settings.ignore_apps:
            self._trace("capture skipped because app is ignored app=%s", app_name)
            return CaptureBatch(
                captured_at=captured_at,
                displays_targeted=0,
                focused_display_id=None,
                focused_app_name=app_name,
                keyframes=0,
                deltas=0,
                skipped=0,
                skipped_low_change=0,
                skipped_low_text=0,
                frames=[],
            )

        terminal_context_json = _terminal_context_json(snapshot.focused_app_name)

        displays = snapshot.displays or [
            DisplayInfo(index=1, name=None, x=0.0, y=0.0, width=0.0, height=0.0, is_main=True)
        ]
        focused_display_id = _focused_display_from_bounds(snapshot.focused_window_bounds, displays)
        focus_source = "bounds" if focused_display_id is not None else "unresolved"

        if not self.settings.capture_all_displays:
            display_id = focused_display_id or _main_display_id(displays)
            displays = [display for display in displays if display.index == display_id]
            if not displays:
                displays = [
                    DisplayInfo(
                        index=display_id,
                        name=None,
                        x=0.0,
                        y=0.0,
                        width=0.0,
                        height=0.0,
                        is_main=True,
                    )
                ]
            self._trace("single-display capture mode target_display=%s", display_id)

        focus_context = (snapshot.focused_app_name or "", snapshot.focused_window_title or "")
        focus_context_changed = self._last_focus_context is not None and self._last_focus_context != focus_context
        self._last_focus_context = focus_context

        records: list[_DisplayCaptureRecord] = []
        keyframes = 0
        deltas = 0
        skipped_low_change = 0
        skipped_low_text = 0

        for display in displays:
            state = self._state_by_display.setdefault(display.index, _DisplayCaptureState())
            screenshot_path = self._capture_display(captured_at, display.index)

            try:
                outcome = self._capture_display_record(
                    screenshot_path=screenshot_path,
                    display=display,
                    state=state,
                    captured_at=captured_at,
                    force_keyframe=(focus_context_changed and focused_display_id == display.index),
                )
            finally:
                if not self.settings.keep_screenshots:
                    screenshot_path.unlink(missing_ok=True)

            if outcome.status == "keyframe":
                keyframes += 1
            elif outcome.status == "delta":
                deltas += 1
            elif outcome.status == "skip_low_text":
                skipped_low_text += 1
            else:
                skipped_low_change += 1

            if outcome.record is not None:
                records.append(outcome.record)

            if self._trace_enabled():
                self._trace(
                    "capture display=%s status=%s change_ratio=%.5f regions=%d ocr_ms=%.1f chars=%d",
                    display.index,
                    outcome.status,
                    outcome.change_ratio,
                    outcome.regions_count,
                    outcome.ocr_ms,
                    outcome.ocr_chars,
                )

        if focused_display_id is None:
            focused_display_id = _focused_display_from_text(
                snapshot.focused_window_title,
                snapshot.focused_app_name,
                {record.display.index: record.normalized_text for record in records},
            )
            if focused_display_id is not None:
                focus_source = "ocr_text"
        if focused_display_id is None and self._last_focused_display_id is not None:
            visible_display_ids = {display.index for display in displays}
            if self._last_focused_display_id in visible_display_ids:
                focused_display_id = self._last_focused_display_id
                focus_source = "last_known"
        if focused_display_id is None:
            focused_display_id = _main_display_id(displays)
            focus_source = "main_display"
        self._last_focused_display_id = focused_display_id

        frames: list[ActivityFrame] = []
        for record in records:
            is_focused_display = record.display.index == focused_display_id

            frames.append(
                ActivityFrame(
                    id=None,
                    captured_at=captured_at,
                    frame_kind=record.frame_kind,
                    keyframe_group=record.keyframe_group,
                    change_ratio=record.change_ratio,
                    ocr_scope=record.ocr_scope,
                    changed_regions_json=record.changed_regions_json,
                    display_id=record.display.index,
                    display_name=record.display.name,
                    is_primary_display=record.display.is_main,
                    is_focused_display=is_focused_display,
                    focused_app_name=app_name,
                    focused_window_title=snapshot.focused_window_title,
                    app_name=app_name if is_focused_display else None,
                    window_title=snapshot.focused_window_title if is_focused_display else None,
                    ocr_text=record.normalized_text,
                    text_hash=record.text_hash,
                    token_count=record.token_count,
                    terminal_context_json=terminal_context_json,
                )
            )

            if self._trace_enabled():
                self._trace(
                    "frame ready display=%s kind=%s scope=%s focused=%s tokens=%d hash=%s",
                    record.display.index,
                    record.frame_kind,
                    record.ocr_scope,
                    is_focused_display,
                    record.token_count,
                    record.text_hash[:10],
                )

        batch = CaptureBatch(
            captured_at=captured_at,
            displays_targeted=len(displays),
            focused_display_id=focused_display_id,
            focused_app_name=app_name,
            keyframes=keyframes,
            deltas=deltas,
            skipped=(skipped_low_change + skipped_low_text),
            skipped_low_change=skipped_low_change,
            skipped_low_text=skipped_low_text,
            frames=frames,
        )

        if self._trace_enabled():
            self._trace(
                "capture cycle done displays=%d focused_display=%s source=%s keyframes=%d deltas=%d skipped=%d stored_candidates=%d",
                batch.displays_targeted,
                batch.focused_display_id,
                focus_source,
                batch.keyframes,
                batch.deltas,
                batch.skipped,
                len(batch.frames),
            )

        return batch

    def _capture_display_record(
        self,
        screenshot_path: Path,
        display: DisplayInfo,
        state: _DisplayCaptureState,
        captured_at: datetime,
        force_keyframe: bool,
    ) -> _DisplayCaptureOutcome:
        with Image.open(screenshot_path) as image:
            current_gray = ImageOps.grayscale(image)
            previous_gray = state.previous_gray
            change_ratio = _pixel_change_ratio(
                current_gray,
                previous_gray,
                intensity_threshold=self.settings.pixel_change_intensity_threshold,
            )

            frame_kind = self._classify_frame_kind(
                state=state,
                captured_at=captured_at,
                change_ratio=change_ratio,
                force_keyframe=force_keyframe,
            )

            keyframe_group = state.keyframe_group
            ocr_scope = ""
            changed_regions: list[Region] = []

            if frame_kind == "keyframe":
                keyframe_group = self._rotate_keyframe_group(state, display.index, captured_at)
                ocr_scope = "full"
            elif frame_kind == "delta":
                if keyframe_group is None:
                    keyframe_group = self._rotate_keyframe_group(state, display.index, captured_at)
                ocr_scope = "regions"
                changed_regions = _detect_changed_regions(
                    current_gray=current_gray,
                    previous_gray=previous_gray,
                    intensity_threshold=self.settings.pixel_change_intensity_threshold,
                    grid_rows=self.settings.delta_grid_rows,
                    grid_cols=self.settings.delta_grid_cols,
                    tile_change_ratio=self.settings.delta_tile_change_ratio,
                    max_regions=self.settings.delta_max_regions,
                )
                if not changed_regions:
                    state.previous_gray = current_gray.copy()
                    return _DisplayCaptureOutcome(
                        record=None,
                        status="skip_low_change",
                        change_ratio=change_ratio,
                        regions_count=0,
                        ocr_chars=0,
                        ocr_ms=0.0,
                    )
            else:
                state.previous_gray = current_gray.copy()
                return _DisplayCaptureOutcome(
                    record=None,
                    status="skip_low_change",
                    change_ratio=change_ratio,
                    regions_count=0,
                    ocr_chars=0,
                    ocr_ms=0.0,
                )

            prepared = _prepare_for_ocr(current_gray)
            ocr_started = time.perf_counter()
            if frame_kind == "delta":
                raw_text = _ocr_regions(prepared, changed_regions, lang=self.settings.ocr_lang)
            else:
                raw_text = _ocr_full_image(prepared, lang=self.settings.ocr_lang)
            ocr_ms = (time.perf_counter() - ocr_started) * 1000.0

            state.previous_gray = current_gray.copy()

        normalized_text = normalize_ocr_text(raw_text)
        if self.settings.redact_pii:
            normalized_text = _redact_sensitive_text(normalized_text)
        if len(normalized_text) < self.settings.min_text_chars:
            return _DisplayCaptureOutcome(
                record=None,
                status="skip_low_text",
                change_ratio=change_ratio,
                regions_count=len(changed_regions),
                ocr_chars=len(normalized_text),
                ocr_ms=ocr_ms,
            )

        text_hash = hashlib.sha1(normalized_text.encode("utf-8")).hexdigest()
        token_count = len(tokenize(normalized_text))

        return _DisplayCaptureOutcome(
            record=_DisplayCaptureRecord(
                display=display,
                frame_kind=frame_kind,
                keyframe_group=keyframe_group or f"{display.index}:{captured_at.strftime('%Y%m%d%H%M%S%f')}",
                change_ratio=round(change_ratio, 5),
                ocr_scope=ocr_scope,
                changed_regions_json=_regions_to_json(changed_regions) if changed_regions else None,
                normalized_text=normalized_text,
                text_hash=text_hash,
                token_count=token_count,
            ),
            status=frame_kind,
            change_ratio=change_ratio,
            regions_count=len(changed_regions),
            ocr_chars=len(normalized_text),
            ocr_ms=ocr_ms,
        )

    def _classify_frame_kind(
        self,
        state: _DisplayCaptureState,
        captured_at: datetime,
        change_ratio: float,
        force_keyframe: bool,
    ) -> str:
        if state.previous_gray is None:
            return "keyframe"
        if force_keyframe:
            return "keyframe"
        if state.last_keyframe_at is None:
            return "keyframe"

        seconds_since_keyframe = (captured_at - state.last_keyframe_at).total_seconds()
        if seconds_since_keyframe >= self.settings.keyframe_interval_seconds:
            return "keyframe"
        if change_ratio >= self.settings.keyframe_min_change_ratio:
            return "keyframe"
        if change_ratio >= self.settings.delta_min_change_ratio:
            return "delta"
        return "skip"

    def _rotate_keyframe_group(self, state: _DisplayCaptureState, display_id: int, captured_at: datetime) -> str:
        group = f"{display_id}:{captured_at.strftime('%Y%m%d%H%M%S%f')}"
        state.last_keyframe_at = captured_at
        state.keyframe_group = group
        return group

    def _capture_display(self, captured_at: datetime, display_id: int) -> Path:
        self.settings.screenshot_dir.mkdir(parents=True, exist_ok=True)
        file_name = captured_at.strftime("%Y%m%d-%H%M%S-%f") + f"-d{display_id}.png"
        output_path = self.settings.screenshot_dir / file_name
        started = time.perf_counter()
        fallback_used = False

        result = subprocess.run(
            ["screencapture", "-x", "-D", str(display_id), str(output_path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )

        if result.returncode != 0 and display_id == 1:
            fallback_used = True
            fallback = subprocess.run(
                ["screencapture", "-x", str(output_path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                check=False,
            )
            if fallback.returncode == 0:
                if self._trace_enabled():
                    self._trace(
                        "screenshot display=%s fallback=true ms=%.1f path=%s",
                        display_id,
                        (time.perf_counter() - started) * 1000.0,
                        output_path,
                    )
                return output_path
            result = fallback

        if result.returncode != 0:
            raise RuntimeError(f"screencapture failed: {result.stderr.strip()}")

        if self._trace_enabled():
            self._trace(
                "screenshot display=%s fallback=%s ms=%.1f path=%s",
                display_id,
                fallback_used,
                (time.perf_counter() - started) * 1000.0,
                output_path,
            )

        return output_path


def _prepare_for_ocr(gray_image: Image.Image) -> Image.Image:
    contrasted = ImageOps.autocontrast(gray_image)
    threshold_lut = [0 if value < 165 else 255 for value in range(256)]
    return contrasted.point(threshold_lut, mode="1")


def _ocr_full_image(image: Image.Image, lang: str) -> str:
    return pytesseract.image_to_string(image, lang=lang, config="--oem 3 --psm 6")


def _ocr_regions(image: Image.Image, regions: list[Region], lang: str) -> str:
    snippets: list[str] = []
    for x1, y1, x2, y2 in regions:
        if x2 <= x1 or y2 <= y1:
            continue
        snippet_image = image.crop((x1, y1, x2, y2))
        try:
            text = normalize_ocr_text(pytesseract.image_to_string(snippet_image, lang=lang, config="--oem 3 --psm 6"))
        finally:
            snippet_image.close()
        if text and text not in snippets:
            snippets.append(text)
    return "\n".join(snippets)


def _regions_to_json(regions: list[Region]) -> str:
    payload = [
        {
            "x": x1,
            "y": y1,
            "width": (x2 - x1),
            "height": (y2 - y1),
        }
        for x1, y1, x2, y2 in regions
    ]
    return json.dumps(payload, separators=(",", ":"))


def _pixel_change_ratio(
    current_gray: Image.Image, previous_gray: Image.Image | None, intensity_threshold: int
) -> float:
    if previous_gray is None:
        return 1.0
    if current_gray.size != previous_gray.size:
        return 1.0

    diff = ImageChops.difference(current_gray, previous_gray)
    histogram = diff.histogram()
    changed_pixels = sum(histogram[intensity_threshold + 1 :])
    total_pixels = current_gray.width * current_gray.height
    if total_pixels <= 0:
        return 0.0
    return changed_pixels / total_pixels


def _detect_changed_regions(
    current_gray: Image.Image,
    previous_gray: Image.Image | None,
    intensity_threshold: int,
    grid_rows: int,
    grid_cols: int,
    tile_change_ratio: float,
    max_regions: int,
) -> list[Region]:
    if previous_gray is None:
        return [(0, 0, current_gray.width, current_gray.height)]
    if current_gray.size != previous_gray.size:
        return [(0, 0, current_gray.width, current_gray.height)]

    diff = ImageChops.difference(current_gray, previous_gray)
    width, height = diff.size
    rows = max(1, int(grid_rows))
    cols = max(1, int(grid_cols))
    tile_width = max(1, width // cols)
    tile_height = max(1, height // rows)

    regions: list[Region] = []
    for row in range(rows):
        for col in range(cols):
            x1 = col * tile_width
            y1 = row * tile_height
            x2 = width if col == cols - 1 else min(width, x1 + tile_width)
            y2 = height if row == rows - 1 else min(height, y1 + tile_height)

            tile = diff.crop((x1, y1, x2, y2))
            histogram = tile.histogram()
            changed_pixels = sum(histogram[intensity_threshold + 1 :])
            pixel_total = max(1, (x2 - x1) * (y2 - y1))
            ratio = changed_pixels / pixel_total

            if ratio >= tile_change_ratio:
                regions.append((x1, y1, x2, y2))

    if not regions:
        return []
    if len(regions) <= max_regions:
        return regions

    return [_union_region(regions)]


def _union_region(regions: list[Region]) -> Region:
    min_x = min(region[0] for region in regions)
    min_y = min(region[1] for region in regions)
    max_x = max(region[2] for region in regions)
    max_y = max(region[3] for region in regions)
    return (min_x, min_y, max_x, max_y)


def _capture_focus_snapshot() -> FocusSnapshot:
    result = subprocess.run(
        ["osascript", "-l", "JavaScript", "-e", FOCUS_AND_DISPLAY_JXA],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        LOGGER.debug("focus snapshot command failed")
        return FocusSnapshot(
            focused_app_name=None,
            focused_window_title=None,
            focused_window_bounds=None,
            displays=[],
        )

    payload_text = result.stdout.strip()
    if not payload_text:
        LOGGER.debug("focus snapshot was empty")
        return FocusSnapshot(
            focused_app_name=None,
            focused_window_title=None,
            focused_window_bounds=None,
            displays=[],
        )

    try:
        payload = json.loads(payload_text)
    except json.JSONDecodeError:
        LOGGER.debug("focus snapshot json decode failed")
        return FocusSnapshot(
            focused_app_name=None,
            focused_window_title=None,
            focused_window_bounds=None,
            displays=[],
        )

    displays: list[DisplayInfo] = []
    for raw_display in payload.get("screens", []):
        try:
            displays.append(
                DisplayInfo(
                    index=int(raw_display.get("index", len(displays) + 1)),
                    name=(raw_display.get("name") or None),
                    x=float(raw_display.get("x", 0.0)),
                    y=float(raw_display.get("y", 0.0)),
                    width=float(raw_display.get("width", 0.0)),
                    height=float(raw_display.get("height", 0.0)),
                    is_main=bool(raw_display.get("isMain", False)),
                )
            )
        except (TypeError, ValueError):
            continue

    raw_window = payload.get("focusedWindow")
    window_bounds: WindowBounds | None = None
    if isinstance(raw_window, dict):
        try:
            width = float(raw_window.get("width", 0.0))
            height = float(raw_window.get("height", 0.0))
            if width > 0 and height > 0:
                window_bounds = WindowBounds(
                    x=float(raw_window.get("x", 0.0)),
                    y=float(raw_window.get("y", 0.0)),
                    width=width,
                    height=height,
                )
        except (TypeError, ValueError):
            window_bounds = None

    app_name = payload.get("focusedAppName") or None
    window_title = payload.get("focusedWindowTitle") or None

    return FocusSnapshot(
        focused_app_name=app_name,
        focused_window_title=window_title,
        focused_window_bounds=window_bounds,
        displays=displays,
    )


def _focused_display_from_bounds(window_bounds: WindowBounds | None, displays: list[DisplayInfo]) -> int | None:
    if window_bounds is None:
        return None
    center_x = window_bounds.x + (window_bounds.width / 2.0)
    center_y = window_bounds.y + (window_bounds.height / 2.0)

    for display in displays:
        if _point_inside_display(center_x, center_y, display):
            return display.index
    return None


def _point_inside_display(x: float, y: float, display: DisplayInfo) -> bool:
    left = display.x
    top = display.y
    right = display.x + display.width
    bottom = display.y + display.height
    return left <= x < right and top <= y < bottom


def _focused_display_from_text(
    focused_window_title: str | None,
    focused_app_name: str | None,
    text_by_display: dict[int, str],
) -> int | None:
    title_tokens = set(tokenize(focused_window_title or ""))
    app_tokens = set(tokenize(focused_app_name or ""))
    if not title_tokens and not app_tokens:
        return None

    best_display_id: int | None = None
    best_score = 0

    for display_id, text in text_by_display.items():
        frame_tokens = set(tokenize(text))
        score = (len(frame_tokens & title_tokens) * 3) + len(frame_tokens & app_tokens)
        if score > best_score:
            best_score = score
            best_display_id = display_id

    return best_display_id if best_score > 0 else None


def _main_display_id(displays: list[DisplayInfo]) -> int:
    for display in displays:
        if display.is_main:
            return display.index
    return displays[0].index if displays else 1


def _redact_sensitive_text(text: str) -> str:
    redacted = EMAIL_RE.sub("<email>", text)
    redacted = SSN_LIKE_RE.sub("<ssn>", redacted)
    redacted = PHONE_RE.sub("<phone>", redacted)
    return redacted


def _terminal_context_json(focused_app_name: str | None) -> str | None:
    if not focused_app_name or focused_app_name.lower() not in TERMINAL_APP_NAMES:
        return None

    tmux_context = _tmux_context_for_current_window()
    if tmux_context is None:
        payload = {
            "terminal_app": focused_app_name,
            "is_tmux": False,
        }
        return json.dumps(payload, separators=(",", ":"))

    payload = {
        "terminal_app": focused_app_name,
        "is_tmux": True,
        **tmux_context,
    }
    return json.dumps(payload, separators=(",", ":"))


def _tmux_context_for_current_window() -> dict | None:
    try:
        result = subprocess.run(
            ["tmux", "list-panes", "-a", "-F", TMUX_PANES_FORMAT],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            check=False,
            timeout=0.35,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None

    if result.returncode != 0 or not result.stdout:
        return None

    panes = _parse_tmux_panes(result.stdout)
    selected = _select_tmux_window(panes)
    if selected is None:
        return None

    return {
        "session_name": selected["session_name"],
        "window_index": selected["window_index"],
        "window_name": selected["window_name"],
        "window_id": selected["window_id"],
        "active_pane_id": selected["active_pane_id"],
        "panes": selected["panes"],
    }


def _parse_tmux_panes(output: str) -> list[dict]:
    panes: list[dict] = []
    for line in output.splitlines():
        if not line.strip():
            continue
        parts = line.split(TMUX_FIELD_SEPARATOR)
        if len(parts) != 14:
            continue

        panes.append(
            {
                "session_name": parts[0],
                "session_attached": _to_int(parts[1]),
                "window_index": _to_int(parts[2]),
                "window_name": parts[3] or None,
                "window_id": parts[4] or None,
                "window_active": _to_int(parts[5]),
                "pane_id": parts[6] or None,
                "pane_index": _to_int(parts[7]),
                "pane_active": _to_int(parts[8]),
                "pane_pid": _to_int(parts[9]),
                "pane_current_command": parts[10] or None,
                "pane_current_path": parts[11] or None,
                "pane_title": parts[12] or None,
                "pane_activity": _to_int(parts[13]),
            }
        )
    return panes


def _select_tmux_window(panes: list[dict]) -> dict | None:
    if not panes:
        return None

    grouped: dict[tuple[str, int, str | None], dict] = {}
    for pane in panes:
        key = (str(pane["session_name"]), int(pane["window_index"]), pane["window_id"])
        group = grouped.get(key)
        if group is None:
            group = {
                "session_name": pane["session_name"],
                "window_index": pane["window_index"],
                "window_name": pane["window_name"],
                "window_id": pane["window_id"],
                "session_attached": pane["session_attached"],
                "window_active": pane["window_active"],
                "max_activity": pane["pane_activity"],
                "panes": [],
            }
            grouped[key] = group

        group["session_attached"] = max(int(group["session_attached"]), int(pane["session_attached"]))
        group["window_active"] = max(int(group["window_active"]), int(pane["window_active"]))
        group["max_activity"] = max(int(group["max_activity"]), int(pane["pane_activity"]))
        group["panes"].append(pane)

    selected = max(
        grouped.values(),
        key=lambda value: (
            int(int(value["session_attached"]) > 0),
            int(value["window_active"]),
            int(value["max_activity"]),
            len(value["panes"]),
        ),
    )

    panes_payload = []
    active_pane_id: str | None = None
    for pane in sorted(selected["panes"], key=lambda value: int(value["pane_index"])):
        is_active = bool(int(pane["pane_active"]))
        if is_active and pane["pane_id"]:
            active_pane_id = str(pane["pane_id"])
        panes_payload.append(
            {
                "pane_id": pane["pane_id"],
                "pane_index": int(pane["pane_index"]),
                "is_active": is_active,
                "pid": int(pane["pane_pid"]),
                "current_command": pane["pane_current_command"],
                "current_path": pane["pane_current_path"],
                "title": pane["pane_title"],
            }
        )

    return {
        "session_name": selected["session_name"],
        "window_index": int(selected["window_index"]),
        "window_name": selected["window_name"],
        "window_id": selected["window_id"],
        "active_pane_id": active_pane_id,
        "panes": panes_payload,
    }


def _to_int(value: str | None, default: int = 0) -> int:
    if value is None:
        return default
    try:
        return int(value)
    except ValueError:
        return default


def _open_fd_count() -> int | None:
    try:
        return len(os.listdir("/dev/fd"))
    except OSError:
        return None
