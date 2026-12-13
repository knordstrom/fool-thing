"""Inline SVG charts, built server-side.

No chart library, no CDN, no client build. Every function returns an `<svg>`
string that inherits the page theme through CSS custom properties, so the same
markup works in light and dark mode. Templates always render the underlying
numbers in a table as well; the picture is a convenience, not the only way to
read the value.
"""

from __future__ import annotations

import html
from datetime import date


def _esc(value) -> str:
    return html.escape(str(value))


def _svg(width: int, height: int, label: str, body: list[str]) -> str:
    return (
        f'<svg viewBox="0 0 {width} {height}" width="100%" height="{height}" role="img"'
        f' aria-label="{_esc(label)}" class="chart">'
        + "".join(body)
        + "</svg>"
    )


def empty(message: str, width: int = 600, height: int = 120) -> str:
    body = [
        f'<text x="{width / 2}" y="{height / 2}" text-anchor="middle" font-size="12"'
        f' fill="var(--muted)">{_esc(message)}</text>'
    ]
    return _svg(width, height, message, body)


def interval_dots(rows: list[dict], base_rate: float, width: int = 700, label: str = "hit rate by slice") -> str:
    """Dot plot: point estimate, interval whisker, dashed base rate."""
    usable = [row for row in rows if row.get("hit_rate") is not None]
    if not usable:
        return empty("No slices with enough outcomes to plot", width)
    row_h = 56
    height = 30 + row_h * len(usable) + 34
    plot_x, plot_w = 210, width - 210 - 80
    body: list[str] = []
    base_x = plot_x + base_rate * plot_w
    body.append(
        f'<line x1="{base_x:.1f}" y1="12" x2="{base_x:.1f}" y2="{height - 34}"'
        ' stroke="var(--muted)" stroke-width="1" stroke-dasharray="4 4" opacity="0.8"/>'
    )
    body.append(
        f'<text x="{base_x:.1f}" y="10" text-anchor="middle" font-size="10" fill="var(--muted)">base {base_rate:.0%}</text>'
    )
    for index, row in enumerate(usable):
        y = 34 + index * row_h
        name = _esc(row.get("label") or row.get("key") or "?")
        n = row.get("n", 0)
        tickers = row.get("tickers", 0)
        body.append(f'<text x="12" y="{y}" font-size="12" fill="var(--ink)">{name}</text>')
        body.append(
            f'<text x="12" y="{y + 15}" font-size="10" fill="var(--muted)">n={n} · {tickers} tickers</text>'
        )
        low, high = row.get("ci_low") or 0.0, row.get("ci_high") or 1.0
        body.append(
            f'<line x1="{plot_x + low * plot_w:.1f}" y1="{y - 5}" x2="{plot_x + high * plot_w:.1f}" y2="{y - 5}"'
            ' stroke="var(--chart-band)" stroke-width="6" stroke-linecap="round"/>'
        )
        body.append(
            f'<circle cx="{plot_x + (row["hit_rate"]) * plot_w:.1f}" cy="{y - 5}" r="5.5"'
            ' fill="var(--accent)"/>'
        )
        if not row.get("promotable", True):
            body.append(
                f'<text x="{plot_x + (row["hit_rate"]) * plot_w + 10:.1f}" y="{y + 1}" font-size="9"'
                ' fill="var(--warn)">not promotable</text>'
            )
        body.append(
            f'<text x="{plot_x + (row["hit_rate"]) * plot_w + 10:.1f}" y="{y + 14}" font-size="10"'
            f' fill="var(--muted)">{row["hit_rate"]:.0%}</text>'
        )
    axis_y = height - 34
    body.append(f'<line x1="{plot_x}" y1="{axis_y}" x2="{plot_x + plot_w}" y2="{axis_y}" stroke="var(--line)"/>')
    for tick in (0.0, 0.25, 0.5, 0.75, 1.0):
        x = plot_x + tick * plot_w
        body.append(f'<line x1="{x:.1f}" y1="{axis_y}" x2="{x:.1f}" y2="{axis_y + 5}" stroke="var(--line)"/>')
        body.append(
            f'<text x="{x:.1f}" y="{axis_y + 20}" text-anchor="middle" font-size="10"'
            f' fill="var(--muted)">{tick:.0%}</text>'
        )
    return _svg(width, height, label, body)


def waterfall(contributions: list[dict], width: int = 340, height: int = 220) -> str:
    """Signed contribution bars, labels in a fixed left column."""
    if not contributions:
        return empty("No model contributions", width, height)
    body: list[str] = []
    label_width = 118
    plot_left = label_width + 6
    plot_width = width - plot_left - 8
    zero_x = plot_left + plot_width / 2
    peak = max(abs(float(item["contribution"])) for item in contributions) or 1.0
    half = max(10.0, plot_width / 2 - 34)
    scale = half / peak
    row_h = min(28, (height - 8) / max(1, len(contributions)))
    for index, item in enumerate(contributions):
        y = 8 + index * row_h
        value = float(item["contribution"])
        bar = value * scale
        colour = "var(--good)" if value > 0 else "var(--bad)"
        label = str(item["label"])
        if len(label) > 20:
            label = label[:19] + "\u2026"
        body.append(
            f'<text x="4" y="{y + 11:.1f}" font-size="10.5" fill="var(--ink)">{_esc(label)}</text>'
        )
        if bar >= 0:
            body.append(f'<rect x="{zero_x:.1f}" y="{y + 2:.1f}" width="{bar:.1f}" height="11" rx="2" fill="{colour}"/>')
            body.append(
                f'<text x="{min(zero_x + bar + 5, width - 4):.1f}" y="{y + 11:.1f}" font-size="9.5"'
                f' fill="var(--muted)" text-anchor="{"end" if zero_x + bar + 5 > width - 4 else "start"}">{value:+.2f}</text>'
            )
        else:
            body.append(
                f'<rect x="{zero_x + bar:.1f}" y="{y + 2:.1f}" width="{-bar:.1f}" height="11" rx="2" fill="{colour}"/>'
            )
            body.append(
                f'<text x="{max(plot_left + 2, zero_x + bar - 5):.1f}" y="{y + 11:.1f}" font-size="9.5"'
                f' fill="var(--muted)" text-anchor="end">{value:+.2f}</text>'
            )
    body.append(
        f'<line x1="{zero_x:.1f}" y1="0" x2="{zero_x:.1f}" y2="{height}" stroke="var(--line)" stroke-dasharray="2 3"/>'
    )
    return _svg(width, height, "model contribution waterfall", body)


def fold_timeline(folds: list[dict], width: int = 560, height: int = 150) -> str:
    """Train / purge / test spans for each walk-forward fold."""
    usable = [fold for fold in folds if fold.get("test_start") and fold.get("test_end")]
    if not usable:
        return empty("No scored folds for this horizon", width, height)
    starts = [date.fromisoformat(fold["test_start"][:10]) for fold in usable]
    ends = [date.fromisoformat(fold["test_end"][:10]) for fold in usable]
    span_start, span_end = min(starts), max(ends)
    total = max(1, (span_end - span_start).days)
    row_h = min(34, (height - 20) / len(usable))
    body: list[str] = []
    for index, fold in enumerate(usable):
        y = 10 + index * row_h
        test_start = date.fromisoformat(fold["test_start"][:10])
        test_end = date.fromisoformat(fold["test_end"][:10])
        plot_left = 150
        plot_width = width - plot_left - 16
        x0 = plot_left + (test_start - span_start).days / total * plot_width
        x1 = plot_left + (test_end - span_start).days / total * plot_width
        body.append(
            f'<rect x="{plot_left}" y="{y:.1f}" width="{max(2, x0 - plot_left):.1f}" height="12" rx="2"'
            ' fill="var(--chart-soft)" opacity="0.8"/>'
        )
        body.append(
            f'<rect x="{x0:.1f}" y="{y:.1f}" width="{max(3, x1 - x0):.1f}" height="12" rx="2"'
            ' fill="var(--accent)"/>'
        )
        if x0 - 4 > plot_left:
            body.append(
                f'<line x1="{x0 - 4:.1f}" y1="{y:.1f}" x2="{x0 - 4:.1f}" y2="{y + 12:.1f}"'
                ' stroke="var(--warn)" stroke-width="2"/>'
            )
        body.append(
            f'<text x="4" y="{y + 10:.1f}" font-size="10" fill="var(--muted)">fold {index + 1}'
            f' · {fold.get("n_train", "?")}/{fold.get("n_test", "?")}</text>'
        )
    body.append(
        f'<text x="{width - 8}" y="{height - 4}" text-anchor="end" font-size="10" fill="var(--muted)">'
        "grey = training span (purged) · blue = test span · amber tick = purge boundary</text>"
    )
    return _svg(width, height, "walk-forward fold timeline", body)


def calibration(points: list[dict], width: int = 260, height: int = 250) -> str:
    """Predicted probability versus observed hit rate, with the 45° line."""
    usable = [point for point in points if point.get("mean_prediction") is not None]
    if not usable:
        return empty("No resolved predictions yet", width, height)
    pad = 34
    size = min(width, height) - pad - 12
    body: list[str] = [
        f'<rect x="{pad}" y="12" width="{size}" height="{size}" fill="var(--chart-bg)" stroke="var(--line)" rx="4"/>',
        f'<line x1="{pad}" y1="{12 + size}" x2="{pad + size}" y2="12" stroke="var(--muted)"'
        ' stroke-dasharray="3 3" opacity="0.7"/>',
        f'<text x="{pad + size}" y="{12 + size + 18}" text-anchor="end" font-size="10"'
        ' fill="var(--muted)">predicted →</text>',
    ]
    for point in usable:
        radius = 3 + min(7, (point.get("n") or 0) / 8)
        x = pad + float(point["mean_prediction"]) * size
        y = 12 + size - float(point["hit_rate"]) * size
        body.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{radius:.1f}" fill="var(--good)" opacity="0.8"/>')
    return _svg(width, height, "calibration of frozen predictions", body)


def funnel(stages: list[tuple[str, int]], width: int = 260) -> str:
    """Horizontal stage bars, for 'why is there no model yet'."""
    if not stages:
        return empty("No data yet", width, 90)
    row_h = 24
    height = row_h * len(stages) + 8
    peak = max(value for _, value in stages) or 1
    bar_width = (width - 120) / peak
    body: list[str] = []
    for index, (label, value) in enumerate(stages):
        y = 6 + index * row_h
        body.append(f'<text x="4" y="{y + 12}" font-size="11" fill="var(--muted)">{_esc(label)}</text>')
        body.append(
            f'<rect x="78" y="{y + 3}" width="{max(2, value * bar_width):.1f}" height="10" rx="5"'
            ' fill="var(--accent)" opacity="0.85"/>'
        )
        body.append(
            f'<text x="{width - 4}" y="{y + 12}" text-anchor="end" font-size="10" fill="var(--muted)">{value}</text>'
        )
    return _svg(width, height, "pipeline funnel", body)


def price_timeline(
    bars: list[dict],
    entry_date: str | None,
    *,
    benchmark: list[dict] | None = None,
    width: int = 760,
    height: int = 240,
) -> str:
    """Adjusted close with an entry marker and optional rebased benchmark."""
    values = [float(bar["adj_close"] or bar["close"]) for bar in bars if bar.get("close") is not None]
    if len(values) < 3:
        return empty("No usable price history for this ticker", width, height)
    pad_x, pad_y = 10, 16
    lo, hi = min(values), max(values)
    span = (hi - lo) or 1.0
    body: list[str] = []
    points = []
    for index, bar in enumerate([bar for bar in bars if bar.get("close") is not None]):
        x = pad_x + (width - 2 * pad_x) * index / (len(values) - 1)
        y = height - pad_y - (height - 2 * pad_y) * (float(bar["adj_close"] or bar["close"]) - lo) / span
        points.append(f"{x:.1f},{y:.1f}")
    body.append(
        f'<polyline points="{" ".join(points)}" fill="none" stroke="var(--accent)" stroke-width="1.8"/>'
    )
    if benchmark:
        base = float(benchmark[0]["adj_close"] or benchmark[0]["close"])
        bench_values = [float(bar["adj_close"] or bar["close"]) / base * values[0] for bar in benchmark]
        bench_points = []
        for index, value in enumerate(bench_values):
            x = pad_x + (width - 2 * pad_x) * index / (max(1, len(bench_values) - 1))
            y = height - pad_y - (height - 2 * pad_y) * (value - lo) / span
            bench_points.append(f"{x:.1f},{y:.1f}")
        body.append(
            f'<polyline points="{" ".join(bench_points)}" fill="none" stroke="var(--muted)"'
            ' stroke-width="1.2" stroke-dasharray="4 3"/>'
        )
    if entry_date:
        index = next((i for i, bar in enumerate(bars) if bar["date"] >= entry_date), None)
        if index is not None:
            x = pad_x + (width - 2 * pad_x) * index / (len(values) - 1)
            body.append(
                f'<line x1="{x:.1f}" y1="0" x2="{x:.1f}" y2="{height}" stroke="var(--warn)"'
                ' stroke-width="1.2" stroke-dasharray="4 4"/>'
            )
            body.append(
                f'<text x="{x + 5:.1f}" y="12" font-size="10" fill="var(--warn)">entry</text>'
            )
    return _svg(width, height, "price around recommendation", body)
