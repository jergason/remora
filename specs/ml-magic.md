# remora ml+llm plan ("ml magic")

last updated: 2026-03-14
status: exploration roadmap

## 1) why this exists

this doc is the practical plan for turning remora's raw telemetry into high-quality "what i worked on" summaries.

it is also a learning roadmap for ml/ai engineering in practice, with clear experiments, metrics, and decision gates.

## 2) target outcomes

1. produce useful daily/weekly summaries from local telemetry.
2. support low-latency q&a ("what was i doing from 2-4pm?").
3. keep privacy-first defaults (local-first; no screenshot upload by default).
4. build this incrementally so each step teaches a real ml/ai skill.

## 3) non-goals (for now)

- training a giant foundation model from scratch.
- sending raw screenshots continuously to cloud models.
- trying to optimize everything at once before we have eval data.

## 4) current data we can already use

from remora today:

- frame-level OCR text and metadata
- keyframe/delta/skip behavior and capture metrics
- focused app/window and display attribution
- timeline segments and daily summary endpoints
- terminal enrichment (`terminal_context`) including tmux panes, cwd-like paths, commands (when available)

this is enough to build a strong hybrid pipeline without touching raw images.

## 5) approach options (and when to use them)

### option a: prompt-only llm over chunked telemetry

what it is:

- deterministic chunking + strong prompt to a general model

pros:

- fastest to ship
- best first baseline
- easiest to debug

cons:

- can be inconsistent in style/labels without constraints

recommendation:

- start here first

### option b: lightweight boundary/classification models + llm summarizer

what it is:

- small supervised model predicts block boundaries
- small model classifies block/project/activity
- llm writes final natural-language summaries

pros:

- very low latency for chunking + labeling
- stable behavior and cheap inference
- good real-world ml learning loop

cons:

- requires labeled data and eval setup

recommendation:

- best second step after prompt baseline

### option c: lora/adapters for summary model behavior

what it is:

- fine-tune adapters on summary outputs (style/schema consistency)

pros:

- cheaper than full fine-tune
- improves consistency once dataset exists

cons:

- still needs curated training pairs
- does not fix bad chunking inputs

recommendation:

- explore only after good chunking + eval data

### option d: full model fine-tune

what it is:

- update a large fraction of model weights

pros:

- highest customization ceiling

cons:

- expensive, complex, easy to overfit
- often unnecessary early

recommendation:

- defer; likely overkill for v1/v2

### option e: screenshot-to-llm summarization

what it is:

- feed images directly to multimodal model for understanding

pros:

- sometimes useful fallback for OCR misses

cons:

- expensive/noisy at scale
- privacy risk if remote
- harder to cache and evaluate deterministically

recommendation:

- use only as selective fallback, not default pipeline

## 6) recommended architecture (v1)

hybrid pipeline:

1. ingest frames from sqlite (`frames` table)
2. build segments (existing timeline logic)
3. merge segments into "work blocks" with deterministic rules
4. summarize each block with llm (structured json output)
5. roll up block summaries into day summary
6. store summaries + embeddings for retrieval and q&a

### why this is the recommendation

- strongest quality/cost ratio
- robust to OCR noise
- debuggable (you can inspect each stage)
- ideal for learning ai engineering: data, eval, prompting, retrieval, iteration

## 7) chunking strategy (deterministic first)

start with rules, then optionally add ml boundary model.

create a new block when one or more conditions are met:

- time gap > threshold (example: 3-5 minutes)
- focused app change + low text similarity
- terminal tmux active pane changes and path/command diverges
- large topic drift (top-term overlap below threshold)

keep in same block when:

- same app/context, small gaps, similar terms
- same repo path in terminal even if command shifts (e.g., edit -> test)

## 8) summary schema (structured output first, prose second)

have llm return strict json per block:

- `block_id`
- `time_range`
- `primary_project`
- `primary_goal`
- `actions_taken[]`
- `tools/apps[]`
- `evidence_snippets[]`
- `open_loops[]`
- `confidence` (0-1)

then create human-friendly prose from structured fields.

this makes eval and downstream search much easier.

## 9) storage additions to support ml workflows

add tables (or equivalent persisted artifacts):

- `work_blocks`
  - deterministic block boundaries + key features
- `block_summaries`
  - structured llm output + model/prompt version
- `summary_embeddings`
  - vector per block summary for retrieval
- `feedback_labels`
  - human corrections (gold data for training)

include versioning fields everywhere:

- `chunker_version`
- `prompt_version`
- `model_version`
- `generated_at`

## 10) evaluation plan (must-have)

### datasets

- curate a small "gold" set of manually reviewed days/blocks
- include diverse days (deep work, meetings, mixed terminal/browser, noisy OCR)

### metrics

for chunking:

- boundary precision/recall/f1
- over-segmentation rate
- under-segmentation rate

for summaries:

- factual grounding score (is claim supported by evidence)
- coverage score (major work streams captured)
- hallucination rate
- user usefulness rating (1-5)

for system:

- latency (p50/p95)
- cost per day summary
- cache hit rate

### decision gates

- do not fine-tune until prompt baseline is stable and measured
- do not ship new chunker/model without side-by-side eval vs baseline

## 11) latency + cost guidance

target shape:

- chunking/classification: sub-second local compute
- per-block summarization: seconds, async background
- day rollup: a few seconds
- q&a: near-instant via retrieval + small synthesis call

key rule:

- precompute summaries; do not re-run llm over all raw frames on each query.

## 12) privacy/safety posture

- local-first by default
- avoid shipping raw screenshots remotely
- redact pii before llm calls (reuse existing redaction + add guards)
- allow offline/local model mode for sensitive workflows
- include explicit "what data was sent" logging for auditability

## 13) phased roadmap

### phase 0: baseline + instrumentation

- deterministic block builder
- structured llm block summaries
- day rollups
- eval harness and prompt/model versioning

exit criteria:

- stable summaries for several real days
- usable latency and cost profile

### phase 1: retrieval + qa

- embed block summaries
- retrieval endpoint for time/project/topic queries
- citation-style evidence snippets

exit criteria:

- can answer "what did i work on" questions quickly and correctly

### phase 2: lightweight ml models

- train boundary classifier from feedback labels
- train block classifier (project/activity)
- hybrid inference with confidence thresholds and fallbacks

exit criteria:

- better boundary f1 and lower llm spend than phase 0

### phase 3: specialization experiments (optional)

- lora/adapters for summary consistency
- selective multimodal fallback for low-confidence blocks

exit criteria:

- measurable gain over phase 2, otherwise revert

## 14) recommended immediate next steps

1. implement `work_blocks` artifact generation from current timeline output.
2. define strict json summary schema + validation.
3. add one endpoint: `GET /v1/summary/day?day=YYYY-MM-DD` backed by cached results.
4. add feedback capture UI/endpoint ("wrong/missing/correct").
5. start a tiny gold dataset (10-20 days) for eval and learning.

## 15) practical learning track (ai engineering)

to learn effectively, focus on this sequence:

1. data/feature design (chunking + metadata quality)
2. prompt and schema engineering
3. evaluation + observability
4. retrieval + grounding
5. lightweight supervised models
6. adapter tuning (lora) only when justified

this sequence mirrors production reality: data and eval win first; model cleverness comes later.

## 16) open questions

- should summary generation run continuously in background or on-demand with caching?
- what confidence threshold should trigger multimodal fallback?
- should passive monitor context be included by default in summaries?
- what is the right retention period for raw OCR vs summarized artifacts?
