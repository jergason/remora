# remora initial design spec

last updated: 2026-03-13
status: initial baseline

## 1) purpose

remora is a local-first desktop activity telemetry daemon for macos.

it captures screen context over time, converts visual state into searchable text and metadata, and exposes that timeline via a local API so tools (humans or coding agents) can answer questions like:

- what was i working on?
- where did time get fragmented?
- what workflows look inefficient?

this document is the initial spec snapshot so future versions can track deltas against original intent.

## 2) product goals

1. record a high-signal activity timeline with low user effort.
2. keep all data local by default.
3. support multi-monitor setups and distinguish active focus from passive reference screens.
4. reduce OCR cost/noise with keyframe + delta capture strategy.
5. expose simple JSON endpoints for downstream analysis and assistants.
6. provide practical inefficiency insights without requiring a cloud LLM.

## 3) non-goals (initial)

- no cloud sync.
- no remote auth model.
- no video recording/replay UI.
- no guaranteed semantic understanding of intent from OCR alone.
- no strong claims of productivity scoring accuracy; this is directional telemetry.

## 4) primary use cases

- daily retrospective of what happened across coding/chat/browser workflows.
- automated prompts for assistants to analyze workflow friction.
- search for "when did i touch X?" across OCR text.
- identify context-switching, short work bursts, and communication overhead.

## 5) architecture overview

runtime components:

- `remora/capture.py`
  - multi-display screenshot capture
  - focused app/window discovery
  - keyframe/delta/skip classification
  - OCR and redaction
- `remora/service.py`
  - background loop scheduling
  - duplicate suppression
  - capture-cycle persistence
- `remora/storage.py`
  - sqlite schema + migrations
  - frame and cycle read/write queries
- `remora/timeline.py`
  - frame segmentation and bucketed summaries
- `remora/analysis.py`
  - rule-based inefficiency heuristics
- `remora/api.py`
  - local fastapi JSON API
- `remora/cli.py`
  - process startup and env overrides

## 6) capture pipeline spec

### 6.1 cycle loop

each cycle:

1. detect focused app/window and display geometry.
2. choose displays to capture (`all` or focused/main based on config).
3. capture screenshot per display (`screencapture -D`).
4. compare with prior display state.
5. classify frame type:
   - `keyframe`
   - `delta`
   - `skip`
6. run OCR if needed.
7. redact/normalize text.
8. emit candidate frame(s).
9. persist frames and cycle counters.

### 6.2 multi-monitor and focus attribution

- each frame carries display metadata and focused context.
- focused display selection priority:
  1. focused window bounds overlap,
  2. OCR token match to focused title/app,
  3. last known focused display,
  4. main display fallback.
- passive monitor activity is preserved but marked (`is_focused_display=false`).

### 6.3 keyframe/delta/skip policy

defaults:

- forced keyframe every 60s.
- keyframe on large pixel change.
- delta on moderate change; OCR only changed regions.
- skip OCR on tiny change (clock/menu-bar style noise).

### 6.4 OCR preprocessing and execution

- grayscale -> autocontrast -> binary threshold.
- tesseract OCR (`--oem 3 --psm 6`).
- keyframe: full frame OCR.
- delta: OCR only changed tile regions.
- low-text results can be dropped (`min_text_chars`).

### 6.5 redaction

optional text redaction before persistence for:

- email-like patterns
- phone-like patterns
- ssn-like patterns

## 7) storage spec

sqlite database includes two core tables:

### 7.1 `frames`

stores OCR-derived activity records with:

- timestamp
- frame kind and keyframe group
- change ratio and OCR scope
- changed region metadata
- display and focus attribution
- focused app/window context
- normalized OCR text + hash + token count

### 7.2 `capture_cycles`

stores per-cycle telemetry:

- targeted display count
- keyframe/delta/skip counts
- duplicate drops
- stored frame count
- focused display/app snapshot

## 8) API spec (v1)

base url: `http://127.0.0.1:4477`

- `GET /health`
  - daemon counters + latest capture status
- `GET /v1/frames`
  - raw frames by day
  - supports `focus_only`
- `GET /v1/timeline`
  - segmented timeline and daily summary
  - supports `include_passive`
- `GET /v1/inefficiencies`
  - rule-based inefficiency report
  - supports `focused_only`
- `GET /v1/search`
  - text search over OCR history
  - supports `focus_only`
- `GET /v1/metrics/capture`
  - hourly and daily capture efficiency metrics
  - keyframe:delta:skip ratios

## 9) inefficiency inference spec (initial)

inference is deterministic/rule-based (no llm required in v1).

inputs are timeline segments and derived metrics:

- context switches per hour
- short-segment ratio (<3 minutes)
- revisit loops within 30 minutes
- comms-app time ratio
- short browser burst count

output:

- `score` (0-100, higher is better)
- `metrics` map
- `findings[]` with severity, evidence detail, and suggestion text

known limitation: this is heuristic and may miss nuanced intent.

## 10) privacy and safety requirements

- local-only data path by default.
- screenshots deleted after OCR by default.
- configurable app ignore list for sensitive apps.
- no remote transmission required for core function.
- users must explicitly grant macos screen recording + accessibility permissions.

## 11) operability and debugging

- standard run modes via CLI and env vars.
- optional debug logging for capture and analysis paths.
- health endpoint as quick liveliness/status check.
- capture metrics endpoint to tune thresholds over time.

## 12) configuration surface (initial)

all runtime config is env-driven with `REMORA_` prefix.

key groups:

- capture cadence and dedupe
- keyframe/delta thresholds
- display strategy (`capture_all_displays`)
- OCR and redaction
- ignored app list
- API host/port
- debug logging toggles

## 13) success criteria for v1

functional:

- daemon runs continuously without crashing.
- timeline and search endpoints return meaningful data.
- multi-monitor focus attribution is mostly correct.
- keyframe/delta policy materially reduces OCR workload.

quality:

- capture metrics show non-trivial skip ratio on stable screens.
- no sustained file descriptor growth under normal load.
- inefficiency output is directionally useful for workflow tuning.

## 14) expected evolution areas

likely next iterations:

- app-specific enrichers (browser url, editor file, git context)
- local llm summarization layer on top of structured telemetry
- better active input signals (keyboard/mouse idleness)
- quality scoring/confidence for OCR and focus attribution
- long-term retention and compaction strategy

## 15) open questions

- what threshold profile best balances OCR cost vs recall per user setup?
- should passive reference time be excluded from all productivity metrics by default?
- what confidence model should gate low-signal inference output?
- where should llm augmentation sit: endpoint-time or background summarization?
