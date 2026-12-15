"""Every outside service the backend calls (Groq, Tavily, Yahoo, HN) can be pointed somewhere
else with an env var, so the end-to-end tests run against a local fake instead of paying for
real AI and search calls (find.md section 6). With the env var unset, the real URL is used."""

import pytest

from backend import llm
from backend.collectors import base
from backend.discovery import search
from backend.market import stocks


@pytest.mark.parametrize(
    ("getter", "env_name", "default"),
    [
        (llm.groq_base_url, "GROQ_BASE_URL", "https://api.groq.com/openai/v1"),
        (search.tavily_search_url, "TAVILY_SEARCH_URL", "https://api.tavily.com/search"),
        (stocks.yahoo_chart_url, "YAHOO_CHART_URL", "https://query1.finance.yahoo.com/v8/finance/chart/{ticker}"),
        (base.hn_search_by_date_url, "HN_SEARCH_BY_DATE_URL", "https://hn.algolia.com/api/v1/search_by_date"),
    ],
)
def test_upstream_url_defaults_and_override(monkeypatch, getter, env_name, default):
    monkeypatch.delenv(env_name, raising=False)
    assert getter() == default
    monkeypatch.setenv(env_name, "http://127.0.0.1:9999/fake")
    assert getter() == "http://127.0.0.1:9999/fake"


def test_loopback_refused_without_allowlist(monkeypatch):
    monkeypatch.delenv("FETCH_ALLOW_HOSTS", raising=False)
    assert not base.is_public_http_url("http://127.0.0.1:8765/pricing")


def test_allowlisted_host_can_be_fetched_locally(monkeypatch):
    monkeypatch.delenv("K_SERVICE", raising=False)
    monkeypatch.setenv("FETCH_ALLOW_HOSTS", "127.0.0.1")
    assert base.is_public_http_url("http://127.0.0.1:8765/pricing")
    # Only the hosts named, and still only http(s).
    assert not base.is_public_http_url("http://localhost:8765/pricing")
    assert not base.is_public_http_url("http://169.254.169.254/latest/meta-data/")
    assert not base.is_public_http_url("file://127.0.0.1/etc/passwd")


def test_allowlist_ignored_on_cloud_run(monkeypatch):
    # A stray FETCH_ALLOW_HOSTS on the deployed service must not reopen the SSRF hole (#7).
    monkeypatch.setenv("K_SERVICE", "founders-radar-api")
    monkeypatch.setenv("FETCH_ALLOW_HOSTS", "127.0.0.1")
    assert not base.is_public_http_url("http://127.0.0.1:8765/pricing")
