"""Static PNG of a chart, for places that can't render the inline OpenUI chart (Telegram, files).

Draws the stored Chart.js-shaped ``chart.json`` (report_generator._build_chart_json) as SVG in the
same look as the chat's ChartView, then rasterises it with PyMuPDF (already a dependency; no
browser, no matplotlib). Supports bar, line, pie/doughnut; anything else draws as bar.
"""
from __future__ import annotations

import logging
import math
from pathlib import Path
from xml.sax.saxutils import escape

logger = logging.getLogger(__name__)

COLORS = ["#22c55e", "#3b82f6", "#eab308", "#a855f7", "#f97316", "#14b8a6", "#ec4899", "#737373"]
BG, GRID, MUTED, TEXT = "#0d0d0d", "#262626", "#8a8a8a", "#e5e5e5"
FONT = 'font-family="Helvetica, Arial, sans-serif"'


def _fmt(n: float) -> str:
    a = abs(n)
    if a >= 1e9:
        return f"{n / 1e9:.1f}B"
    if a >= 1e6:
        return f"{n / 1e6:.1f}M"
    if a >= 1e3:
        return f"{n / 1e3:.1f}K"
    return f"{int(n)}" if float(n).is_integer() else f"{n:.2f}"


def _num(v) -> float:
    try:
        f = float(v)
        return f if math.isfinite(f) else 0.0
    except (TypeError, ValueError):
        return 0.0


def _series(chart_json: dict) -> tuple[list[str], list[dict]]:
    data = chart_json.get("data") or {}
    labels = [str(x) for x in data.get("labels") or []]
    series = [{"name": str(d.get("label") or "Value"), "values": [_num(v) for v in d.get("data") or []]}
              for d in data.get("datasets") or []]
    return labels, series


def _title(chart_json: dict) -> str:
    t = (((chart_json.get("options") or {}).get("plugins") or {}).get("title") or {}).get("text")
    return str(t or "Chart")


def build_svg(chart_json: dict, width: int = 900, height: int = 480) -> str:
    """Chart.js config → standalone SVG string."""
    kind = str(chart_json.get("type") or "bar")
    labels, series = _series(chart_json)
    title = escape(_title(chart_json))
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
           f'<rect width="{width}" height="{height}" rx="16" fill="{BG}"/>',
           f'<text x="28" y="40" fill="{TEXT}" font-size="18" {FONT}>{title}</text>']

    if not labels or not series:
        out.append(f'<text x="{width / 2}" y="{height / 2}" fill="{MUTED}" font-size="16" text-anchor="middle" {FONT}>No data</text>')
        return "".join(out) + "</svg>"

    if kind in ("pie", "doughnut"):
        values = [max(0.0, v) for v in series[0]["values"]]
        total = sum(values) or 1.0
        cx, cy, r = 220, height / 2 + 20, min(170, height / 2 - 50)
        angle = -math.pi / 2
        for i, v in enumerate(values):
            a0, angle = angle, angle + v / total * 2 * math.pi
            c = COLORS[i % len(COLORS)]
            if len(values) == 1:
                out.append(f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="{c}"/>')
                continue
            large = 1 if angle - a0 > math.pi else 0
            x0, y0 = cx + r * math.cos(a0), cy + r * math.sin(a0)
            x1, y1 = cx + r * math.cos(angle), cy + r * math.sin(angle)
            out.append(f'<path d="M{cx},{cy} L{x0:.1f},{y0:.1f} A{r},{r} 0 {large} 1 {x1:.1f},{y1:.1f} Z" fill="{c}"/>')
        if kind == "doughnut":
            out.append(f'<circle cx="{cx}" cy="{cy}" r="{r * 0.55}" fill="{BG}"/>')
        for i, lb in enumerate(labels[:14]):
            y = 90 + i * 26
            pct = (values[i] if i < len(values) else 0) / total * 100
            out.append(f'<circle cx="460" cy="{y - 5}" r="6" fill="{COLORS[i % len(COLORS)]}"/>')
            out.append(f'<text x="476" y="{y}" fill="{TEXT}" font-size="14" {FONT}>{escape(lb[:40])}'
                       f'<tspan fill="{MUTED}"> {pct:.1f}%</tspan></text>')
        return "".join(out) + "</svg>"

    # cartesian: bar / line
    L, R, T, B = 80, 24, 70, 60 + (24 if len(series) > 1 else 0)
    all_v = [v for s in series for v in s["values"]]
    vmax, vmin = max(0.0, *all_v), min(0.0, *all_v)
    span = (vmax - vmin) or 1.0
    n = max(1, len(labels))
    slot = (width - L - R) / n

    def y(v: float) -> float:
        return T + (height - T - B) * (1 - (v - vmin) / span)

    for f in (0, 0.25, 0.5, 0.75, 1):
        t = vmin + span * f
        out.append(f'<line x1="{L}" x2="{width - R}" y1="{y(t):.1f}" y2="{y(t):.1f}" stroke="{GRID}"/>')
        out.append(f'<text x="{L - 10}" y="{y(t) + 4:.1f}" fill="{MUTED}" font-size="12" text-anchor="end" {FONT}>{_fmt(t)}</text>')
    step = math.ceil(n / 12)
    for i, lb in enumerate(labels):
        if i % step == 0:
            text = escape(lb if len(lb) <= 12 else lb[:11] + "…")
            out.append(f'<text x="{L + slot * (i + 0.5):.1f}" y="{height - B + 22}" fill="{MUTED}" font-size="12" '
                       f'text-anchor="middle" {FONT}>{text}</text>')

    if kind == "line":
        for si, s in enumerate(series):
            c = COLORS[si % len(COLORS)]
            pts = " ".join(f"{L + slot * (i + 0.5):.1f},{y(v):.1f}" for i, v in enumerate(s["values"]))
            out.append(f'<polyline points="{pts}" fill="none" stroke="{c}" stroke-width="3" stroke-linejoin="round"/>')
            if len(s["values"]) <= 40:
                out += [f'<circle cx="{L + slot * (i + 0.5):.1f}" cy="{y(v):.1f}" r="3.5" fill="{c}"/>'
                        for i, v in enumerate(s["values"])]
    else:
        bw = slot * 0.7 / len(series)
        for si, s in enumerate(series):
            c = COLORS[si % len(COLORS)]
            for i, v in enumerate(s["values"]):
                top, bottom = min(y(v), y(0)), max(y(v), y(0))
                out.append(f'<rect x="{L + slot * i + slot * 0.15 + bw * si:.1f}" y="{top:.1f}" '
                           f'width="{max(1.0, bw - 2):.1f}" height="{max(0.5, bottom - top):.1f}" rx="3" fill="{c}"/>')

    if len(series) > 1:
        x = L
        for si, s in enumerate(series[:8]):
            out.append(f'<circle cx="{x}" cy="{height - 22}" r="6" fill="{COLORS[si % len(COLORS)]}"/>')
            out.append(f'<text x="{x + 12}" y="{height - 17}" fill="{TEXT}" font-size="13" {FONT}>{escape(s["name"][:24])}</text>')
            x += 30 + 8 * min(24, len(s["name"]))
    return "".join(out) + "</svg>"


def render_chart_png(chart_json: dict, out_path: str | Path, scale: float = 2.0) -> Path | None:
    """Write a PNG of ``chart_json`` to ``out_path``; None (logged) if rendering fails."""
    try:
        import fitz  # PyMuPDF
        doc = fitz.open(stream=build_svg(chart_json).encode("utf-8"), filetype="svg")
        pix = doc[0].get_pixmap(matrix=fitz.Matrix(scale, scale))
        out = Path(out_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        pix.save(str(out))
        return out
    except Exception as e:  # a missing image must never fail the chart itself
        logger.warning("Chart PNG render failed: %s", e)
        return None
