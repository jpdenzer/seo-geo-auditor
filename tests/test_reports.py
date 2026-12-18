import csv
import io
import json
from pathlib import Path

import httpx
import pytest
from streamlit.testing.v1 import AppTest

from core.pipeline import Options, run_audit
from reporting.export import audit_json, findings_csv
from reporting.html_generator import generate_html
from reporting.pdf_generator import generate_pdf
from scoring.engine import compare

APP = str(Path(__file__).parent.parent / "app.py")


@pytest.fixture
def audit(config, web, storage):
    return run_audit("acme.test", config, Options(render=False), storage, transport=httpx.MockTransport(web))


def test_html_is_standalone_and_complete(audit):
    page = generate_html(audit, {**compare(audit, audit), "since": audit["created_at"]})
    assert "<script" not in page and "<link" not in page and "src=" not in page
    for text in ("Priorities", "Methodology", "Limitations", "<svg", "Not tested", "Changes since"):
        assert text in page


def test_crawled_text_cannot_inject_markup(audit):
    audit["crawl"]["pages"][0]["title"] = "<script>alert(1)</script>"
    audit["findings"][0]["evidence"] = "<img src=x onerror=alert(1)>"
    audit["findings"][0]["urls"] = ["javascript:alert(1)"]
    page = generate_html(audit)
    assert "<script" not in page and "<img" not in page and 'href="javascript' not in page


def test_keys_never_reach_reports(audit, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "openai-secret")
    audit["findings"][0]["evidence"] = "leaked openai-secret"
    for output in (generate_html(audit), findings_csv(audit).decode(), audit_json(audit, [{"raw": "openai-secret"}]).decode()):
        assert "openai-secret" not in output


def test_csv_and_json(audit):
    audit["findings"][0]["evidence"] = "=HYPERLINK(1)"
    rows = list(csv.DictReader(io.StringIO(findings_csv(audit).decode("utf-8-sig"))))
    assert len(rows) == len(audit["findings"]) and rows[0]["evidence"] == "'=HYPERLINK(1)"
    assert json.loads(audit_json(audit))["host"] == "acme.test"


@pytest.mark.browser
def test_pdf(audit):
    try:
        content = generate_pdf(audit)
    except Exception as error:
        if "Executable doesn't exist" in str(error):
            pytest.skip("Chromium is not installed")
        raise
    assert content.startswith(b"%PDF-") and len(content) > 10_000


def test_dashboard(audit, config, storage, monkeypatch):
    import streamlit as st

    config["storage"]["database"] = str(storage.path)
    monkeypatch.setattr("core.config.load_config", lambda: config)
    st.cache_resource.clear()
    app = AppTest.from_file(APP, default_timeout=30).run()
    assert not app.exception and not app.metric
    app.session_state["audit_id"] = audit["id"]
    app.run()
    assert not app.exception
    assert app.metric[0].label == "Overall" and app.metric[4].value == "Not tested"
    downloads = [b.proto for b in app.get("download_button")]
    assert downloads[0].label == "Download PDF report" and downloads[0].type == "primary"
    assert any(b.label == "PDF report" for b in downloads)
    app.sidebar.text_input[0].input("http://127.0.0.1/")
    next(b for b in app.sidebar.button if b.label == "Run audit").click().run()
    assert not app.exception and "not a public web address" in app.error[0].value
    st.cache_resource.clear()
