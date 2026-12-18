"""Technical SEO checks: HTTPS, robots.txt, sitemaps, links, canonicals, indexability, schema."""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timedelta, timezone

from auditors.crawler import Site, bare_host, node_types, normalize
from core.models import FAIL, NOT_TESTED, PASS, WARNING, Finding, not_tested, ratio_finding

CAT = "technical_seo"
# W3C Datetime, the format the sitemap protocol requires for lastmod.
W3C_DATE = re.compile(r"^\d{4}(-\d{2}(-\d{2}(T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:\d{2}))?)?)?$")
# BCP 47 as used by hreflang: language, optional script, optional region; or x-default.
HREFLANG = re.compile(r"^(x-default|[a-z]{2,3}(-[a-z]{4})?(-([a-z]{2}|\d{3}))?)$", re.I)
NOT_FOR_SEARCH = re.compile(r"/(wp-login|wp-admin|login|log-in|signin|sign-in|register|cart|checkout|account|feed)\b", re.I)
EMAIL = re.compile(r"^([^@\s])[^@\s]*@([^@\s]+\.[^@\s]+)$")
# Statuses that sites commonly send to automated clients even though the page works.
UNVERIFIABLE = {401, 403, 405, 406, 429, 451, 503, 999}


def audit(site: Site, config: dict) -> list[Finding]:
    fail_ratio = config["scoring"]["fail_ratio"]
    return [f for f in (
        _https(site), _mixed_content(site, fail_ratio), _robots(site), *_sitemaps(site),
        _sitemap_dates(site), _http_errors(site, fail_ratio), _missing_pages(site), *_links(site, fail_ratio),
        _broken_images(site), _redirects(site, fail_ratio), _nofollow(site, fail_ratio),
        _canonical(site, fail_ratio), _indexability(site), _hreflang(site, fail_ratio),
        *_structured_data(site, fail_ratio), _viewport(site, fail_ratio)) if f]


def _https(site: Site) -> Finding:
    args = ("https", CAT, "Security", "HTTPS")
    if not site.home_url.startswith("https://"):
        return Finding(*args, FAIL, f"The site was served from {site.home_url} without HTTPS.",
                       "Install a TLS certificate and redirect all HTTP traffic to HTTPS.")
    probe = site.http_probe
    if probe is None or not probe.status:
        reason = probe.error if probe else "not requested"
        return Finding(*args, PASS, f"The home page loads over HTTPS with a certificate that validates. "
                                    f"The plain HTTP address gave no response ({reason}).")
    if probe.final_url.startswith("https://"):
        return Finding(*args, PASS, f"The home page loads over HTTPS with a certificate that validates, and "
                                    f"{probe.url} redirects to {probe.final_url}.")
    return Finding(*args, WARNING, f"HTTPS works, but {probe.url} answers with status {probe.status} "
                                   "instead of redirecting to HTTPS.",
                   "Redirect every HTTP URL to its HTTPS version with a 301.")


def _mixed_content(site: Site, fail_ratio: float) -> Finding:
    bad, example = [], ""
    pages = [p for p in site.pages if p.url.startswith("https://")]
    for page in pages:
        tags = page.soup.select("script[src], img[src], iframe[src], source[src], link[rel~=stylesheet][href]")
        insecure = [t.get("src") or t.get("href") for t in tags
                    if (t.get("src") or t.get("href")).strip().lower().startswith("http://")]
        if insecure:
            bad.append(page.url)
            example = example or f"Example: {insecure[0][:150]}"
    return ratio_finding("mixed_content", CAT, "Security", "Mixed content", bad, len(pages),
                         noun="load resources over insecure HTTP", detail=example, fail_ratio=fail_ratio,
                         recommendation="Change these resource URLs to https://.")


def _robots(site: Site) -> Finding:
    args = ("robots_txt", CAT, "Crawling", "robots.txt")
    response = site.robots_response
    if response is None or not response.status:
        return not_tested(*args, f"robots.txt could not be requested: {response.error if response else 'no attempt'}.")
    if response.status >= 500:
        return Finding(*args, FAIL, f"{response.url} returned status {response.status}. Search engines may stop "
                                    "crawling the site while this lasts.", "Fix the server error on robots.txt.")
    if not response.ok:
        return Finding(*args, WARNING, f"{response.url} returned status {response.status}. Crawlers treat this as "
                                       "permission to crawl everything.",
                       "Publish a robots.txt that names your XML sitemap.")
    if response.is_html:
        return Finding(*args, WARNING, f"{response.url} returned an HTML page instead of plain text rules.",
                       "Serve a plain text robots.txt.")
    _, rules = site.robots.load(site.home_url)
    if not rules.can_fetch(site.home_url, "Googlebot"):
        return Finding(*args, FAIL, "robots.txt blocks Googlebot from the home page.",
                       "Remove the rule that disallows the home page.")
    sitemaps = list(rules.sitemaps)
    if not sitemaps:
        return Finding(*args, WARNING, "robots.txt is valid and allows Googlebot, but does not name a sitemap.",
                       "Add a Sitemap: line with the full URL of your XML sitemap.")
    return Finding(*args, PASS, f"robots.txt allows Googlebot on the home page and names {len(sitemaps)} "
                                f"sitemap(s): {', '.join(sitemaps[:3])}.")


def _sitemaps(site: Site) -> list[Finding]:
    present = ("sitemap_present", CAT, "Crawling", "XML sitemap")
    if not site.sitemaps:
        return [Finding(*present, FAIL, "No sitemap is named in robots.txt, and /sitemap.xml and "
                                        "/sitemap_index.xml did not return one.",
                        "Publish an XML sitemap and name it in robots.txt.")]
    total = len(site.sitemap_urls)
    findings = [Finding(*present, PASS if total else FAIL,
                        f"Found {len(site.sitemaps)} sitemap file(s) listing {total} URLs.",
                        "" if total else "Make sure the sitemap lists your pages.")]
    problems = [f"{s.url}: {s.error}" for s in site.sitemaps if s.error]
    foreign = [u for u in site.sitemap_urls if not site.is_internal(u)]
    invalid = [u for u in site.sitemap_urls if not normalize(u)]
    if foreign:
        problems.append(f"{len(foreign)} URLs belong to another host, for example {foreign[0]}")
    if invalid:
        problems.append(f"{len(invalid)} entries are not absolute web URLs")
    valid = ("sitemap_valid", CAT, "Crawling", "Sitemap validity")
    if problems:
        broken = sum(1 for s in site.sitemaps if s.error)
        findings.append(Finding(*valid, FAIL if broken == len(site.sitemaps) else WARNING,
                                "; ".join(problems[:4]) + ".", "Regenerate the sitemap and fix these entries."))
    else:
        findings.append(Finding(*valid, PASS, "Every sitemap file is well-formed, and all entries are absolute "
                                              "URLs on this host."))

    listed = {normalize(u) for u in site.sitemap_urls}
    checked = [p for p in site.responses if p.response.url in listed and p.response.status]
    bad, reasons = [], Counter()
    for page in checked:
        reason = ("redirects" if page.response.chain else "errors" if not page.response.ok
                  else "noindex" if page.response.is_html and page.noindex else "")
        if reason:
            bad.append(page.response.url)
            reasons[reason] += 1
    findings.append(ratio_finding(
        "sitemap_urls_ok", CAT, "Crawling", "Sitemap URLs are indexable", bad, len(checked),
        unit="crawled sitemap URLs", noun="redirect, return an error or are marked noindex", fail_ratio=0.25,
        detail="(" + ", ".join(f"{n} {r}" for r, n in reasons.items()) + ")" if reasons else "",
        recommendation="List only final, indexable URLs that return status 200."))
    return findings


def _sitemap_dates(site: Site) -> Finding:
    args = ("sitemap_dates", CAT, "Crawling", "Sitemap dates")
    entries = [(u, d) for s in site.sitemaps for u, d in zip(s.urls, s.lastmods)]
    if not entries:
        return not_tested(*args, "No sitemap with page entries was found.")
    tomorrow = datetime.now(timezone.utc) + timedelta(days=1)
    missing = [u for u, d in entries if not d]
    malformed = [u for u, d in entries if d and not W3C_DATE.match(d)]
    future = []
    for url, value in entries:
        if value and W3C_DATE.match(value):
            if _parse_w3c(value) > tomorrow:
                future.append(url)
    dated = len(entries) - len(missing)
    evidence = f"{dated} of {len(entries)} sitemap entries ({dated / len(entries):.0%}) have a last-modified date."
    problems = []
    if malformed:
        example = next(d for u, d in entries if u == malformed[0])
        problems.append(f"{len(malformed)} are not in W3C date format, for example “{example[:40]}”")
    if future:
        problems.append(f"{len(future)} lie in the future")
    if problems:
        evidence += " " + "; ".join(problems) + "."
    bad = malformed + future
    if bad or dated < len(entries) * 0.9:
        return Finding(*args, WARNING, evidence,
                       "Give every sitemap entry an accurate lastmod in W3C format, such as 2026-01-31. Search engines "
                       "ignore dates they find unreliable.", urls=bad or missing,
                       affected_ratio=len(bad or missing) / len(entries))
    return Finding(*args, PASS, evidence)


def _parse_w3c(value: str) -> datetime:
    """Read a W3C Datetime of any precision; partial dates count from their first day."""
    if "T" in value:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    year, month, day = (value.split("-") + ["01", "01"])[:3]
    return datetime(int(year), int(month), int(day), tzinfo=timezone.utc)


def _missing_pages(site: Site) -> Finding:
    args = ("missing_pages", CAT, "Crawling", "Missing pages return 404")
    probe = site.missing_page
    if probe is None or not probe.status:
        return not_tested(*args, f"The test URL could not be requested: {probe.error if probe else 'no attempt'}.")
    where = f"{probe.url} (made up for this test)"
    if probe.status in (404, 410):
        return Finding(*args, PASS, f"{where} returned status {probe.status}.")
    if probe.ok:
        landed = f" after redirecting to {probe.final_url}" if probe.chain else ""
        return Finding(*args, FAIL, f"{where} returned status 200{landed}. Search engines call this a soft 404 and "
                                    "may index error pages or waste crawl time on them.",
                       "Return status 404 for pages that do not exist, while still showing a helpful error page.")
    return Finding(*args, WARNING, f"{where} returned status {probe.status} instead of 404.",
                   "Return status 404, or 410 for pages removed on purpose.")


def _http_errors(site: Site, fail_ratio: float) -> Finding:
    bad = [p.response.url for p in site.responses if p.response.status >= 400 or not p.response.status]
    codes = Counter(str(p.response.status or "no response") for p in site.responses
                    if p.response.status >= 400 or not p.response.status)
    return ratio_finding("http_errors", CAT, "Crawling", "Page status codes", bad, len(site.responses),
                         unit="crawled URLs", noun="returned an error", fail_ratio=min(fail_ratio, 0.1),
                         detail="Statuses: " + ", ".join(f"{c} ×{n}" for c, n in codes.items()) + "." if bad else "",
                         recommendation="Restore these pages, or redirect them and update the links.")


def _links(site: Site, fail_ratio: float) -> list[Finding]:
    findings = []
    for kind, title in (("internal", "Broken internal links"), ("external", "Broken external links")):
        checks = {u: r for u, r in site.link_checks.items() if site.is_internal(u) == (kind == "internal")}
        verified = {u: r for u, r in checks.items() if r.status and r.status not in UNVERIFIABLE}
        # Without a response, only a host name that no longer exists proves that the link is dead.
        dead = {u for u, r in checks.items() if not r.status and "Could not resolve" in r.error}
        bad = sorted([u for u, r in verified.items() if r.status >= 400] + list(dead))
        unclear = len(checks) - len(verified) - len(dead)
        details = []
        if bad:
            url = bad[0]
            source = sorted(site.link_sources.get(url, {"unknown page"}))[0]
            status = checks[url].status or "no connection"
            details.append(f"Example: {url} ({status}), linked from {source}.")
        finding = ratio_finding(
            f"broken_{kind}_links", CAT, "Links", title, bad, len(verified) + len(dead),
            unit=f"{kind} link targets", noun="are broken", fail_ratio=0.05 if kind == "internal" else fail_ratio,
            detail=" ".join(details), recommendation="Update or remove these links.",
            max_status=FAIL if kind == "internal" else WARNING)
        if unclear:
            finding.evidence += (f" {unclear} more could not be verified because the server refused automated "
                                 "requests, timed out, or robots.txt disallows them.")
        findings.append(finding)
    return findings


def _broken_images(site: Site) -> Finding:
    args = ("broken_images", CAT, "Links", "Broken images")
    checks = site.image_checks
    verified = {u: r for u, r in checks.items() if r.status and r.status not in UNVERIFIABLE}
    dead = {u for u, r in checks.items() if not r.status and "Could not resolve" in r.error}
    bad = sorted([u for u, r in verified.items() if r.status >= 400] + list(dead))
    detail = ""
    if bad:
        detail = (f"Example: {bad[0]} ({checks[bad[0]].status or 'host not found'}) on "
                  f"{sorted(site.image_sources[bad[0]])[0]}.")
    finding = ratio_finding(*args, bad, len(verified) + len(dead), unit="images", noun="are broken",
                            fail_ratio=0.05, detail=detail, recommendation="Replace or remove these images.")
    unclear = len(checks) - len(verified) - len(dead)
    notes = []
    if unclear:
        notes.append(f"{unclear} could not be verified")
    if site.unchecked_images:
        notes.append(f"{site.unchecked_images} were not checked because of the image limit")
    if notes and finding.status != NOT_TESTED:
        finding.evidence += " " + "; ".join(notes).capitalize() + "."
    return finding


def _nofollow(site: Site, fail_ratio: float) -> Finding:
    bad, example = [], ""
    for page in site.pages:
        targets = [u for u in page.nofollow_links if site.is_internal(u) and u != page.url
                   and not NOT_FOR_SEARCH.search(u)]
        if targets:
            bad.append(page.url)
            example = example or f"Example: {page.url} links to {targets[0]} with nofollow."
    return ratio_finding("nofollow_internal", CAT, "Links", "Nofollow on internal links", bad, len(site.pages),
                         noun="mark links to the site's own pages as nofollow", detail=example,
                         fail_ratio=fail_ratio, max_status=WARNING,
                         recommendation="Remove rel=nofollow from links to your own pages. It stops search engines "
                                        "from following them. Login, cart and feed links are left out of this check.")


def _hreflang(site: Site, fail_ratio: float) -> Finding:
    args = ("hreflang", CAT, "Indexing", "Language versions (hreflang)")
    pages = [p for p in site.indexable if p.hreflangs]
    if not pages:
        return not_tested(*args, "No page uses hreflang annotations, so there is nothing to check. That is normal for "
                                 "a site in one language.",
                          "Add hreflang only if you publish the same content in several languages or regions.")
    by_url = {p.url: p for p in site.indexable}
    status = {p.response.url: p.response for p in site.responses}
    bad, reasons = [], Counter()
    for page in pages:
        problems = set()
        codes: dict[str, set[str]] = {}
        for code, url, written in page.hreflangs:
            if not HREFLANG.match(code):
                problems.add(f"invalid code “{code[:20]}”")
            if not url or not written.lower().startswith(("http://", "https://")):
                problems.add("relative or invalid URL")
            codes.setdefault(code.lower(), set()).add(url)
            known = status.get(url)
            if known and (known.chain or not known.ok):
                problems.add("pointing to a redirect or error")
            target = by_url.get(url)
            if target and url != page.url and target.hreflangs and \
                    page.url not in {u for _, u, _ in target.hreflangs}:
                problems.add("no return link")
        if page.url not in {url for _, url, _ in page.hreflangs}:
            problems.add("no link to itself")
        if any(len(urls) > 1 for urls in codes.values()):
            problems.add("one code for several URLs")
        if problems:
            bad.append(page.url)
            reasons.update(problems)
    return ratio_finding(*args, bad, len(pages), unit="pages with hreflang", noun="have an hreflang problem",
                         fail_ratio=fail_ratio,
                         detail="Problems: " + ", ".join(f"{r} ({n})" for r, n in reasons.most_common(4)) + "." if bad else "",
                         recommendation="Use valid language codes such as en or en-GB, absolute URLs, a link to the "
                                        "page itself, and matching return links on every language version.")


def _redirects(site: Site, fail_ratio: float) -> Finding:
    internal = {u: r for u, r in site.link_checks.items() if site.is_internal(u) and r.status}
    bad = sorted(u for u, r in internal.items() if r.chain)
    chains = [u for u in bad if len(internal[u].chain) > 1]
    detail = ""
    if bad:
        hop = internal[bad[0]]
        detail = f"Example: {bad[0]} goes to {hop.final_url} ({hop.chain[0][1]})."
        if chains:
            detail += f" {len(chains)} of them pass through more than one redirect."
    return ratio_finding("redirects", CAT, "Links", "Internal links to redirects", bad, len(internal),
                         unit="internal link targets", noun="redirect to another URL", fail_ratio=fail_ratio,
                         detail=detail, recommendation="Link straight to the final URL.",
                         max_status=FAIL if chains else WARNING)


def _canonical(site: Site, fail_ratio: float) -> Finding:
    status = {p.response.url: p.response for p in site.responses}
    bad, reasons = [], Counter()
    for page in site.indexable:
        targets = set(page.canonicals)
        if not targets:
            reason = "missing"
        elif len(targets) > 1:
            reason = "conflicting"
        else:
            target = targets.pop()
            known = status.get(target)
            if not target:
                reason = "invalid"
            elif bare_host(target) != site.host:
                reason = "pointing to another site"
            elif known and (known.chain or not known.ok):
                reason = "pointing to a redirect or error"
            else:
                continue
        bad.append(page.url)
        reasons[reason] += 1
    return ratio_finding("canonical", CAT, "Indexing", "Canonical tags", bad, len(site.indexable),
                         unit="indexable pages", noun="have a canonical problem", fail_ratio=fail_ratio,
                         detail="Problems: " + ", ".join(f"{n} {r}" for r, n in reasons.items()) + "." if bad else "",
                         recommendation="Give each page one canonical tag that points to its preferred, live URL.")


def _indexability(site: Site) -> Finding:
    args = ("indexability", CAT, "Indexing", "Indexability")
    if not site.pages:
        return not_tested(*args, "No pages could be read.")
    blocked = [p.url for p in site.pages if p.noindex]
    if site.home and site.home.noindex:
        return Finding(*args, FAIL, f"The home page is marked noindex "
                                    f"({', '.join(sorted(site.home.robots_directives))}).",
                       "Remove noindex from the home page.", urls=blocked)
    linked_note = (f" {len(blocked)} are marked noindex; confirm that each is intentional." if blocked else "")
    share = len(blocked) / len(site.pages)
    return Finding(*args, WARNING if share > 0.25 else PASS,
                   f"{len(site.pages) - len(blocked)} of {len(site.pages)} crawled pages can be indexed.{linked_note}",
                   "Review the listed pages and remove noindex where it is not wanted." if share > 0.25 else "",
                   urls=blocked, affected_ratio=share if share > 0.25 else 1.0)


def _structured_data(site: Site, fail_ratio: float) -> list[Finding]:
    args = ("structured_data_valid", CAT, "Structured data", "Structured data")
    pages = site.pages
    if not pages:
        return [not_tested(*args, "No pages could be read.")]
    broken = [p.url for p in pages if p.json_ld[1]]
    types = Counter(t for p in pages for t in p.schema_types)
    microdata = sum(1 for p in pages if p.soup.find(attrs={"itemtype": True}))
    covered = sum(1 for p in pages if p.schema_types)
    if broken:
        message = next(p.json_ld[1][0] for p in pages if p.json_ld[1])
        finding = ratio_finding(*args, broken, len(pages), noun="contain JSON-LD that does not parse",
                                detail=f"First error: {message}.", fail_ratio=fail_ratio,
                                recommendation="Correct the JSON syntax and test it with the Schema Markup Validator.")
    elif not covered and not microdata:
        finding = Finding(*args, FAIL, f"None of the {len(pages)} crawled pages has JSON-LD or microdata.",
                          "Add JSON-LD that describes the site, its owner and its main content.")
    else:
        listing = ", ".join(f"{t} ×{n}" for t, n in types.most_common(8)) or "microdata only"
        finding = Finding(*args, PASS if max(covered, microdata) >= len(pages) * 0.5 else WARNING,
                          f"{covered} of {len(pages)} pages have JSON-LD that parses, and {microdata} use microdata. "
                          f"Types: {listing}.",
                          "" if covered >= len(pages) * 0.5 else "Extend structured data to the remaining pages.")
    findings = [finding]

    named = [(p.url, n) for p in pages for n in p.json_ld[0]
             if {"Person", "Organization"} & set(node_types(n)) and isinstance(n.get("name"), str)]
    if named:
        bad = sorted({url for url, node in named if EMAIL.match(node["name"].strip())})
        detail = ""
        if bad:
            name = next(n["name"].strip() for _, n in named if EMAIL.match(n["name"].strip()))
            masked = EMAIL.sub(r"\1***@\2", name)
            detail = f"Example name: {masked}."
        findings.append(ratio_finding(
            "structured_data_identity", CAT, "Structured data", "Person and organization names", bad,
            len({url for url, _ in named}), noun="give an email address as the name of a person or organization",
            detail=detail, fail_ratio=fail_ratio,
            recommendation="Set a public display name. Search and AI systems read this field as the name, "
                           "and it exposes the address to scrapers."))
    return findings


def _viewport(site: Site, fail_ratio: float) -> Finding:
    bad = [p.url for p in site.pages if "width" not in p.meta("viewport")]
    return ratio_finding("viewport", CAT, "Mobile", "Mobile viewport", bad, len(site.pages),
                         noun="have no mobile viewport tag", fail_ratio=fail_ratio,
                         recommendation='Add <meta name="viewport" content="width=device-width, initial-scale=1">.')
