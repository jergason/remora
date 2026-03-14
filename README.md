# remora

`remora` is a local-first activity daemon for macOS.

it periodically captures your screen(s), runs OCR, stores structured activity events in SQLite, and exposes a local JSON API for timeline + workflow analysis.

## what it does

- captures one or all connected displays on a fixed interval
- identifies focused app/window and focused display
- classifies each capture as `keyframe`, `delta`, or `skip`
- OCRs full keyframes and changed regions on deltas
- redacts basic PII patterns before storage
- stores frames and capture-cycle metrics in SQLite
- serves timeline, inefficiency, search, and capture-quality metrics over HTTP

## how it works

### 1) capture + focus detection

on each cycle, `remora`:

1. reads connected display geometry with JXA (`osascript -l JavaScript`)
2. reads frontmost app/window from `System Events`
3. captures each target display via `screencapture -x -D <display_id>`

focus metadata is attached to every stored frame so passive reference monitors can be separated from active work.

### 2) keyframe / delta / skip classification

for each display, remora keeps in-memory state:

- previous grayscale frame
- last keyframe timestamp
- current keyframe group id

it computes pixel-diff change ratio and applies thresholds:

- `keyframe`: first frame, forced interval, focus context switch, or large change
- `delta`: medium change (OCR only changed regions)
- `skip`: tiny change (do not OCR)

this reduces OCR cost and improves signal quality vs repeatedly OCRing static UI.

### 3) OCR pipeline

- grayscale + autocontrast + threshold preprocessing
- tesseract OCR (`pytesseract`)
- keyframes: full-frame OCR
- deltas: tile-based changed region detection, OCR only those regions
- normalization + optional redaction (`email`, `phone`, `ssn-like`)

### 4) storage

two tables in SQLite:

- `frames`: OCR output and focus/display metadata
- `capture_cycles`: per-cycle counts (keyframes/deltas/skips/duplicates/stored)

schema migrations are applied automatically at startup.

### 5) timeline + analysis

- frames are segmented into contiguous work blocks
- daily timeline can include focused-only or passive monitor activity
- inefficiency heuristics score fragmentation, switching, comms overhead, etc.
- capture metrics endpoint reports hourly keyframe:delta:skip ratios

## requirements

- macOS (uses `screencapture` + AppleScript/JXA)
- Python 3.11+
- uv (recommended)
- tesseract OCR engine

install tesseract:

```bash
brew install tesseract
```

## setup

```bash
brew install uv
uv sync --extra test
```

for development (tests + lint/format):

```bash
uv sync --extra test --extra dev
```

lint + format:

```bash
uv run ruff check .
uv run ruff format --check .
```

auto-fix lint issues + apply formatting:

```bash
uv run ruff check . --fix
uv run ruff format .
```

## permissions (important)

grant these in macOS privacy settings:

- screen recording permission for terminal/python runtime
- accessibility permission for focus/window inspection

without these, captures or focus tagging may be incomplete.

## run

```bash
uv run remora --interval 8 --port 4477
```

or:

```bash
uv run python -m remora --interval 8 --port 4477
```

### cli flags

- `--host` API host (default from config)
- `--port` API port (default `4477`)
- `--interval` capture interval seconds
- `--db-path` SQLite path
- `--keep-screenshots` keep PNGs after OCR
- `--capture-debug` verbose capture/OCR debug logs
- `--analysis-debug` verbose inefficiency-inference logs
- `--log-level` uvicorn log level

### debug logging

to see detailed capture/OCR and inference logs:

```bash
uv run remora --capture-debug --analysis-debug --log-level info
```

or with env vars:

```bash
REMORA_CAPTURE_DEBUG_LOGGING=true REMORA_ANALYSIS_DEBUG_LOGGING=true uv run remora
```

## api overview

base URL: `http://127.0.0.1:4477`

- `GET /health`
  - daemon counters and last cycle/frame info
- `GET /v1/frames?day=YYYY-MM-DD&focus_only=true`
  - raw frame events
- `GET /v1/timeline?day=YYYY-MM-DD&include_passive=false`
  - segmented timeline + daily summary
- `GET /v1/inefficiencies?day=YYYY-MM-DD&focused_only=true`
  - heuristic inefficiency report (rule-based, not LLM-driven)
- `GET /v1/search?q=...&focus_only=true`
  - OCR text search
- `GET /v1/metrics/capture?day=YYYY-MM-DD`
  - hourly capture quality/efficiency ratios

quick test:

```bash
curl http://127.0.0.1:4477/health
curl "http://127.0.0.1:4477/v1/timeline?day=$(date +%F)"
curl "http://127.0.0.1:4477/v1/inefficiencies?day=$(date +%F)"
curl "http://127.0.0.1:4477/v1/metrics/capture?day=$(date +%F)"
```

## frame schema highlights

important `frames` fields:

- `frame_kind`: `keyframe` or `delta`
- `keyframe_group`: groups deltas under a keyframe chain
- `change_ratio`: pixel-change ratio vs previous frame (same display)
- `ocr_scope`: `full` or `regions`
- `changed_regions`: delta OCR bounding boxes
- `display_id`, `display_name`, `is_primary_display`
- `is_focused_display`, `focused_app_name`, `focused_window_title`
- `terminal_context` (when focused app is a terminal; includes tmux window/pane cwd + command metadata when available)
- `ocr_text`, `text_hash`, `token_count`

`capture_cycles` tracks per cycle:

- `keyframes`, `deltas`, `skipped`
- `duplicates` (dedupe drops)
- `stored` (frames written)

## config

configuration is env-driven via `REMORA_*`.

### core

- `REMORA_CAPTURE_INTERVAL_SECONDS=8`
- `REMORA_DB_PATH=~/.remora/remora.db`
- `REMORA_CAPTURE_ALL_DISPLAYS=true`
- `REMORA_KEEP_SCREENSHOTS=false`
- `REMORA_OCR_LANG=eng`
- `REMORA_REDACT_PII=true`
- `REMORA_IGNORE_APPS_CSV="1Password,Bitwarden,Keychain Access,LastPass"`
- `REMORA_BUCKET_MINUTES=15`
- `REMORA_CAPTURE_DEBUG_LOGGING=false`
- `REMORA_ANALYSIS_DEBUG_LOGGING=false`

### keyframe/delta tuning

- `REMORA_KEYFRAME_INTERVAL_SECONDS=60`
- `REMORA_KEYFRAME_MIN_CHANGE_RATIO=0.18`
- `REMORA_DELTA_MIN_CHANGE_RATIO=0.01`
- `REMORA_PIXEL_CHANGE_INTENSITY_THRESHOLD=24`
- `REMORA_DELTA_GRID_ROWS=6`
- `REMORA_DELTA_GRID_COLS=8`
- `REMORA_DELTA_TILE_CHANGE_RATIO=0.05`
- `REMORA_DELTA_MAX_REGIONS=8`

## privacy notes

- all data stays local in SQLite
- screenshots are deleted by default after OCR
- basic PII redaction runs before text storage
- sensitive apps can be excluded entirely

this project still captures screen content, so treat it as sensitive local telemetry.

## implementation map

- `remora/capture.py` capture, focus detection, keyframe/delta logic, OCR
- `remora/service.py` background loop, dedupe, cycle persistence
- `remora/storage.py` SQLite schema, migrations, query methods
- `remora/timeline.py` segmentation + bucketed timeline summaries
- `remora/analysis.py` inefficiency heuristics
- `remora/api.py` FastAPI routes
- `remora/config.py` env-backed settings

## troubleshooting

- no frames show up:
  - verify screen recording permission
  - check `/health` for `last_error`
- focus data missing:
  - verify accessibility permission
- OCR too noisy:
  - increase `REMORA_DELTA_MIN_CHANGE_RATIO`
  - increase `REMORA_KEYFRAME_INTERVAL_SECONDS`
  - tighten ignored apps list

## future improvements

- optional local LLM summarization on timeline segments
- app-specific enrichers (browser URL/editor file)
- launchd service for auto-start on login
