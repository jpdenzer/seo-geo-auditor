"""Standalone HTML report."""

from __future__ import annotations

from urllib.parse import urlsplit

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from core.config import ROOT, redact
from core.models import CATEGORIES, STATUSES
from reporting.charts import STATUS_ICONS, bar_chart, status_chart


def _web_link(url: str) -> str:
    """Only http(s) addresses become links; crawled content can contain javascript: URLs."""
    return url if urlsplit(url).scheme in ("http", "https") else ""


def _environment() -> Environment:
    env = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=True,
                      undefined=StrictUndefined, trim_blocks=True, lstrip_blocks=True)
    env.filters["web_link"] = _web_link
    env.filters["points"] = lambda v: "Not tested" if v is None else f"{v:.0f}"
    return env


def generate_html(audit: dict, comparison: dict | None = None) -> str:
    """Render an audit to one HTML file with no external resources or scripts."""
    audit = redact(audit)
    scores = audit["scores"]
    order = {status: index for index, status in enumerate(STATUSES)}
    sections = [(key, label, sorted((f for f in audit["findings"] if f["category"] == key),
                                    key=lambda f: order[f["status"]]))
                for key, label in CATEGORIES.items()]
    competitors = audit["search"]["competitors"]
    tested = sum(r["tested"] for r in audit["search"]["results"])
    return _environment().get_template("report.html").render(
        audit=audit, scores=scores, sections=sections, icons=STATUS_ICONS, comparison=comparison,
        statuses=STATUSES, scoring=audit["settings"]["scoring"],
        totals={s: sum(f["status"] == s for f in audit["findings"]) for s in STATUSES},
        score_chart=bar_chart([(c["label"], c["score"], "Not tested" if c["score"] is None else f"{c['score']:.0f}")
                               for c in scores["categories"].values()], 100, "Score by category"),
        status_chart=status_chart(scores["categories"]),
        competitor_chart=bar_chart([(c["domain"], c["keywords"], f"{c['keywords']} of {tested}") for c in competitors],
                                   tested, "Domains ranking in the top 10") if competitors else "")
