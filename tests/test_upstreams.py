"""Outside services can be pointed at a local fake (the end-to-end tests do), and fixture sites
on 127.0.0.1 can be fetched locally without reopening the SSRF guard (find.md #7) in production."""

from backend.collectors import base
from backend.settings import env_url


def test_env_url_defaults_and_override(monkeypatch):
    monkeypatch.delenv("SOME_SERVICE_URL", raising=False)
    assert env_url("SOME_SERVICE_URL", "https://real.example/api") == "https://real.example/api"
    monkeypatch.setenv("SOME_SERVICE_URL", "http://127.0.0.1:9999/fake")
    assert env_url("SOME_SERVICE_URL", "https://real.example/api") == "http://127.0.0.1:9999/fake"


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
