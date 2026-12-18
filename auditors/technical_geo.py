"""Technical GEO checks: can AI systems reach, read, attribute and cite the content?"""

from __future__ import annotations

import re
from collections import Counter

from auditors.crawler import Page, Site, bare_host, main_text, node_types, normalize
from core.models import ESTIMATED, FAIL, PASS, WARNING, Finding, not_tested, ratio_finding

CAT = "technical_geo"
PURPOSES = {
    "search": ("ai_search_crawlers", "AI search crawlers", FAIL,
               "Allow these crawlers if you want to be cited in AI answers."),
    "user": ("ai_user_fetchers", "AI assistants acting for a user", WARNING,
             "Allow these agents so that assistants can open your pages when someone asks."),
    "training": ("ai_training_crawlers", "AI training crawlers", WARNING,
                 "Blocking training is a legitimate choice. If it is not deliberate, remove the rule."),
}
DATE_META = ("article:published_time", "article:modified_time", "date", "dc.date", "last-modified")


def audit(site: Site, config: dict) -> list[Finding]:
    return [*_crawlers(site, config), _llms_txt(site), _markdown(site), _rendering(site, config), _semantic(site, config),
            _extractability(site, config), _authors(site, config), _dates(site, config),
            _entity(site), _trust_pages(site), _citation_readiness(site, config)]


def crawler_access(site: Site, config: dict) -> list[dict]:
    """robots.txt permission on the home page for each configured AI agent."""
    response, rules = site.robots.load(site.home_url)
    if rules is None:
        return []
    return [{**bot, "allowed": rules.can_fetch(site.home_url, bot["token"])} for bot in config["ai_crawlers"]]


def _crawlers(site: Site, config: dict) -> list[Finding]:
    access = crawler_access(site, config)
    findings = []
    for purpose, (id, title, blocked_status, advice) in PURPOSES.items():
        bots = [b for b in access if b["purpose"] == purpose]
        if not bots:
            findings.append(not_tested(id, CAT, "AI access", title, "robots.txt could not be read."))
            continue
        blocked = [b["token"] for b in bots if not b["allowed"]]
        allowed = [b["token"] for b in bots if b["allowed"]]
        evidence = "robots.txt on the home page: " + "; ".join(
            part for part in (f"allows {', '.join(allowed)}" if allowed else "",
                              f"blocks {', '.join(blocked)}" if blocked else "") if part) + "."
        evidence += " Firewall or CDN blocking is not visible to this check."
        findings.append(Finding(id, CAT, "AI access", title, blocked_status if blocked else PASS, evidence,
                                advice if blocked else "", affected_ratio=len(blocked) / len(bots) if blocked else 1.0))
    return findings


def _llms_txt(site: Site) -> Finding:
    args = ("llms_txt", CAT, "AI access", "llms.txt")
    response = site.llms
    if response is None or not response.status:
        return not_tested(*args, f"/llms.txt could not be requested: {response.error if response else 'no attempt'}.")
    if response.ok and not response.is_html and response.text.lstrip("\ufeff \n").startswith("#"):
        links = len(re.findall(r"\]\(https?://", response.text))
        return Finding(*args, PASS, f"{response.url} exists, starts with a heading and contains {links} links.")
    what = ("is not a Markdown file that starts with a heading" if response.ok
            else f"returned status {response.status}")
    return Finding(*args, WARNING, f"{response.url} {what}.",
                   "Optional: publish a short Markdown overview with links to your key pages. llms.txt is a "
                   "proposal, and major AI providers have not confirmed that they use it.")


MARKDOWN_TYPES = ("text/markdown", "text/x-markdown", "text/plain")


def _is_markdown(response) -> bool:
    if not response or not response.ok or response.is_html or response.content_type not in MARKDOWN_TYPES:
        return False
    return response.content_type != "text/plain" or response.text.lstrip("\ufeff \n").startswith("#")


def _markdown(site: Site) -> Finding:
    args = ("markdown_versions", CAT, "AI access", "Markdown version for AI agents")
    probes = site.markdown
    if not probes:
        return not_tested(*args, "The home page was not checked for a Markdown version.")
    negotiation = probes.get("negotiation")
    answers = {
        "a request with Accept: text/markdown": _is_markdown(negotiation),
        "a rel=alternate type=text/markdown link in the home page": _is_markdown(probes.get("link")),
        "/index.md": _is_markdown(probes.get("index.md")),
    }
    found = [name for name, works in answers.items() if works]
    missing = [name for name, works in answers.items() if not works]
    if found:
        evidence = "The home page has a Markdown version, offered through " + " and ".join(found) + "."
        if answers["a request with Accept: text/markdown"] and "accept" not in negotiation.headers.get("vary", "").lower():
            evidence += " The Markdown response does not send Vary: Accept, so a cache could serve it to browsers."
        return Finding(*args, PASS, evidence)
    return Finding(*args, WARNING, "No Markdown version was found. Checked: " + "; ".join(missing) + ".",
                   "Optional: offer a Markdown copy of key pages, for example at /index.md, and answer "
                   "Accept: text/markdown requests with it, sending Vary: Accept. This is an emerging convention, "
                   "and major AI providers have not confirmed that they use it.")


def _rendering(site: Site, config: dict) -> Finding:
    args = ("raw_vs_rendered", CAT, "Readability for AI", "Content without JavaScript")
    if not site.rendered:
        return not_tested(*args, "No page was rendered in a browser.")
    working = [r for r in site.rendered if r.html and not r.error]
    if not working:
        return not_tested(*args, f"Browser rendering failed: {site.rendered[0].error}",
                          "Run: playwright install chromium")
    raw = {p.url: p for p in site.pages}
    warn, fail = config["thresholds"]["rendered_only_text_ratio"]
    ratios = {}
    for item in working:
        before = Counter(raw[item.url].text.lower().split())
        after = Counter(main_text(item.html).lower().split())
        total = sum(after.values())
        ratios[item.url] = sum((after - before).values()) / total if total >= 20 else 0.0
    worst = max(ratios, key=ratios.get)
    status = FAIL if ratios[worst] > fail else WARNING if ratios[worst] > warn else PASS
    return Finding(*args, status,
                   f"Compared raw and rendered HTML on {len(ratios)} page(s). At most {ratios[worst]:.0%} of the "
                   f"main text appears only after JavaScript runs ({worst}).",
                   "" if status == PASS else "Render the main content on the server. Many AI crawlers do not run "
                                             "JavaScript.",
                   urls=[u for u, r in ratios.items() if r > warn])


def _semantic(site: Site, config: dict) -> Finding:
    bad, missing = [], Counter()
    for page in site.pages:
        soup = page.soup
        lacks = [name for name, selector in (("main", "main, [role=main]"),
                                             ("article or section", "article, section"),
                                             ("header", "header, [role=banner]"),
                                             ("nav", "nav, [role=navigation]"),
                                             ("footer", "footer, [role=contentinfo]"))
                 if not soup.select_one(selector)]
        if "main" in lacks or len(lacks) >= 2:
            bad.append(page.url)
            missing.update(lacks)
    return ratio_finding("semantic_html", CAT, "Readability for AI", "Semantic HTML", bad, len(site.pages),
                         noun="lack a main landmark or several other landmarks", basis=ESTIMATED,
                         detail="Most often missing: " + ", ".join(n for n, _ in missing.most_common(3)) + "." if bad else "",
                         fail_ratio=config["scoring"]["fail_ratio"],
                         recommendation="Wrap the primary content in <main>, and use <article>, <nav>, <header> and <footer>.")


def _extractability(site: Site, config: dict) -> Finding:
    minimum = config["thresholds"]["min_text_to_html_ratio"]
    thin_words = config["thresholds"]["thin_content_words"]
    bad = []
    for page in site.content_pages:
        words = len(page.text.split())
        ratio = len(page.text) / max(1, len(page.response.text))
        headed = any(level in (2, 3) for level, _ in page.headings)
        # Two of three signals must be weak; one alone is common on healthy pages.
        if (words < thin_words) + (ratio < minimum) + (not headed) >= 2:
            bad.append(page.url)
    return ratio_finding("extractability", CAT, "Readability for AI", "Content extractability", bad,
                         len(site.content_pages), unit="content pages", basis=ESTIMATED,
                         noun="give a text extractor little to work with", fail_ratio=config["scoring"]["fail_ratio"],
                         detail="Pages are flagged when two apply: few words, a low share of text in the HTML, "
                                "no subheadings.",
                         recommendation="Put substantial text under descriptive subheadings, and answer the "
                                        "page's main question early.")


def _author(page: Page) -> bool:
    if page.meta("author") or page.soup.select_one('[rel~=author], [itemprop=author], .author, .byline, .entry-author'):
        return True
    return any(node.get("author") for node in page.json_ld[0])


def _has_date(page: Page) -> bool:
    if any(page.meta(name) for name in DATE_META) or page.soup.select_one("time[datetime]"):
        return True
    return any(node.get("datePublished") or node.get("dateModified") for node in page.json_ld[0])


def _articles(site: Site) -> tuple[list[Page], str]:
    return [p for p in site.indexable if p.is_article], "article pages"


def _authors(site: Site, config: dict) -> Finding:
    pages, unit = _articles(site)
    args = ("author_attribution", CAT, "Trust and citation", "Author attribution")
    if not pages:
        return not_tested(*args, "No crawled page identifies itself as an article through schema.org or og:type.",
                          "Mark articles with Article or BlogPosting structured data, including an author.")
    return ratio_finding(*args, [p.url for p in pages if not _author(p)], len(pages), unit=unit,
                         noun="name no author in visible or structured markup",
                         fail_ratio=config["scoring"]["fail_ratio"],
                         recommendation="Show a byline linked to an author page, and add author to the article's "
                                        "structured data.")


def _dates(site: Site, config: dict) -> Finding:
    pages, unit = _articles(site)
    args = ("content_dates", CAT, "Trust and citation", "Publication dates")
    if not pages:
        return not_tested(*args, "No crawled page identifies itself as an article through schema.org or og:type.")
    return ratio_finding(*args, [p.url for p in pages if not _has_date(p)], len(pages), unit=unit,
                         noun="have no machine-readable date", fail_ratio=config["scoring"]["fail_ratio"],
                         recommendation="Add datePublished and dateModified, or a <time datetime> element.")


def _entity(site: Site) -> Finding:
    args = ("entity_markup", CAT, "Trust and citation", "Entity identification")
    if not site.pages:
        return not_tested(*args, "No pages could be read.")
    entities = [n for p in site.pages for n in p.json_ld[0]
                if any(t in ("Person", "Organization", "LocalBusiness", "Corporation") for t in node_types(n))
                and n.get("name")]
    if not entities:
        return Finding(*args, FAIL, "No crawled page describes the owner as a schema.org Person or Organization.",
                       "Add Person or Organization structured data with name, url and sameAs links.")
    linked = [n for n in entities if n.get("sameAs")]
    if not linked:
        return Finding(*args, WARNING, "A Person or Organization is described, but without sameAs links to "
                                       "profiles elsewhere.",
                       "Add sameAs links to authoritative profiles such as LinkedIn, ORCID or Wikidata.")
    links = linked[0]["sameAs"]
    count = len(links) if isinstance(links, list) else 1
    return Finding(*args, PASS, f"A Person or Organization is described with {count} sameAs link(s).")


TRUST_PAGES = {
    "About": re.compile(r"\babout\b|who we are|our story|über uns|a propos|acerca", re.I),
    "Contact": re.compile(r"\bcontact|kontakt|contacto", re.I),
    "Privacy": re.compile(r"\bprivacy|datenschutz|privacidad|confidentialit", re.I),
}


def _trust_pages(site: Site) -> Finding:
    args = ("trust_pages", CAT, "Trust and citation", "About, contact and privacy pages")
    home = site.home
    if not home:
        return not_tested(*args, "The home page could not be read.")
    links = [(url, text) for url, text in home.links if site.is_internal(url)]
    found = {name: next((url for url, text in links if pattern.search(text) or pattern.search(url.split("?")[0])), "")
             for name, pattern in TRUST_PAGES.items()}
    missing = [name for name, url in found.items() if not url]
    present = ", ".join(f"{name} ({url})" for name, url in found.items() if url)
    evidence = (f"The home page links to: {present}." if present else "The home page links to none of them.")
    if missing:
        evidence += f" No link found for: {', '.join(missing)}."
    return Finding(*args, WARNING if missing else PASS, evidence + " Matched by link text and URL.",
                   f"Link your {', '.join(missing)} page(s) from every page, for example in the footer. They show "
                   "readers and AI systems who stands behind the site." if missing else "",
                   basis=ESTIMATED, affected_ratio=len(missing) / len(TRUST_PAGES) if missing else 1.0)


def _citation_readiness(site: Site, config: dict) -> Finding:
    """Share of content pages with fewer than three of five traits that make a page easy to cite."""
    pages = [p for p in site.content_pages if p.url != site.home_url]
    args = ("citation_readiness", CAT, "Trust and citation", "Citation readiness")
    if not pages:
        return not_tested(*args, "No content page other than the home page was crawled.")
    bad, traits = [], Counter()
    for page in pages:
        have = {
            "author": _author(page),
            "date": _has_date(page),
            "subheadings": sum(level in (2, 3) for level, _ in page.headings) >= 2,
            "outside sources": any(bare_host(u) != site.host for u, _ in _content_links(page)),
            "canonical URL": len(set(page.canonicals)) == 1,
        }
        traits.update(name for name, present in have.items() if not present)
        if sum(have.values()) < 3:
            bad.append(page.url)
    common = ", ".join(f"{n} ({c})" for n, c in traits.most_common(3))
    return ratio_finding(*args, bad, len(pages), unit="content pages", basis=ESTIMATED,
                         noun="show fewer than three of five citation traits", fail_ratio=config["scoring"]["fail_ratio"],
                         detail=f"Traits: author, date, subheadings, links to outside sources, canonical URL. "
                                f"Most often missing: {common}.",
                         recommendation="Add the missing traits, starting with the most common gap.")


def _content_links(page: Page) -> list[tuple[str, str]]:
    region = page.soup.select_one("main, [role=main], article") or page.soup
    return [(url, "") for tag in region.find_all("a", href=True) if (url := normalize(tag["href"], page.url))]
