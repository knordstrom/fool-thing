# Fool Lab

[![CI](https://github.com/knordstrom/fool-thing/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/knordstrom/fool-thing/actions/workflows/ci.yml)
[![coverage](https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2Fknordstrom%2Ffool-thing%2Fmain%2Fdocs%2Fbadges%2Fcoverage-main.json)](https://github.com/knordstrom/fool-thing/actions/workflows/ci.yml)

A local research tool for Motley Fool recommendations. It reads the recommendations out of your
own mailbox, attaches what the market did afterwards, and asks one question honestly:

> Is there anything about a recommendation — its timing, the market regime, the stock's momentum,
> the news around it — that made it *more likely* to beat the index?

If the answer is "not enough data to tell", the app says that instead of inventing a signal.

## What it does

1. **Ingests** recommendation emails over read-only IMAP, or from an `.mbox`/CSV file.
2. **Parses** ticker, company, action (buy/add/sell/trim), service, analyst, and a confidence score
   with the evidence behind it. A headline that merely says "buy" is not a call; recommendation
   phrasing is required.
3. **Prices** every ticker through Yahoo Finance (yfinance), with FRED index levels as a
   benchmark-only fallback, then a local CSV. A failed fetch is reported, never filled with
   synthetic data.
4. **Labels** each recommendation with forward returns at 21/63/126/252/504 trading days, the
   benchmark's return over the same window, alpha, and the worst drawdown inside the window.
5. **Describes** slices of that history with sample sizes and intervals that resample *tickers*, and
   tests spread with a permutation test corrected for multiple comparisons.
6. **Models** the probability of beating the benchmark with a small regularized logistic regression,
   evaluated walk-forward with a purge so no training label overlaps a test outcome.
7. **Ranks** open recommendations by that score, shows the three features that moved it, and
   suggests a capped position size as a heuristic — clearly labelled as such.
8. **Freezes predictions** when a call is first scored, records what you decided (with an optional
   actual fill), and reports both in a shadow book that no retrain can rewrite.
9. **Runs itself** from the Pipeline screen or a weekly cron job: sync, parse, prices, news, build,
   retrain, score.

Screens: **Today** (decision queue, pipeline rail), **Outcomes** (base rate, slice dot plot, looks
counter, calibration), **Model** (folds, coefficients, shadow book), **Pipeline** (preflight, steps,
failures, schedule), **Calls** (history). Dark theme ships with a header toggle.

## Quick start

```bash
cd fool-lab
python3 -m venv ../.venv
../.venv/bin/pip install -r requirements.txt

cp .env.example .env              # fill in IMAP, or skip and use mbox/CSV

../.venv/bin/python -m foollab demo        # synthetic data, safe to explore
../.venv/bin/python -m foollab serve       # http://127.0.0.1:8765/today
```

The weekly job (also the *Run weekly* button) is `../.venv/bin/python -m foollab weekly`; add it to
cron with the line the Pipeline page prints.

The demo's **recommendations are fictional, but its prices are real**: it fetches historical
data from Yahoo Finance for every ticker in its fixed list (`AAPL`, `MSFT`, `NVDA`, `SHOP`, `CRWD`,
`MELI`, `AMZN`, `GOOGL`, `NET`, `DDOG`, `ZS`, `TSLA`, plus `SPY`) and never generates synthetic bars.
A ticker that cannot be priced aborts the demo with its name in the error rather than being filled
in; there is no synthetic fallback. Because the prices are historical, the demo can train and rank —
its scores are about those fictional calls measured against real market moves, not about the Motley
Fool.

Every demo ticker and the benchmark must be Yahoo-sourced: cached FRED or CSV prices for them are
refused rather than used, and synthetic rows are deleted before fetching.

The demo owns its database: a second run replaces its own rows instead of duplicating them, and it
refuses to run beside recommendations it did not create or prices for tickers outside its list. Keep
it in its own file (`--db data/demo.db`) rather than mixing it into `data/fool_lab.db`. A failed
fetch leaves the previous recommendations in place, though any synthetic prices from an older demo
run are removed before the fetch.

## Using your own mail

### IMAP (automatic)

Use an app password, not your account password:

| Provider | Host | Where the app password lives |
|---|---|---|
| Gmail | `imap.gmail.com` | Google Account → Security → App passwords |
| iCloud | `imap.mail.me.com` | appleid.apple.com → App-specific passwords |
| Fastmail | `imap.fastmail.com` | Settings → Privacy & Security → App passwords |
| Outlook | `outlook.office365.com` | Account security → App password |

```dotenv
FOOL_LAB_IMAP_HOST=imap.gmail.com
FOOL_LAB_IMAP_USER=you@gmail.com
FOOL_LAB_IMAP_PASSWORD=xxxx-xxxx-xxxx-xxxx
FOOL_LAB_IMAP_FOLDER=INBOX
FOOL_LAB_IMAP_SEARCH=FROM "fool.com"
```

Prefer the **Vault** screen: start `foollab serve`, open `/vault`, and add the same fields there.
Credentials are encrypted at rest (AES-GCM) with a key in `data/vault.key` (mode 0600), and the mail
client reads them automatically; the password is never displayed again. The environment variables
still work as a fallback, with the vault taking precedence.

Back up `vault.key` with the database — without it the stored password cannot be decrypted. This
protects a copied database, a screenshot, or a commit, not someone who can already read your data
directory. To supply the key from the environment instead (hosted or test runs), set
`FOOL_LAB_VAULT_KEY` to URL-safe base64 of 32 random bytes.

Sync opens the folder read-only and never sets the `\Seen` flag. Start wide
(`FROM "fool.com" SINCE 01-Jan-2019`) to backfill, then narrow once you know what matches.

Each ticker on the Calls page links to `/tickers/<SYMBOL>`, which collects the calls and the
emails behind them. Ticker mentions are matched case-sensitively: a lowercase "shop" in prose is not
the SHOP ticker, and one- or two-letter symbols (`A`, `IT`) only count when marked as a ticker
(`$A`, `NYSE: A`, "ticker A"), so unrelated mail is not pulled in.

### mbox or CSV (manual)

Export the TMF folder from your mail client to `.mbox` and use **Import**, or:

```bash
../.venv/bin/python -m foollab ingest ~/Downloads/fool.mbox
```

CSV columns: `date,ticker,action,company,service,analyst` (only the first three are required).

## The pipeline

```bash
python -m foollab sync        # IMAP -> emails -> parsed recommendations
python -m foollab sync --since 2019-01-01   # backfill older recommendations
python -m foollab reprocess   # re-run the parser after editing patterns
python -m foollab prices      # price history + benchmark
python -m foollab news        # headlines for open recommendations
python -m foollab build       # features (as of entry) + forward labels
python -m foollab analyze --horizon 252
python -m foollab train --horizon 252
python -m foollab rank --horizon 252
```

Order matters: `prices` before `build`, `build` before `train`, `train` before `rank`.

`sync` reads the mailbox read-only and skips messages already stored. By default it pulls the newest
`--limit` matches; `--since YYYY-MM-DD` narrows the IMAP search to that date and fetches the whole
window, which is how an older stretch of recommendations is backfilled. The same control is on the
Pipeline screen under **Backfill older mail**: pick a past date and the sync runs in the background
like any other step.

## How the numbers are kept honest

- **Entry is the first close strictly after the email date.** The email's time of day is unknown, so
  the same day's close would be optimistic. A recommendation read after the close is not actionable
  at that price.
- **No lookahead.** Trailing features end at the last bar before entry, and benchmark statistics are
  **date-aligned** with the stock rather than index-aligned. Two tests tamper with future prices on
  the stock and on the benchmark in turn and assert the features do not move.
- **Purged walk-forward evaluation.** A label runs up to 504 trading days forward, so a training row
  is only eligible when its label window closed before the first recommendation of the test block.
  Without that purge the model would be trained on returns it is then scored on.
- **Intervals resample tickers, not rows.** Recommendations for the same stock share a fate and
  overlapping windows are not independent; the base rate and any bucket with at least four tickers use
  a ticker cluster bootstrap. A bucket built from one or two stocks shows a Wilson interval and is
  never allowed to drive the verdict, and the permutation test shuffles whole ticker blocks.
- **Multiple comparisons are corrected.** Ten pre-registered slice families are tested with a
  permutation test, and the p-values are adjusted with Benjamini-Hochberg at q = 0.10. Calendar years
  are descriptive only and never promoted. The correction is within one horizon: looking at all five
  horizons is five exploratory looks, not one confirmed finding.
- **A horizon with no purged fold is unavailable.** If every training label overlaps the test period,
  training refuses rather than serving a model with no out-of-sample support, and the ranking page says
  so instead of showing scores.
- **Thresholds are consistent.** Buckets below 10 outcomes are hidden everywhere; a slice needs 20
  outcomes and an adjusted p-value at or below 0.10 before the verdict will call it.
- **Synthetic data is refused by default.** `PRICE_SOURCE=auto` never falls back to generated prices.
  A ticker with only synthetic history is excluded, counted, and shown as a data-quality flag.
- **Right-censoring and unpriceable calls are explicit.** Recent calls count as open, not wins.
  Recommendations without usable prices keep a row with an `unpriceable` status and are counted.
- **Small samples fail loudly.** Under `FOOL_LAB_MIN_LABELS_FOR_ANALYSIS` (20) the verdict is
  "insufficient"; under `FOOL_LAB_MIN_LABELS_FOR_MODEL` (60) training refuses.
- **Synthetic prices never train a model.** `train()` derives provenance from the stored price rows in
  each holding window, not from a flag that could be edited: if the stock or the benchmark has synthetic
  bars there, the row is refused, and rows with no prices are refused too. Models trained on synthetic
  prices are never served — artifacts record their own provenance, `load_model` hides synthetic or
  unknown ones, the model version was bumped to retire older artifacts, and frozen predictions from a
  retired model are excluded from the shadow book and the counts. The demo therefore shows the
  interface but fits nothing, and its ranking shows no scores. `FOOL_LAB_ALLOW_SYNTHETIC_TRAINING` is a
  test-only convention: setting it lets synthetic artifacts load, which production must not do.

## Reading the output

The priority page shows three different numbers, and they mean different things:

- **Model P(beat)** — the model's estimate from features. It is *directional*: the page shows the
  test folds' mean prediction beside their actual base rate so you can see the calibration gap.
- **Est. alpha (out-of-fold band)** — the mean alpha of past recommendations whose *out-of-fold*
  prediction fell into the nearest probability band. It is history, not a forecast.
- **Suggested size** — `max(0, P(beat) − base rate) × 20%`, capped at 10% per name. A heuristic to
  distinguish "act" from "watch", not a portfolio recommendation.

## Layout

```
foollab/
  parser.py          email -> recommendation, with evidence and a precision gate
  ingest/            imap, mbox, csv, and the shared store
  market/            providers, price cache, date-aligned trailing features
  news.py            headlines + keyword tone
  dataset.py         entry rule, features, forward labels, unpriceable tracking
  analysis.py        cluster bootstrap, Wilson fallback, permutation + BH, verdict
  model.py           logistic regression, purged walk-forward, out-of-fold bands
  ranking.py         priority list, alpha bands, capped size heuristic
  web/               FastAPI app, Jinja templates, one stylesheet
  demo.py            synthetic dataset for exploration
tests/               129 tests, including no-lookahead, purge, frozen-prediction, ticker-cluster,
                     refusal-path, and parser edge-case guarantees
```

Storage is one SQLite file at `data/fool_lab.db`. Derived tables (`features`, `labels`, `runs`) can be
rebuilt; `emails` and `recommendations` are the source of truth.

## Known gaps

These are deliberate, documented limits rather than mysteries:

- **The parser is heuristic and precision-first.** Some real emails will be missed and appear in the
  "no recommendation" list; add a pattern in `foollab/parser.py` and run `reprocess`.
- **One recommendation per email.** A "three stocks to buy now" issue yields only the first ticker.
- **No fundamentals.** Valuation and balance-sheet features are not in the model yet.
- **Historical news is not backfilled.** Google News RSS only returns recent headlines, so older
  recommendations carry "news unavailable" (not zero), and news features mostly inform recent rows.
- **FRED is a biased benchmark.** Its index level excludes dividends, which understates the
  benchmark and overstates alpha. The UI flags it when it is in use.
- **CSRF protection is an Origin/Host check**, not a token, and uploads are capped at 50 MB before
  parsing but the type is decided by filename suffix. The app binds to 127.0.0.1 and is meant for one
  user.
- **Your mailbox is not a random sample.** Deleted mail, changed subscriptions, and a partial history
  all bias what can be concluded.
- **Not investment advice.** It is a way to check whether a claimed edge exists in your own history
  before you act on it.

## Roadmap

- Multiple tickers per email, with per-ticker evidence.
- Fundamentals via a keyed provider (market cap, EV/S, FCF yield) as model features.
- Calibration curve and a held-out report in the UI.
- Portfolio construction with correlation-aware sizing instead of independent caps.
- A "shadow book" that tracks hypothetical positions against your actual decisions.

## Testing and CI

```bash
../.venv/bin/pip install -r requirements-dev.txt
../.venv/bin/python -m pytest -q --cov=foollab --cov-branch --cov-report=term-missing --cov-report=json
python ../scripts/check_branch_coverage.py coverage.json 85
```

`.github/workflows/ci.yml` runs `ruff` and the suite on Python 3.11 and 3.12 for pushes to `main` and for
every pull request, requires **branch coverage above 85%** (85.0% fails) plus combined coverage of at least 85%,
and uploads `coverage.xml`. The badge numbers include branch coverage (`--cov-branch`), not just
executed lines. Edge cases are part of the contract: every behavior is expected to ship a failure or
boundary test alongside its happy path, not only line coverage.

**Coverage badge.** On a successful push to `main`, a job reads `coverage.xml` and opens (or updates) a
pull request from `bot/coverage-main` that changes `docs/badges/coverage-main.json`. Because `main` is
protected, the badge data follows the same branch → review → merge path as code; merging the bot pull
request updates the badge, and GitHub deletes the bot branch. The bot opens its PR with the workflow
token, so GitHub may hold the run for a maintainer to approve; the diff is a single data file. Coverage for any other branch is in that
run's logs and `coverage.xml` artifact.

The JSON is the shields.io endpoint schema, so the badge needs no third-party coverage service or
token.
