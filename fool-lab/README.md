# Fool Lab

A local research tool for Motley Fool recommendations. It reads the recommendations out of your
own mailbox, attaches what the market did afterwards, and asks one question honestly:

> Is there anything about a recommendation — its timing, the market regime, the stock's momentum,
> the news around it — that made it more likely to beat the index?

If the answer is "not enough data to tell", the app says that instead of inventing a signal.

## What it does

1. **Ingests** recommendation emails over read-only IMAP, or from an `.mbox`/CSV file.
2. **Parses** ticker, company, action (buy/add/sell/trim), service, analyst, and a confidence score
   with the evidence that produced it.
3. **Prices** every ticker through Yahoo Finance (yfinance), falling back to FRED for index
   benchmarks, then a local CSV, then synthetic data for demos only.
4. **Labels** each recommendation with forward returns at 21/63/126/252/504 trading days, the
   benchmark's return over the same window, alpha, and the worst drawdown inside the window.
5. **Describes** slices of that history with sample sizes and 95% intervals, and runs a permutation
   test on the spread before calling anything a pattern.
6. **Models** the probability of beating the benchmark with a small regularized logistic regression,
   evaluated walk-forward (every prediction comes from a model that had not seen that row).
7. **Ranks** open recommendations by that probability, shows the three features that moved the
   score, and suggests a capped position size as a heuristic — clearly labelled as such.

## Quick start

```bash
cd fool-lab
python3 -m venv ../.venv          # or reuse the one already there
../.venv/bin/pip install -r requirements.txt

cp .env.example .env              # fill in IMAP, or skip and use mbox/CSV

../.venv/bin/python -m foollab demo        # synthetic data, safe to explore
../.venv/bin/python -m foollab serve       # http://127.0.0.1:8765
```

The demo writes **synthetic** prices. The UI says so on the dashboard, and any conclusion from it is a
conclusion about a random walk, not about the Motley Fool.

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

The sync opens the folder read-only and never sets the `\Seen` flag. Start with a wide date range
(`FROM "fool.com" SINCE 01-Jan-2019`) to backfill; narrow it once you know what matches.

### mbox or CSV (manual)

Export the TMF folder from your mail client to `.mbox` and use **Import**, or:

```bash
../.venv/bin/python -m foollab ingest ~/Downloads/fool.mbox
```

CSV columns: `date,ticker,action,company,service,analyst` (only the first three are required).

## The pipeline

```bash
python -m foollab sync        # IMAP -> emails -> parsed recommendations
python -m foollab reprocess   # re-run the parser after editing patterns
python -m foollab prices      # price history + benchmark
python -m foollab news        # headlines for open recommendations
python -m foollab build       # features (as of entry) + forward labels
python -m foollab analyze --horizon 252
python -m foollab train --horizon 252
python -m foollab rank --horizon 252
```

Order matters: `prices` before `build`, `build` before `train`, `train` before `rank`.

## How the numbers are kept honest

- **No lookahead.** Trailing features end at the bar *before* entry. `tests/test_features.py`
  multiplies every price after entry by five and asserts the features do not change.
- **Entry is the next trading day's close** after the email date. A recommendation read after the
  market moved is not actionable at the old price.
- **Right-censoring is explicit.** Recent calls have no 252-day label yet; they are counted as open,
  not as wins.
- **Walk-forward evaluation.** The reported AUC and top-decile lift come from predictions on rows the
  model was not trained on.
- **Multiple comparisons are called out.** Every slice you look at costs power; the verdict text says
  so, hides buckets under 15 outcomes, and runs a permutation test before promoting a slice.
- **Small samples fail loudly.** Under `FOOL_LAB_MIN_LABELS_FOR_ANALYSIS` (20) the verdict is
  "insufficient"; under `FOOL_LAB_MIN_LABELS_FOR_MODEL` (60) training refuses.

## Layout

```
foollab/
  parser.py          email -> recommendation, with evidence
  ingest/            imap, mbox, csv, and the shared store
  market/            providers, price cache, feature extraction
  news.py            headlines + keyword tone
  dataset.py         features and forward labels in SQLite
  analysis.py        bucket statistics, Wilson intervals, permutation test, verdict
  model.py           logistic regression, walk-forward metrics, saved artifact
  ranking.py         priority list, calibrated alpha, capped size heuristic
  web/               FastAPI app, Jinja templates, one stylesheet
  demo.py            synthetic dataset for exploration
tests/               22 tests, including the no-lookahead guarantee
```

Storage is one SQLite file at `data/fool_lab.db`. Derived tables (`features`, `labels`, `runs`) can be
rebuilt; `emails` and `recommendations` are the source of truth.

## Honest limitations

- **The parser is heuristic.** Real TMF templates change, and there are variants this has not seen.
  Unparsed emails are listed on the Import page; extend `foollab/parser.py` and run `reprocess`.
- **One recommendation per email.** A "three stocks to buy now" issue yields only the first ticker.
- **No fundamentals.** Valuation and balance-sheet features are not in the model yet; price action,
  regime, news tone, and cadence are.
- **Survivorship and selection.** Your mailbox is not a random sample: you may have deleted mail,
  changed subscriptions, or started mid-history.
- **Yahoo/FRED data is not error-free**, and split adjustment can differ from your broker.
- **This is not investment advice.** It is a way to check whether a claimed edge exists in your own
  history before you act on it.

## Roadmap

- Multiple tickers per email, with per-ticker evidence.
- Fundamentals via a keyed provider (market cap, EV/S, FCF yield) as model features.
- Calibration curve and a proper holdout report in the UI.
- Portfolio construction with correlation-aware sizing instead of independent caps.
- A "shadow book" that tracks hypothetical positions against your actual decisions.
