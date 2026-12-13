"""Price providers.

A provider turns (ticker, start, end) into daily bars. The app tries providers in
order and remembers which one supplied each bar, because data quality differs:
Yahoo gives split-adjusted closes, FRED gives index levels only, a user CSV is
whatever they exported. Synthetic data exists for demos and tests and is always
labelled as such.
"""

from __future__ import annotations

import csv
import hashlib
import io
import math
import random
import urllib.request
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Protocol


class ProviderError(RuntimeError):
    """A provider could not supply data; the caller may try the next one."""


@dataclass(frozen=True)
class Bar:
    ticker: str
    date: str
    open: float | None
    high: float | None
    low: float | None
    close: float | None
    adj_close: float | None
    volume: float | None
    source: str

    def as_tuple(self) -> tuple:
        return (
            self.ticker,
            self.date,
            self.open,
            self.high,
            self.low,
            self.close,
            self.adj_close,
            self.volume,
            self.source,
        )


class Provider(Protocol):
    name: str

    def fetch_daily(self, ticker: str, start: date, end: date) -> list[Bar]: ...


class YahooProvider:
    """Yahoo Finance through yfinance. Needs the optional `yfinance` package."""

    name = "yahoo"

    def fetch_daily(self, ticker: str, start: date, end: date) -> list[Bar]:
        try:
            import yfinance as yf
        except ImportError as exc:  # pragma: no cover - depends on environment
            raise ProviderError("yfinance is not installed") from exc
        try:
            frame = yf.download(
                ticker,
                start=start.isoformat(),
                end=(end + timedelta(days=1)).isoformat(),
                progress=False,
                auto_adjust=False,
                actions=False,
                threads=False,
            )
        except Exception as exc:  # network, parsing, or rate limiting
            raise ProviderError(f"yahoo fetch failed for {ticker}: {exc}") from exc
        if frame is None or len(frame) == 0:
            raise ProviderError(f"yahoo returned no rows for {ticker}")

        # Single-ticker downloads have a (field, ticker) column index.
        if getattr(frame.columns, "nlevels", 1) > 1:
            frame.columns = [str(col[0]) for col in frame.columns]
        frame = frame.dropna(how="all")

        bars: list[Bar] = []
        for index, row in frame.iterrows():
            close = _as_float(row.get("Close"))
            if close is None:
                continue
            bars.append(
                Bar(
                    ticker=ticker.upper(),
                    date=_as_date(index).isoformat(),
                    open=_as_float(row.get("Open")),
                    high=_as_float(row.get("High")),
                    low=_as_float(row.get("Low")),
                    close=close,
                    adj_close=_as_float(row.get("Adj Close")) or close,
                    volume=_as_float(row.get("Volume")),
                    source=self.name,
                )
            )
        if not bars:
            raise ProviderError(f"yahoo returned no usable closes for {ticker}")
        return bars


class FredProvider:
    """FRED CSV levels. Good for index benchmarks (SP500), not for single stocks."""

    name = "fred"
    SERIES = {"SPY": "SP500", "^GSPC": "SP500", "^SPX": "SP500", "SP500": "SP500"}

    def fetch_daily(self, ticker: str, start: date, end: date) -> list[Bar]:
        series = self.SERIES.get(ticker.upper())
        if not series:
            raise ProviderError(f"fred has no series mapped for {ticker}")
        url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series}"
        try:
            with urllib.request.urlopen(url, timeout=30) as response:
                text = response.read().decode("utf-8", errors="replace")
        except Exception as exc:
            raise ProviderError(f"fred fetch failed: {exc}") from exc

        bars: list[Bar] = []
        for row in csv.DictReader(io.StringIO(text)):
            raw_date = row.get("observation_date") or row.get("DATE") or ""
            try:
                bar_date = datetime.strptime(raw_date[:10], "%Y-%m-%d").date()
            except ValueError:
                continue
            if bar_date < start or bar_date > end:
                continue
            value = _as_float(row.get(series))
            if value is None:
                continue
            bars.append(
                Bar(ticker.upper(), bar_date.isoformat(), None, None, None, value, value, None, self.name)
            )
        if not bars:
            raise ProviderError(f"fred returned no rows for {ticker}")
        return bars


class CsvProvider:
    """Read `data/prices/<TICKER>.csv` (date,close[,open,high,low,volume,adj_close])."""

    name = "csv"

    def __init__(self, directory: Path) -> None:
        self.directory = Path(directory)

    def fetch_daily(self, ticker: str, start: date, end: date) -> list[Bar]:
        path = self.directory / f"{ticker.upper()}.csv"
        if not path.is_file():
            raise ProviderError(f"no CSV for {ticker} at {path}")
        rows = list(csv.DictReader(io.StringIO(path.read_text(encoding="utf-8"))))
        if not rows:
            raise ProviderError(f"empty CSV for {ticker}")
        fields = {name.lower().strip(): name for name in rows[0]}

        def cell(row: dict[str, str], key: str) -> float | None:
            column = fields.get(key)
            return _as_float(row.get(column)) if column else None

        bars: list[Bar] = []
        for row in rows:
            raw_date = (row.get(fields.get("date", "date")) or "").strip()
            try:
                bar_date = datetime.strptime(raw_date[:10], "%Y-%m-%d").date()
            except ValueError:
                continue
            if bar_date < start or bar_date > end:
                continue
            close = cell(row, "close")
            if close is None:
                continue
            bars.append(
                Bar(
                    ticker.upper(),
                    bar_date.isoformat(),
                    cell(row, "open"),
                    cell(row, "high"),
                    cell(row, "low"),
                    close,
                    cell(row, "adj_close") or cell(row, "adjclose") or close,
                    cell(row, "volume"),
                    self.name,
                )
            )
        if not bars:
            raise ProviderError(f"no usable rows for {ticker} in {path.name}")
        return bars


class SyntheticProvider:
    """Deterministic pseudo-market data for demos and tests.

    Seeded from the ticker and date, so the same ticker always produces the same
    history. Never mix synthetic bars with real ones for decisions.
    """

    name = "synthetic"

    def __init__(self, annual_drift: float = 0.09, annual_vol: float = 0.32) -> None:
        self.annual_drift = annual_drift
        self.annual_vol = annual_vol

    def fetch_daily(self, ticker: str, start: date, end: date) -> list[Bar]:
        seed = int(hashlib.sha256(ticker.upper().encode()).hexdigest()[:12], 16)
        rng = random.Random(seed)
        price = 20.0 + (seed % 180)
        daily_drift = self.annual_drift / 252
        daily_vol = self.annual_vol / math.sqrt(252)
        bars: list[Bar] = []
        current = start
        while current <= end:
            if current.weekday() < 5:
                shock = rng.gauss(daily_drift, daily_vol)
                price = max(1.0, price * (1 + shock))
                bars.append(
                    Bar(
                        ticker.upper(),
                        current.isoformat(),
                        round(price * 0.997, 4),
                        round(price * 1.012, 4),
                        round(price * 0.988, 4),
                        round(price, 4),
                        round(price, 4),
                        float(rng.randint(200_000, 5_000_000)),
                        self.name,
                    )
                )
            current += timedelta(days=1)
        return bars


def provider_chain(*, source: str, csv_dir: Path, allow_network: bool = True) -> list[Provider]:
    """Build the ordered provider chain for this run.

    Synthetic data is only ever used when the caller explicitly asks for it
    (`source="synthetic"`, i.e. the demo and the tests). It is deliberately not a
    fallback: fabricated prices that reach the analysis would be worse than a
    visible failure to fetch.
    """
    normalized = (source or "auto").lower()
    if normalized == "synthetic":
        return [SyntheticProvider()]
    chain: list[Provider] = []
    if normalized in {"auto", "yahoo"} and allow_network:
        chain.append(YahooProvider())
    if normalized in {"auto", "fred"} and allow_network:
        # FRED serves index levels without dividends, so a benchmark return from
        # it is understated and alpha is biased upward. It is a last resort.
        chain.append(FredProvider())
    if normalized in {"auto", "csv"}:
        chain.append(CsvProvider(csv_dir))
    return chain


def _as_float(value) -> float | None:
    if value is None:
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(result) or math.isinf(result):
        return None
    return result


def _as_date(value) -> date:
    # datetime is a subclass of date, so it must be checked first: a pandas
    # Timestamp would otherwise be returned unchanged and stored with a time part.
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return datetime.fromisoformat(str(value)[:10]).date()


def iter_days(start: date, end: date) -> Iterable[date]:
    current = start
    while current <= end:
        yield current
        current += timedelta(days=1)
