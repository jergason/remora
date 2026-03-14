from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from remora.models import ActivityFrame, ActivitySegment
from remora.textutil import clip, tokenize, top_terms


@dataclass
class _MutableSegment:
    start: datetime
    end: datetime
    display_id: int
    display_name: str | None
    is_focused_display: bool
    focused_app_name: str | None
    focused_window_title: str | None
    app_name: str | None
    window_title: str | None
    frame_count: int = 1
    text_samples: list[str] = field(default_factory=list)
    last_text: str = ""
    last_hash: str = ""


def segment_frames(
    frames: list[ActivityFrame],
    gap_seconds: int = 120,
    similarity_threshold: float = 0.72,
) -> list[ActivitySegment]:
    if not frames:
        return []

    ordered_frames = sorted(frames, key=lambda frame: frame.captured_at)
    segments: list[ActivitySegment] = []
    current: _MutableSegment | None = None

    for frame in ordered_frames:
        if current is None:
            current = _new_segment(frame)
            continue

        gap = (frame.captured_at - current.end).total_seconds()
        same_display = frame.display_id == current.display_id
        same_focus_role = frame.is_focused_display == current.is_focused_display
        same_app = (frame.app_name or "") == (current.app_name or "")
        similar_text = (
            frame.text_hash == current.last_hash
            or _text_similarity(frame.ocr_text, current.last_text) >= similarity_threshold
        )

        if gap <= gap_seconds and same_display and same_focus_role and same_app and similar_text:
            current.end = frame.captured_at
            current.frame_count += 1
            current.last_text = frame.ocr_text
            current.last_hash = frame.text_hash
            if frame.ocr_text and frame.ocr_text not in current.text_samples and len(current.text_samples) < 3:
                current.text_samples.append(frame.ocr_text)
        else:
            segments.append(_freeze_segment(current))
            current = _new_segment(frame)

    if current is not None:
        segments.append(_freeze_segment(current))

    return segments


def build_bucketed_timeline(segments: list[ActivitySegment], bucket_minutes: int = 15) -> list[dict]:
    buckets: dict[datetime, list[ActivitySegment]] = defaultdict(list)

    for segment in segments:
        bucket_start = _floor_datetime(segment.start, bucket_minutes)
        buckets[bucket_start].append(segment)

    entries: list[dict] = []
    for bucket_start in sorted(buckets.keys()):
        bucket_segments = buckets[bucket_start]
        bucket_end = bucket_start + timedelta(minutes=bucket_minutes)

        app_seconds: Counter[str] = Counter()
        reference_display_seconds: Counter[str] = Counter()
        focused_seconds = 0
        passive_seconds = 0
        texts: list[str] = []

        for segment in bucket_segments:
            app_seconds[_segment_app_label(segment)] += segment.duration_seconds
            texts.append(segment.sample_text)

            if segment.is_focused_display:
                focused_seconds += segment.duration_seconds
            else:
                passive_seconds += segment.duration_seconds
                reference_display_seconds[_display_label(segment)] += segment.duration_seconds

        app_breakdown = [
            {
                "app": app,
                "minutes": round(seconds / 60, 1),
            }
            for app, seconds in app_seconds.most_common(4)
        ]
        reference_displays = [
            {
                "display": display,
                "minutes": round(seconds / 60, 1),
            }
            for display, seconds in reference_display_seconds.most_common(3)
        ]
        themes = top_terms(texts, limit=5)

        entries.append(
            {
                "start": bucket_start.isoformat(),
                "end": bucket_end.isoformat(),
                "segment_count": len(bucket_segments),
                "duration_minutes": round(sum(segment.duration_seconds for segment in bucket_segments) / 60, 1),
                "focused_minutes": round(focused_seconds / 60, 1),
                "passive_reference_minutes": round(passive_seconds / 60, 1),
                "themes": themes,
                "app_breakdown": app_breakdown,
                "reference_displays": reference_displays,
                "summary": _bucket_summary(app_breakdown, themes, focused_seconds, passive_seconds),
            }
        )

    return entries


def build_daily_summary(segments: list[ActivitySegment]) -> dict:
    if not segments:
        return {
            "total_segments": 0,
            "active_minutes": 0.0,
            "focused_minutes": 0.0,
            "passive_reference_minutes": 0.0,
            "top_apps": [],
            "top_reference_displays": [],
            "themes": [],
            "narrative": "no activity recorded yet",
        }

    app_seconds: Counter[str] = Counter()
    reference_display_seconds: Counter[str] = Counter()
    texts: list[str] = []
    focused_seconds = 0
    passive_seconds = 0

    for segment in segments:
        app_seconds[_segment_app_label(segment)] += segment.duration_seconds
        texts.append(segment.sample_text)
        if segment.is_focused_display:
            focused_seconds += segment.duration_seconds
        else:
            passive_seconds += segment.duration_seconds
            reference_display_seconds[_display_label(segment)] += segment.duration_seconds

    top_apps = [
        {
            "app": app,
            "minutes": round(seconds / 60, 1),
        }
        for app, seconds in app_seconds.most_common(5)
    ]
    top_reference_displays = [
        {
            "display": display,
            "minutes": round(seconds / 60, 1),
        }
        for display, seconds in reference_display_seconds.most_common(3)
    ]
    themes = top_terms(texts, limit=8)
    active_minutes = round(sum(segment.duration_seconds for segment in segments) / 60, 1)

    app_fragment = ", ".join(f"{entry['app']} ({entry['minutes']}m)" for entry in top_apps[:3])
    theme_fragment = ", ".join(themes[:4]) if themes else "general browsing"
    passive_ratio = passive_seconds / max(1, focused_seconds + passive_seconds)

    passive_note = ""
    if passive_ratio >= 0.25 and top_reference_displays:
        reference_fragment = ", ".join(
            f"{entry['display']} ({entry['minutes']}m)" for entry in top_reference_displays[:2]
        )
        passive_note = f"; passive reference time mostly on {reference_fragment}"

    return {
        "total_segments": len(segments),
        "active_minutes": active_minutes,
        "focused_minutes": round(focused_seconds / 60, 1),
        "passive_reference_minutes": round(passive_seconds / 60, 1),
        "top_apps": top_apps,
        "top_reference_displays": top_reference_displays,
        "themes": themes,
        "narrative": (
            f"{len(segments)} work blocks; most time in {app_fragment}; dominant themes: {theme_fragment}{passive_note}"
        ),
    }


def segment_to_dict(segment: ActivitySegment) -> dict:
    return {
        "start": segment.start.isoformat(),
        "end": segment.end.isoformat(),
        "display_id": segment.display_id,
        "display_name": segment.display_name,
        "is_focused_display": segment.is_focused_display,
        "activity_role": "focused" if segment.is_focused_display else "passive_reference",
        "focused_app_name": segment.focused_app_name,
        "focused_window_title": segment.focused_window_title,
        "duration_seconds": segment.duration_seconds,
        "duration_minutes": round(segment.duration_seconds / 60, 1),
        "app_name": segment.app_name,
        "window_title": segment.window_title,
        "frame_count": segment.frame_count,
        "top_terms": segment.top_terms,
        "sample_text": clip(segment.sample_text, limit=220),
    }


def _new_segment(frame: ActivityFrame) -> _MutableSegment:
    sample = clip(frame.ocr_text, limit=240)
    return _MutableSegment(
        start=frame.captured_at,
        end=frame.captured_at,
        display_id=frame.display_id,
        display_name=frame.display_name,
        is_focused_display=frame.is_focused_display,
        focused_app_name=frame.focused_app_name,
        focused_window_title=frame.focused_window_title,
        app_name=frame.app_name,
        window_title=frame.window_title,
        frame_count=1,
        text_samples=[sample] if sample else [],
        last_text=frame.ocr_text,
        last_hash=frame.text_hash,
    )


def _freeze_segment(segment: _MutableSegment) -> ActivitySegment:
    sample_text = max(segment.text_samples, key=len) if segment.text_samples else ""
    duration = max(1, int((segment.end - segment.start).total_seconds()))
    return ActivitySegment(
        start=segment.start,
        end=segment.end,
        display_id=segment.display_id,
        display_name=segment.display_name,
        is_focused_display=segment.is_focused_display,
        focused_app_name=segment.focused_app_name,
        focused_window_title=segment.focused_window_title,
        app_name=segment.app_name,
        window_title=segment.window_title,
        frame_count=segment.frame_count,
        duration_seconds=duration,
        sample_text=sample_text,
        top_terms=top_terms(segment.text_samples, limit=4),
    )


def _text_similarity(text_a: str, text_b: str) -> float:
    if not text_a or not text_b:
        return 0.0
    tokens_a = set(tokenize(text_a))
    tokens_b = set(tokenize(text_b))
    if not tokens_a and not tokens_b:
        return 1.0
    union = tokens_a | tokens_b
    if not union:
        return 0.0
    return len(tokens_a & tokens_b) / len(union)


def _floor_datetime(moment: datetime, bucket_minutes: int) -> datetime:
    floored_minute = (moment.minute // bucket_minutes) * bucket_minutes
    return moment.replace(minute=floored_minute, second=0, microsecond=0)


def _segment_app_label(segment: ActivitySegment) -> str:
    if segment.app_name:
        return segment.app_name
    if segment.is_focused_display:
        return "unknown"
    return f"reference@{_display_label(segment)}"


def _display_label(segment: ActivitySegment) -> str:
    if segment.display_name:
        return segment.display_name
    return f"display-{segment.display_id}"


def _bucket_summary(
    app_breakdown: list[dict],
    themes: list[str],
    focused_seconds: int,
    passive_seconds: int,
) -> str:
    if not app_breakdown:
        return "low signal window"

    app_part = ", ".join(entry["app"] for entry in app_breakdown[:2])
    summary = f"primarily {app_part}"
    if themes:
        summary += f"; topics: {', '.join(themes[:3])}"

    total_seconds = max(1, focused_seconds + passive_seconds)
    passive_ratio = passive_seconds / total_seconds
    if passive_ratio >= 0.4:
        summary += "; high passive reference monitor time"
    return summary
