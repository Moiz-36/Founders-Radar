"""backend/llm.py: waiting out Groq's per-minute rate limit instead of failing on the first 429."""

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
