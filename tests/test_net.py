import socket

import httpcore
import httpx
import pytest

from core.config import redact, safe_error
from core.net import Robots, SafeClient, UnsafeURLError, clean_start_url, is_public_ip


@pytest.mark.parametrize("address", [
    "127.0.0.1", "10.1.2.3", "172.16.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1", "0.0.0.0", "224.0.0.1",
    "255.255.255.255", "::1", "::", "fe80::1", "fe80::1%eth0", "fc00::1", "::ffff:127.0.0.1", "64:ff9b::7f00:1",
    "2002:7f00:1::"])
def test_private_addresses_are_not_public(address):
    assert not is_public_ip(address)


def test_public_addresses_are_public():
    assert is_public_ip("8.8.8.8") and is_public_ip("2606:4700:4700::1111")


@pytest.mark.parametrize("url", [
    "", "two words", "localhost", "file:///etc/passwd", "ftp://example.com", "http://127.0.0.1", "http://[::1]/",
    "https://user:pass@example.com", "https://example.com:8080", "http://169.254.169.254/latest", "https://example.com:bad"])
def test_unsafe_start_urls_are_rejected(url):
    with pytest.raises(UnsafeURLError):
        clean_start_url(url)


def test_start_url_is_completed():
    assert clean_start_url(" Example.com ") == "https://example.com/"


def fake_dns(monkeypatch, *addresses):
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, port, **kw: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, port)) for a in addresses])


@pytest.mark.parametrize("addresses", [["127.0.0.1"], ["8.8.8.8", "10.0.0.1"]])
def test_names_that_resolve_to_private_addresses_are_refused(monkeypatch, config, addresses):
    """Uses the real transport, so this also proves that the httpx hook is in place."""
    fake_dns(monkeypatch, *addresses)
    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp",
                        lambda *a, **k: pytest.fail("a connection was attempted"))
    response = SafeClient(config).fetch("http://internal.example/")
    assert response.status == 0 and response.error.startswith("Refused")


def test_the_checked_address_is_the_one_dialled(monkeypatch, config):
    fake_dns(monkeypatch, "93.184.215.14")
    dialled = []

    def connect(self, host, *args, **kwargs):
        dialled.append(host)
        raise httpcore.ConnectError("stop here")

    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", connect)
    SafeClient(config).fetch("http://example.com/")
    assert set(dialled) == {"93.184.215.14"}


def client_for(config, handler):
    return SafeClient(config, transport=httpx.MockTransport(handler))


def test_redirect_to_a_private_address_is_refused(config):
    client = client_for(config, lambda r: httpx.Response(302, headers={"location": "http://169.254.169.254/"}))
    response = client.fetch("https://example.com/")
    assert response.error.startswith("Refused") and not response.body


def test_redirect_loops_end(config):
    client = client_for(config, lambda r: httpx.Response(302, headers={"location": "/again"}))
    assert client.fetch("https://example.com/").error == "Too many redirects"


def test_large_bodies_are_cut(config):
    config["crawler"]["max_response_bytes"] = 1000
    response = client_for(config, lambda r: httpx.Response(200, content=b"x" * 500_000)).fetch("https://example.com/")
    assert response.truncated and len(response.body) == 1000


def test_one_transient_failure_is_retried(config):
    calls = []

    def handler(request):
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ConnectError("flaky")
        return httpx.Response(200)

    assert client_for(config, handler).fetch("https://example.com/").ok


def test_robots_rules(config):
    text = "User-agent: *\nDisallow: /no\nCrawl-delay: 7"
    client = client_for(config, lambda r: httpx.Response(200, text=text))
    robots = Robots(client, "TestBot")
    assert robots.allowed("https://example.com/yes") and not robots.allowed("https://example.com/no")
    assert client.delays["example.com"] == 7


@pytest.mark.parametrize("status, allowed", [(404, True), (503, False)])
def test_robots_errors_follow_rfc_9309(config, status, allowed):
    robots = Robots(client_for(config, lambda r: httpx.Response(status)), "TestBot")
    assert robots.allowed("https://example.com/") is allowed


def test_keys_are_redacted(monkeypatch):
    monkeypatch.setenv("SERPAPI_API_KEY", "super-secret-value")
    assert redact({"a": ["x super-secret-value y"]}) == {"a": ["x [redacted] y"]}
    assert "other" not in safe_error(RuntimeError("GET https://x.test/?q=1&api_key=other"))
