"""Site crawling and page discovery."""

from __future__ import annotations

import gzip
import io
import json
import re
import secrets
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import cached_property
from typing import Callable
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup
from lxml import etree

from core.net import Response, Robots, SafeClient

TRACKING = re.compile(r"^(utm_\w+|fbclid|gclid|msclkid|mc_[ce]id|replytocom|share|nb)$", re.I)
NOT_PAGES = re.compile(
    r"\.(jpe?g|png|gif|webp|svg|avif|ico|css|js|json|xml|txt|pdf|zip|gz|rar|7z|mp[34]|m4a|wav|"
    r"mov|avi|webm|docx?|xlsx?|pptx?|epub|woff2?|ttf|eot|rss|atom)$", re.I)
BOILERPLATE = ["script", "style", "noscript", "template", "svg", "nav", "header", "footer", "aside", "form"]
MAX_SITEMAP_FILES = 20
MAX_SITEMAP_URLS = 50_000


def bare_host(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def normalize(url: str, base: str = "") -> str:
    """Absolute URL without fragment or tracking parameters. Empty if not http(s)."""
    try:
        parts = urlsplit(urljoin(base, url.strip()))
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return ""
        host, port = parts.hostname.lower(), parts.port
    except ValueError:
        return ""
    if ":" in host:
        host = f"[{host}]"
    if port and port != {"http": 80, "https": 443}[parts.scheme]:
        host += f":{port}"
    query = parts.query
    if query:
        pairs = parse_qsl(query, keep_blank_values=True)
        kept = [(k, v) for k, v in pairs if not TRACKING.match(k)]
        if len(kept) != len(pairs):
            query = urlencode(kept)
    return urlunsplit((parts.scheme, host, parts.path or "/", query, ""))


def squash(text: str) -> str:
    return " ".join(text.split())


def main_text(html: str) -> str:
    """Visible text of the main content area, without navigation and other boilerplate."""
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(BOILERPLATE):
        tag.decompose()
    for link in soup.find_all("a", href=re.compile("^#")):
        if link.get_text(strip=True).lower().startswith("skip to"):
            link.decompose()
    for selector in ("main", "[role=main]", "article", "#content"):
        region = soup.select_one(selector)
        if region and len(region.get_text(" ", strip=True)) > 200:
            if selector == "article":  # listing pages hold several
                return squash(" ".join(a.get_text(" ") for a in soup.select("article")))
            return squash(region.get_text(" "))
    return squash((soup.body or soup).get_text(" "))


@dataclass
class Page:
    """A crawled URL with lazily parsed content."""

    response: Response
    depth: int = 0

    @property
    def url(self) -> str:
        return self.response.final_url

    @cached_property
    def soup(self) -> BeautifulSoup:
        return BeautifulSoup(self.response.text, "lxml")

    @cached_property
    def title(self) -> str:
        tag = self.soup.head.find("title") if self.soup.head else None
        return squash(tag.get_text()) if tag else ""

    def meta(self, name: str) -> str:
        for tag in self.soup.find_all("meta"):
            key = tag.get("name") or tag.get("property") or ""
            if key.lower() == name:
                return squash(tag.get("content") or "")
        return ""

    @cached_property
    def canonicals(self) -> list[str]:
        links = [t for t in self.soup.find_all("link", href=True)
                 if "canonical" in [r.lower() for r in (t.get("rel") or [])]]
        return [normalize(t["href"], self.url) for t in links]

    @cached_property
    def robots_directives(self) -> set[str]:
        values = [self.response.headers.get("x-robots-tag", "")]
        values += [t.get("content") or "" for t in self.soup.find_all("meta")
                   if (t.get("name") or "").lower() in ("robots", "googlebot")]
        return {part.strip().lower() for value in values for part in value.split(",") if part.strip()}

    @property
    def noindex(self) -> bool:
        # X-Robots-Tag may carry a bot prefix such as "googlebot: noindex".
        return any(d.split(":")[-1].strip() in ("noindex", "none") for d in self.robots_directives)

    @cached_property
    def headings(self) -> list[tuple[int, str]]:
        return [(int(t.name[1]), squash(t.get_text(" ")))
                for t in self.soup.find_all(re.compile(r"^h[1-6]$"))]

    @cached_property
    def links(self) -> list[tuple[str, str]]:
        """(absolute URL, anchor text) for each followable link."""
        base_tag = self.soup.find("base", href=True)
        base = urljoin(self.url, base_tag["href"]) if base_tag else self.url
        found = []
        for tag in self.soup.find_all("a", href=True):
            url = normalize(tag["href"], base)
            if url:
                found.append((url, squash(tag.get_text(" "))))
        return found

    @cached_property
    def text(self) -> str:
        return main_text(self.response.text)

    @cached_property
    def hreflangs(self) -> list[tuple[str, str, str]]:
        """(language code, absolute URL, href as written) for each hreflang annotation."""
        return [((t.get("hreflang") or "").strip(), normalize(t.get("href") or "", self.url), t.get("href") or "")
                for t in self.soup.find_all("link", hreflang=True)
                if "alternate" in [r.lower() for r in (t.get("rel") or [])]]

    @cached_property
    def nofollow_links(self) -> list[str]:
        """Followable-looking links that carry rel=nofollow."""
        found = []
        for tag in self.soup.find_all("a", href=True):
            if "nofollow" in [r.lower() for r in (tag.get("rel") or [])]:
                url = normalize(tag["href"], self.url)
                if url:
                    found.append(url)
        return found

    @cached_property
    def image_urls(self) -> list[str]:
        return [url for tag in self.soup.find_all("img")
                if (url := normalize(tag.get("src") or tag.get("data-src") or "", self.url))]

    @cached_property
    def asset_urls(self) -> list[str]:
        """Scripts and style sheets the page loads."""
        tags = self.soup.select("script[src], link[rel~=stylesheet][href]")
        return [url for t in tags if (url := normalize(t.get("src") or t.get("href"), self.url))]

    @cached_property
    def json_ld(self) -> tuple[list[dict], list[str]]:
        """(flattened schema.org nodes, parse errors)."""
        nodes: list[dict] = []
        errors: list[str] = []

        def walk(value, depth=0):
            if depth > 12:
                return
            if isinstance(value, dict):
                if "@type" in value:
                    nodes.append(value)
                for item in value.values():
                    walk(item, depth + 1)
            elif isinstance(value, list):
                for item in value:
                    walk(item, depth + 1)

        for tag in self.soup.find_all("script", type=re.compile(r"^application/ld\+json", re.I)):
            try:
                walk(json.loads(tag.get_text(), strict=False))
            except (ValueError, RecursionError) as error:
                errors.append(str(error)[:120])
        return nodes, errors

    @cached_property
    def schema_types(self) -> set[str]:
        return {t for node in self.json_ld[0] for t in node_types(node)}

    @property
    def is_article(self) -> bool:
        types = {t.lower() for t in self.schema_types}
        if types & {"article", "blogposting", "newsarticle", "techarticle", "scholarlyarticle"}:
            return not self.is_listing
        # Some SEO plugins set og:type=article on every page, so schema.org page types win.
        return self.meta("og:type").lower() == "article" and not any(t.endswith("page") for t in types)

    @property
    def is_listing(self) -> bool:
        """Archive, category and search pages, which mostly repeat other pages."""
        return bool({"CollectionPage", "SearchResultsPage"} & self.schema_types)


def node_types(node: dict) -> list[str]:
    value = node.get("@type", [])
    return [str(v) for v in (value if isinstance(value, list) else [value])]


@dataclass
class Sitemap:
    url: str
    status: int
    kind: str = ""           # urlset or sitemapindex
    urls: list[str] = field(default_factory=list)
    lastmods: list[str] = field(default_factory=list)  # one per URL; empty when absent
    error: str = ""


@dataclass
class Site:
    """Everything collected from the website, shared by all auditors."""

    start_url: str
    home_url: str = ""
    responses: list[Page] = field(default_factory=list)   # every crawled URL
    robots_response: Response | None = None
    robots: Robots | None = None
    http_probe: Response | None = None
    sitemaps: list[Sitemap] = field(default_factory=list)
    llms: Response | None = None
    link_sources: dict[str, set[str]] = field(default_factory=dict)  # target -> pages linking to it
    link_checks: dict[str, Response] = field(default_factory=dict)
    unchecked_links: int = 0
    image_sources: dict[str, set[str]] = field(default_factory=dict)  # image -> pages showing it
    image_checks: dict[str, Response] = field(default_factory=dict)
    unchecked_images: int = 0
    asset_checks: dict[str, Response] = field(default_factory=dict)   # same-site scripts and styles
    missing_page: Response | None = None                              # a URL that should not exist
    markdown: dict[str, Response] = field(default_factory=dict)      # probes for Markdown versions
    blocked: list[str] = field(default_factory=list)      # disallowed for this crawler
    rendered: list = field(default_factory=list)
    queue_left: int = 0

    @cached_property
    def pages(self) -> list[Page]:
        """Crawled HTML pages that returned 200, one per final URL."""
        unique = {}
        for page in self.responses:
            if page.response.ok and page.response.is_html:
                unique.setdefault(page.url, page)
        return list(unique.values())

    @property
    def home(self) -> Page | None:
        return next((p for p in self.pages if p.url == self.home_url), self.pages[0] if self.pages else None)

    @property
    def indexable(self) -> list[Page]:
        return [p for p in self.pages if not p.noindex]

    @property
    def content_pages(self) -> list[Page]:
        """Indexable pages with content of their own."""
        return [p for p in self.indexable if not p.is_listing]

    @property
    def host(self) -> str:
        return bare_host(self.home_url or self.start_url)

    def is_internal(self, url: str) -> bool:
        return bare_host(url) == self.host

    @cached_property
    def sitemap_urls(self) -> list[str]:
        return list(dict.fromkeys(u for s in self.sitemaps for u in s.urls))


def parse_sitemap(response: Response) -> tuple[str, list[str], list[str], str]:
    """Return (kind, locations, lastmods, error). Entities and network access are disabled."""
    body = response.body
    if body[:2] == b"\x1f\x8b":
        try:
            body = gzip.GzipFile(fileobj=io.BytesIO(body)).read(20_000_000)
        except (OSError, EOFError):
            return "", [], [], "The gzip data is damaged"
    if response.truncated:
        return "", [], [], "The file is larger than this tool's size limit"
    parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False, load_dtd=False)
    try:
        root = etree.fromstring(body, parser)
    except (etree.XMLSyntaxError, ValueError) as error:
        return "", [], [], f"Not well-formed XML: {str(error)[:120]}"
    kind = etree.QName(root).localname
    if kind not in ("urlset", "sitemapindex"):
        return "", [], [], f"Unexpected root element <{kind}>"
    entry = "url" if kind == "urlset" else "sitemap"
    locations, lastmods = [], []
    for item in root.iterfind(f"{{*}}{entry}"):
        loc = item.find("{*}loc")
        if loc is None:
            continue
        lastmod = item.find("{*}lastmod")
        locations.append(squash(loc.text or ""))
        lastmods.append(squash(lastmod.text or "") if lastmod is not None else "")
    return kind, locations, lastmods, "" if len(locations) <= MAX_SITEMAP_URLS else "More than 50,000 URLs"


def discover_sitemaps(site: Site, client: SafeClient) -> None:
    _, rules = site.robots.load(site.home_url)
    declared = [normalize(u, site.home_url) for u in (rules.sitemaps if rules else [])]
    queue = deque(u for u in declared if u) or deque(
        urljoin(site.home_url, path) for path in ("/sitemap.xml", "/sitemap_index.xml"))
    guessed = not declared
    seen: set[str] = set()
    while queue and len(site.sitemaps) < MAX_SITEMAP_FILES:
        url = queue.popleft()
        if url in seen:
            continue
        seen.add(url)
        response = client.fetch(url, allow=site.robots.allowed)
        if guessed and (not response.ok or response.is_html):
            continue  # a guess that missed is not a broken sitemap
        if not response.ok:
            site.sitemaps.append(Sitemap(url, response.status,
                                         error=response.error or f"HTTP status {response.status}"))
            continue
        kind, locations, lastmods, error = parse_sitemap(response)
        is_urlset = kind == "urlset"
        site.sitemaps.append(Sitemap(url, response.status, kind, locations if is_urlset else [],
                                     lastmods if is_urlset else [], error))
        if kind == "sitemapindex":
            queue.extend(locations)
        guessed = guessed and not kind


def crawl(start_url: str, client: SafeClient, config: dict,
          progress: Callable[[float, str], None] = lambda share, text: None) -> Site:
    """Collect robots.txt, sitemaps, pages and link statuses for one website."""
    options = config["crawler"]
    robots = Robots(client, options["robots_token"])
    site = Site(start_url=start_url, home_url=normalize(start_url), robots=robots)

    progress(0.02, "Reading robots.txt")
    first = client.fetch(site.home_url, accept="text/html,*/*;q=0.5", allow=robots.allowed)
    # Follow the site's own canonical host (for example www to non-www).
    site.home_url = normalize(first.final_url) or site.home_url
    site.robots_response, _ = robots.load(site.home_url)
    if not first.status:
        if first.error == "Blocked by robots.txt":
            site.blocked.append(site.home_url)
        site.responses.append(Page(first))
        return site
    site.responses.append(Page(first))

    host = urlsplit(site.home_url).netloc
    site.http_probe = client.fetch(f"http://{host}/", allow=robots.allowed)
    site.llms = client.fetch(urljoin(site.home_url, "/llms.txt"), allow=robots.allowed)
    progress(0.06, "Reading sitemaps")
    discover_sitemaps(site, client)

    queue: deque[tuple[str, int]] = deque()
    seen = {normalize(start_url), site.home_url}

    def enqueue(url: str, depth: int) -> None:
        if url and url not in seen and site.is_internal(url) and not NOT_PAGES.search(urlsplit(url).path):
            seen.add(url)
            queue.append((url, depth))

    def collect(page: Page) -> None:
        if not (page.response.ok and page.response.is_html):
            return
        for url, _ in page.links:
            site.link_sources.setdefault(url, set()).add(page.url)
        if "nofollow" not in page.robots_directives and page.depth < options["max_depth"]:
            for url, _ in page.links:
                enqueue(url, page.depth + 1)

    collect(site.responses[0])
    for url in site.sitemap_urls:
        enqueue(normalize(url), 1)
    while queue and len(site.responses) < options["max_pages"]:
        url, depth = queue.popleft()
        if not robots.allowed(url):
            site.blocked.append(url)
            continue
        progress(0.08 + 0.5 * len(site.responses) / options["max_pages"], f"Crawling {url}")
        page = Page(client.fetch(url, accept="text/html,*/*;q=0.5", allow=robots.allowed), depth)
        site.responses.append(page)
        if page.response.chain and not site.is_internal(page.url):
            continue  # the link led off the site; keep the status, not the content
        collect(page)
    site.queue_left = len(queue)
    # Pages reached through a redirect to another website are not part of this one.
    site.responses = [p for p in site.responses if site.is_internal(p.url) or not p.response.ok]

    progress(0.6, "Checking links and images")
    check_links(site, client, options)
    progress(0.75, "Checking scripts, styles and missing pages")
    probe_site(site, client, options)
    return site


def probe_site(site: Site, client: SafeClient, options: dict) -> None:
    """Extra requests: a missing page, Markdown versions, and same-site scripts and styles."""
    allow = site.robots.allowed
    # A random path, so the answer cannot come from a real page or a cache.
    site.missing_page = client.fetch(urljoin(site.home_url, f"/this-page-does-not-exist-{secrets.token_hex(6)}"),
                                     accept="text/html,*/*;q=0.5", allow=allow)
    site.markdown["negotiation"] = client.fetch(site.home_url, accept="text/markdown", allow=allow)
    site.markdown["index.md"] = client.fetch(urljoin(site.home_url, "/index.md"), allow=allow)
    home = site.home
    if home and home.soup.head:
        for tag in home.soup.head.find_all("link", href=True):
            if ("alternate" in [r.lower() for r in (tag.get("rel") or [])]
                    and (tag.get("type") or "").lower() in ("text/markdown", "text/x-markdown")):
                target = normalize(tag["href"], home.url)
                if target:
                    site.markdown["link"] = client.fetch(target, allow=allow)
                break
    assets = list(dict.fromkeys(u for p in site.pages for u in p.asset_urls if site.is_internal(u)))
    for url in assets[:options.get("max_asset_checks", 15)]:
        site.asset_checks[url] = client.fetch(url, allow=allow)


def check_links(site: Site, client: SafeClient, options: dict) -> None:
    """Request the status of linked URLs that the crawl did not visit."""
    crawled = {p.response.url: p.response for p in site.responses}
    crawled[site.home_url] = site.responses[0].response
    pending = {"internal": [], "external": []}
    for url in site.link_sources:
        if url in crawled:
            site.link_checks[url] = crawled[url]
        else:
            pending["internal" if site.is_internal(url) else "external"].append(url)
    chosen = (pending["internal"][:options["max_internal_link_checks"]]
              + pending["external"][:options["max_external_link_checks"]])
    site.unchecked_links = len(pending["internal"]) + len(pending["external"]) - len(chosen)

    for page in site.pages:
        for url in page.image_urls:
            site.image_sources.setdefault(url, set()).add(page.url)
    images = [u for u in site.image_sources if u not in site.link_checks]
    chosen += images[:options.get("max_image_checks", 60)]
    site.unchecked_images = max(0, len(images) - options.get("max_image_checks", 60))

    def check(url: str) -> tuple[str, Response]:
        response = client.fetch(url, method="HEAD", allow=site.robots.allowed)
        if response.status in (400, 403, 404, 405, 501) or (
                not response.status and response.error != "Blocked by robots.txt"
                and not response.error.startswith("Refused")):
            response = client.fetch(url, allow=site.robots.allowed)  # HEAD is often mishandled
        return url, response

    with ThreadPoolExecutor(max_workers=6) as pool:  # pacing per host still applies
        results = dict(pool.map(check, chosen))
    for url, response in results.items():
        if url in site.link_sources:
            site.link_checks[url] = response
        if url in site.image_sources:
            site.image_checks[url] = response
    for url in site.image_sources:  # images that are also linked were checked as links
        if url in site.link_checks:
            site.image_checks[url] = site.link_checks[url]
