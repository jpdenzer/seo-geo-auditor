"""Content checks: heading structure and thin pages."""

from __future__ import annotations

from auditors.crawler import Site
from core.models import ESTIMATED, WARNING, Finding, ratio_finding

CAT, GROUP = "technical_seo", "Content"


def audit(site: Site, config: dict) -> list[Finding]:
    fail_ratio = config["scoring"]["fail_ratio"]
    pages = site.indexable
    none = [p.url for p in pages if not any(level == 1 and text for level, text in p.headings)]
    many = [p.url for p in pages if sum(level == 1 for level, _ in p.headings) > 1]
    findings = [ratio_finding(
        "h1", CAT, GROUP, "Main heading (H1)", none + [u for u in many if u not in none], len(pages),
        unit="indexable pages", noun="do not have exactly one H1 with text", fail_ratio=fail_ratio,
        detail=f"{len(none)} have none and {len(many)} have several.",
        recommendation="Give each page one H1 that says what the page is about.",
        # Several H1s are untidy but valid HTML, so only missing ones can fail.
        max_status="Fail" if none else WARNING)]

    skipped, example = [], ""
    for page in pages:
        levels = page.headings
        jump = next(((a, b) for a, b in zip(levels, levels[1:]) if b[0] > a[0] + 1), None)
        if jump:
            skipped.append(page.url)
            example = example or f"Example: H{jump[0][0]} is followed by H{jump[1][0]} “{jump[1][1][:60]}”."
    findings.append(ratio_finding(
        "heading_order", CAT, GROUP, "Heading order", skipped, len(pages), unit="indexable pages",
        noun="skip a heading level", detail=example, fail_ratio=fail_ratio, max_status=WARNING,
        recommendation="Nest headings in order: H2 under H1, H3 under H2."))

    minimum = config["thresholds"]["thin_content_words"]
    counts = {p.url: len(p.text.split()) for p in site.content_pages}
    thin = [u for u, n in counts.items() if n < minimum]
    findings.append(ratio_finding(
        "thin_content", CAT, GROUP, "Thin content", thin, len(counts), unit="content pages",
        noun=f"have fewer than {minimum} words of main content", fail_ratio=fail_ratio, basis=ESTIMATED,
        detail=f"Shortest: {min(counts.values())} words." if thin else "",
        recommendation="Expand or merge these pages, or mark them noindex if they are only navigation."))
    return findings
