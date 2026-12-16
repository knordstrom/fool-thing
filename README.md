# fool-thing

[![CI](https://github.com/knordstrom/fool-thing/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/knordstrom/fool-thing/actions/workflows/ci.yml)
[![coverage](https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2Fknordstrom%2Ffool-thing%2Fmain%2Fdocs%2Fbadges%2Fcoverage-main.json)](https://github.com/knordstrom/fool-thing/actions/workflows/ci.yml)

Research tooling for Motley Fool recommendations — and the agent presets used to build it.

## Contents

| Path | What it is |
|---|---|
| [`fool-lab/`](fool-lab/README.md) | The application: reads Stock Advisor recommendations from email, labels them with forward returns against a benchmark, tests which slices of history actually separate from the base rate, and ranks open calls. |
| [`loop-preset/`](loop-preset/README.md) | A DeepSeek Harness bundle that imports Claude-style agent files as a team of presets (lead, planner, database, backend, frontend, committer, reviewer) for a gated plan → code → commit → review loop. Used to build and audit the app. |
| [`docs/UI-PLAN.md`](docs/UI-PLAN.md) | UI plan and wireframes, now implemented: decision queue, evidence explorer, model report, pipeline runner, forward-testing shadow book. |
| [`docs/screenshots/`](docs/screenshots/) | Screenshots of the five screens, light and dark, with demo data. |

## Fool Lab in one paragraph

A local Python app that pulls recommendation emails over read-only IMAP (or mbox/CSV), prices each
ticker, computes forward returns, alpha, and drawdown at five horizons, and then asks whether anything
about a recommendation predicted that it beat the index. It is built to fail honestly: synthetic
prices are refused in normal runs, intervals resample tickers rather than rows, multiple comparisons
are corrected, walk-forward evaluation purges overlapping labels, and a model with no out-of-sample
evidence is not served at all.

```bash
cd fool-lab
python3 -m venv ../.venv && ../.venv/bin/pip install -r requirements.txt
cp .env.example .env               # IMAP app password, or skip and use mbox/CSV
../.venv/bin/python -m foollab demo
../.venv/bin/python -m foollab serve    # http://127.0.0.1:8765/today
```

Screens: **Today** (what needs a decision), **Outcomes** (does anything beat the base rate),
**Model** (walk-forward evidence and the shadow book), **Pipeline** (run the steps, see failures),
**Calls** (history). A header toggle switches light and dark; `?theme=dark` forces one for a link.

Full documentation, including the data-quality rules and known gaps, is in
[`fool-lab/README.md`](fool-lab/README.md). Run the suite with:

```bash
cd fool-lab
../.venv/bin/pip install -r requirements-dev.txt
../.venv/bin/python -m pytest -q --cov=foollab --cov-branch --cov-report=term-missing
```

CI runs the same suite on Python 3.11 and 3.12 for pushes to `main` and for every pull request, lints with `ruff`, and
requires branch coverage to stay **above 85%** (85.0% fails) and combined coverage at or above 85%.
`--cov-branch` means the percentages cover branch targets, not only lines.

## Workflow

`main` is protected and is never written directly. Changes travel on a feature branch
(`feat/<atom>`) through a pull request to `main`: CI must pass, the reviewer agent reviews the request
until it is sound, the merge waits for the human's go-ahead (the Lead merges with a merge commit, or the
human presses the button), and the branch is deleted. The coverage badge is published the same way — CI
opens a `bot/coverage-main` pull request instead of committing to `main`; because it is opened with the
workflow token, GitHub may hold its checks for a maintainer's approval, and the change is a single
data file.

## Nothing here is investment advice

The tool measures whether a claimed edge existed in a specific mailbox's history. It does not
recommend securities, and its output is only as good as the imported history.
