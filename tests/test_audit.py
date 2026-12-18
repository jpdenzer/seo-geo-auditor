"""Integration tests: the whole pipeline against the fake website."""

import httpx
import pytest

from auditors.crawler import normalize, parse_sitemap
from core.models import FAIL, NOT_TESTED, PASS, WARNING
from core.net import Response
from core.pipeline import AuditError, Options, run_audit


@pytest.fixture
def audit(config, web, storage):
    return run_audit("acme.test", config, Options(render=False), storage, transport=httpx.MockTransport(web))


def by_id(audit):
    return {f["id"]: f for f in audit["findings"]}


@pytest.mark.parametrize("check, status", [
    ("https", PASS), ("robots_txt", PASS), ("sitemap_present", PASS), ("sitemap_valid", PASS),
    ("sitemap_urls_ok", FAIL), ("http_errors", FAIL), ("broken_internal_links", FAIL),
    ("broken_external_links", WARNING), ("redirects", WARNING), ("canonical", FAIL), ("indexability", PASS),
    ("structured_data_identity", FAIL), ("title_present", PASS), ("title_unique", FAIL), ("description_present", FAIL),
    ("heading_order", WARNING), ("sitemap_dates", WARNING), ("missing_pages", PASS), ("broken_images", FAIL),
    ("nofollow_internal", WARNING), ("hreflang", FAIL), ("markdown_versions", WARNING), ("trust_pages", WARNING),
    ("minified_assets", WARNING), ("image_alt", FAIL), ("html_lang", WARNING),
    ("ai_search_crawlers", FAIL), ("ai_training_crawlers", WARNING), ("ai_user_fetchers", PASS), ("llms_txt", WARNING),
    ("author_attribution", PASS), ("content_dates", PASS), ("entity_markup", PASS), ("raw_vs_rendered", NOT_TESTED),
    ("psi_performance", NOT_TESTED), ("google_positions", NOT_TESTED), ("ai_mentions", NOT_TESTED)])
def test_known_defects(audit, check, status):
    finding = by_id(audit)[check]
    assert finding["status"] == status, finding["evidence"]


def test_every_finding_has_evidence_and_failures_have_advice(audit):
    for f in audit["findings"]:
        assert f["evidence"] and f["basis"] in ("measured", "estimated")
        assert f["recommendation"] or f["status"] in (PASS, NOT_TESTED), f["id"]


def test_robots_txt_is_respected(audit, web):
    assert not any("/private/" in url for url in web.requests)
    assert audit["crawl"]["blocked_by_robots"] == 1


def test_email_in_structured_data_is_masked(audit):
    evidence = by_id(audit)["structured_data_identity"]["evidence"]
    assert "j***@acme.test" in evidence and "jane.doe" not in evidence


def test_refused_links_are_not_called_broken(audit):
    finding = by_id(audit)["broken_external_links"]
    assert finding["urls"] == ["https://gone.test/"] and "1 more could not be verified" in finding["evidence"]


def test_untested_categories_have_no_score(audit):
    categories = audit["scores"]["categories"]
    assert categories["search_visibility"]["score"] is None and categories["ai_visibility"]["score"] is None
    assert audit["search"]["results"] == [] and audit["ai"]["answers"] == []


def test_suggestions(audit):
    assert audit["brand"] == "Acme Garden"
    assert audit["search"]["keywords"][0] == "acme garden" and len(audit["search"]["keywords"]) > 1
    assert any("Acme Garden" in q for q in audit["ai"]["questions"])


def test_audit_is_saved_and_second_run_uses_the_cache(audit, config, web, storage):
    assert storage.load_audit(audit["id"])["scores"] == audit["scores"]
    before = len(web.requests)
    again = run_audit("acme.test", config, Options(render=False), storage, transport=httpx.MockTransport(web))
    assert again["crawl"]["from_cache"] > 0 and len(web.requests) - before < before / 2
    assert len(storage.list_audits("acme.test")) == 2


def test_page_limit(config, web):
    result = run_audit("acme.test", config, Options(max_pages=2, render=False), transport=httpx.MockTransport(web))
    assert result["crawl"]["urls_requested"] == 2 and result["crawl"]["urls_not_visited"] > 0


def test_unreachable_site_is_an_error(config):
    def down(request):
        raise httpx.ConnectError("Could not resolve nowhere.test")

    with pytest.raises(AuditError):
        run_audit("nowhere.test", config, Options(render=False), transport=httpx.MockTransport(down))


def test_unavailable_robots_txt_is_explained(config):
    with pytest.raises(AuditError, match="robots.txt on down.test is unavailable"):
        run_audit("down.test", config, Options(render=False),
                  transport=httpx.MockTransport(lambda request: httpx.Response(503)))


@pytest.mark.browser
def test_rendering_finds_script_content_and_stays_isolated(config, web):
    result = run_audit("acme.test", config, Options(), transport=httpx.MockTransport(web))
    finding = by_id(result)["raw_vs_rendered"]
    if finding["status"] == NOT_TESTED:
        pytest.skip(finding["evidence"])
    config["crawler"]["max_rendered_pages"] = 10
    result = run_audit("acme.test", config, Options(), transport=httpx.MockTransport(web))
    finding = by_id(result)["raw_vs_rendered"]
    assert finding["status"] == FAIL and finding["urls"] == ["https://acme.test/js"]
    assert by_id(result)["page_weight"]["status"] == PASS
    assert not any("169.254" in url for url in web.requests)


def test_normalize():
    assert normalize("/a?utm_source=x&b=1#top", "https://Example.com:443/z") == "https://example.com/a?b=1"
    assert normalize("mailto:a@b.c") == normalize("javascript:alert(1)") == ""


def test_sitemap_entities_are_not_expanded():
    body = (b'<!DOCTYPE urlset [<!ENTITY x SYSTEM "file:///etc/passwd">]>'
            b"<urlset><url><loc>https://a.test/&x;</loc></url></urlset>")
    _, urls, _, _ = parse_sitemap(Response("https://a.test/sitemap.xml", status=200, body=body))
    assert not any("root:" in url for url in urls)
    assert parse_sitemap(Response("u", status=200, body=b"<html>"))[3]
