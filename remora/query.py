"""remora-query: CLI for exploring remora data offline (no daemon needed)."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime
from pathlib import Path

from remora.analysis import detect_inefficiencies
from remora.config import Settings
from remora.models import ActivityFrame
from remora.storage import SQLiteStore
from remora.textutil import clip
from remora.timeline import (
    build_bucketed_timeline,
    build_daily_summary,
    segment_frames,
    segment_to_dict,
)
from remora.timeutil import local_timezone, parse_day_or_today


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _store(args: argparse.Namespace) -> SQLiteStore:
    db = Path(args.db) if args.db else Settings().db_path
    if not db.exists():
        print(f"error: database not found at {db}", file=sys.stderr)
        sys.exit(1)
    return SQLiteStore(db)


def _parse_day(value: str | None) -> date:
    return parse_day_or_today(value)


def _json_out(obj: object) -> None:
    print(json.dumps(obj, indent=2, default=str))


def _frame_row(f: ActivityFrame, show_text: bool = False) -> str:
    ts = f.captured_at.astimezone(local_timezone()).strftime("%H:%M:%S")
    app = f.app_name or "?"
    kind = f.frame_kind[0].upper()  # K or D
    focus = "*" if f.is_focused_display else " "
    tokens = f.token_count
    line = f"{ts} {focus}{kind} {app:<24s} [{tokens:>5d} tok]"
    if show_text:
        line += "  " + clip(f.ocr_text, limit=100).replace("\n", " ")
    return line


# ---------------------------------------------------------------------------
# subcommands
# ---------------------------------------------------------------------------

def cmd_frames(args: argparse.Namespace) -> None:
    """List raw frames for a day."""
    store = _store(args)
    day = _parse_day(args.day)
    rows = store.frames_for_day(day, limit=args.limit, focused_only=args.focused)

    if args.json:
        _json_out({
            "date": day.isoformat(),
            "count": len(rows),
            "frames": [_frame_dict(f) for f in rows],
        })
        return

    print(f"frames for {day.isoformat()}  ({len(rows)} frames, {'focused only' if args.focused else 'all displays'})\n")
    for f in rows:
        print(_frame_row(f, show_text=args.text))


def cmd_tail(args: argparse.Namespace) -> None:
    """Show the most recent N frames."""
    store = _store(args)
    rows = store.latest_frames(limit=args.n)
    rows.reverse()  # oldest first

    if args.json:
        _json_out({"count": len(rows), "frames": [_frame_dict(f) for f in rows]})
        return

    print(f"latest {len(rows)} frames\n")
    for f in rows:
        print(_frame_row(f, show_text=args.text))


def cmd_timeline(args: argparse.Namespace) -> None:
    """Show segmented timeline for a day."""
    store = _store(args)
    day = _parse_day(args.day)
    rows = store.frames_for_day(day, limit=20000, focused_only=not args.passive)
    segments = segment_frames(rows)
    buckets = build_bucketed_timeline(segments, bucket_minutes=args.bucket)
    summary = build_daily_summary(segments)

    if args.json:
        _json_out({
            "date": day.isoformat(),
            "frames": len(rows),
            "segments": [segment_to_dict(s) for s in segments],
            "timeline": buckets,
            "daily_summary": summary,
        })
        return

    print(f"timeline for {day.isoformat()}  ({len(rows)} frames -> {len(segments)} segments)\n")
    print(f"  {summary['narrative']}\n")

    tz = local_timezone()
    for seg in segments:
        start = seg.start.astimezone(tz).strftime("%H:%M")
        end = seg.end.astimezone(tz).strftime("%H:%M")
        dur = f"{seg.duration_seconds // 60}m{seg.duration_seconds % 60:02d}s"
        focus = "*" if seg.is_focused_display else " "
        app = seg.app_name or "?"
        terms = ", ".join(seg.top_terms[:3]) if seg.top_terms else ""
        print(f"  {start}-{end} {focus} {dur:>7s}  {app:<24s}  {terms}")


def cmd_search(args: argparse.Namespace) -> None:
    """Full-text search across OCR frames."""
    store = _store(args)
    day = _parse_day(args.day) if args.day else None
    rows = store.search_frames(args.query, day, limit=args.limit, focused_only=args.focused)

    if args.json:
        _json_out({
            "query": args.query,
            "date": day.isoformat() if day else None,
            "count": len(rows),
            "frames": [_frame_dict(f) for f in rows],
        })
        return

    scope = f"day={day.isoformat()}" if day else "all time"
    print(f"search '{args.query}' ({scope}, {len(rows)} results)\n")
    for f in rows:
        print(_frame_row(f, show_text=True))


def cmd_apps(args: argparse.Namespace) -> None:
    """Show per-app breakdown for a day."""
    store = _store(args)
    day = _parse_day(args.day)
    rows = store.frames_for_day(day, limit=20000, focused_only=args.focused)
    segments = segment_frames(rows)

    app_stats: dict[str, dict] = {}
    for seg in segments:
        app = seg.app_name or "unknown"
        entry = app_stats.setdefault(app, {"segments": 0, "frames": 0, "seconds": 0})
        entry["segments"] += 1
        entry["frames"] += seg.frame_count
        entry["seconds"] += seg.duration_seconds

    ranked = sorted(app_stats.items(), key=lambda kv: kv[1]["seconds"], reverse=True)

    if args.json:
        _json_out({"date": day.isoformat(), "apps": [{"app": app, **stats} for app, stats in ranked]})
        return

    print(f"app breakdown for {day.isoformat()}  ({'focused only' if args.focused else 'all displays'})\n")
    print(f"  {'app':<28s} {'time':>8s}  {'segments':>8s}  {'frames':>7s}")
    print(f"  {'-'*28} {'-'*8}  {'-'*8}  {'-'*7}")
    for app, stats in ranked:
        mins = stats["seconds"] // 60
        secs = stats["seconds"] % 60
        print(f"  {app:<28s} {mins:>5d}m{secs:02d}s  {stats['segments']:>8d}  {stats['frames']:>7d}")


def cmd_inefficiencies(args: argparse.Namespace) -> None:
    """Run inefficiency analysis for a day."""
    store = _store(args)
    day = _parse_day(args.day)
    all_rows = store.frames_for_day(day, limit=20000, focused_only=False)
    all_segments = segment_frames(all_rows)
    segments = [s for s in all_segments if s.is_focused_display] if args.focused else all_segments
    report = detect_inefficiencies(segments)

    if args.json:
        _json_out({"date": day.isoformat(), "segments": len(segments), "report": report})
        return

    score = report.get("score", "?")
    print(f"inefficiency report for {day.isoformat()}  (score: {score}/100, {len(segments)} segments)\n")

    metrics = report.get("metrics", {})
    for key, val in metrics.items():
        print(f"  {key}: {val}")

    findings = report.get("findings", [])
    if findings:
        print(f"\nfindings ({len(findings)}):")
        for finding in findings:
            label = finding.get("label", finding.get("rule", "?"))
            detail = finding.get("detail", "")
            print(f"  - {label}: {detail}")


def cmd_dump(args: argparse.Namespace) -> None:
    """Dump frames as JSON for piping to LLMs or other tools."""
    store = _store(args)
    day = _parse_day(args.day)
    rows = store.frames_for_day(day, limit=args.limit, focused_only=args.focused)
    segments = segment_frames(rows)
    summary = build_daily_summary(segments)

    if args.segments:
        _json_out({
            "date": day.isoformat(),
            "daily_summary": summary,
            "segments": [segment_to_dict(s) for s in segments],
        })
    else:
        # Compact frame format: strip heavy fields, keep what an LLM needs
        compact = []
        for f in rows:
            entry: dict = {
                "t": f.captured_at.isoformat(),
                "app": f.app_name,
                "window": f.window_title,
                "focused": f.is_focused_display,
                "tokens": f.token_count,
                "text": f.ocr_text,
            }
            if args.no_text:
                del entry["text"]
            compact.append(entry)

        _json_out({
            "date": day.isoformat(),
            "daily_summary": summary,
            "frame_count": len(compact),
            "frames": compact,
        })


def cmd_context(args: argparse.Namespace) -> None:
    """Show a single frame's full OCR text (for detailed inspection)."""
    store = _store(args)
    # We need to fetch by ID - use a small wrapper
    import sqlite3
    from remora.storage import FRAME_COLUMNS, _row_to_frame

    conn = sqlite3.connect(store.db_path)
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        f"SELECT {FRAME_COLUMNS} FROM frames WHERE id = ?", (args.id,)
    ).fetchone()
    conn.close()

    if not row:
        print(f"error: frame {args.id} not found", file=sys.stderr)
        sys.exit(1)

    frame = _row_to_frame(row)

    if args.json:
        _json_out(_frame_dict(frame))
        return

    tz = local_timezone()
    ts = frame.captured_at.astimezone(tz).strftime("%Y-%m-%d %H:%M:%S")
    print(f"frame #{frame.id}  {ts}")
    print(f"  app: {frame.app_name}  window: {frame.window_title}")
    print(f"  kind: {frame.frame_kind}  focused: {frame.is_focused_display}  tokens: {frame.token_count}")
    print(f"  display: {frame.display_name} (id={frame.display_id}, primary={frame.is_primary_display})")
    print()
    print(frame.ocr_text)


# ---------------------------------------------------------------------------
# frame dict helper (shared by JSON outputs)
# ---------------------------------------------------------------------------

def _frame_dict(f: ActivityFrame) -> dict:
    return {
        "id": f.id,
        "captured_at": f.captured_at.isoformat(),
        "frame_kind": f.frame_kind,
        "app_name": f.app_name,
        "window_title": f.window_title,
        "focused_app_name": f.focused_app_name,
        "is_focused_display": f.is_focused_display,
        "display_id": f.display_id,
        "display_name": f.display_name,
        "token_count": f.token_count,
        "change_ratio": f.change_ratio,
        "ocr_text": f.ocr_text,
    }


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        prog="remora-query",
        description="explore remora activity data (no daemon needed)",
    )
    parser.add_argument("--db", help="path to remora.db (default: ~/.remora/remora.db)")
    sub = parser.add_subparsers(dest="command")

    # --- frames ---
    p = sub.add_parser("frames", help="list raw frames for a day")
    p.add_argument("day", nargs="?", help="YYYY-MM-DD (default: today)")
    p.add_argument("-n", "--limit", type=int, default=500)
    p.add_argument("-f", "--focused", action="store_true", help="focused display only")
    p.add_argument("-t", "--text", action="store_true", help="show truncated OCR text")
    p.add_argument("--json", action="store_true")

    # --- tail ---
    p = sub.add_parser("tail", help="show most recent N frames")
    p.add_argument("-n", type=int, default=20, help="number of frames")
    p.add_argument("-t", "--text", action="store_true", help="show truncated OCR text")
    p.add_argument("--json", action="store_true")

    # --- timeline ---
    p = sub.add_parser("timeline", help="segmented timeline for a day")
    p.add_argument("day", nargs="?", help="YYYY-MM-DD (default: today)")
    p.add_argument("--passive", action="store_true", help="include passive displays")
    p.add_argument("--bucket", type=int, default=15, help="bucket size in minutes")
    p.add_argument("--json", action="store_true")

    # --- search ---
    p = sub.add_parser("search", help="full-text search OCR frames")
    p.add_argument("query", help="search text")
    p.add_argument("--day", help="YYYY-MM-DD (default: all time)")
    p.add_argument("-n", "--limit", type=int, default=50)
    p.add_argument("-f", "--focused", action="store_true")
    p.add_argument("--json", action="store_true")

    # --- apps ---
    p = sub.add_parser("apps", help="per-app time breakdown for a day")
    p.add_argument("day", nargs="?", help="YYYY-MM-DD (default: today)")
    p.add_argument("-f", "--focused", action="store_true")
    p.add_argument("--json", action="store_true")

    # --- inefficiencies ---
    p = sub.add_parser("inefficiencies", help="run inefficiency analysis")
    p.add_argument("day", nargs="?", help="YYYY-MM-DD (default: today)")
    p.add_argument("-f", "--focused", action="store_true", default=True)
    p.add_argument("--json", action="store_true")

    # --- dump ---
    p = sub.add_parser("dump", help="dump frames as JSON for LLM consumption")
    p.add_argument("day", nargs="?", help="YYYY-MM-DD (default: today)")
    p.add_argument("-n", "--limit", type=int, default=2000)
    p.add_argument("-f", "--focused", action="store_true")
    p.add_argument("--segments", action="store_true", help="dump segments instead of raw frames")
    p.add_argument("--no-text", action="store_true", help="omit OCR text (metadata only)")

    # --- context ---
    p = sub.add_parser("context", help="show full OCR text for a single frame by ID")
    p.add_argument("id", type=int, help="frame ID")
    p.add_argument("--json", action="store_true")

    args = parser.parse_args()

    dispatch = {
        "frames": cmd_frames,
        "tail": cmd_tail,
        "timeline": cmd_timeline,
        "search": cmd_search,
        "apps": cmd_apps,
        "inefficiencies": cmd_inefficiencies,
        "dump": cmd_dump,
        "context": cmd_context,
    }

    if not args.command:
        parser.print_help()
        sys.exit(0)

    dispatch[args.command](args)


if __name__ == "__main__":
    main()
