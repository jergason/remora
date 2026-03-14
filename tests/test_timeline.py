from __future__ import annotations

from datetime import datetime, timedelta, timezone

from remora.timeline import build_bucketed_timeline, build_daily_summary, segment_frames, segment_to_dict

from tests._helpers import make_frame, make_segment


def test_segment_frames_merges_contiguous_matching_frames() -> None:
    base = datetime(2026, 1, 1, 9, 0, tzinfo=timezone.utc)
    frames = [
        make_frame(captured_at=base, ocr_text="build capture metrics endpoint"),
        make_frame(captured_at=base + timedelta(seconds=30), ocr_text="build capture metrics endpoint"),
        make_frame(captured_at=base + timedelta(seconds=70), ocr_text="build capture metrics endpoint"),
    ]

    segments = segment_frames(frames)

    assert len(segments) == 1
    segment = segments[0]
    assert segment.frame_count == 3
    assert segment.duration_seconds == 70
    assert segment.app_name == "Cursor"


def test_segment_frames_merges_on_text_similarity_even_when_hash_changes() -> None:
    base = datetime(2026, 1, 1, 9, 0, tzinfo=timezone.utc)
    frames = [
        make_frame(captured_at=base, ocr_text="auth token refresh flow stable"),
        make_frame(captured_at=base + timedelta(seconds=15), ocr_text="auth token refresh flow stable now"),
    ]

    segments = segment_frames(frames)

    assert len(segments) == 1
    assert segments[0].frame_count == 2


def test_segment_frames_splits_on_app_change_and_large_gap() -> None:
    base = datetime(2026, 1, 1, 9, 0, tzinfo=timezone.utc)
    frames = [
        make_frame(captured_at=base, app_name="Cursor", ocr_text="write tests"),
        make_frame(captured_at=base + timedelta(seconds=10), app_name="Slack", ocr_text="chat"),
        make_frame(captured_at=base + timedelta(seconds=400), app_name="Slack", ocr_text="chat follow-up"),
    ]

    segments = segment_frames(frames)

    assert len(segments) == 3


def test_build_bucketed_timeline_summarizes_focused_and_passive_time() -> None:
    bucket_start = datetime(2026, 1, 1, 10, 5, tzinfo=timezone.utc)
    segments = [
        make_segment(
            start=bucket_start,
            end=bucket_start + timedelta(minutes=5),
            app_name="Cursor",
            display_name="Built-in",
            is_focused_display=True,
            sample_text="python tests refactor coverage",
            top_terms=["python", "tests"],
        ),
        make_segment(
            start=bucket_start + timedelta(minutes=7),
            end=bucket_start + timedelta(minutes=9),
            app_name=None,
            display_id=2,
            display_name="External",
            is_focused_display=False,
            sample_text="design docs architecture",
            top_terms=["design", "docs"],
        ),
    ]

    timeline = build_bucketed_timeline(segments, bucket_minutes=15)

    assert len(timeline) == 1
    row = timeline[0]
    assert row["segment_count"] == 2
    assert row["duration_minutes"] == 7.0
    assert row["focused_minutes"] == 5.0
    assert row["passive_reference_minutes"] == 2.0
    assert row["app_breakdown"][0]["app"] == "Cursor"
    assert row["reference_displays"][0]["display"] == "External"
    assert "primarily" in row["summary"]


def test_build_daily_summary_empty_response() -> None:
    summary = build_daily_summary([])
    assert summary == {
        "total_segments": 0,
        "active_minutes": 0.0,
        "focused_minutes": 0.0,
        "passive_reference_minutes": 0.0,
        "top_apps": [],
        "top_reference_displays": [],
        "themes": [],
        "narrative": "no activity recorded yet",
    }


def test_build_daily_summary_mentions_passive_reference_when_high() -> None:
    start = datetime(2026, 1, 1, 11, 0, tzinfo=timezone.utc)
    segments = [
        make_segment(
            start=start,
            end=start + timedelta(minutes=5),
            app_name="Cursor",
            display_name="Built-in",
            is_focused_display=True,
            sample_text="implement timeline endpoint",
        ),
        make_segment(
            start=start + timedelta(minutes=6),
            end=start + timedelta(minutes=9),
            app_name=None,
            display_name="External",
            display_id=2,
            is_focused_display=False,
            sample_text="reference docs",
        ),
    ]

    summary = build_daily_summary(segments)

    assert summary["focused_minutes"] == 5.0
    assert summary["passive_reference_minutes"] == 3.0
    assert "passive reference time mostly on External" in summary["narrative"]


def test_segment_to_dict_clips_long_sample_text() -> None:
    segment = make_segment(sample_text="x" * 400)

    payload = segment_to_dict(segment)

    assert payload["activity_role"] == "focused"
    assert len(payload["sample_text"]) <= 220
    assert payload["sample_text"].endswith("...")
