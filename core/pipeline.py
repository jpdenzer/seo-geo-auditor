"""Runs a complete audit. The dashboard and the command line both use this module."""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from auditors import (accessibility, ai_visibility, content, metadata, performance, search_visibility,
                      technical_geo, technical_seo)
from auditors.crawler import Site, crawl
from core.models import Finding
from core.net import SafeClient, clean_start_url
from core.render import render_pages
from core.storage import Cache, Storage
from scoring.engine import recommendations, score_audit

Progress = Callable[[float, str], None]


@dataclass
class Options:
    max_pages: int | None = None
    render: bool = True
    use_psi: bool = True
    fresh: bool = False               # ignore cached pages and API answers
    brand: str = ""
    keywords: list[str] = field(default_factory=list)
    questions: list[str] = field(default_factory=list)
    competitors: list[str] = field(default_factory=list)
    check_search: bool = False        # uses paid SerpAPI searches
    ai_providers: list[str] = field(default_factory=list)  # uses paid AI requests


class AuditError(RuntimeError):
    """The website could not be audited at all."""


def collect(url: str, config: dict, options: Options, cache: Cache | None, progress: Progress,
            transport=None) -> Site:
    """Crawl the site and render a few pages."""
    client = SafeClient(config, cache, transport)
    try:
        site = crawl(clean_start_url(url), client, config, progress)
        if not site.pages:
            first = site.responses[0].response
            robots = site.robots_response
            if first.error == "Blocked by robots.txt" and robots and not 200 <= robots.status < 500:
                detail = robots.error or f"status {robots.status}"
                raise AuditError(f"robots.txt on {site.host} is unavailable ({detail}), so the site was not crawled.")
            reason = first.error or f"status {first.status}, content type {first.content_type or 'unknown'}"
            raise AuditError(f"{site.home_url} could not be read ({reason}).")
        if options.render:
            progress(0.8, "Rendering pages in a browser")
            # The home page, then articles, then whatever else was found.
            others = sorted((p for p in site.indexable if p.url != site.home.url), key=lambda p: not p.is_article)
            chosen = [site.home, *others][:config["crawler"]["max_rendered_pages"]]
            site.rendered = render_pages([p.url for p in chosen], client, site.robots.allowed,
                                         media_for=site.home_url)
        return site
    finally:
        client.close()


def run_audit(url: str, config: dict, options: Options, storage: Storage | None = None,
              progress: Progress = lambda share, text: None, transport=None) -> dict[str, Any]:
    """Audit a website and return a JSON-serializable result. Saved if storage is given."""
    config = copy.deepcopy(config)
    if options.max_pages:
        config["crawler"]["max_pages"] = options.max_pages
    cache = None
    if storage and config["cache"]["enabled"]:
        cache = Cache(storage, config["cache"]["ttl_seconds"], read=not options.fresh)
    site = collect(url, config, options, cache, progress, transport)

    progress(0.88, "Analyzing pages")
    findings: list[Finding] = []
    for module in (technical_seo, metadata, content, accessibility, technical_geo):
        findings += module.audit(site, config)
    progress(0.9, "Checking performance")
    findings += performance.audit(site, config, cache, options.use_psi)

    brand = options.brand.strip() or search_visibility.detect_brand(site)
    keywords = options.keywords or search_visibility.suggest_keywords(
        site, brand, config["search_visibility"]["max_keywords"])
    questions = options.questions or ai_visibility.suggest_questions(
        site, brand, config["ai_visibility"]["max_questions"])
    progress(0.93, "Checking search and AI visibility")
    found, search_data, raw = search_visibility.audit(site, config, keywords, options.check_search, cache)
    findings += found
    found, ai_data, ai_raw = ai_visibility.audit(
        site, config, brand, questions, options.ai_providers, options.competitors, cache,
        lambda text: progress(0.95, text))
    findings += found

    records = [f.to_dict() for f in findings]
    result = {
        "url": site.home_url, "host": site.host, "brand": brand,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "settings": {"max_pages": config["crawler"]["max_pages"], "rendered_pages": len(site.rendered),
                     "scoring": config["scoring"]},
        "crawl": {
            "pages_read": len(site.pages), "urls_requested": len(site.responses),
            "urls_not_visited": site.queue_left, "blocked_by_robots": len(site.blocked),
            "sitemap_urls": len(site.sitemap_urls), "links_checked": len(site.link_checks),
            "links_not_checked": site.unchecked_links,
            "from_cache": sum(p.response.from_cache for p in site.responses),
            "pages": [{"url": p.url, "status": p.response.status, "title": p.title, "words": len(p.text.split()),
                       "response_ms": round(p.response.elapsed_ms), "indexable": not p.noindex,
                       "depth": p.depth} for p in site.pages]},
        "ai_crawlers": technical_geo.crawler_access(site, config),
        "findings": records, "scores": score_audit(records, config),
        "recommendations": recommendations(records, config),
        "search": search_data, "ai": ai_data}
    if storage:
        progress(0.98, "Saving")
        result["id"] = storage.save_audit(result, raw + ai_raw)
    progress(1.0, "Done")
    return result
