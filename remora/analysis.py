from __future__ import annotations

import logging

from remora.models import ActivitySegment

LOGGER = logging.getLogger(__name__)


CHAT_APPS = {
    "Slack",
    "Discord",
    "Messages",
    "Mail",
    "Microsoft Teams",
    "Outlook",
}

BROWSER_APPS = {
    "Google Chrome",
    "Safari",
    "Arc",
    "Brave Browser",
    "Firefox",
}


def detect_inefficiencies(segments: list[ActivitySegment], debug: bool = False) -> dict:
    if not segments:
        if debug:
            LOGGER.info("inefficiency analysis: no segments available")
        return {
            "score": 100,
            "metrics": {
                "active_minutes": 0.0,
                "switches": 0,
                "switches_per_hour": 0.0,
                "short_segment_ratio": 0.0,
                "revisit_count": 0,
            },
            "findings": [],
        }

    total_seconds = sum(segment.duration_seconds for segment in segments)
    active_hours = max(total_seconds / 3600.0, 0.01)

    switches = _count_context_switches(segments)
    switches_per_hour = switches / active_hours

    short_segments = [segment for segment in segments if segment.duration_seconds < 180]
    short_ratio = len(short_segments) / len(segments)

    revisit_count = _count_revisits(segments)
    communication_seconds = _communication_seconds(segments)
    communication_ratio = communication_seconds / total_seconds if total_seconds else 0.0

    if debug:
        LOGGER.info(
            "inefficiency analysis inputs segments=%d active_minutes=%.1f switches_per_hour=%.2f short_ratio=%.3f revisit_count=%d communication_ratio=%.3f",
            len(segments),
            total_seconds / 60.0,
            switches_per_hour,
            short_ratio,
            revisit_count,
            communication_ratio,
        )

    findings: list[dict] = []

    if switches_per_hour >= 15:
        findings.append(
            {
                "id": "high-context-switching",
                "severity": "high",
                "detail": f"{switches_per_hour:.1f} app switches per hour",
                "suggestion": "batch shallow tasks into fixed windows and mute non-critical notifications during maker time",
            }
        )
    elif switches_per_hour >= 10:
        findings.append(
            {
                "id": "moderate-context-switching",
                "severity": "medium",
                "detail": f"{switches_per_hour:.1f} app switches per hour",
                "suggestion": "try 30-minute focus blocks before checking chat/browser tabs",
            }
        )

    if short_ratio >= 0.55:
        findings.append(
            {
                "id": "fragmented-work-blocks",
                "severity": "high",
                "detail": f"{short_ratio:.0%} of sessions are shorter than 3 minutes",
                "suggestion": "group related micro-tasks and enforce one-tab-at-a-time during execution",
            }
        )

    if revisit_count >= 6:
        findings.append(
            {
                "id": "rework-loops",
                "severity": "medium",
                "detail": f"{revisit_count} rapid revisits to the same context",
                "suggestion": "capture explicit next steps before switching away so resume cost drops",
            }
        )

    if communication_ratio >= 0.35:
        findings.append(
            {
                "id": "high-comms-overhead",
                "severity": "medium",
                "detail": f"{communication_ratio:.0%} of active time in chat/mail apps",
                "suggestion": "set two communication sprints and keep async channels closed outside those windows",
            }
        )

    browser_bursts = _browser_bursts(segments)
    if browser_bursts >= 10:
        findings.append(
            {
                "id": "browser-tab-drift",
                "severity": "medium",
                "detail": f"{browser_bursts} short browser bursts detected",
                "suggestion": "maintain a parking-lot list for links instead of immediate tab hopping",
            }
        )

    friction = 0.0
    friction += min(40.0, switches_per_hour * 2.2)
    friction += min(25.0, short_ratio * 40.0)
    friction += min(20.0, revisit_count * 2.0)
    friction += min(15.0, communication_ratio * 30.0)
    score = max(0, min(100, round(100 - friction)))

    if debug:
        LOGGER.info(
            "inefficiency analysis result score=%d findings=%s",
            score,
            [finding["id"] for finding in findings],
        )

    return {
        "score": score,
        "metrics": {
            "active_minutes": round(total_seconds / 60, 1),
            "switches": switches,
            "switches_per_hour": round(switches_per_hour, 2),
            "short_segment_ratio": round(short_ratio, 3),
            "revisit_count": revisit_count,
            "communication_ratio": round(communication_ratio, 3),
        },
        "findings": findings,
    }


def _count_context_switches(segments: list[ActivitySegment]) -> int:
    switches = 0
    for index in range(1, len(segments)):
        prev_app = segments[index - 1].app_name or "unknown"
        current_app = segments[index].app_name or "unknown"
        if prev_app != current_app:
            switches += 1
    return switches


def _count_revisits(segments: list[ActivitySegment]) -> int:
    revisits = 0
    last_seen: dict[str, ActivitySegment] = {}

    for segment in segments:
        key = f"{segment.app_name or 'unknown'}::{(segment.top_terms[0] if segment.top_terms else '')}"
        previous = last_seen.get(key)
        if previous is not None:
            gap_seconds = (segment.start - previous.end).total_seconds()
            if 0 <= gap_seconds <= 1800:
                revisits += 1
        last_seen[key] = segment

    return revisits


def _communication_seconds(segments: list[ActivitySegment]) -> int:
    return sum(segment.duration_seconds for segment in segments if (segment.app_name or "") in CHAT_APPS)


def _browser_bursts(segments: list[ActivitySegment]) -> int:
    return sum(
        1 for segment in segments if (segment.app_name or "") in BROWSER_APPS and segment.duration_seconds <= 180
    )
