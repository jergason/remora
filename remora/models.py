from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class ActivityFrame:
    id: int | None
    captured_at: datetime
    frame_kind: str
    keyframe_group: str
    change_ratio: float
    ocr_scope: str
    changed_regions_json: str | None
    display_id: int
    display_name: str | None
    is_primary_display: bool
    is_focused_display: bool
    focused_app_name: str | None
    focused_window_title: str | None
    app_name: str | None
    window_title: str | None
    ocr_text: str
    text_hash: str
    token_count: int
    terminal_context_json: str | None = None


@dataclass(frozen=True)
class ActivitySegment:
    start: datetime
    end: datetime
    display_id: int
    display_name: str | None
    is_focused_display: bool
    focused_app_name: str | None
    focused_window_title: str | None
    app_name: str | None
    window_title: str | None
    frame_count: int
    duration_seconds: int
    sample_text: str
    top_terms: list[str]
