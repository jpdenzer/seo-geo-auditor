"""PDF report, printed from the HTML report."""

from __future__ import annotations

from core.render import html_to_pdf
from reporting.html_generator import generate_html


def generate_pdf(audit: dict, comparison: dict | None = None) -> bytes:
    """Return the report as PDF. Needs the Playwright Chromium browser."""
    footer = f"Visibility audit of {audit['host']} · {audit['created_at'][:10]}"
    return html_to_pdf(generate_html(audit, comparison), footer)
