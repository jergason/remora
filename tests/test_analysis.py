from __future__ import annotations

from datetime import datetime, timedelta, timezone

from remora.analysis import detect_inefficiencies

from tests._helpers import make_segment


def test_detect_inefficiencies_empty_segments() -> None:
    report = detect_inefficiencies([])

    assert report["score"] == 100
    assert report["findings"] == []
    assert report["metrics"] == {
        "active_minutes": 0.0,
        "switches": 0,
        "switches_per_hour": 0.0,
        "short_segment_ratio": 0.0,
        "revisit_count": 0,
    }


def test_detect_inefficiencies_flags_multiple_friction_patterns() -> None:
    start = datetime(2026, 1, 1, 8, 0, tzinfo=timezone.utc)
    segments = []
    for index in range(20):
        app_name = "Slack" if index % 2 == 0 else "Google Chrome"
        segment_start = start + timedelta(minutes=index)
        segments.append(
            make_segment(
                start=segment_start,
                end=segment_start + timedelta(minutes=1),
                app_name=app_name,
                top_terms=["sync"] if app_name == "Slack" else ["docs"],
                sample_text="quick switch",
            )
        )

    report = detect_inefficiencies(segments)

    assert report["score"] == 0
    metrics = report["metrics"]
    assert metrics["active_minutes"] == 20.0
    assert metrics["switches"] == 19
    assert metrics["switches_per_hour"] == 57.0
    assert metrics["short_segment_ratio"] == 1.0
    assert metrics["revisit_count"] == 18
    assert metrics["communication_ratio"] == 0.5

    finding_ids = {finding["id"] for finding in report["findings"]}
    assert {
        "high-context-switching",
        "fragmented-work-blocks",
        "rework-loops",
        "high-comms-overhead",
        "browser-tab-drift",
    }.issubset(finding_ids)
