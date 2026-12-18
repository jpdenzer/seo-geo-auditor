"""Page metadata checks: titles, descriptions, duplicates and social tags."""

from __future__ import annotations

from collections import defaultdict

from auditors.crawler import Site
from core.models import ESTIMATED, WARNING, Finding, ratio_finding

CAT, GROUP = "technical_seo", "Metadata"


def audit(site: Site, config: dict) -> list[Finding]:
    fail_ratio = config["scoring"]["fail_ratio"]
    pages = site.indexable  # metadata on noindex pages does not reach search results
    findings = []
    for key, label, values in (
        ("title", "Title tags", {p.url: p.title for p in pages}),
        ("description", "Meta descriptions", {p.url: p.meta("description") for p in pages}),
    ):
        low, high = config["thresholds"][f"{key}_length"]
        noun = {"title": "title tag", "description": "meta description"}[key]
        present = {u: v for u, v in values.items() if v}
        findings.append(ratio_finding(
            f"{key}_present", CAT, GROUP, label, [u for u, v in values.items() if not v], len(values),
            unit="indexable pages", noun=f"have no {noun}", fail_ratio=fail_ratio,
            recommendation=f"Write a specific {noun} for each page."))

        wrong = {u: v for u, v in present.items() if not low <= len(v) <= high}
        short = sum(1 for v in wrong.values() if len(v) < low)
        detail = ""
        if wrong:
            example = next(iter(wrong.values()))
            detail = (f"{short} are too short and {len(wrong) - short} too long. "
                      f"Example ({len(example)} characters): “{example[:90]}”.")
        findings.append(ratio_finding(
            f"{key}_length", CAT, GROUP, f"{noun.capitalize()} length", list(wrong), len(present),
            unit=f"pages with a {noun}", noun=f"fall outside {low}–{high} characters", detail=detail,
            fail_ratio=fail_ratio, max_status=WARNING, basis=ESTIMATED,
            recommendation=f"Aim for {low}–{high} characters. Search engines shorten by pixel width, so treat "
                           "this as a guide."))

        groups = defaultdict(list)
        for url, value in present.items():
            groups[value.casefold()].append(url)
        repeated = [g for g in groups.values() if len(g) > 1]
        detail = ""
        if repeated:
            largest = max(repeated, key=len)
            detail = f"{len(repeated)} repeated value(s). Most common ({len(largest)} pages): “{present[largest[0]][:90]}”."
        findings.append(ratio_finding(
            f"{key}_unique", CAT, GROUP, f"Duplicate {noun}s", [u for g in repeated for u in g], len(present),
            unit=f"pages with a {noun}", noun=f"share their {noun} with another page", detail=detail,
            fail_ratio=fail_ratio, recommendation=f"Give each page its own {noun}."))

    bad = [p.url for p in pages if not (p.meta("og:title") and p.meta("og:image"))]
    findings.append(ratio_finding(
        "social_metadata", CAT, GROUP, "Social sharing tags", bad, len(pages), unit="indexable pages",
        noun="lack an og:title or og:image tag", fail_ratio=fail_ratio, max_status=WARNING,
        recommendation="Add Open Graph title and image tags so shared links show a preview."))
    return findings
