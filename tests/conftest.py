"""A fake website with known defects. Tests never touch the network."""

import httpx
import pytest

from core import config as config_module
from core.config import KEY_NAMES, load_config
from core.storage import Storage

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 2000
WORDS = "Useful sentence about garden tools and soil care. " * 40

HOME = f"""<!DOCTYPE html><html lang="en"><head><title>Garden Tools Guide - Acme Garden</title>
<meta name="viewport" content="width=device-width"><meta name="description" content="Short">
<meta property="og:site_name" content="Acme Garden"><link rel="canonical" href="https://acme.test/">
<link rel="alternate" hreflang="en" href="https://acme.test/"><link rel="alternate" hreflang="english" href="/de">
<link rel="stylesheet" href="/style.css"><script src="/app.js"></script>
<script type="application/ld+json">{{"@type":"Organization","name":"jane.doe@acme.test","sameAs":["https://social.test/a"]}}</script>
</head><body><header><nav><a href="/post">Garden tools</a> <a href="/old">Old page</a> <a href="/missing">Missing</a>
<a href="/private/x">Private</a> <a href="/hidden">Hidden</a> <a href="/js">App</a>
<a href="https://gone.test/">Gone</a> <a href="https://refuses.test/">Refuses</a>
<a href="/post" rel="nofollow">Tools again</a> <a href="/wp-login.php" rel="nofollow">Log in</a></nav></header>
<main><h1>Garden Tools Guide</h1><h3>Skipped level</h3><p>{WORDS}</p><img src="/a.png"><img src="/b.png" alt="Spade"><img src="/missing.png" alt="Rake"></main>
<footer>Acme</footer></body></html>"""
POST = f"""<!DOCTYPE html><html lang="en"><head><title>Garden Tools Guide - Acme Garden</title>
<meta name="viewport" content="width=device-width"><link rel="canonical" href="https://acme.test/post">
<script type="application/ld+json">{{"@type":"BlogPosting","author":{{"@type":"Person","name":"Jane"}},"datePublished":"2026-01-01"}}</script>
</head><body><main><article><h1>Best garden tools</h1><h2>Spades</h2><h2>Rakes</h2><p>{WORDS}</p>
<a href="https://refuses.test/">source</a></article></main></body></html>"""
JS = """<!DOCTYPE html><html><head><title>Application page for customers</title></head><body><main id="m"></main>
<script>document.getElementById('m').innerHTML = '<p>' + 'rendered only words here '.repeat(60) + '</p>';
fetch('http://169.254.169.254/latest/meta-data').then(r => r.text()).then(t => document.title = 'LEAK ' + t);</script>
</body></html>"""
HIDDEN = '<html lang="en"><head><title>Hidden</title><meta name="robots" content="noindex"></head><body>x</body></html>'
ROBOTS = "User-agent: *\nDisallow: /private/\n\nUser-agent: OAI-SearchBot\nDisallow: /\n\nUser-agent: GPTBot\nDisallow: /\n\nSitemap: https://acme.test/sitemap.xml\n"
SITEMAP = """<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<url><loc>https://acme.test/</loc><lastmod>2026-01-31</lastmod></url><url><loc>https://acme.test/old</loc></url></urlset>"""
# Unminified: indented, with comments.
APP_JS = "/* Garden helper */\n" + "function water(plant) {\n    // check soil first\n    return plant;\n}\n" * 60
STYLE_CSS = "body{margin:0;color:#111}" * 100


def html(text):
    return httpx.Response(200, html=text)


class FakeWeb:
    def __init__(self):
        self.requests = []

    def __call__(self, request):
        url = str(request.url)
        self.requests.append(url)
        host, path = request.url.host, request.url.path
        if host == "gone.test":
            raise httpx.ConnectError("Could not resolve gone.test")
        if path == "/robots.txt":
            return httpx.Response(200, text=ROBOTS) if host == "acme.test" else httpx.Response(404)
        if host == "refuses.test":
            return httpx.Response(403)
        if host != "acme.test":
            return httpx.Response(404)
        if request.url.scheme == "http":
            return httpx.Response(301, headers={"location": f"https://acme.test{path}"})
        if path == "/old":
            return httpx.Response(301, headers={"location": "/post"})
        if path == "/app.js":
            return httpx.Response(200, text=APP_JS, headers={"content-type": "text/javascript"})
        if path == "/style.css":
            return httpx.Response(200, text=STYLE_CSS, headers={"content-type": "text/css"})
        if path.endswith(".png") and path != "/missing.png":
            return httpx.Response(200, content=PNG, headers={"content-type": "image/png"})
        if path == "/sitemap.xml":
            return httpx.Response(200, text=SITEMAP, headers={"content-type": "application/xml"})
        pages = {"/": HOME, "/post": POST, "/js": JS, "/hidden": HIDDEN}
        return html(pages[path]) if path in pages else httpx.Response(404, html="<h1>Not found</h1>")


@pytest.fixture(autouse=True)
def no_keys(monkeypatch):
    """Keep the developer's real keys out of tests."""
    monkeypatch.setattr(config_module, "load_dotenv", lambda *a, **k: None)
    for name in KEY_NAMES:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def config():
    settings = load_config()
    settings["crawler"].update(delay_seconds=0, retry_wait_seconds=0)
    return settings


@pytest.fixture
def web():
    return FakeWeb()


@pytest.fixture
def storage(config, tmp_path):
    return Storage(config, tmp_path / "test.sqlite3")
