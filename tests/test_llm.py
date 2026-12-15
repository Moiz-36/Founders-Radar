"""backend/llm.py: waiting out Groq's per-minute rate limit instead of failing on the first 429."""

import types

import httpx
import pytest
from openai import RateLimitError

from backend import llm


def rate_limit_error(message: str, retry_after: str | None = None) -> RateLimitError:
    headers = {"retry-after": retry_after} if retry_after else {}
    response = httpx.Response(429, headers=headers, request=httpx.Request("POST", "https://api.groq.com"))
    return RateLimitError(message, response=response, body=None)


def test_wait_comes_from_header_or_message_and_is_capped():
    assert llm._rate_limit_wait(rate_limit_error("x", retry_after="12")) == 13
    assert llm._rate_limit_wait(rate_limit_error("Please try again in 40.62s. Need more")) == pytest.approx(41.62)
    assert llm._rate_limit_wait(rate_limit_error("try again in 2m3s")) == llm.MAX_RATE_LIMIT_WAIT_SECONDS
    assert llm._rate_limit_wait(rate_limit_error("no hint")) == 20.0


def test_complete_json_retries_rate_limits_then_succeeds(monkeypatch):
    calls, sleeps = [], []
    monkeypatch.setattr(llm.time, "sleep", sleeps.append)

    def flaky(system_prompt, user_message, max_tokens):
        calls.append(1)
        if len(calls) < 3:
            raise rate_limit_error("try again in 5s")
        return {"ok": True}

    monkeypatch.setattr(llm, "_complete_json_once", flaky)
    assert llm.complete_json("s", "u") == {"ok": True}
    assert sleeps == [6.0, 6.0]


def test_complete_json_gives_up_after_the_retry_budget(monkeypatch):
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)

    def always_limited(system_prompt, user_message, max_tokens):
        raise rate_limit_error("try again in 1s")

    monkeypatch.setattr(llm, "_complete_json_once", always_limited)
    with pytest.raises(RateLimitError):
        llm.complete_json("s", "u")


def test_wait_budget_fails_fast_when_groq_asks_for_too_long(monkeypatch):
    # find.md #12: the price/funding routes give up after 60s, but a rate-limited call could
    # sleep 3 x 65s and then save anyway, so a retry click started an overlapping job.
    sleeps = []
    monkeypatch.setattr(llm.time, "sleep", sleeps.append)

    def limited(system_prompt, user_message, max_tokens):
        raise rate_limit_error("try again in 40s")

    monkeypatch.setattr(llm, "_complete_json_once", limited)
    with llm.wait_budget(30), pytest.raises(RateLimitError):
        llm.complete_json("s", "u")
    assert sleeps == []  # didn't wait at all: 41s would never fit


def test_wait_budget_allows_short_waits_until_it_runs_out(monkeypatch):
    sleeps = []
    monkeypatch.setattr(llm.time, "sleep", sleeps.append)

    def limited(system_prompt, user_message, max_tokens):
        raise rate_limit_error("try again in 5s")

    monkeypatch.setattr(llm, "_complete_json_once", limited)
    with llm.wait_budget(15), pytest.raises(RateLimitError):
        llm.complete_json("s", "u")
    assert sleeps == [6.0, 6.0]  # a third 6s wait would pass 15s


def test_without_a_budget_long_waits_still_happen(monkeypatch):
    # Background work (after a run) can wait as long as Groq asks.
    sleeps = []
    monkeypatch.setattr(llm.time, "sleep", sleeps.append)
    calls = []

    def limited_once(system_prompt, user_message, max_tokens):
        calls.append(1)
        if len(calls) == 1:
            raise rate_limit_error("try again in 50s")
        return {"ok": True}

    monkeypatch.setattr(llm, "_complete_json_once", limited_once)
    assert llm.complete_json("s", "u") == {"ok": True}
    assert sleeps == [51.0]


class _FakeStreamClient:
    """get_client() stand-in: each create() call takes the next item; an exception is raised,
    a list of strings is streamed as chunks."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.chat = self
        self.completions = self

    def with_options(self, **kwargs):
        return self

    def create(self, **kwargs):
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return iter(
            types.SimpleNamespace(choices=[types.SimpleNamespace(delta=types.SimpleNamespace(content=text))])
            for text in outcome
        )


def test_chat_stream_waits_out_a_short_rate_limit(monkeypatch):
    # find.md #18: chat failed outright on the first 429 even when Groq asked for a few seconds.
    sleeps = []
    monkeypatch.setattr(llm.time, "sleep", sleeps.append)
    client = _FakeStreamClient(rate_limit_error("try again in 3s"), ["Hel", "lo"])
    monkeypatch.setattr(llm, "get_client", lambda: client)
    assert "".join(llm.stream_text([], max_tokens=10, max_wait_seconds=20)) == "Hello"
    assert sleeps == [4.0]


def test_chat_stream_does_not_wait_longer_than_its_budget(monkeypatch):
    sleeps = []
    monkeypatch.setattr(llm.time, "sleep", sleeps.append)
    monkeypatch.setattr(llm, "get_client", lambda: _FakeStreamClient(rate_limit_error("try again in 40s")))
    with pytest.raises(RateLimitError):
        list(llm.stream_text([], max_tokens=10, max_wait_seconds=20))
    assert sleeps == []


def _real_client_answering_429(monkeypatch, retry_after: str) -> list[httpx.Request]:
    """get_client() returns a real OpenAI client whose HTTP layer always answers 429. The SDK's
    own retry logic then runs for real, which the fake clients above skip."""
    from openai import OpenAI

    requests_seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests_seen.append(request)
        return httpx.Response(429, headers={"retry-after": retry_after},
                              json={"error": {"message": f"Rate limit reached. Please try again in {retry_after}s."}})

    client = OpenAI(api_key="x", base_url="http://groq.test/v1", http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(llm, "get_client", lambda: client)
    return requests_seen


def test_chat_stream_budget_is_not_spent_inside_the_sdk(monkeypatch):
    # Found by the end-to-end tests: the OpenAI SDK retries a 429 twice by itself, sleeping for
    # Groq's retry-after (up to 60s) each time, before stream_text's own 20s budget is checked.
    # A chat user then waited about a minute for "the AI is busy".
    sleeps = []
    monkeypatch.setattr(llm.time, "sleep", sleeps.append)
    requests_seen = _real_client_answering_429(monkeypatch, "30")
    with pytest.raises(RateLimitError):
        list(llm.stream_text([{"role": "user", "content": "hi"}], max_tokens=10, max_wait_seconds=20))
    assert len(requests_seen) == 1
    assert sleeps == []


def test_wait_budget_is_not_spent_inside_the_sdk(monkeypatch):
    sleeps = []
    monkeypatch.setattr(llm.time, "sleep", sleeps.append)
    requests_seen = _real_client_answering_429(monkeypatch, "30")
    with llm.wait_budget(20), pytest.raises(RateLimitError):
        llm.complete_json("system", "user")
    assert len(requests_seen) == 1
    assert sleeps == []
