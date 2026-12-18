"""Outbound HTTP for untrusted URLs.

Every request for a user-supplied or crawled URL goes through SafeClient. It only
connects to public addresses. The address is checked inside the connection step and
the checked address is the one dialled, so DNS rebinding cannot swap it afterwards.
"""

from __future__ import annotations

import ipaddress
import socket
import threading
import time
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpcore
import httpx
from protego import Protego

ALLOWED_PORTS = {80, 443}
REDIRECTS = {301, 302, 303, 307, 308}
TRANSIENT = ("Connect", "Read", "RemoteProtocolError", "PoolTimeout")  # worth one retry


class UnsafeURLError(ValueError):
    """The URL does not point to a public web address."""


def is_public_ip(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%")[0])
    if isinstance(ip, ipaddress.IPv6Address):
        embedded = ip.ipv4_mapped or ip.sixtofour
        if ip in ipaddress.ip_network("64:ff9b::/96"):  # NAT64
            embedded = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        if ip.teredo:
            return False
        if embedded is not None:
            return is_public_ip(str(embedded))
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_unspecified)


def resolve_public(host: str, port: int) -> list[str]:
    """Resolve a host and refuse it if any of its addresses is not public."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as error:
        raise httpcore.ConnectError(f"Could not resolve {host}") from error
    addresses = list(dict.fromkeys(info[4][0] for info in infos))
    if not addresses or not all(is_public_ip(a) for a in addresses):
        raise UnsafeURLError(f"{host} does not resolve to a public web address")
    return sorted(addresses, key=lambda a: ":" in a)  # prefer IPv4


def check_url(url: str) -> None:
    """Reject URLs that can be ruled out without a DNS lookup."""
    try:
        parts = urlsplit(url)
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError as error:
        raise UnsafeURLError("The URL is not valid") from error
    if parts.scheme not in ("http", "https"):
        raise UnsafeURLError("Only http and https URLs are allowed")
    if not parts.hostname:
        raise UnsafeURLError("The URL has no host name")
    if parts.username or parts.password:
        raise UnsafeURLError("URLs containing credentials are not allowed")
    if port not in ALLOWED_PORTS:
        raise UnsafeURLError("Only ports 80 and 443 are allowed")
    try:
        public = is_public_ip(parts.hostname)
    except ValueError:
        return  # a name, checked when connecting
    if not public:
        raise UnsafeURLError(f"{parts.hostname} is not a public web address")


def clean_start_url(text: str) -> str:
    """Turn what a person typed into an absolute URL."""
    text = text.strip()
    if not text or any(c.isspace() for c in text):
        raise UnsafeURLError("Enter a website address such as example.com")
    if "://" not in text:
        text = "https://" + text
    check_url(text)
    parts = urlsplit(text)
    if "." not in parts.hostname and ":" not in parts.hostname:
        raise UnsafeURLError("Enter a full domain name such as example.com")
    return urlunsplit((parts.scheme, parts.netloc.lower(), parts.path or "/", parts.query, ""))


class _PublicOnlyBackend(httpcore.SyncBackend):
    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        error: Exception | None = None
        for address in resolve_public(host, port)[:3]:
            try:
                return super().connect_tcp(address, port, timeout, local_address, socket_options)
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as caught:
                error = caught
        raise error or httpcore.ConnectError(f"Could not connect to {host}")

    def connect_unix_socket(self, *args, **kwargs):
        raise UnsafeURLError("Unix sockets are not allowed")


def _public_transport() -> httpx.HTTPTransport:
    transport = httpx.HTTPTransport(retries=0)
    # httpx has no public option for this; test_net.py fails if the hook stops working.
    transport._pool._network_backend = _PublicOnlyBackend()
    return transport


@dataclass
class Response:
    url: str                       # the URL asked for
    final_url: str = ""
    status: int = 0                # 0 means no HTTP response was received
    headers: dict[str, str] = field(default_factory=dict)  # lower-case names
    body: bytes = b""
    chain: list[tuple[str, int]] = field(default_factory=list)  # redirect hops
    elapsed_ms: float = 0.0        # until response headers of the last hop
    transfer_bytes: int = 0
    error: str = ""
    truncated: bool = False
    from_cache: bool = False

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    @property
    def content_type(self) -> str:
        return self.headers.get("content-type", "").split(";")[0].strip().lower()

    @property
    def is_html(self) -> bool:
        return self.content_type in ("text/html", "application/xhtml+xml")

    @property
    def text(self) -> str:
        charset = "utf-8"
        for part in self.headers.get("content-type", "").split(";")[1:]:
            name, _, value = part.strip().partition("=")
            if name.lower() == "charset" and value:
                charset = value.strip("\"' ")
        try:
            return self.body.decode(charset, "replace")
        except LookupError:
            return self.body.decode("utf-8", "replace")


class SafeClient:
    """HTTP client with SSRF protection, per-host pacing, size caps and caching."""

    def __init__(self, config: dict, cache=None, transport: httpx.BaseTransport | None = None):
        options = config["crawler"]
        self.options = options
        self.cache = cache
        self.delays: dict[str, float] = {}
        self._next_slot: dict[str, float] = {}
        self._lock = threading.Lock()
        self._client = httpx.Client(
            transport=transport or _public_transport(),
            headers={"User-Agent": options["user_agent"], "Accept-Language": "en;q=0.9,*;q=0.5"},
            timeout=options["timeout_seconds"],
            follow_redirects=False,
            trust_env=False,  # an ambient proxy would bypass the address check
        )

    def close(self) -> None:
        self._client.close()

    def _pace(self, host: str) -> None:
        delay = self.delays.get(host, self.options["delay_seconds"])
        with self._lock:
            now = time.monotonic()
            slot = max(now, self._next_slot.get(host, 0))
            self._next_slot[host] = slot + delay
        if slot > now:
            time.sleep(slot - now)

    def fetch(self, url: str, *, method: str = "GET", pace: bool = True,
              accept: str = "*/*", allow=None) -> Response:
        """Fetch a URL, following redirects by hand so that each hop is checked.

        ``allow`` is an optional robots.txt predicate, also applied to every hop.
        Network problems are returned in ``Response.error``, never raised.
        """
        cache_key = f"{method} {accept} {self.options['user_agent']} {url}"
        if self.cache:
            cached = self.cache.get_response(cache_key)
            if cached:
                return cached
        result = self._attempt(url, method, pace, accept, allow)
        if result.error.startswith(TRANSIENT):
            time.sleep(self.options.get("retry_wait_seconds", 1.5))
            result = self._attempt(url, method, pace, accept, allow)
        if self.cache and not result.error:
            self.cache.put_response(cache_key, result)
        return result

    def _attempt(self, url: str, method: str, pace: bool, accept: str, allow) -> Response:
        result = Response(url=url, final_url=url)
        current = url
        try:
            for _ in range(self.options["max_redirects"] + 1):
                check_url(current)
                if allow and not allow(current):
                    result.error = "Blocked by robots.txt"
                    return result
                if pace:
                    self._pace(urlsplit(current).hostname)
                location = self._one_hop(method, current, accept, result)
                if location is None:
                    break
                result.chain.append((current, result.status))
                current = urljoin(current, location)
                result.final_url = current
            else:
                result.error = "Too many redirects"
        except UnsafeURLError as error:
            result.status, result.body, result.error = 0, b"", f"Refused: {error}"
        except (httpx.HTTPError, httpx.InvalidURL, httpcore.NetworkError, ValueError) as error:
            result.status, result.body = 0, b""
            result.error = f"{type(error).__name__}: {error}"[:300]
        return result

    def _one_hop(self, method: str, url: str, accept: str, result: Response) -> str | None:
        limit = self.options["max_response_bytes"]
        started = time.monotonic()
        deadline = started + self.options["timeout_seconds"] * 3
        with self._client.stream(method, url, headers={"Accept": accept}) as response:
            result.elapsed_ms = (time.monotonic() - started) * 1000
            result.status = response.status_code
            result.headers = {k.lower(): v for k, v in response.headers.items()}
            result.final_url = url
            location = response.headers.get("location")
            if response.status_code in REDIRECTS and location:
                return location
            body = bytearray()
            for chunk in response.iter_bytes(65536):
                body += chunk
                if len(body) > limit or time.monotonic() > deadline:
                    result.truncated = True
                    del body[limit:]
                    break
            result.body = bytes(body)
            result.transfer_bytes = response.num_bytes_downloaded
        return None


class Robots:
    """robots.txt rules per origin, fetched on first use (RFC 9309 semantics)."""

    def __init__(self, client: SafeClient, token: str):
        self.client = client
        self.token = token
        self._rules: dict[str, tuple[Response, Protego | None]] = {}
        self._lock = threading.Lock()

    def load(self, url: str) -> tuple[Response, Protego | None]:
        """Return the robots.txt response and rules. Rules of None mean "allow nothing"."""
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        with self._lock:
            known = self._rules.get(origin)
        if known:
            return known
        response = self.client.fetch(origin + "/robots.txt", accept="text/plain,*/*;q=0.5")
        if response.ok:
            rules = Protego.parse(response.text)
        elif 400 <= response.status < 500:
            rules = Protego.parse("")  # no robots.txt: everything is allowed
        else:
            rules = None               # server error or unreachable: stay away
        if rules:
            delay = rules.crawl_delay(self.token)
            if delay:
                cap = self.client.options["max_crawl_delay_seconds"]
                base = self.client.options["delay_seconds"]
                self.client.delays[parts.hostname] = max(base, min(float(delay), cap))
        with self._lock:
            self._rules[origin] = (response, rules)
        return response, rules

    def allowed(self, url: str, token: str | None = None) -> bool:
        response, rules = self.load(url)
        if "Could not resolve" in response.error:
            return True  # the host does not exist; let the request itself report that
        return bool(rules and rules.can_fetch(url, token or self.token))
