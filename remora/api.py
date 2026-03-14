from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timedelta

from fastapi import FastAPI, HTTPException, Query

from remora.analysis import detect_inefficiencies
from remora.capture import ScreenCapture
from remora.config import Settings
from remora.models import ActivityFrame
from remora.service import ContextService
from remora.storage import SQLiteStore
from remora.timeline import build_bucketed_timeline, build_daily_summary, segment_frames, segment_to_dict
from remora.timeutil import local_timezone, parse_day_or_today

LOGGER = logging.getLogger(__name__)


def create_app() -> FastAPI:
    settings = Settings()
    store = SQLiteStore(settings.db_path)
    capture = ScreenCapture(settings)
    service = ContextService(settings, store, capture)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        await service.start()
        try:
            yield
        finally:
            await service.stop()

    app = FastAPI(title="remora", version="0.1.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.store = store
    app.state.service = service

    @app.get("/health")
    async def health() -> dict:
        latest = store.latest_frame()
        return {
            "ok": True,
            "service": {
                "captures_total": service.stats.captures_total,
                "stored_total": service.stats.stored_total,
                "skipped_total": service.stats.skipped_total,
                "last_keyframes_seen": service.stats.last_keyframes_seen,
                "last_deltas_seen": service.stats.last_deltas_seen,
                "last_skipped_seen": service.stats.last_skipped_seen,
                "last_skipped_low_change_seen": service.stats.last_skipped_low_change_seen,
                "last_skipped_low_text_seen": service.stats.last_skipped_low_text_seen,
                "last_capture_at": _iso(service.stats.last_capture_at),
                "last_displays_seen": service.stats.last_displays_seen,
                "last_focused_display_id": service.stats.last_focused_display_id,
                "last_focused_app_name": service.stats.last_focused_app_name,
                "last_error": service.stats.last_error,
            },
            "latest_frame_at": _iso(latest.captured_at) if latest else None,
        }

    @app.get("/v1/metrics/capture")
    async def capture_metrics(day: str | None = Query(default=None, description="YYYY-MM-DD")) -> dict:
        parsed_day = _parse_day(day)
        rows = store.capture_cycles_for_day(parsed_day, limit=50000)
        return _capture_metrics_response(parsed_day.isoformat(), rows)

    @app.get("/v1/frames")
    async def frames(
        day: str | None = Query(default=None, description="YYYY-MM-DD, defaults to today"),
        focus_only: bool = Query(default=False, description="return only focused-display frames"),
        limit: int = Query(default=500, ge=1, le=5000),
    ) -> dict:
        parsed_day = _parse_day(day)
        rows = store.frames_for_day(parsed_day, limit=limit, focused_only=focus_only)
        return {
            "date": parsed_day.isoformat(),
            "focus_only": focus_only,
            "count": len(rows),
            "frames": [_frame_to_dict(frame) for frame in rows],
        }

    @app.get("/v1/timeline")
    async def timeline(
        day: str | None = Query(default=None, description="YYYY-MM-DD"),
        include_passive: bool = Query(default=False, description="include non-focused monitor activity"),
    ) -> dict:
        parsed_day = _parse_day(day)
        rows = store.frames_for_day(parsed_day, limit=20000, focused_only=not include_passive)
        segments = segment_frames(rows)
        buckets = build_bucketed_timeline(segments, bucket_minutes=settings.bucket_minutes)

        return {
            "date": parsed_day.isoformat(),
            "include_passive": include_passive,
            "frames": len(rows),
            "segments": [segment_to_dict(segment) for segment in segments],
            "timeline": buckets,
            "daily_summary": build_daily_summary(segments),
        }

    @app.get("/v1/inefficiencies")
    async def inefficiencies(
        day: str | None = Query(default=None, description="YYYY-MM-DD"),
        focused_only: bool = Query(default=True, description="analyze focused-display timeline only"),
    ) -> dict:
        parsed_day = _parse_day(day)
        all_rows = store.frames_for_day(parsed_day, limit=20000, focused_only=False)
        all_segments = segment_frames(all_rows)
        segments = [segment for segment in all_segments if segment.is_focused_display] if focused_only else all_segments
        report = detect_inefficiencies(segments, debug=settings.analysis_debug_logging)

        passive_seconds = sum(segment.duration_seconds for segment in all_segments if not segment.is_focused_display)
        focused_seconds = sum(segment.duration_seconds for segment in all_segments if segment.is_focused_display)
        total_seconds = focused_seconds + passive_seconds

        report["metrics"]["focused_minutes"] = round(focused_seconds / 60, 1)
        report["metrics"]["passive_reference_minutes"] = round(passive_seconds / 60, 1)
        report["metrics"]["passive_reference_ratio"] = (
            round(passive_seconds / total_seconds, 3) if total_seconds else 0.0
        )

        if settings.analysis_debug_logging:
            LOGGER.info(
                "inefficiency endpoint day=%s focused_only=%s segments=%d total_segments=%d score=%s",
                parsed_day.isoformat(),
                focused_only,
                len(segments),
                len(all_segments),
                report.get("score"),
            )

        return {
            "date": parsed_day.isoformat(),
            "focused_only": focused_only,
            "segments_total": len(all_segments),
            "segments": len(segments),
            "report": report,
        }

    @app.get("/v1/search")
    async def search(
        q: str = Query(description="free text query"),
        day: str | None = Query(default=None, description="optional YYYY-MM-DD"),
        focus_only: bool = Query(default=False, description="search only focused-display frames"),
        limit: int = Query(default=100, ge=1, le=1000),
    ) -> dict:
        parsed_day = _parse_day(day) if day else None
        rows = store.search_frames(q, parsed_day, limit=limit, focused_only=focus_only)
        return {
            "query": q,
            "date": parsed_day.isoformat() if parsed_day else None,
            "focus_only": focus_only,
            "count": len(rows),
            "frames": [_frame_to_dict(frame) for frame in rows],
        }

    return app


def _parse_day(day: str | None):
    try:
        return parse_day_or_today(day)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid day, expected YYYY-MM-DD") from exc


def _frame_to_dict(frame: ActivityFrame) -> dict:
    return {
        "id": frame.id,
        "captured_at": frame.captured_at.isoformat(),
        "frame_kind": frame.frame_kind,
        "keyframe_group": frame.keyframe_group,
        "change_ratio": frame.change_ratio,
        "ocr_scope": frame.ocr_scope,
        "changed_regions": _parse_changed_regions(frame.changed_regions_json),
        "display_id": frame.display_id,
        "display_name": frame.display_name,
        "is_primary_display": frame.is_primary_display,
        "is_focused_display": frame.is_focused_display,
        "focused_app_name": frame.focused_app_name,
        "focused_window_title": frame.focused_window_title,
        "app_name": frame.app_name,
        "window_title": frame.window_title,
        "terminal_context": _parse_json_object(frame.terminal_context_json),
        "token_count": frame.token_count,
        "ocr_text": frame.ocr_text,
    }


def _iso(value) -> str | None:
    if value is None:
        return None
    return value.isoformat()


def _parse_changed_regions(value: str | None) -> list[dict] | None:
    if not value:
        return None
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, list) else None


def _parse_json_object(value: str | None) -> dict | None:
    if not value:
        return None
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _capture_metrics_response(day: str, rows: list[dict]) -> dict:
    tz = local_timezone()
    hourly: dict[datetime, dict] = {}
    totals = {
        "cycles": 0,
        "displays_targeted": 0,
        "keyframes": 0,
        "deltas": 0,
        "skipped": 0,
        "duplicates": 0,
        "stored": 0,
    }

    for row in rows:
        captured_at = datetime.fromisoformat(str(row["captured_at"]))
        local_dt = captured_at.astimezone(tz)
        bucket = local_dt.replace(minute=0, second=0, microsecond=0)

        entry = hourly.setdefault(
            bucket,
            {
                "cycles": 0,
                "displays_targeted": 0,
                "keyframes": 0,
                "deltas": 0,
                "skipped": 0,
                "duplicates": 0,
                "stored": 0,
            },
        )

        cycle_counts = {
            "cycles": 1,
            "displays_targeted": int(row["displays_targeted"]),
            "keyframes": int(row["keyframes"]),
            "deltas": int(row["deltas"]),
            "skipped": int(row["skipped"]),
            "duplicates": int(row["duplicates"]),
            "stored": int(row["stored"]),
        }

        for key, value in cycle_counts.items():
            entry[key] += value
            totals[key] += value

    hourly_rows = []
    for bucket_start in sorted(hourly.keys()):
        values = hourly[bucket_start]
        considered = max(1, values["keyframes"] + values["deltas"] + values["skipped"])
        ocr_attempts = max(1, values["keyframes"] + values["deltas"])

        hourly_rows.append(
            {
                "hour_start": bucket_start.isoformat(),
                "hour_end": (bucket_start + timedelta(hours=1)).isoformat(),
                "cycles": values["cycles"],
                "displays_targeted": values["displays_targeted"],
                "keyframes": values["keyframes"],
                "deltas": values["deltas"],
                "skipped": values["skipped"],
                "duplicates": values["duplicates"],
                "stored": values["stored"],
                "ratios": {
                    "keyframe_ratio": round(values["keyframes"] / considered, 4),
                    "delta_ratio": round(values["deltas"] / considered, 4),
                    "skip_ratio": round(values["skipped"] / considered, 4),
                    "stored_ratio_of_ocr": round(values["stored"] / ocr_attempts, 4),
                },
            }
        )

    considered_total = max(1, totals["keyframes"] + totals["deltas"] + totals["skipped"])
    ocr_attempts_total = max(1, totals["keyframes"] + totals["deltas"])

    return {
        "date": day,
        "cycles": totals["cycles"],
        "totals": {
            **totals,
            "ratios": {
                "keyframe_ratio": round(totals["keyframes"] / considered_total, 4),
                "delta_ratio": round(totals["deltas"] / considered_total, 4),
                "skip_ratio": round(totals["skipped"] / considered_total, 4),
                "stored_ratio_of_ocr": round(totals["stored"] / ocr_attempts_total, 4),
            },
        },
        "hourly": hourly_rows,
    }
