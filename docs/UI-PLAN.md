# Fool Lab — UI plan

Status: **implemented** (screens, decisions, pipeline runner, dark theme). Scope: the browser UI for
visualising analysis outcomes and for running the pipeline on new recommendations.

Implemented with these answers to the open questions:

1. Decisions record `act`/`pass` **plus optional actual fill** (price, shares, date), and the shadow book
   compares fill with the theoretical entry (mean slippage).
2. The weekly job **retrains** as well as syncing, building, and scoring (`foollab weekly`, exposed as
   *Run weekly* on Today and Pipeline).
3. Comparables are restricted to the **same service**, falling back to all services only when the
   service has no labelled history.
4. **Dark theme** ships with a toggle in the header, a `?theme=dark` override for sharing, and system
   preference as the default.

Deviations from the sketch below: the pipeline log is polled from the run record rather than streamed
line by line; the coverage calendar is not built (the Pipeline page lists failures instead); charts are
server-rendered SVG rather than JS-driven.

## 1. What the UI is for

Three jobs, in the order they happen:

1. **Decide what to act on**, once a week, right after the Motley Fool mail arrives. Time budget: two
   minutes. Needs: what is new, what the model says, how much to trust it, and the size of the caveat.
2. **Audit whether past calls worked**, once a quarter. Time budget: twenty minutes. Needs: base rate
   with intervals, which slices (if any) separate from it, calibration, and the ability to see that
   most apparent patterns are noise.
3. **Run the pipeline without a terminal**, whenever mail arrives. Needs: one button, visible step
   status, and an honest list of what failed.

The current UI serves (2) reasonably and (1) barely: the dashboard is a status page, not a decision
page, and the only way to run the pipeline is `POST /actions/{name}` behind an unlabelled button row.
There is no forward test at all — the model is always re-scored in hindsight, so nothing records what
it said *before* an outcome was known.

## 2. Principles

These are the review findings turned into interface rules. They are not stylistic preferences; each
one prevents a specific way this product could mislead.

| # | Rule | Why |
|---|---|---|
| 1 | No naked point estimate. Every hit rate, alpha, and probability is shown with `n` and an interval. | Buckets of 7 rows look like findings. |
| 2 | The base rate is always visible as a reference line, never implied. | "62% of the time" means nothing without the base rate beside it. |
| 3 | Count the looks. A visible tally of slices examined, with the adjusted threshold, grows as the user filters. | Every filter is a new comparison; the UI must cost what the statistics cost. |
| 4 | Simulation is not evidence. Any page whose numbers include synthetic or unpriceable data says so in the first screenful. | The demo once showed a 92% probability from a random walk. |
| 5 | Calibration before confidence. The score carries its calibration gap; position size is withheld when the gap is large. | An uncalibrated score is a ranking, not a probability. |
| 6 | Predictions freeze at decision time. A shadow-book row is written when the model first scores a live call, and its probability is never recomputed. | Otherwise every "backtest" is a hindsight story. |
| 7 | One primary action per screen. | Today: log a decision. Outcomes: change the horizon. Pipeline: run. |

## 3. Information architecture

Five destinations, replacing the current six-tab row. The recommendation list survives as a filter
view inside Outcomes; `recommendations/{id}` stays as the detail page.

```
Today            /today            decision queue  (new; replaces the dashboard)
Outcomes         /outcomes         base rate, slices, calibration, explorer (merges /analysis)
Recommendation   /recommendations/{id}   one call in depth (extended)
Model            /model            walk-forward evidence, coefficients, versions (new)
Pipeline         /pipeline         run, schedule, failures, data health (merges /import + actions)
```

Redirects: `/` → `/today`, `/analysis` → `/outcomes`, `/ranking` → `/outcomes?view=open`,
`/import` → `/pipeline`.

## 4. Screens

### 4.1 Today — the decision queue

**Purpose:** "what needs a decision today, and is the data fresh enough to trust?"

![Today wireframe](wireframes/today.png)

*Freshness chips, the decision queue with calibration glyphs and withheld sizes, the pipeline rail, and
the funnel that explains why a model may not exist yet.*

**Layout**, top to bottom:

- **Freshness strip.** Three chips: `3 new emails` · `prices 2 days stale` · `model trained 41 days ago`.
  Each chip links to the Pipeline screen. If a chip is a problem, it is amber; if data is missing
  entirely, red.
- **Queue table.** Open recommendations, newest first, one row per call:
  - ticker and company, call date
  - **score** with a small calibration glyph (filled = calibrated within 15 points, hollow = not)
  - **band alpha** with `n` and interval, or `—` when the band is thin
  - **size** or the reason it is withheld (hover reveals `result.size_note`)
  - flags: `new`, `unpriceable`, `synthetic`
  - **Log decision** button → inline row expansion: `Act` / `Pass`, size, note. Writes `decisions`.
- **Right rail.** Pipeline state: last sync, rows per step, a `Run` button. Below it, the funnel for
  this month: emails → recommendations → priced → labelled → trainable. The funnel is the answer to
  "why is there no model yet".

**Empty and blocked states**
- No recommendations: explain the two ways in (IMAP, mbox) with a single primary button.
- No model: replace the score column with a "not enough history" note and show how many more labelled
  calls are needed (`min_labels_for_model − labelled`).
- Model refused (zero purged folds): the column stays empty and the rail explains why, link to Model.

**Acceptance:** a first-time user can tell, without scrolling, whether the data is fresh, what the top
three calls are, and why a size is missing.

### 4.2 Recommendation detail

Extends the existing page; the top half becomes visual, the bottom stays textual.

![Recommendation detail wireframe](wireframes/detail.png)

*Entry marker on a price-versus-benchmark timeline, contribution waterfall, horizon table with
intervals, comparables, and the decision row that freezes the prediction.*

- **Outcome timeline.** Adjusted close since 60 days before entry, benchmark rebased to the same start,
  vertical entry marker, hollow ticks at each horizon that has closed, worst-drawdown shaded band.
  Censored horizons are drawn as dotted ticks labelled "open".
- **Horizon table.** Per horizon: return, benchmark, alpha with interval, drawdown, verdict. Alpha
  intervals come from the ticker cluster bootstrap already used in analysis.
- **Why this score.** A contribution waterfall of the top five `predict()` contributions, signed bars
  around a vertical zero line, each labelled with the raw feature value and its z-score. Footer:
  model version, trained-through date, calibration gap at this horizon.
- **Comparables.** Five nearest historical recommendations by standardised feature distance, each with
  its outcome and a mini interval. This is the intuitive version of "what has looked like this before".
- **Decision log.** If a decision exists, show it with its frozen prediction; if not, the same inline
  form as Today.
- **Source email.** Collapsed by default, with the parser evidence list above it.

### 4.3 Outcomes — the evidence explorer

**Purpose:** "does anything actually separate from the base rate, and how much should I discount that?"

![Outcomes wireframe](wireframes/outcomes.png)

*Base rate with its cluster interval, the slice dot plot against that base line, the looks counter, and
calibration showing a −46 point gap — the reason sizes are withheld.*

- **Base-rate card.** Hit rate with cluster interval, `n`, distinct tickers, and a `vs 50%` verdict
  (`above` / `below` / `indistinguishable`). This is the anchor for everything below.
- **Slice dot plot** (the main visual). One row per bucket across the selected group:
  - x = hit rate, dot = point estimate, whiskers = interval, dashed vertical line = base rate, grey
    band = the interval around the base rate
  - row label, `n`, and ticker count; rows with `tickers < 4` get an explicit "not promotable" mark
  - group switcher: action, service, analyst, momentum, trend, volatility, drawdown, regime, news,
    cadence. Calendar year is present but visually de-emphasised and labelled **descriptive only**.
- **Looks counter.** A small persistent readout: `14 slices examined · BH threshold 0.10 · strongest
  adjusted p = 0.53`. It increments as the user explores, making the cost of looking visible.
- **Calibration panel.** Predicted vs actual by probability band with the 45° line, band `n`, and the
  mean-prediction-versus-base-rate gap. Points sized by `n`.
- **Fold sampler.** A tiny "reshuffle" control that runs the permutation test again with a new seed,
  showing the p-value jitter. Cheap honesty about how unstable the number is.

**Filters:** horizon, action, service, date range, minimum `n`. Filters update the URL (shareable,
bookmarkable, and every combination is a documented look).

### 4.4 Model

- **Fold chart.** Timeline of walk-forward folds: training span, purge gap, test span, coloured per fold,
  with `n_train`/`n_test` on hover. This is the single picture that proves the purge.
- **Metrics table** per horizon: AUC, Brier, accuracy, calibration gap, top-k lift with `n_test`.
  Horizons with no scored folds show `unavailable`, not zeros.
- **Calibration curve** with bootstrap band.
- **Coefficient forest plot.** Logistic coefficients on standardised features with bootstrap intervals;
  zero line. Sorted by absolute effect. Labels use the existing `FEATURE_LABELS`.
- **Versions.** `runs` history: model id, created, trained-through, `n`, metrics; the newest per horizon
  is marked "in use".
- **Shadow book scorecard** (see §5): frozen predictions that have resolved, hit rate vs base rate,
  Brier, and per-band calibration. This is the only honest answer to "is the model any good on new
  calls?".

### 4.5 Pipeline

- **Preflight card.** `3 new emails since last sync` · `12 tickers need prices` · `model is 41 days old`
  · `IMAP configured: yes`. Each maps to a step.
- **Stepper.** Sync → Parse → Prices → News → Build → Train → Rank. Per step: last run, duration, counts
  (in/out/failed), and a `Run` button. `Run all` executes the safe sequence (sync → parse → prices →
  news → build → rank) and leaves `Train` separate, because retraining changes every score.
- **Live log.** The step posts a job and the page polls `/api/pipeline/status` every second, showing the
  step's last lines and its counters. No websockets.
- **Failures panel.** Unpriceable recommendations with reasons, parse failures, synthetic refusals, and
  the benchmark source (with the FRED-dividend warning when relevant). Every row links to its
  recommendation.
- **Schedule.** A cron line the app prints (`0 7 * * * cd fool-lab && … sync && … build && … rank`) rather
  than a scheduler in the app. Retraining stays manual, or weekly at most.

### 4.6 Data health (a tab inside Pipeline)

Coverage calendar by month (emails, recommendations, priced share), plus the three exception tables:
unpriceable, no-call emails, synthetic rows. A small `Rebuild derived tables` action runs `build` after
a confirmation that names what will be deleted.

## 5. Forward testing: the shadow book

This is the mechanism that makes "run it on future recommendations" mean something. Today the app
always scores open calls with the current model and never records the prediction, so any later
evaluation is retrospective.

**Flow**

1. On every `rank` (manual or scheduled), for each open recommendation, insert a `predictions` row:
   `(rec_id, horizon, model_run_id, probability, expected_alpha, base_rate, calibration_gap, features_hash, created_at)`.
   Unique on `(rec_id, horizon, model_run_id)`.
2. `features_hash` is a stable digest of the feature vector, so a later pipeline change cannot silently
   reinterpret an old prediction.
3. When the horizon closes, `build` writes the label as it does now; a projection marks the prediction
   resolved with its actual outcome. The probability is **never** rewritten.
4. The Model screen scores frozen predictions: hit rate vs base rate, Brier, calibration by band, and
   per-model-version comparison.
5. `decisions` records what the human did (`act`/`pass`, size, note). The shadow book shows both the
   model's record and the human's, side by side.

**Hypothetical equity** for acted decisions: equal-weight, entry at the label's entry price, no
rebalancing, benchmark overlay. Labelled "hypothetical" everywhere; it is not a track record.

## 6. Data model additions

```sql
CREATE TABLE predictions (
    id INTEGER PRIMARY KEY,
    rec_id INTEGER NOT NULL REFERENCES recommendations(id) ON DELETE CASCADE,
    horizon_days INTEGER NOT NULL,
    model_run_id INTEGER NOT NULL REFERENCES runs(id),
    probability REAL NOT NULL,
    expected_alpha REAL,
    base_rate REAL,
    calibration_gap REAL,
    features_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    outcome_alpha REAL,          -- filled once by build, never updated
    resolved_at TEXT,
    UNIQUE(rec_id, horizon_days, model_run_id)
);

CREATE TABLE decisions (
    id INTEGER PRIMARY KEY,
    rec_id INTEGER NOT NULL REFERENCES recommendations(id) ON DELETE CASCADE,
    action TEXT NOT NULL,        -- act | pass
    size_pct REAL,
    note TEXT,
    decided_at TEXT NOT NULL,
    UNIQUE(rec_id)
);

CREATE TABLE pipeline_runs (
    id INTEGER PRIMARY KEY,
    step TEXT NOT NULL,          -- sync | parse | prices | news | build | train | rank
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,        -- running | ok | failed
    counts TEXT,                 -- JSON
    error TEXT
);
```

`ranking.rank()` gains a write-through: it returns the same payload it does today and also persists
`predictions` for open rows (idempotent per model run).

## 7. Rendering and technical approach

- **Stay server-rendered.** Jinja templates plus Python SVG builders, exactly like the existing
  `_price_spark`. No build step, no CDN, works offline, and every chart is testable by string assertions.
- **One small vanilla JS file** (~200 lines) for: expanding a decision row, polling pipeline status,
  toggling slice groups, and chart tooltips via `<title>` elements. Progressive enhancement only — all
  numbers exist as text in the DOM.
- **Chart primitives** in `foollab/web/charts.py`: `dot_interval`, `waterfall`, `timeline_gantt`,
  `calibration`, `coverage_calendar`. Each returns an SVG string and takes a "caption data" dict so the
  template can render the table fallback.
- **Colour semantics** (colour-blind safe): base rate = neutral grey dashed; above-base = teal;
  below-base = amber; refused/unavailable = grey with a diagonal hatch; synthetic = violet hatch.
  Never encode significance by colour alone; intervals and the `not promotable` marks carry it too.
- **Accessibility:** every SVG gets `role="img"` and an `aria-label` summarising the finding; each chart
  is followed by a `<details>` table of the same numbers.
- **Performance:** `summarize()` is cached on database mtime already; add a `(horizon, filters)` cache
  key. Chunk the outcomes table at 200 rows.

## 8. Chart specification

| Chart | Encoding | Source | Mandatory annotation |
|---|---|---|---|
| Base-rate card | number + interval bar | `analysis.overall` | `n`, tickers, `vs 50%` |
| Slice dot plot | x hit rate, whiskers CI, dashed base | `analysis.groups[b].buckets` | `n`, tickers, promotable flag |
| Looks counter | text tally | session filters + `thresholds` | BH q |
| Calibration | predicted vs actual, 45° line | `model.metrics`, bands | band `n`, gap |
| Fold chart | timeline bars | `metrics.fold_details` | purge label |
| Coefficient forest | estimate ± bootstrap CI | artifact coefficients | standardised units |
| Outcome timeline | price, benchmark, entry marker | `prices`, `entry_date` | censored ticks |
| Waterfall | contribution per feature | `predict()` | model version |
| Shadow book | frozen hit rate vs base | `predictions` | sample size |
| Coverage calendar | month cells by completeness | `emails`, `prices` | counted vs expected |

## 9. Milestones

| # | Deliverable | Effort | Acceptance |
|---|---|---|---|
| M0 | `charts.py` primitives + tests | 0.5 d | every primitive renders valid SVG and a table fallback |
| M1 | Today + detail charts | 2 d | first-time user answers "fresh? what now? why no size?" without scrolling |
| M2 | Outcomes explorer | 2 d | base rate, dot plot, looks counter, calibration; filters are URL state |
| M3 | Pipeline runner, status endpoint, health tab | 2 d | a new mbox imported and ranked entirely from the browser; failures listed |
| M4 | `predictions`/`decisions`, shadow book, model screen | 2 d | a frozen prediction survives a model retrain unchanged; scorecard matches a hand calculation |
| M5 | Polish, exports, accessibility pass | 1 d | axe-clean on the four main pages; CSV export of any table |

Backend work is concentrated in M4 (`predictions`, write-through in `rank`, resolution in `build`) and
M3 (job status). M0–M2 are presentation only.

## 10. Non-goals

- No authentication or multi-user support. The app binds to `127.0.0.1` and is one person's tool.
- No broker connection, order placement, or position tracking against a real account.
- No real-time quotes; daily closes are the unit of truth.
- No scraping fool.com. Email and manual entry remain the only ingestion paths.
- No mobile layout beyond "the tables wrap".

## 11. Wireframes

The SVG sources live in [`docs/wireframes/`](wireframes/) and are generated by
[`generate.py`](wireframes/generate.py) (`python3 docs/wireframes/generate.py`), so a layout change is a
code change rather than an exported mock. Rendered PNGs sit beside them for quick reading. They are
layout sketches with invented numbers; none of the figures are results from this repository.

## 12. Open questions

1. **Decision logging:** is `act`/`pass` plus a size enough, or do you want to record the actual fill
   (date, price, shares) so the shadow book can be compared with the real book?
2. **Retraining cadence:** the plan treats retraining as manual. Should the weekly job retrain, or only
   score with the current model? Retraining weekly makes scores move without new recommendations.
3. **Comparables:** five nearest by standardised feature distance is cheap and explainable. Do you want
   them filtered to the same service only?
4. **Exports:** CSV of any table, or a single "quarterly pack" PDF/HTML report?
