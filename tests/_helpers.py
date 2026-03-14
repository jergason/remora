from __future__ import annotations

from datetime import datetime, timedelta, timezone
from hashlib import sha1
from typing import Any

from remora.models import ActivityFrame, ActivitySegment
from remora.textutil import tokenize


def make_frame(captured_at: datetime | None = None, **overrides: Any) -> ActivityFrame:
    timestamp = captured_at or datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    defaults: dict[str, Any] = {
        "id": None,
        "captured_at": timestamp,
        "frame_kind": "keyframe",
        "keyframe_group": "g0",
        "change_ratio": 1.0,
        "ocr_scope": "full",
        "changed_regions_json": None,
        "display_id": 1,
        "display_name": "built-in",
        "is_primary_display": True,
        "is_focused_display": True,
        "focused_app_name": "Cursor",
        "focused_window_title": "main.py",
        "app_name": "Cursor",
        "window_title": "main.py",
        "ocr_text": "default ocr text",
        "text_hash": "",
        "token_count": 0,
        "terminal_context_json": None,
    }
    defaults.update(overrides)

    text = str(defaults["ocr_text"])
    if "text_hash" not in overrides:
        defaults["text_hash"] = sha1(text.encode("utf-8")).hexdigest()
    if "token_count" not in overrides:
        defaults["token_count"] = len(tokenize(text))

    return ActivityFrame(**defaults)


def make_segment(
    start: datetime | None = None,
    end: datetime | None = None,
    **overrides: Any,
) -> ActivitySegment:
    segment_start = start or datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    segment_end = end or (segment_start + timedelta(minutes=5))
    defaults: dict[str, Any] = {
        "start": segment_start,
        "end": segment_end,
        "display_id": 1,
        "display_name": "built-in",
        "is_focused_display": True,
        "focused_app_name": "Cursor",
        "focused_window_title": "main.py",
        "app_name": "Cursor",
        "window_title": "main.py",
        "frame_count": 3,
        "duration_seconds": max(1, int((segment_end - segment_start).total_seconds())),
        "sample_text": "default segment sample text",
        "top_terms": ["default", "segment"],
    }
    defaults.update(overrides)

    if "duration_seconds" not in overrides:
        defaults["duration_seconds"] = max(1, int((defaults["end"] - defaults["start"]).total_seconds()))

    return ActivitySegment(**defaults)
