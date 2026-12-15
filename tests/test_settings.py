"""Number settings read from the environment: a typo must not stop the backend starting."""

import pathlib
import re

import pytest

from backend.settings import env_int


@pytest.mark.parametrize("raw, expected", [("7", 7), (" 12 ", 12), ("", 40), ("40/h", 40), ("abc", 40), ("-3", 40), ("2.5", 40)])
def test_env_int_falls_back_to_the_default_on_bad_values(monkeypatch, raw, expected):
    monkeypatch.setenv("SOME_LIMIT", raw)
    assert env_int("SOME_LIMIT", 40) == expected


def test_env_int_uses_the_default_when_unset(monkeypatch):
    monkeypatch.delenv("SOME_LIMIT", raising=False)
    assert env_int("SOME_LIMIT", 40) == 40


def test_env_int_warns_about_a_bad_value(monkeypatch, caplog):
    monkeypatch.setenv("SOME_LIMIT", "40/h")
    with caplog.at_level("WARNING"):
        env_int("SOME_LIMIT", 40)
    assert "SOME_LIMIT" in caplog.text and "40" in caplog.text


def test_no_number_setting_is_parsed_with_a_bare_int():
    backend = pathlib.Path(__file__).resolve().parent.parent / "backend"
    offenders = [str(p) for p in backend.rglob("*.py") if re.search(r"int\(os\.(environ|getenv)", p.read_text(encoding="utf-8"))]
    assert offenders == []
