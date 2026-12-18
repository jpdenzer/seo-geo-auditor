"""Search, AI and PageSpeed adapters, using recorded response shapes."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
import pytest

from auditors import ai_visibility, search_visibility
from auditors.crawler import Site
from auditors.performance import parse_pagespeed
from core.models import FAIL, NOT_TESTED, PASS, WARNING


@pytest.fixture
def site():
    return Site("https://acme.test/", home_url="https://acme.test/")


def serp(*links):
    return {"organic_results": [{"position": i + 1, "link": link, "title": "t"} for i, link in enumerate(links)]}


def test_google_positions_continue_across_pages(site, config, monkeypatch):
    monkeypatch.setenv("SERPAPI_API_KEY", "serp-secret")
    first = serp(*[f"https://rival{i}.test/" for i in range(10)])
    second = serp("https://www.acme.test/post", "https://rival1.test/x")

    def get(url, params, timeout):
        assert params["q"] == "garden tools"
        return httpx.Response(200, json=second if params["start"] else first)

    monkeypatch.setattr(search_visibility.httpx, "get", get)
    findings, data, raw = search_visibility.audit(site, config, ["garden tools"], True)
    assert data["results"][0]["position"] == 11
    assert findings[0].status == WARNING and findings[0].score == 35
    assert data["competitors"][0]["keywords"] == 1 and len(raw) == 2 and raw[0]["requested_at"]


def test_absent_site_fails_and_failed_search_is_not_tested(site, config, monkeypatch):
    monkeypatch.setenv("SERPAPI_API_KEY", "serp-secret")
    monkeypatch.setattr(search_visibility.httpx, "get", lambda *a, **k: httpx.Response(200, json=serp("https://r.test/")))
    findings, *_ = search_visibility.audit(site, config, ["x"], True)
    assert findings[0].status == FAIL and "not among" in findings[0].evidence

    def broken(*args, **kwargs):
        raise httpx.ConnectError("https://serpapi.com/?api_key=serp-secret failed")

    monkeypatch.setattr(search_visibility.httpx, "get", broken)
    findings, data, _ = search_visibility.audit(site, config, ["x"], True)
    assert findings[0].status == NOT_TESTED and "serp-secret" not in findings[0].evidence
    assert data["competitors"] == []


def test_no_key_means_not_tested(site, config):
    findings, data, raw = search_visibility.audit(site, config, ["x"], True)
    assert findings[0].status == NOT_TESTED and not raw and not data["results"]


def test_mentions_match_whole_names():
    assert ai_visibility.mentions("Try **Acme Garden** first", "acme garden")
    assert not ai_visibility.mentions("Acmeville", "Acme")


def test_ai_rates_ignore_branded_questions_and_failures(site, config, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "openai-secret")
    answers = {
        "Best spades?": {"text": "1. **Rival Tools** - good\n2. Acme Garden", "model": "m-1",
                         "sources": ["https://acme.test/post", "https://rival.test/"], "raw": {"id": 1}},
        "Best rakes?": {"text": "Rival Tools", "model": "m-1", "sources": ["https://rival.test/"], "raw": {"id": 2}},
        "What is Acme Garden?": {"text": "Acme Garden is a shop", "model": "m-1", "sources": [], "raw": {"id": 3}}}

    def ask(question, options, model, key):
        if question not in answers:
            raise RuntimeError("rejected openai-secret")
        return dict(answers[question])

    monkeypatch.setitem(ai_visibility.ASK, "openai", ask)
    findings, data, raw = ai_visibility.audit(site, config, "Acme Garden", [*answers, "Fails?"], ["openai"], ["Rival Tools"])
    mention, citation = findings
    assert mention.score == 50 and mention.status == PASS and "1 of 2" in mention.evidence
    assert citation.score == 50 and "m-1" in citation.evidence
    assert data["competitor_mentions"] == [("Rival Tools", 2)] and dict(data["named"])["Rival Tools"] == 1
    assert len(raw) == 3 and raw[0]["source_urls"] and raw[0]["model"] == "m-1" and raw[0]["requested_at"]
    assert "openai-secret" not in data["errors"][0]["error"]


def test_all_failures_mean_not_tested(site, config, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "openai-secret")

    def fail(*args):
        raise RuntimeError("no")

    monkeypatch.setitem(ai_visibility.ASK, "openai", fail)
    findings, *_ = ai_visibility.audit(site, config, "Acme", ["Q?"], ["openai"], [])
    assert {f.status for f in findings} == {NOT_TESTED}


def test_openai_and_perplexity_parsers():
    answer = ai_visibility.parse_openai({"model": "gpt-x", "output": [
        {"type": "web_search_call"}, {"type": "message", "content": [
            {"type": "output_text", "text": "Hi", "annotations": [{"type": "url_citation", "url": "https://a.test"}]}]}]})
    assert (answer["text"], answer["model"], answer["sources"]) == ("Hi", "gpt-x", ["https://a.test"])
    answer = ai_visibility.parse_perplexity({"model": "sonar-pro", "citations": ["https://b.test"],
                                             "choices": [{"message": {"content": "Yo"}}]})
    assert (answer["text"], answer["sources"]) == ("Yo", ["https://b.test"])


def test_anthropic_adapter_with_the_real_sdk(config, monkeypatch):
    """Runs the SDK against a local stub, including a paused turn."""
    received = []
    base = {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5", "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1}}
    replies = [
        {**base, "stop_reason": "pause_turn", "content": [{"type": "text", "text": "Searching. "}]},
        {**base, "stop_reason": "end_turn", "content": [{"type": "text", "text": "Acme Garden", "citations": [
            {"type": "web_search_result_location", "url": "https://acme.test/", "title": "A", "encrypted_index": "e",
             "cited_text": "c"}]}]}]

    class Stub(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append(json.loads(self.rfile.read(int(self.headers["content-length"]))))
            body = json.dumps(replies[len(received) - 1]).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Stub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        monkeypatch.setenv("ANTHROPIC_BASE_URL", f"http://127.0.0.1:{server.server_port}")
        answer = ai_visibility._ask_anthropic("Best?", config["ai_visibility"], "claude-opus-5-5", "test-key")
    finally:
        server.shutdown()
    assert answer["text"] == "Searching. Acme Garden" and answer["sources"] == ["https://acme.test/"]
    assert answer["model"] == "claude-opus-5-5" and json.dumps(answer["raw"])
    assert received[0]["tools"][0]["name"] == "web_search" and len(received[1]["messages"]) == 2


def test_pagespeed_parser():
    data = {"lighthouseResult": {"categories": {"performance": {"score": 0.42}}, "audits": {}},
            "loadingExperience": {"metrics": {"LARGEST_CONTENTFUL_PAINT_MS": {"percentile": 3000},
                                              "CUMULATIVE_LAYOUT_SHIFT_SCORE": {"percentile": 5}}}}
    score, vitals = parse_pagespeed(data)
    assert score.status == FAIL and score.score == 42
    assert vitals.status == WARNING and "LCP 3.0 s" in vitals.evidence and "CLS 0.05" in vitals.evidence
    assert {f.status for f in parse_pagespeed({})} == {NOT_TESTED}
