"""The newer checks, on small hand-built sites."""

import pytest

from auditors import performance, technical_geo, technical_seo
from auditors.crawler import Page, Site, Sitemap
from core.models import FAIL, NOT_TESTED, PASS, WARNING
from core.net import Response


def page(url, html, **headers):
    return Page(Response(url, final_url=url, status=200, body=html.encode(),
                         headers={"content-type": "text/html", **headers}))


def site_with(*pages, **fields):
    return Site("https://a.test/", home_url="https://a.test/", responses=list(pages), **fields)


def result(findings, id):
    return next(f for f in findings if f.id == id)


@pytest.mark.parametrize("status, chain, expected", [(404, [], PASS), (410, [], PASS), (200, [], FAIL),
                                                     (200, [("https://a.test/x", 302)], FAIL), (403, [], WARNING),
                                                     (0, [], NOT_TESTED)])
def test_missing_pages(status, chain, expected):
    site = site_with(missing_page=Response("https://a.test/x", final_url="https://a.test/", status=status, chain=chain))
    assert technical_seo._missing_pages(site).status == expected


@pytest.mark.parametrize("dates, expected", [
    (["2026-01-31", "2025-12-01T10:00:00+00:00"], PASS), (["2026", "2026-01"], PASS),
    (["2026-01-31", ""], WARNING), (["31/01/2026", "2026-01-31"], WARNING), (["2999-01-01", "2026-01-31"], WARNING)])
def test_sitemap_dates(dates, expected):
    urls = [f"https://a.test/{i}" for i in range(len(dates))]
    site = site_with(sitemaps=[Sitemap("https://a.test/s.xml", 200, "urlset", urls, dates)])
    assert technical_seo._sitemap_dates(site).status == expected


def test_valid_hreflang_pair_passes_and_missing_return_link_does_not():
    en = '<link rel="alternate" hreflang="en" href="https://a.test/en"><link rel="alternate" hreflang="de-DE" href="https://a.test/de">'
    de_good = page("https://a.test/de", f"<html><head>{en}</head></html>")
    de_bad = page("https://a.test/de", '<html><head><link rel="alternate" hreflang="de" href="https://a.test/de"></head></html>')
    english = page("https://a.test/en", f"<html><head>{en}</head></html>")
    assert technical_seo._hreflang(site_with(english, de_good), 0.25).status == PASS
    finding = technical_seo._hreflang(site_with(english, de_bad), 0.25)
    assert finding.status == FAIL and "no return link" in finding.evidence
    assert technical_seo._hreflang(site_with(page("https://a.test/", "<html></html>")), 0.25).status == NOT_TESTED


def test_markdown_by_negotiation():
    markdown = Response("https://a.test/", status=200, body=b"# Home", headers={"content-type": "text/markdown",
                                                                               "vary": "Accept"})
    site = site_with(markdown={"negotiation": markdown, "index.md": Response("https://a.test/index.md", status=404)})
    finding = technical_geo._markdown(site)
    assert finding.status == PASS and "Accept: text/markdown" in finding.evidence and "Vary" not in finding.evidence
    html = Response("https://a.test/", status=200, body=b"<html>", headers={"content-type": "text/html"})
    assert technical_geo._markdown(site_with(markdown={"negotiation": html})).status == WARNING


def test_trust_pages_found_by_text_or_address():
    home = page("https://a.test/", '<a href="/about-me">Who am I</a> <a href="/kontakt">Write</a> '
                                   '<a href="/legal">Privacy policy</a>')
    finding = technical_geo._trust_pages(site_with(home))
    assert finding.status == PASS and finding.basis == "estimated"


def test_minified_detection():
    minified = "function a(b){return b}" * 200
    readable = "/* note */\nfunction a(b) {\n    return b;\n}\n" * 100
    assert performance.removable_share(minified) < 0.05 < 0.1 < performance.removable_share(readable)
    files = {"https://a.test/m.js": Response("https://a.test/m.js", status=200, body=minified.encode(),
                                             headers={"content-type": "text/javascript"})}
    assert performance._minified(site_with(asset_checks=files)).status == PASS
    assert performance._minified(site_with()).status == NOT_TESTED


def test_nofollow_ignores_login_links_and_self_links():
    html = '<a rel="nofollow" href="/wp-login.php">Log in</a> <a rel="nofollow" href="/?replytocom=5">Reply</a>'
    assert technical_seo._nofollow(site_with(page("https://a.test/", html)), 0.25).status == PASS
