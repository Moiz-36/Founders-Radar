import ipaddress
import socket
from contextlib import contextmanager
from urllib.parse import parse_qs, urlparse

import pytest
import requests
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from backend.collectors import (
    COLLECTOR_BY_SOURCE_TYPE,
    CommunityCollector,
    NewsCollector,
    PricingCollector,
    base,
)
from backend.collectors.base import BaseCollector, html_to_text


class _Resp:
    def __init__(self, status=200, text="", data=None, location=None):
        self.status_code, self.text, self._data = status, text, data
        self.headers = {"Location": location} if location else {}
        self.is_redirect = status in (301, 302, 303, 307, 308) and location is not None

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code}")


class _Static(BaseCollector):
    source_type = "test"

    def __init__(self, text):
        super().__init__("https://example.com/page")
        self.text = text

    def fetch_raw(self):
        return self.text


@pytest.fixture(autouse=True)
def allow_robots(monkeypatch):
    monkeypatch.setattr(base, "is_allowed_by_robots", lambda url: True)


# Fixed DNS answers, so tests never do real lookups. Unknown names fail like real DNS would.
FAKE_DNS = {
    "example.com": ["93.184.216.34"],
    "rebind.example": ["93.184.216.34", "10.0.0.5"],  # one public, one private answer
    "internal.example": ["10.0.0.5"],
    "localhost": ["127.0.0.1", "::1"],
    "metadata.google.internal": ["169.254.169.254"],
}


@pytest.fixture(autouse=True)
def fake_dns(monkeypatch):
    def getaddrinfo(host, port, *args, **kwargs):
        try:
            addresses = [str(ipaddress.ip_address(host))]  # an IP literal resolves to itself
        except ValueError:
            if host not in FAKE_DNS:
                raise socket.gaierror(f"unknown host {host}") from None
            addresses = FAKE_DNS[host]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, port or 0)) for a in addresses]

    monkeypatch.setattr(base.socket, "getaddrinfo", getaddrinfo)


@pytest.mark.parametrize(
    ("url", "public"),
    [
        ("https://example.com/pricing", True),
        ("http://93.184.216.34/", True),
        ("http://127.0.0.1:8000/health", False),
        ("http://localhost/", False),
        ("http://169.254.169.254/computeMetadata/v1/", False),  # cloud metadata server
        ("http://metadata.google.internal/", False),
        ("http://10.0.0.5/", False),
        ("http://192.168.1.1/admin", False),
        ("http://[::1]/", False),
        ("http://internal.example/", False),
        ("http://rebind.example/", False),  # any private answer is enough to refuse
        ("http://no-such-host.example/", False),
        ("file:///etc/passwd", False),
        ("ftp://example.com/", False),
        ("https:///no-host", False),
        ("not a url", False),
    ],
)
def test_is_public_http_url(url, public):
    # Users type source URLs, and the backend fetches them from inside Cloud Run.
    assert base.is_public_http_url(url) is public


def test_collect_refuses_internal_addresses_before_fetching():
    collector = _Static("secret internal page")
    collector.url = "http://169.254.169.254/computeMetadata/v1/"
    with pytest.raises(PermissionError, match="not a public web address"):
        collector.collect(None)


def test_get_does_not_follow_redirects_to_internal_addresses(monkeypatch):
    requested = []

    def fake_get(url, **kwargs):
        requested.append(url)
        return _Resp(302, location="http://169.254.169.254/computeMetadata/v1/")

    monkeypatch.setattr(base.requests, "get", fake_get)
    with pytest.raises(PermissionError, match="not a public web address"):
        PricingCollector("https://example.com/pricing")._get()
    assert requested == ["https://example.com/pricing"]  # the internal address was never fetched


def test_get_follows_redirects_between_public_addresses(monkeypatch):
    pages = {
        "https://example.com/pricing": _Resp(301, location="/plans"),
        "https://example.com/plans": _Resp(200, "plans page"),
    }
    monkeypatch.setattr(base.requests, "get", lambda url, **kw: pages[url])
    assert PricingCollector("https://example.com/pricing")._get().text == "plans page"


def test_get_gives_up_on_redirect_loops(monkeypatch):
    monkeypatch.setattr(base.requests, "get", lambda url, **kw: _Resp(302, location="https://example.com/loop"))
    with pytest.raises(requests.TooManyRedirects):
        PricingCollector("https://example.com/pricing")._get()


class _Route:
    """The two methods of Playwright's Route that the guard uses."""

    def __init__(self, url):
        self.request = type("Request", (), {"url": url})()
        self.outcome = None

    def abort(self, *args):
        self.outcome = "aborted"

    def continue_(self, *args, **kwargs):
        self.outcome = "continued"


@pytest.mark.parametrize(
    ("url", "outcome"),
    [
        ("https://example.com/app.js", "continued"),
        ("http://169.254.169.254/computeMetadata/v1/", "aborted"),
        ("http://localhost:8000/", "aborted"),
        ("data:image/png;base64,AAAA", "continued"),  # inline content, no network
    ],
)
def test_browser_guard_blocks_requests_to_internal_addresses(url, outcome):
    # Chromium follows redirects and loads a page's scripts/images itself, so each of its
    # requests is checked too, not just the first URL.
    route = _Route(url)
    base.block_non_public_requests(route)
    assert route.outcome == outcome


def test_collect_normalizes_and_hashes():
    first = _Static("  Hello\n\n World  ").collect(None)
    assert first.normalized_content == "hello world"
    assert len(first.content_hash) == 64
    assert _Static("hello world").collect(first.content_hash) is None  # same content -> no change
    assert _Static("hello there").collect(first.content_hash) is not None


def test_collect_rejects_empty_pages():
    with pytest.raises(ValueError):
        _Static("   \n ").collect(None)


def test_collect_respects_robots(monkeypatch):
    monkeypatch.setattr(base, "is_allowed_by_robots", lambda url: False)
    with pytest.raises(PermissionError):
        _Static("content").collect(None)


def test_robots_parsing_and_fail_open(monkeypatch):
    base._robots_cache.clear()
    responses = {
        "https://blocked.example/robots.txt": _Resp(200, "User-agent: *\nDisallow: /private"),
        "https://missing.example/robots.txt": _Resp(404),
        "https://forbidden.example/robots.txt": _Resp(403),
    }

    def fake_get(url, **kwargs):
        if url == "https://down.example/robots.txt":
            raise requests.ConnectionError("down")
        return responses[url]

    monkeypatch.undo()  # restore the real is_allowed_by_robots replaced by the autouse fixture
    monkeypatch.setattr(base.requests, "get", fake_get)
    assert base.is_allowed_by_robots("https://blocked.example/public")
    assert not base.is_allowed_by_robots("https://blocked.example/private/x")
    assert base.is_allowed_by_robots("https://missing.example/anything")
    assert base.is_allowed_by_robots("https://forbidden.example/anything")
    assert base.is_allowed_by_robots("https://down.example/anything")


def test_robots_cache_expires(monkeypatch):
    monkeypatch.undo()
    base._robots_cache.clear()
    calls = []

    def fake_get(url, **kwargs):
        calls.append(url)
        return _Resp(404)

    monkeypatch.setattr(base.requests, "get", fake_get)
    clock = [1000.0]
    monkeypatch.setattr(base.time, "monotonic", lambda: clock[0])
    base.is_allowed_by_robots("https://cache.example/a")
    base.is_allowed_by_robots("https://cache.example/b")
    assert len(calls) == 1
    clock[0] += base.ROBOTS_CACHE_TTL_SECONDS + 1
    base.is_allowed_by_robots("https://cache.example/c")
    assert len(calls) == 2


def test_get_retries_then_raises(monkeypatch):
    attempts = []

    def fake_get(url, **kwargs):
        attempts.append(url)
        return _Resp(503)

    monkeypatch.setattr(base.requests, "get", fake_get)
    monkeypatch.setattr(base.time, "sleep", lambda s: None)
    with pytest.raises(requests.HTTPError):
        PricingCollector("https://example.com/pricing")._get()
    assert len(attempts) == 3


def test_static_collector_strips_boilerplate(monkeypatch):
    html = (
        "<html><head><style>.x{}</style><script>track()</script></head><body>"
        "<nav>Home About</nav><h1>Pricing</h1><p>Pro $49</p><footer>© 2026</footer></body></html>"
    )
    monkeypatch.setattr(base.requests, "get", lambda url, **kw: _Resp(200, html))
    assert PricingCollector("https://example.com/pricing").fetch_raw() == "Pricing Pro $49"


def test_html_to_text_handles_garbage():
    assert html_to_text("") == ""
    assert html_to_text("<div><p>unclosed") == "unclosed"
    assert html_to_text("plain text") == "plain text"


def test_hn_queries_are_url_encoded_and_counts_excluded(monkeypatch):
    urls = []

    def fake_get(url, **kwargs):
        urls.append(url)
        return _Resp(200, data={"hits": [
            {"objectID": "1", "title": "AT&T launches thing", "url": "https://x.example/1", "points": 99},
            {"objectID": "1", "title": "AT&T launches thing", "url": "https://x.example/1", "points": 99},
            {"objectID": "2", "comment_text": "<p>switching from <i>Q&A #1</i></p>", "story_url": "https://x.example/2"},
            {"objectID": "3", "title": ""},
        ]})

    monkeypatch.setattr(base.requests, "get", fake_get)
    text = CommunityCollector("Q&A #1 Corp").fetch_raw()

    queries = [parse_qs(urlparse(u).query)["query"][0] for u in urls]
    assert queries == ["Q&A #1 Corp alternative", "switching from Q&A #1 Corp"]
    assert all(urlparse(u).path.endswith("/search_by_date") for u in urls)
    assert "points" not in text and "99" not in text
    assert text.count("AT&T launches thing") == 1  # de-duplicated by objectID
    assert "switching from Q&A #1" in text and "<p>" not in text


def test_news_collector_single_query(monkeypatch):
    urls = []
    monkeypatch.setattr(base.requests, "get", lambda url, **kw: urls.append(url) or _Resp(200, data={"hits": []}))
    assert NewsCollector("Vanta").fetch_raw() == ""
    assert len(urls) == 1 and parse_qs(urlparse(urls[0]).query)["tags"] == ["story"]


def test_hn_collectors_check_robots_for_the_api_host():
    assert urlparse(NewsCollector("x")._robots_check_url()).netloc == "hn.algolia.com"


def test_registry_covers_schema_source_types():
    assert set(COLLECTOR_BY_SOURCE_TYPE) == {
        "pricing", "feature", "job_posting", "news", "community", "review", "general"
    }
    for source_type, cls in COLLECTOR_BY_SOURCE_TYPE.items():
        assert cls.source_type == source_type


class _NeverQuietPage:
    """A page with a chat widget or analytics that keeps the network busy forever: waiting
    for "networkidle" times out, but the content is there once the DOM has loaded."""

    def __init__(self):
        self.waits = []

    def route(self, pattern, handler):
        pass

    def goto(self, url, wait_until=None, timeout=None):
        self.waits.append(("goto", wait_until))
        if wait_until == "networkidle":
            raise PlaywrightTimeoutError("network never went idle")

    def wait_for_load_state(self, state, timeout=None):
        self.waits.append(("wait", state, timeout))
        raise PlaywrightTimeoutError("network never went idle")

    def content(self):
        return "<html><body>Pro $49/month</body></html>"


def test_rendering_a_page_that_never_goes_quiet_still_returns_it(monkeypatch):
    # Waiting for "networkidle" timed out on pages that poll forever, so their
    # source failed every run even though the content had loaded.

    page = _NeverQuietPage()

    @contextmanager
    def fake_chromium():
        yield type("Browser", (), {"new_page": lambda self, **kw: page})()

    monkeypatch.setattr(base, "chromium", fake_chromium)
    assert "Pro $49/month" in base.render_with_playwright("https://rival.example/pricing")
    assert page.waits[0] == ("goto", "domcontentloaded")
    assert page.waits[1][:2] == ("wait", "networkidle")
    assert page.waits[1][2] <= base.SETTLE_WAIT_MS  # a short, bounded settle wait
