"""Performance checks: server response, page size, and Google PageSpeed Insights."""

from __future__ import annotations

import re
from statistics import median

import httpx

from auditors.crawler import Site
from core.config import api_key, safe_error
from core.models import ESTIMATED, FAIL, PASS, WARNING, Finding, not_tested, ratio_finding

CAT = "performance"
PSI_URL = "https://www.googleapis.com/pagespeedonline/v5/runPagespeed"
# Google's published good / poor limits at the 75th percentile.
VITALS = {
    "LARGEST_CONTENTFUL_PAINT_MS": ("LCP", 2500, 4000, lambda v: f"{v / 1000:.1f} s"),
    "INTERACTION_TO_NEXT_PAINT": ("INP", 200, 500, lambda v: f"{v:.0f} ms"),
    "CUMULATIVE_LAYOUT_SHIFT_SCORE": ("CLS", 10, 25, lambda v: f"{v / 100:.2f}"),  # API sends CLS × 100
}


def _judge(value: float, limits: list) -> str:
    return FAIL if value > limits[1] else WARNING if value > limits[0] else PASS


def audit(site: Site, config: dict, cache=None, use_psi: bool = True) -> list[Finding]:
    limits = config["thresholds"]
    findings = []
    pages = [p for p in site.pages if p.response.elapsed_ms]
    if not pages:
        return [not_tested("response_time", CAT, "Loading", "Server response time", "No pages could be read.")]
    middle = median(p.response.elapsed_ms for p in pages)
    slowest = max(pages, key=lambda p: p.response.elapsed_ms)
    status = _judge(middle, limits["response_time_ms"])
    findings.append(Finding(
        "response_time", CAT, "Loading", "Server response time", status,
        f"Median time to response headers: {middle:.0f} ms over {len(pages)} pages, measured from this computer. "
        f"Slowest: {slowest.response.elapsed_ms:.0f} ms ({slowest.url}).",
        "" if status == PASS else "Add page caching or a CDN, and look for slow database queries."))
    largest = max(pages, key=lambda p: len(p.response.body))
    size = len(largest.response.body) / 1000
    status = _judge(size, limits["html_size_kb"])
    findings.append(Finding(
        "html_size", CAT, "Page size", "HTML size", status,
        f"Largest HTML document: {size:.0f} kB uncompressed ({largest.url}).",
        "" if status == PASS else "Move inline styles, scripts and data out of the HTML."))

    weight_args = ("page_weight", CAT, "Page size", "Home page weight")
    rendered = next((r for r in site.rendered if r.url == site.home_url and r.resources and not r.error), None)
    if rendered:
        total = sum(r["bytes"] for r in rendered.resources) / 1000
        by_type: dict[str, float] = {}
        for item in rendered.resources:
            by_type[item["type"]] = by_type.get(item["type"], 0) + item["bytes"] / 1000
        parts = ", ".join(f"{k} {v:.0f} kB" for k, v in sorted(by_type.items(), key=lambda x: -x[1])[:5])
        status = _judge(total, limits["page_weight_kb"])
        skipped = f" {rendered.skipped} requests were not loaded, so the true weight may be higher." if rendered.skipped else ""
        findings.append(Finding(
            *weight_args, status,
            f"{len(rendered.resources)} requests transferred {total:.0f} kB: {parts}.{skipped}",
            "" if status == PASS else "Compress images, remove unused scripts, and lazy-load media below the fold."))
    else:
        findings.append(not_tested(*weight_args, "The home page was not rendered in a browser."))
    findings.append(_minified(site))
    return findings + _pagespeed(site.home_url, cache, use_psi)


COMMENT_LINE = re.compile(r"^\s*(//|/\*|\*)")


def removable_share(text: str) -> float:
    """Share of a script or style sheet that is indentation, blank lines or comment lines."""
    lines = text.splitlines()
    waste = sum(len(line) if COMMENT_LINE.match(line) or not line.strip() else len(line) - len(line.lstrip())
                for line in lines) + len(lines)
    return waste / max(1, len(text))


def _minified(site: Site) -> Finding:
    args = ("minified_assets", CAT, "Page size", "Minified scripts and styles")
    files = {u: r for u, r in site.asset_checks.items()
             if r.ok and not r.truncated and len(r.body) >= 2000
             and ("javascript" in r.content_type or "css" in r.content_type)}
    if not files:
        return not_tested(*args, "No same-site script or style sheet of 2 kB or more was found.")
    shares = {u: removable_share(r.text) for u, r in files.items()}
    bad = sorted((u for u, share in shares.items() if share > 0.1), key=lambda u: -shares[u])
    saving = sum(len(files[u].body) * shares[u] for u in bad) / 1000
    detail = ""
    if bad:
        detail = (f"About {saving:.0f} kB of indentation and comments could be removed. Largest share: "
                  f"{shares[bad[0]]:.0%} in {bad[0]}.")
    finding = ratio_finding(*args, bad, len(files), unit="same-site scripts and style sheets of 2 kB or more",
                            noun="look unminified", detail=detail, fail_ratio=1.0, max_status=WARNING,
                            basis=ESTIMATED, recommendation="Serve minified copies, for example through your build "
                                                            "tool or a caching plugin.")
    return finding


def _pagespeed(url: str, cache, enabled: bool) -> list[Finding]:
    score = ("psi_performance", CAT, "PageSpeed Insights", "Lighthouse performance (mobile)")
    vitals = ("core_web_vitals", CAT, "PageSpeed Insights", "Core Web Vitals (real visitors)")
    key = api_key("PAGESPEED_API_KEY")
    how = "Create a free PageSpeed Insights API key and set PAGESPEED_API_KEY in .env."
    if not enabled or not key:
        reason = "PageSpeed Insights was turned off for this audit." if not enabled else "PAGESPEED_API_KEY is not set."
        return [not_tested(*score, reason, how), not_tested(*vitals, reason, how)]
    cache_key = f"psi mobile {url}"
    data = cache.get(cache_key) if cache else None
    if data is None:
        try:
            # The key travels in a header so it cannot end up in URLs or error messages.
            response = httpx.get(PSI_URL, params={"url": url, "strategy": "mobile", "category": "performance"},
                                 headers={"X-Goog-Api-Key": key}, timeout=120)
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as error:
            reason = f"PageSpeed Insights request failed: {safe_error(error)}"
            return [not_tested(*score, reason), not_tested(*vitals, reason)]
        if cache:
            cache.put(cache_key, data)
    return parse_pagespeed(data)


def parse_pagespeed(data: dict) -> list[Finding]:
    score = ("psi_performance", CAT, "PageSpeed Insights", "Lighthouse performance (mobile)")
    vitals = ("core_web_vitals", CAT, "PageSpeed Insights", "Core Web Vitals (real visitors)")
    lighthouse = data.get("lighthouseResult") or {}
    raw = ((lighthouse.get("categories") or {}).get("performance") or {}).get("score")
    if raw is None:
        first = not_tested(*score, "PageSpeed Insights returned no performance score.")
    else:
        value = round(raw * 100)
        audits = lighthouse.get("audits") or {}
        names = {"largest-contentful-paint": "LCP", "total-blocking-time": "TBT",
                 "cumulative-layout-shift": "CLS", "speed-index": "Speed Index"}
        lab = ", ".join(f"{label} {audits[k]['displayValue']}".replace("\xa0", " ")
                        for k, label in names.items() if (audits.get(k) or {}).get("displayValue"))
        status = PASS if value >= 90 else WARNING if value >= 50 else FAIL
        first = Finding(*score, status, f"Lab score {value} of 100. {lab}. Tested {lighthouse.get('fetchTime', 'now')}.",
                        "" if status == PASS else "Open the page in PageSpeed Insights and work through its largest savings.",
                        score=value)
    for field, scope in (("loadingExperience", "this page"), ("originLoadingExperience", "the whole site")):
        experience = data.get(field) or {}
        metrics = experience.get("metrics") or {}
        rows = [(label, metrics[name]["percentile"], good, poor, show)
                for name, (label, good, poor, show) in VITALS.items() if name in metrics]
        if not rows:
            continue
        if experience.get("origin_fallback"):
            scope = "the whole site"
        status = (FAIL if any(v > poor for _, v, _, poor, _ in rows)
                  else WARNING if any(v > good for _, v, good, _, _ in rows) else PASS)
        values = ", ".join(f"{label} {show(v)}" for label, v, _, _, show in rows)
        return [first, Finding(*vitals, status, f"75th percentile of real Chrome visits to {scope}: {values}.",
                               "" if status == PASS else "Improve the metrics above Google's limits: LCP 2.5 s, "
                                                         "INP 200 ms, CLS 0.1.")]
    return [first, not_tested(*vitals, "Google has too little real-visitor data for this site.")]
