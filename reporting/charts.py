"""Static SVG charts for reports. The dashboard uses Plotly for the interactive versions."""

from __future__ import annotations

from html import escape

from markupsafe import Markup

from core.models import STATUSES

BLUE, TRACK, INK, MUTED = "#257de0", "#ededed", "#191919", "#666666"
STATUS_COLORS = {"Pass": "#0aac23", "Warning": "#fbb315", "Fail": "#dc3c3d", "Not Tested": "#b5b5b5"}
STATUS_ICONS = {"Pass": "✓", "Warning": "!", "Fail": "✕", "Not Tested": "–"}


def _bar(x: float, y: float, width: float, height: float, color: str) -> str:
    """A bar that is square at the baseline and rounded at its end."""
    r = min(4, width)
    return (f'<path fill="{color}" d="M{x:.1f},{y} h{width - r:.1f} q{r},0 {r},{r} v{height - 2 * r} '
            f'q0,{r} -{r},{r} h-{width - r:.1f} z"/>')


def bar_chart(rows: list[tuple[str, float | None, str]], maximum: float, title: str) -> Markup:
    """Horizontal bars: (label, value, text at the end). A value of None shows only the text."""
    left, width, step = 190, 400, 34
    parts = []
    for index, (label, value, text) in enumerate(rows):
        y = index * step + 8
        short = label if len(label) <= 28 else label[:27] + "…"
        parts.append(f'<text x="{left - 12}" y="{y + 13}" text-anchor="end" fill="{INK}">{escape(short)}</text>')
        end = 0.0
        if value is not None:
            end = width * min(value, maximum) / maximum if maximum else 0
            if end > 0.5:
                parts.append(_bar(left, y, end, 18, BLUE))
        parts.append(f'<text x="{left + end + 8:.1f}" y="{y + 13}" fill="{INK if value is not None else MUTED}">'
                     f'{escape(text)}</text>')
    height = len(rows) * step + 4
    return Markup(
        f'<svg viewBox="0 0 740 {height}" role="img" aria-label="{escape(title)}" class="chart">'
        f'<line x1="{left}" x2="{left}" y1="0" y2="{height}" stroke="#d0d0d0"/>{"".join(parts)}</svg>')


def status_chart(categories: dict) -> Markup:
    """Number of checks per status for each category, as stacked bars."""
    left, width, step = 190, 500, 34
    rows = [(c["label"], c["counts"]) for c in categories.values()]
    biggest = max((sum(counts.values()) for _, counts in rows), default=1) or 1
    parts = []
    for index, (label, counts) in enumerate(rows):
        x, y = float(left), index * step + 8
        parts.append(f'<text x="{left - 12}" y="{y + 13}" text-anchor="end" fill="{INK}">{escape(label)}</text>')
        for status in STATUSES:
            if not counts[status]:
                continue
            size = width * counts[status] / biggest
            parts.append(f'<rect x="{x:.1f}" y="{y}" width="{size - 2:.1f}" height="18" fill="{STATUS_COLORS[status]}"/>')
            if size >= 14:
                ink = INK if status in ("Warning", "Not Tested") else "#ffffff"
                parts.append(f'<text x="{x + size / 2 - 1:.1f}" y="{y + 13}" text-anchor="middle" fill="{ink}">'
                             f'{counts[status]}</text>')
            x += size
    return Markup(f'<svg viewBox="0 0 740 {len(rows) * step + 4}" role="img" class="chart" '
                  f'aria-label="Checks by status and category">{"".join(parts)}</svg>')
