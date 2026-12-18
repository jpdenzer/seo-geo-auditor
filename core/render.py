"""Headless Chromium, used for rendered HTML and for PDF output.

The browser has no network access of its own. Its DNS is disabled and every request
it makes is answered by SafeClient, so pages cannot use it to reach private addresses.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from core.net import SafeClient

NO_NETWORK = ["--host-resolver-rules=MAP * ~NOTFOUND", "--disable-background-networking",
              "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"]
MAX_REQUESTS = 250
DROP_HEADERS = {"content-encoding", "content-length", "transfer-encoding", "connection", "set-cookie"}


@dataclass
class Rendered:
    url: str
    html: str = ""
    error: str = ""
    resources: list[dict] = field(default_factory=list)  # url, type, bytes, status
    skipped: int = 0  # requests not loaded: robots.txt, limits, non-GET


def in_thread(function):
    """Run Playwright's sync API away from any event loop in the calling thread."""
    box: dict = {}

    def work():
        try:
            box["value"] = function()
        except BaseException as error:  # re-raised in the caller
            box["error"] = error

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join()
    if "error" in box:
        raise box["error"]
    return box["value"]


def render_pages(urls: list[str], client: SafeClient, allow, *, media_for: str = "") -> list[Rendered]:
    """Render pages. Images, media and fonts are only loaded for ``media_for``."""
    return in_thread(lambda: _render_pages(urls, client, allow, media_for))


def _render_pages(urls, client, allow, media_for):
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    timeout = client.options["render_timeout_seconds"] * 1000
    results = []
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(args=NO_NETWORK)
            try:
                for url in urls:
                    results.append(_render_one(browser, url, client, allow, url == media_for, timeout))
            finally:
                browser.close()
    except PlaywrightError as error:
        message = str(error).strip().splitlines()[0][:200]
        results += [Rendered(u, error=f"Browser unavailable: {message}") for u in urls[len(results):]]
    return results


def _render_one(browser, url, client, allow, media, timeout) -> Rendered:
    from playwright.sync_api import Error as PlaywrightError

    result = Rendered(url)
    host = urlsplit(url).hostname
    heavy = set() if media else {"image", "media", "font"}
    context = browser.new_context(
        user_agent=client.options["user_agent"], service_workers="block", accept_downloads=False)

    def handle(route):
        request = route.request
        same_site = urlsplit(request.url).hostname == host
        try:
            if (request.method != "GET" or request.resource_type in heavy
                    or len(result.resources) >= MAX_REQUESTS
                    or not request.url.startswith(("http://", "https://"))
                    or (same_site and not allow(request.url))):
                result.skipped += 1
                route.abort()
                return
            response = client.fetch(request.url, pace=False)
            if not response.status:
                result.skipped += 1
                route.abort()
                return
            result.resources.append({"url": request.url, "type": request.resource_type,
                                     "bytes": response.transfer_bytes, "status": response.status})
            headers = {k: v for k, v in response.headers.items() if k not in DROP_HEADERS}
            route.fulfill(status=response.status, headers=headers, body=response.body)
        except PlaywrightError:
            pass  # the page was closed while this request was in flight

    try:
        context.route("**/*", handle)
        context.route_web_socket("**/*", lambda socket: socket.close())
        page = context.new_page()
        page.set_default_timeout(timeout)
        page.goto(url, wait_until="load")
        try:
            page.wait_for_load_state("networkidle", timeout=5000)
        except PlaywrightError:
            pass  # pages that poll never go idle; use what has loaded
        result.html = page.content()
    except PlaywrightError as error:
        result.error = str(error).strip().splitlines()[0][:200]
    finally:
        context.close()
    return result


def html_to_pdf(html: str, footer: str = "") -> bytes:
    """Print a self-contained HTML document. Scripts and all requests are disabled."""
    def work() -> bytes:
        from html import escape

        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(args=NO_NETWORK)
            try:
                context = browser.new_context(java_script_enabled=False)
                context.route("**/*", lambda route: route.abort())
                page = context.new_page()
                page.set_content(html)
                return page.pdf(
                    format="A4", print_background=True, display_header_footer=True,
                    header_template="<span></span>",
                    footer_template=(
                        "<div style='font:8px sans-serif;color:#666;width:100%;padding:0 14mm;"
                        "display:flex;justify-content:space-between'>"
                        f"<span>{escape(footer)}</span>"
                        "<span><span class='pageNumber'></span> / <span class='totalPages'></span></span></div>"),
                    margin={"top": "14mm", "bottom": "16mm", "left": "14mm", "right": "14mm"})
            finally:
                browser.close()
    return in_thread(work)
