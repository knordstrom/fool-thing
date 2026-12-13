"""Generate the UI-plan wireframes as SVG.

Run from the repository root:

    python3 docs/wireframes/generate.py

Each output is a static, dependency-free SVG at 1200px wide so it can be opened in a browser or
converted to PNG for review. The wireframes are layout sketches, not screenshots.
"""

from __future__ import annotations

from pathlib import Path
from xml.sax.saxutils import escape

OUT = Path(__file__).resolve().parent

INK = "#16181d"
MUTED = "#626b7a"
LINE = "#e3e6ec"
BG = "#f7f8fa"
CARD = "#ffffff"
ACCENT = "#2563eb"
TEAL = "#0f7b4f"
AMBER = "#b45309"
VIOLET = "#6d28d9"
FONT = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Inter, Roboto, Helvetica, Arial, sans-serif"


class Svg:
    def __init__(self, width: int, height: int, title: str) -> None:
        self.width = width
        self.height = height
        self.parts: list[str] = [
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
            f'viewBox="0 0 {width} {height}" font-family="{FONT}" role="img" aria-label="{escape(title)}">',
            f'<rect width="{width}" height="{height}" fill="{BG}"/>',
        ]

    def rect(self, x, y, w, h, fill=CARD, stroke=LINE, rx=10, dash=None, opacity=1.0) -> None:
        extra = f' stroke-dasharray="{dash}"' if dash else ""
        self.parts.append(
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" fill="{fill}" '
            f'stroke="{stroke}" opacity="{opacity}"{extra}/>'
        )

    def text(self, x, y, value, size=13, fill=INK, weight="400", anchor="start", opacity=1.0) -> None:
        self.parts.append(
            f'<text x="{x}" y="{y}" font-size="{size}" fill="{fill}" font-weight="{weight}" '
            f'text-anchor="{anchor}" opacity="{opacity}">{escape(str(value))}</text>'
        )

    def line(self, x1, y1, x2, y2, stroke=LINE, width=1, dash=None) -> None:
        extra = f' stroke-dasharray="{dash}"' if dash else ""
        self.parts.append(
            f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{stroke}" stroke-width="{width}"{extra}/>'
        )

    def circle(self, cx, cy, r, fill=ACCENT, stroke="none", opacity=1.0) -> None:
        self.parts.append(f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="{fill}" stroke="{stroke}" opacity="{opacity}"/>')

    def path(self, d, stroke=ACCENT, fill="none", width=1.6, dash=None) -> None:
        extra = f' stroke-dasharray="{dash}"' if dash else ""
        self.parts.append(f'<path d="{d}" fill="{fill}" stroke="{stroke}" stroke-width="{width}"{extra}/>')

    def chip(self, x, y, label, tone="neutral", width=None) -> int:
        colors = {
            "neutral": (CARD, LINE, MUTED),
            "ok": ("#e7f5ee", "#bfe3d0", TEAL),
            "warn": ("#fff7ed", "#fed7aa", AMBER),
            "info": ("#eef4ff", "#c7d7fe", ACCENT),
        }
        fill, stroke, ink = colors[tone]
        w = width or (len(label) * 6.6 + 24)
        self.rect(x, y, w, 26, fill=fill, stroke=stroke, rx=13)
        self.text(x + 12, y + 17, label, size=12, fill=ink)
        return int(w)

    def nav(self, active: str) -> None:
        self.rect(0, 0, self.width, 56, fill=CARD, stroke=LINE, rx=0)
        self.text(28, 35, "Fool Lab", size=16, weight="700")
        x = 160
        for item in ["Today", "Outcomes", "Model", "Pipeline", "Data"]:
            self.text(x, 35, item, size=13, fill=INK if item == active else MUTED, weight="600" if item == active else "400")
            x += 22 + len(item) * 7.6
        self.text(self.width - 28, 35, "v0.1 · local", size=12, fill=MUTED, anchor="end")

    def save(self, name: str) -> None:
        self.parts.append("</svg>")
        (OUT / name).write_text("\n".join(self.parts), encoding="utf-8")
        print("wrote", OUT / name)


def today() -> None:
    s = Svg(1200, 780, "Today wireframe: freshness strip, decision queue, pipeline rail")

    s.nav("Today")
    s.text(28, 96, "Today", size=24, weight="700")
    s.text(28, 120, "Open calls, ranked. Every score carries its caveat.", size=13, fill=MUTED)

    # freshness strip
    x = 28
    for label, tone in [
        ("3 new emails since last sync", "info"),
        ("prices 2 days stale", "warn"),
        ("model trained 41 days ago", "warn"),
    ]:
        x += s.chip(x, 136, label, tone) + 8

    # queue
    s.rect(28, 184, 828, 470)
    s.text(48, 216, "Decision queue", size=15, weight="650")
    s.text(48, 236, "9 open calls · sorted by model score", size=12, fill=MUTED)

    cols = [(48, "Ticker"), (170, "Call"), (300, "Score"), (400, "Band alpha"), (600, "Size"), (700, "")]
    for cx, label in cols:
        s.text(cx, 268, label, size=11, fill=MUTED, weight="600")
    s.line(44, 278, 840, 278)

    rows = [
        ("AAPL", "Apple", "buy · 2026-12-02", "0.62", "0.61 ± 0.14 (n=38)", "3.0%", TEAL),
        ("NET", "Cloudflare", "buy · 2026-11-18", "0.58", "0.31 ± 0.22 (n=21)", "2.0%", TEAL),
        ("MELI", "MercadoLibre", "add · 2026-11-04", "0.51", "0.09 ± 0.31 (n=12)", "—", MUTED),
        ("COST", "Costco", "buy · 2026-10-27", "0.47", "0.04 ± 0.18 (n=27)", "—", AMBER),
        ("SHOP", "Shopify", "buy · 2026-10-15", "0.44", "unavailable", "—", MUTED),
    ]
    y = 300
    for ticker, company, call, score, band, size, tone in rows:
        s.rect(44, y - 16, 796, 56, fill=CARD, stroke=LINE, rx=8)
        s.text(58, y + 4, ticker, size=14, weight="650")
        s.text(58, y + 24, company, size=11, fill=MUTED)
        s.text(170, y + 4, call, size=12)
        s.circle(312, y + 2, 4, fill=tone)  # calibration glyph: filled = calibrated
        s.text(326, y + 6, score, size=13, weight="600")
        s.text(400, y + 6, band, size=12)
        s.text(600, y + 6, size, size=12, fill=tone)
        s.rect(700, y - 8, 120, 28, fill="#eef4ff", stroke="#c7d7fe", rx=6)
        s.text(760, y + 10, "Log decision", size=11, fill=ACCENT, anchor="middle")
        y += 68

    s.text(48, 630, "Score is directional, not a calibrated probability. Sizes are withheld when the calibration gap is large.", size=11, fill=MUTED)

    # rail
    s.rect(880, 184, 292, 300)
    s.text(900, 216, "Pipeline", size=15, weight="650")
    steps = [
        ("Sync", "3 new · 2s ago", "ok"),
        ("Parse", "3 emails · 1 no call", "ok"),
        ("Prices", "12 tickers stale", "warn"),
        ("News", "412 headlines", "ok"),
        ("Build", "120 recs · 101 labelled", "ok"),
        ("Train", "last run 41d ago", "warn"),
        ("Rank", "19 open scored", "ok"),
    ]
    y = 238
    for label, detail, tone in steps:
        color = TEAL if tone == "ok" else AMBER
        s.circle(906, y, 4, fill=color)
        s.text(920, y + 4, label, size=12, weight="600")
        s.text(920, y + 19, detail, size=11, fill=MUTED)
        y += 29
    s.rect(900, 448, 252, 28, fill=ACCENT, stroke=ACCENT, rx=6)
    s.text(1026, 466, "Run pipeline", size=12, fill="#ffffff", anchor="middle")

    # funnel
    s.rect(880, 500, 292, 156)
    s.text(900, 532, "This month", size=15, weight="650")
    stages = [("emails", 14), ("calls", 11), ("priced", 9), ("labelled", 4), ("trainable", 0)]
    y = 556
    for label, value in stages:
        s.text(900, y, label, size=11, fill=MUTED)
        s.rect(960, y - 9, 120, 10, fill="#eef1f6", stroke="#eef1f6", rx=5)
        s.rect(960, y - 9, max(2, value * 8.5), 10, fill=ACCENT if value else LINE, stroke="none", rx=5)
        s.text(1140, y, value, size=11, fill=MUTED, anchor="end")
        y += 22

    s.text(880, 700, "No model yet? The funnel shows what is missing.", size=11, fill=MUTED)
    s.save("today.svg")


def outcomes() -> None:
    s = Svg(1200, 860, "Outcomes wireframe: base rate, slice dot plot, calibration")

    s.nav("Outcomes")
    s.text(28, 96, "Outcomes", size=24, weight="700")
    s.text(28, 120, "Does anything separate from the base rate?", size=13, fill=MUTED)

    # filters
    x = 28
    for label in ["Horizon 252d", "Action buy", "Service stock_advisor", "Min n 10"]:
        x += s.chip(x, 136, label, "neutral") + 8
    s.text(1150, 154, "URL state", size=11, fill=MUTED, anchor="end")

    # base rate card
    s.rect(28, 184, 560, 128)
    s.text(48, 214, "Base rate", size=11, fill=MUTED, weight="600")
    s.text(48, 254, "61%", size=34, weight="700")
    s.text(175, 254, "beat the index", size=13, fill=MUTED)
    # interval bar
    s.line(48, 276, 500, 276, stroke=LINE, width=6)
    s.line(48 + 0.38 * 452, 276, 48 + 0.80 * 452, 276, stroke=ACCENT, width=6)
    s.circle(48 + 0.61 * 452, 276, 6, fill=ACCENT)
    s.line(48 + 0.50 * 452, 264, 48 + 0.50 * 452, 288, stroke=MUTED, width=1, dash="3 3")
    s.text(48, 300, "95% cluster interval 49–80% · 101 outcomes · 12 tickers · vs 50%: indistinguishable", size=11, fill=MUTED)

    # looks counter
    s.rect(604, 184, 568, 128, fill="#fff7ed", stroke="#fed7aa")
    s.text(624, 214, "Looks examined", size=11, fill=AMBER, weight="600")
    s.text(624, 250, "14", size=30, weight="700")
    s.text(676, 250, "slices in this horizon", size=13, fill=MUTED)
    s.text(624, 276, "BH threshold 0.10 · strongest adjusted p = 0.53 · none promoted", size=11, fill=AMBER)
    s.text(624, 296, "Every filter you add is another comparison and is counted here.", size=11, fill=MUTED)

    # dot plot
    s.rect(28, 330, 720, 430)
    s.text(48, 362, "Hit rate by slice", size=15, weight="650")
    s.text(48, 382, "momentum (12m) · 252-day horizon", size=12, fill=MUTED)

    plot_x, plot_w = 260, 440
    base_x = plot_x + 0.61 * plot_w
    s.line(base_x, 400, base_x, 700, stroke=MUTED, width=1, dash="4 4")
    s.text(base_x, 394, "base 61%", size=10, fill=MUTED, anchor="middle")

    slices = [
        ("high momentum", 25, 0.68, 0.47, 0.84),
        ("mid momentum", 41, 0.59, 0.44, 0.72),
        ("low momentum", 35, 0.57, 0.41, 0.72),
    ]
    y = 424
    for label, n, rate, low, high in slices:
        s.text(48, y + 4, label, size=12)
        s.text(48, y + 22, f"n={n} · 9 tickers", size=10, fill=MUTED)
        s.line(plot_x + low * plot_w, y, plot_x + high * plot_w, y, stroke="#c7d7fe", width=5)
        s.circle(plot_x + rate * plot_w, y, 6, fill=ACCENT)
        s.text(plot_x + high * plot_w + 10, y + 4, f"{rate:.0%}", size=11, fill=MUTED)
        y += 84

    # axis
    s.line(plot_x, 700, plot_x + plot_w, 700, stroke=LINE)
    for tick in [0.0, 0.25, 0.5, 0.75, 1.0]:
        tx = plot_x + tick * plot_w
        s.line(tx, 700, tx, 706, stroke=LINE)
        s.text(tx, 720, f"{int(tick * 100)}%", size=10, fill=MUTED, anchor="middle")

    s.text(48, 744, "Rows with fewer than 4 tickers are labelled “not promotable” and never drive the verdict.", size=11, fill=MUTED)

    # calibration
    s.rect(768, 330, 404, 336)
    s.text(788, 362, "Calibration", size=15, weight="650")
    s.text(788, 382, "252d model · test folds", size=12, fill=MUTED)
    cx, cy, size = 806, 400, 190
    s.rect(cx, cy, size, size, fill="#fafbfc", stroke=LINE, rx=4)
    s.line(cx, cy + size, cx + size, cy, stroke=MUTED, width=1, dash="3 3")  # 45 degrees
    points = [(0.2, 0.30, 10), (0.4, 0.44, 18), (0.55, 0.60, 30), (0.7, 0.72, 22), (0.85, 0.90, 8)]
    for predicted, actual, n in points:
        px = cx + predicted * size
        py = cy + size - actual * size
        s.circle(px, py, 3 + n / 6, fill=TEAL, opacity=0.75)
    s.text(cx + size, cy + size + 18, "predicted →", size=10, fill=MUTED, anchor="end")
    s.text(788, 620, "Mean prediction 48% vs actual 94% in test folds", size=11, fill=AMBER)
    s.text(788, 638, "gap −46 points · sizes withheld while this is large", size=11, fill=MUTED)

    # descriptive years
    s.rect(768, 682, 404, 150)
    s.text(788, 712, "By year — descriptive only", size=13, weight="650")
    s.text(788, 730, "never tested, never promoted", size=11, fill=MUTED)
    y = 754
    for year, rate in [("2023", 0.58), ("2024", 0.62), ("2025", 0.66), ("2026", 0.55)]:
        s.text(788, y + 4, year, size=11, fill=MUTED)
        s.rect(830, y - 6, 300, 8, fill="#eef1f6", stroke="#eef1f6", rx=4)
        s.rect(830, y - 6, 300 * rate, 8, fill="#c9cfda", stroke="none", rx=4)
        s.text(1142, y + 4, f"{rate:.0%}", size=10, fill=MUTED, anchor="end")
        y += 22

    s.save("outcomes.svg")


def detail() -> None:
    s = Svg(1200, 840, "Recommendation detail wireframe: outcome timeline, waterfall, comparables")

    s.nav("Today")
    s.text(28, 92, "AAPL", size=24, weight="700")
    s.text(102, 92, "Apple", size=16, fill=MUTED)
    s.text(28, 116, "buy · 2026-12-02 · stock_advisor · Ron Gross · parser confidence 85%", size=12, fill=MUTED)
    s.rect(1010, 76, 162, 44, fill=CARD, stroke=LINE, rx=8)
    s.text(1028, 96, "entry 2026-12-03", size=11, fill=MUTED)
    s.text(1028, 112, "$284.10", size=13, weight="600")

    # timeline
    s.rect(28, 140, 780, 300)
    s.text(48, 172, "Outcome so far", size=15, weight="650")
    s.text(48, 190, "adjusted close vs SPY, rebased to entry", size=11, fill=MUTED)
    s.line(48, 210, 788, 210, stroke=LINE)
    # price path
    pts = []
    import math

    for i in range(60):
        x = 60 + i * 11.5
        y = 300 - 55 * math.sin(i / 9) - i * 0.9 + 8 * math.sin(i / 2)
        pts.append(f"{x:.1f},{y:.1f}")
    s.path("M " + " L ".join(pts), stroke=ACCENT, width=2)
    # benchmark
    bpts = []
    for i in range(60):
        x = 60 + i * 11.5
        y = 300 - 12 * math.sin(i / 11) - i * 0.15
        bpts.append(f"{x:.1f},{y:.1f}")
    s.path("M " + " L ".join(bpts), stroke="#9aa3b2", width=1.4, dash="4 3")

    entry_x = 60 + 20 * 11.5
    s.line(entry_x, 210, entry_x, 410, stroke=AMBER, width=1.4, dash="4 4")
    s.text(entry_x + 6, 226, "entry", size=10, fill=AMBER)
    for i, label in [(20, "0"), (41, "63d"), (55, "126d")]:
        x = 60 + i * 11.5
        s.line(x, 410, x, 420, stroke=MUTED)
        s.text(x, 434, label, size=10, fill=MUTED, anchor="middle")
    s.line(60 + 57 * 11.5, 405, 60 + 59 * 11.5, 405, stroke=MUTED, dash="2 3")
    s.text(800, 434, "252d open", size=10, fill=MUTED, anchor="end")
    s.text(48, 424, "worst drawdown −18% · shaded", size=10, fill=MUTED)

    # score card + waterfall
    s.rect(828, 140, 344, 300)
    s.text(848, 172, "Why this score", size=15, weight="650")
    s.circle(858, 196, 4, fill=TEAL)
    s.text(870, 200, "0.62 · calibrated (±6 pts)", size=12)
    s.text(848, 220, "model v3 · trained through 2026-11-01", size=10, fill=MUTED)

    zero_x = 1000
    s.line(zero_x, 238, zero_x, 408, stroke=LINE)
    bars = [
        ("12m momentum", 0.42, 34),
        ("news tone", 0.22, 18),
        ("above 200d", 0.15, 12),
        ("volatility", -0.18, -15),
        ("beta", -0.09, -8),
    ]
    y = 250
    for label, contribution, width in bars:
        color = TEAL if contribution > 0 else AMBER
        bar = width * 3
        s.text(848, y + 4, label, size=11)
        if bar > 0:
            s.rect(zero_x, y - 9, bar, 18, fill=color, stroke="none", rx=3, opacity=0.85)
            s.text(zero_x + bar + 8, y + 4, f"{contribution:+.2f}", size=10, fill=MUTED)
        else:
            s.rect(zero_x + bar, y - 9, -bar, 18, fill=color, stroke="none", rx=3, opacity=0.85)
            s.text(zero_x + bar - 8, y + 4, f"{contribution:+.2f}", size=10, fill=MUTED, anchor="end")
        y += 32
    s.text(848, 424, "bars show contribution to the logit, standardised", size=10, fill=MUTED)

    # horizon table
    s.rect(28, 460, 560, 250)
    s.text(48, 492, "Horizons", size=15, weight="650")
    heads = [(48, "Horizon"), (150, "Return"), (240, "SPY"), (320, "Alpha"), (440, "Drawdown")]
    for hx, label in heads:
        s.text(hx, 518, label, size=10, fill=MUTED, weight="600")
    s.line(44, 526, 572, 526)
    rows = [
        ("21d", "+4.1%", "+1.2%", "+2.9% ± 3.1", "−6%"),
        ("63d", "+9.8%", "+3.4%", "+6.4% ± 5.8", "−11%"),
        ("126d", "+2.2%", "+5.1%", "−2.9% ± 8.4", "−18%"),
        ("252d", "open", "—", "—", "—"),
    ]
    y = 550
    for horizon, ret, spy, alpha, dd in rows:
        s.text(48, y, horizon, size=12)
        s.text(150, y, ret, size=12)
        s.text(240, y, spy, size=12)
        s.text(320, y, alpha, size=12, fill=TEAL if alpha.startswith("+") else (AMBER if "−" in alpha else MUTED))
        s.text(440, y, dd, size=12, fill=MUTED)
        y += 32
    s.text(48, 690, "Intervals from the ticker cluster bootstrap; open horizons are dotted, not zero.", size=10, fill=MUTED)

    # comparables
    s.rect(608, 460, 564, 250)
    s.text(628, 492, "Comparables", size=15, weight="650")
    s.text(628, 510, "5 nearest historical calls by standardised features", size=11, fill=MUTED)
    comps = [
        ("MSFT", "2024-03-11", 11),
        ("GOOGL", "2023-08-02", 4),
        ("SHOP", "2022-11-04", -9),
        ("NVDA", "2023-01-20", 38),
        ("MELI", "2024-06-17", -14),
    ]
    y = 538
    for ticker, date, outcome in comps:
        good = outcome >= 0
        s.text(628, y, ticker, size=12, weight="600")
        s.text(686, y, date, size=11, fill=MUTED)
        s.text(790, y, f"{outcome:+d}%", size=12, fill=TEAL if good else AMBER)
        s.rect(860, y - 9, 220, 10, fill="#eef1f6", stroke="#eef1f6", rx=5)
        s.rect(860, y - 9, max(4, abs(outcome) * 4), 10,
               fill=TEAL if good else AMBER, stroke="none", rx=5)
        y += 32
    s.text(628, 700, "same service only · toggle in settings", size=10, fill=MUTED)

    # decision
    s.rect(28, 730, 1144, 70)
    s.text(48, 760, "Decision", size=13, weight="650")
    s.text(48, 782, "No decision logged. Predictions freeze when you act or pass.", size=11, fill=MUTED)
    s.rect(880, 746, 88, 32, fill="#e7f5ee", stroke="#bfe3d0", rx=6)
    s.text(924, 767, "Act", size=12, fill=TEAL, anchor="middle")
    s.rect(978, 746, 88, 32, fill=CARD, stroke=LINE, rx=6)
    s.text(1022, 767, "Pass", size=12, fill=INK, anchor="middle")
    s.rect(1076, 746, 76, 32, fill=CARD, stroke=LINE, rx=6)
    s.text(1114, 767, "Note", size=12, fill=MUTED, anchor="middle")

    s.save("detail.svg")


if __name__ == "__main__":
    today()
    outcomes()
    detail()
