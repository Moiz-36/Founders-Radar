"""Market data: stock price parsing/caching, funding extraction guard rails, the two API
endpoints, and funding_rounds RLS."""

import threading
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from backend import main
from backend.db.models import Competitor, FundingRoundRow
from backend.discovery.search import SearchResult
from backend.market import funding, stocks
from backend.market.stocks import PriceHistory, PricePoint
from tests.conftest import as_user

client = TestClient(main.app)

# --- stocks.py -----------------------------------------------------------------------------

DAY = 86_400
T0 = 1_763_337_600  # 2025-11-17 00:00 UTC


def yahoo_payload(closes, currency="USD"):
    return {"chart": {"result": [{
        "meta": {"currency": currency},
        "timestamp": [T0 + i * DAY for i in range(len(closes))],
        "indicators": {"quote": [{"close": closes}]},
    }], "error": None}}


class _Resp:
    def __init__(self, status=200, data=None):
        self.status_code, self._data = status, data

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


@pytest.fixture(autouse=True)
def clear_stock_cache():
    stocks._cache.clear()
    yield
    stocks._cache.clear()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("msft", "MSFT"), (" $okta ", "OKTA"), ("brk-b", "BRK-B"), ("ry.to", "RY.TO"), ("^gspc", None),
     ("", None), (None, None), ("drop table;", None), ("A" * 16, None), ("ab cd", None)],
)
def test_normalize_ticker(raw, expected):
    assert stocks.normalize_ticker(raw) == expected


def test_parse_skips_nulls_and_sorts():
    history = stocks._parse("X", yahoo_payload([10.0, None, 12.123456, 11.0], currency="EUR"))
    assert history.currency == "EUR"
    assert [p.close for p in history.points] == [10.0, 12.1235, 11.0]
    assert history.points[0].date == date(2025, 11, 17)


@pytest.mark.parametrize(
    "payload",
    [{"chart": {"result": None, "error": {"description": "No data found"}}}, {}, yahoo_payload([None, None])],
)
def test_parse_rejects_empty_data(payload):
    with pytest.raises(ValueError):
        stocks._parse("X", payload)


def test_fetch_caches_and_maps_404(monkeypatch):
    calls = []
    monkeypatch.setattr(stocks.requests, "get",
                        lambda url, **kw: calls.append(url) or _Resp(200, yahoo_payload([1.0, 2.0])))
    assert len(stocks.fetch_price_history("msft").points) == 2
    stocks.fetch_price_history("MSFT")
    assert len(calls) == 1  # cached
    monkeypatch.setattr(stocks.requests, "get", lambda url, **kw: _Resp(404))
    with pytest.raises(ValueError, match="Unknown ticker"):
        stocks.fetch_price_history("ZZZZ")
    with pytest.raises(ValueError, match="Not a valid"):
        stocks.fetch_price_history("bad ticker")


# --- funding.py ----------------------------------------------------------------------------

RESULTS = [SearchResult("Acme raises B", "https://news.example/b", "..."),
           SearchResult("Acme seed", "https://news.example/seed", "...")]


def run_find_funding(monkeypatch, llm_output):
    monkeypatch.setattr(funding, "web_search", lambda q, count=5, include_domains=None: RESULTS)
    monkeypatch.setattr(funding, "complete_json", lambda s, u, max_tokens=2048: llm_output)
    return funding.find_funding("Acme", "https://acme.io")


def test_find_funding_keeps_only_cited_well_formed_rounds(monkeypatch):
    profile = run_find_funding(monkeypatch, {"ticker": " acme ", "rounds": [
        {"round": "Series B", "announced_on": "2024-03-15", "amount_usd": "50,000,000",
         "valuation_usd": 400000000, "investors": "Big VC", "source_url": "https://news.example/b"},
        {"round": "Seed", "announced_on": "2021", "amount_usd": 2e6, "source_url": "https://news.example/seed"},
        {"round": "Series C", "amount_usd": 1e8, "source_url": "https://invented.example/c"},  # uncited
        {"round": "", "amount_usd": 1e6, "source_url": "https://news.example/b"},  # unnamed
        {"round": "Series B", "announced_on": "2024-03-15", "source_url": "https://news.example/b"},  # duplicate
        {"round": "Bridge", "amount_usd": -5, "valuation_usd": "lots", "announced_on": "1850-01-01",
         "source_url": "https://news.example/b"},
        "garbage",
    ]})
    assert profile.ticker == "ACME"
    # Undated rounds first (in the order given), then by date.
    assert [r.round for r in profile.rounds] == ["Seed", "Bridge", "Series B"]
    seed, bridge, series_b = profile.rounds
    assert bridge.amount_usd is None and bridge.valuation_usd is None and bridge.announced_on is None
    assert seed.announced_on is None  # "2021" isn't an ISO date — dropped, not guessed
    assert series_b.amount_usd == 50_000_000 and series_b.valuation_usd == 400_000_000
    assert series_b.announced_on == date(2024, 3, 15)


def test_find_funding_handles_empty_and_odd_output(monkeypatch):
    assert run_find_funding(monkeypatch, {}).rounds == []
    profile = run_find_funding(monkeypatch, {"ticker": "not a ticker!", "rounds": None})
    assert profile.ticker is None and profile.rounds == []


# --- API -----------------------------------------------------------------------------------


@pytest.fixture
def company(session, make_company):
    company_id = make_company(name="Acme")
    for name, ticker in (("Public Co", "PUB"), ("Broken Co", "BRKN"), ("Private Co", None)):
        session.add(Competitor(target_company_id=company_id, name=name, website=None, stock_ticker=ticker))
    session.commit()
    return company_id


def competitor(session, name):
    session.expire_all()
    return session.execute(select(Competitor).where(Competitor.name == name)).scalar_one()


def test_stocks_endpoint_reports_failures_per_ticker(company, monkeypatch):
    def fake(ticker):
        if ticker == "BRKN":
            raise ValueError("Unknown ticker symbol: BRKN")
        return PriceHistory(ticker, "USD", [PricePoint(date(2026, 1, 1), 10.0), PricePoint(date(2026, 1, 2), 11.0)])

    monkeypatch.setattr(main, "fetch_price_history", fake)
    body = client.get(f"/market/{company}/stocks").json()
    assert [s["ticker"] for s in body["series"]] == ["PUB"]
    assert body["series"][0]["points"] == [{"date": "2026-01-01", "close": 10.0}, {"date": "2026-01-02", "close": 11.0}]
    assert body["errors"][0]["ticker"] == "BRKN" and "Unknown" in body["errors"][0]["error"]


def test_stocks_endpoint_edge_cases(make_company):
    assert client.get(f"/market/{make_company(name='No tickers')}/stocks").json() == {"series": [], "errors": []}
    assert client.get(f"/market/{uuid.uuid4()}/stocks").status_code == 404
    assert client.get("/market/not-a-uuid/stocks").status_code == 404


def test_funding_refresh_replaces_rounds_and_fills_ticker(session, company, monkeypatch):
    private = competitor(session, "Private Co")
    rounds = [funding.FundingRound("Seed", date(2022, 1, 1), 1e6, None, None, "https://x/1")]
    monkeypatch.setattr(main, "find_funding", lambda name, website: funding.FundingProfile("PRIV", rounds))

    assert client.post(f"/market/competitors/{private.id}/funding").json() == {"rounds": 1, "ticker": "PRIV"}
    rounds = [funding.FundingRound("Series A", date(2023, 1, 1), 5e6, 2e7, "VC", "https://x/2"),
              funding.FundingRound("Series B", None, None, None, None, "https://x/3")]
    client.post(f"/market/competitors/{private.id}/funding")
    stored = session.execute(select(FundingRoundRow.round).order_by(FundingRoundRow.round)).scalars().all()
    assert stored == ["Series A", "Series B"]  # replaced, not appended
    assert competitor(session, "Private Co").funding_checked_at is not None


def test_funding_refresh_never_overwrites_a_user_ticker(session, company, monkeypatch):
    public = competitor(session, "Public Co")
    monkeypatch.setattr(main, "find_funding", lambda name, website: funding.FundingProfile("OTHER", []))
    assert client.post(f"/market/competitors/{public.id}/funding").json()["ticker"] == "PUB"


def test_lookup_missing_funding_checks_only_unchecked_and_survives_failures(session, company, monkeypatch):
    already = competitor(session, "Broken Co")
    already.funding_checked_at = datetime.now(timezone.utc)  # checked recently
    session.commit()
    looked_up = []

    def fake(name, website):
        looked_up.append(name)
        if name == "Public Co":
            raise RuntimeError("search failed")
        return funding.FundingProfile(None, [funding.FundingRound("Seed", None, 1e6, None, None, "https://x/1")])

    monkeypatch.setattr(main, "find_funding", fake)
    main.lookup_missing_funding(company)
    assert sorted(looked_up) == ["Private Co", "Public Co"]  # Broken Co was already checked
    assert competitor(session, "Private Co").funding_checked_at is not None
    assert competitor(session, "Public Co").funding_checked_at is None  # failed: retried next run
    assert session.execute(select(FundingRoundRow.round)).scalars().all() == ["Seed"]


def test_funding_refresh_failure_keeps_old_rounds(session, company, monkeypatch):
    private = competitor(session, "Private Co")
    session.add(FundingRoundRow(competitor_id=private.id, round="Seed", source_url="https://x"))
    session.commit()

    def boom(name, website):
        raise RuntimeError("tavily quota exhausted")

    monkeypatch.setattr(main, "find_funding", boom)
    assert client.post(f"/market/competitors/{private.id}/funding").status_code == 502
    assert session.execute(select(FundingRoundRow.round)).scalars().all() == ["Seed"]
    assert client.post(f"/market/competitors/{uuid.uuid4()}/funding").status_code == 404


# --- RLS -----------------------------------------------------------------------------------


def test_funding_rounds_rls(db_conn, make_user):
    owner, stranger = make_user(), make_user()
    company_id, competitor_id = uuid.uuid4(), uuid.uuid4()
    db_conn.execute("INSERT INTO target_companies (id, name, owner_id) VALUES (%s, 'A', %s)", (company_id, owner))
    db_conn.execute("INSERT INTO competitors (id, target_company_id, name) VALUES (%s, %s, 'C')", (competitor_id, company_id))
    db_conn.execute("INSERT INTO funding_rounds (competitor_id, round, source_url) VALUES (%s, 'Seed', 'u')", (competitor_id,))

    def count():
        return db_conn.execute("SELECT count(*) FROM funding_rounds").fetchone()[0]

    with as_user(db_conn, owner):
        assert count() == 1
        db_conn.execute("UPDATE competitors SET stock_ticker = 'ABC' WHERE id = %s", (competitor_id,))
    with as_user(db_conn, stranger):
        assert count() == 0
    with as_user(db_conn, None, role="anon"):
        assert count() == 0
    db_conn.execute("DELETE FROM competitors WHERE id = %s", (competitor_id,))
    assert count() == 0  # cascades


# --- pricing.py ----------------------------------------------------------------------------

from backend.db.models import PricePlanRow, Snapshot, Source  # noqa: E402
from backend.market import pricing  # noqa: E402


def test_extract_price_plans_normalizes_and_never_guesses(monkeypatch):
    monkeypatch.setattr(pricing, "complete_json", lambda s, u, max_tokens=2048: {"plans": [
        {"plan": "Free", "price": 0, "currency": "eur", "billing_period": "month", "unit": None},
        {"plan": "Pro", "price": "1,200", "currency": "USD", "billing_period": "year", "unit": "Seat"},
        {"plan": "pro", "price": 5},                       # duplicate name, dropped
        {"plan": "Enterprise", "price": "custom", "currency": "dollars", "billing_period": "weekly"},
        {"plan": "", "price": 3},                          # unnamed, dropped
        "not a dict",
    ]})
    plans = pricing.extract_price_plans("Acme", "page text")
    assert [p.plan for p in plans] == ["Free", "Pro", "Enterprise"]
    assert (plans[0].price, plans[0].currency, plans[0].monthly_price) == (0, "EUR", 0)
    assert (plans[1].price, plans[1].monthly_price, plans[1].unit) == (1200, 100, "seat")
    enterprise = plans[2]
    assert (enterprise.price, enterprise.currency, enterprise.billing_period, enterprise.monthly_price) == (
        None, None, None, None)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # find.md #10: European formats used to lose a factor of ~1000 ("1.234,56" -> 1.23456).
        ("1.234,56", 1234.56),
        ("1 234,56", 1234.56),
        ("1 234,56", 1234.56),   # non-breaking space as thousands separator
        ("24,99", 24.99),
        ("1.234", 1234),             # a lone dot with exactly 3 digits after it: thousands
        ("1,234", 1234),
        ("1,234.56", 1234.56),
        ("24.99", 24.99),
        ("1.200.000", 1200000),
        ("€ 49,00", 49),
        ("$1,200/mo", None),         # not just a number: left as "not listed", never guessed
        (24, 24),
        (0, 0),
        ("-5", None),
        (True, None),
        ("custom", None),
    ],
)
def test_price_parsing_understands_european_and_us_formats(raw, expected):
    assert pricing._price(raw) == expected


def test_price_refresh_extracts_only_when_the_page_changed(session, company, monkeypatch):
    private = competitor(session, "Private Co")
    source = Source(competitor_id=private.id, source_type="pricing", url="https://p.co/pricing")
    session.add(source)
    session.flush()
    session.add(Snapshot(source_id=source.id, content="pro $10/month", content_hash="h1"))
    session.commit()
    calls = []

    def fake(name, text):
        calls.append(text)
        return [pricing.PricePlan("Pro", 10, "USD", "month", 10, None)]

    monkeypatch.setattr(main, "extract_price_plans", fake)
    assert client.post(f"/market/competitors/{private.id}/prices").json() == {"plans": 1}
    assert client.post(f"/market/competitors/{private.id}/prices").json() == {"plans": 1}
    assert len(calls) == 1  # unchanged page, not re-extracted

    session.add(Snapshot(source_id=source.id, content="pro $12/month",
                         content_hash="h2", fetched_at=datetime(2030, 1, 1, tzinfo=timezone.utc)))
    session.commit()
    monkeypatch.setattr(main, "extract_price_plans", lambda n, t: [
        pricing.PricePlan("Pro", 12, "USD", "month", 12, None),
        pricing.PricePlan("Team", 30, "USD", "month", 30, "seat")])
    assert client.post(f"/market/competitors/{private.id}/prices").json() == {"plans": 2}
    session.expire_all()
    stored = session.execute(select(PricePlanRow.plan, PricePlanRow.source_hash).order_by(PricePlanRow.position)).all()
    assert stored == [("Pro", "h2"), ("Team", "h2")]  # replaced, not appended


def test_price_refresh_failure_keeps_old_plans(session, company, monkeypatch):
    private = competitor(session, "Private Co")
    source = Source(competitor_id=private.id, source_type="pricing", url="https://p.co/pricing")
    session.add(source)
    session.flush()
    session.add(Snapshot(source_id=source.id, content="new page", content_hash="new"))
    session.add(PricePlanRow(competitor_id=private.id, source_id=source.id, plan="Old", source_hash="old"))
    session.commit()

    def boom(name, text):
        raise RuntimeError("llm down")

    monkeypatch.setattr(main, "extract_price_plans", boom)
    assert client.post(f"/market/competitors/{private.id}/prices").status_code == 502
    session.expire_all()
    assert session.execute(select(PricePlanRow.plan)).scalars().all() == ["Old"]


def test_price_refresh_that_finds_no_plans_keeps_the_old_ones(session, company, monkeypatch):
    # find.md #9: an extraction returning nothing (a rate-limited AI call, a bot wall, a
    # half-loaded page) used to delete the stored plans and leave nothing in their place.
    private = competitor(session, "Private Co")
    source = Source(competitor_id=private.id, source_type="pricing", url="https://p.co/pricing")
    session.add(source)
    session.flush()
    session.add(Snapshot(source_id=source.id, content="captcha page", content_hash="new"))
    session.add(PricePlanRow(competitor_id=private.id, source_id=source.id, plan="Pro", price=10, source_hash="old"))
    session.commit()

    monkeypatch.setattr(main, "extract_price_plans", lambda name, text: [])
    assert client.post(f"/market/competitors/{private.id}/prices").json() == {"plans": 1}
    session.expire_all()
    assert session.execute(select(PricePlanRow.plan)).scalars().all() == ["Pro"]


def test_funding_refresh_that_finds_no_rounds_keeps_the_old_ones(session, company, monkeypatch):
    private = competitor(session, "Private Co")
    session.add(FundingRoundRow(competitor_id=private.id, round="Seed", source_url="https://x"))
    session.commit()

    monkeypatch.setattr(main, "find_funding", lambda name, website: funding.FundingProfile(None, []))
    assert client.post(f"/market/competitors/{private.id}/funding").json()["rounds"] == 1
    session.expire_all()
    assert session.execute(select(FundingRoundRow.round)).scalars().all() == ["Seed"]
    assert competitor(session, "Private Co").funding_checked_at is not None  # still counts as checked


def run_twice_at_once(target):
    """Runs `target` in two threads at once; returns any exceptions they raised."""
    errors = []

    def run():
        try:
            target()
        except Exception as e:  # noqa: BLE001 - collected and asserted on by the test
            errors.append(e)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    return errors


def test_concurrent_price_refreshes_store_one_set_of_plans(session, company, monkeypatch):
    # find.md #2: a "refresh prices" click while the post-run refresh runs (or a double click)
    # used to store every plan twice: both deleted the old rows, then both inserted.
    private = competitor(session, "Private Co")
    source = Source(competitor_id=private.id, source_type="pricing", url="https://p.co/pricing")
    session.add(source)
    session.flush()
    session.add(Snapshot(source_id=source.id, content="pro $10/month", content_hash="h1"))
    session.commit()
    both_extracted = threading.Barrier(2, timeout=10)

    def fake(name, text):
        both_extracted.wait()  # neither writes until both have their result
        return [pricing.PricePlan("Pro", 10, "USD", "month", 10, None),
                pricing.PricePlan("Team", 30, "USD", "month", 30, "seat")]

    monkeypatch.setattr(main, "extract_price_plans", fake)
    private_id = str(private.id)  # read once: two threads must not reload it through the test's session
    assert run_twice_at_once(lambda: main.refresh_competitor_prices(private_id)) == []
    session.expire_all()
    assert sorted(session.execute(select(PricePlanRow.plan)).scalars().all()) == ["Pro", "Team"]


def test_concurrent_funding_refreshes_store_one_set_of_rounds(session, company, monkeypatch):
    # find.md #3: same race for funding rounds.
    private = competitor(session, "Private Co")
    both_looked_up = threading.Barrier(2, timeout=10)

    def fake(name, website):
        both_looked_up.wait()
        return funding.FundingProfile(None, [
            funding.FundingRound("Seed", date(2022, 1, 1), 1e6, None, None, "https://x/1"),
            funding.FundingRound("Series A", date(2023, 1, 1), 5e6, None, None, "https://x/2")])

    monkeypatch.setattr(main, "find_funding", fake)
    private_id = str(private.id)  # read once: two threads must not reload it through the test's session
    assert run_twice_at_once(lambda: main.refresh_competitor_funding(private_id)) == []
    session.expire_all()
    assert sorted(session.execute(select(FundingRoundRow.round)).scalars().all()) == ["Seed", "Series A"]


def test_price_plans_rls(db_conn, make_user):
    owner, stranger = make_user(), make_user()
    company_id, competitor_id, source_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    db_conn.execute("INSERT INTO target_companies (id, name, owner_id) VALUES (%s, 'A', %s)", (company_id, owner))
    db_conn.execute("INSERT INTO competitors (id, target_company_id, name) VALUES (%s, %s, 'C')", (competitor_id, company_id))
    db_conn.execute("INSERT INTO sources (id, competitor_id, source_type, url) VALUES (%s, %s, 'pricing', 'u')",
                    (source_id, competitor_id))
    db_conn.execute("INSERT INTO price_plans (competitor_id, source_id, plan, source_hash) VALUES (%s, %s, 'Pro', 'h')",
                    (competitor_id, source_id))

    def count():
        return db_conn.execute("SELECT count(*) FROM price_plans").fetchone()[0]

    with as_user(db_conn, owner):
        assert count() == 1
    with as_user(db_conn, stranger):
        assert count() == 0
    with as_user(db_conn, None, role="anon"):
        assert count() == 0
    db_conn.execute("DELETE FROM competitors WHERE id = %s", (competitor_id,))
    assert count() == 0  # cascades


def test_price_endpoint_fails_fast_instead_of_outliving_the_frontend(session, company, monkeypatch):
    # The real extraction path, with Groq rate-limited for longer than the route can wait.
    import httpx
    from openai import RateLimitError

    from backend import llm

    private = competitor(session, "Private Co")
    source = Source(competitor_id=private.id, source_type="pricing", url="https://p.co/pricing")
    session.add(source)
    session.flush()
    session.add(Snapshot(source_id=source.id, content="pro $10/month", content_hash="h1"))
    session.commit()
    sleeps = []
    monkeypatch.setattr(llm.time, "sleep", sleeps.append)

    def limited(system_prompt, user_message, max_tokens):
        response = httpx.Response(429, request=httpx.Request("POST", "https://api.groq.com"))
        raise RateLimitError("try again in 50s", response=response, body=None)

    monkeypatch.setattr(llm, "_complete_json_once", limited)
    assert client.post(f"/market/competitors/{private.id}/prices").status_code == 502
    assert client.post(f"/market/competitors/{private.id}/funding").status_code == 502
    assert sleeps == []


# --- find.md #20: no database transaction held open across slow AI calls ---------------------


def open_transactions(db_conn) -> int:
    """Other connections to the test database sitting inside an unfinished transaction."""
    return db_conn.execute(
        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
        "AND state LIKE 'idle in transaction%' AND pid <> pg_backend_pid()"
    ).fetchone()[0]


def test_post_run_funding_lookup_holds_no_transaction_during_the_ai_call(session, company, db_conn, monkeypatch):
    session.rollback()  # the test's own session must not count
    seen = []

    def fake(name, website):
        seen.append(open_transactions(db_conn))
        return funding.FundingProfile(None, [funding.FundingRound("Seed", None, 1e6, None, None, "https://x/1")])

    monkeypatch.setattr(main, "find_funding", fake)
    main.lookup_missing_funding(company)
    assert len(seen) == 3 and seen == [0, 0, 0]


def test_post_run_price_refresh_holds_no_transaction_during_the_ai_call(session, company, db_conn, monkeypatch):
    for name in ("Private Co", "Public Co"):
        c = competitor(session, name)
        source = Source(competitor_id=c.id, source_type="pricing", url=f"https://{c.id}.co/pricing")
        session.add(source)
        session.flush()
        session.add(Snapshot(source_id=source.id, content=f"{name} pro $10/month", content_hash=f"h-{name}"))
    session.commit()
    seen = []

    def fake(name, text):
        seen.append(open_transactions(db_conn))
        return [pricing.PricePlan("Pro", 10, "USD", "month", 10, None)]

    monkeypatch.setattr(main, "extract_price_plans", fake)
    main.refresh_company_prices(company)
    assert len(seen) == 2 and seen == [0, 0]
    session.expire_all()
    assert session.execute(select(func.count()).select_from(PricePlanRow)).scalar_one() == 2


def test_database_pool_waits_a_bounded_time_for_a_connection():
    from backend.db.session import engine

    assert engine.pool.timeout() <= 10  # fail fast instead of hanging a request for 30s
    assert engine.pool.size() >= 5


# --- find.md #33: a competitor deleted mid-refresh is "not found", not "extraction failed" ---


def delete_competitor_during(db_conn, competitor_id, result):
    def fake(*_args):
        db_conn.execute("DELETE FROM competitors WHERE id = %s", (competitor_id,))
        return result
    return fake


def test_funding_refresh_of_a_competitor_deleted_meanwhile_is_404(session, company, db_conn, monkeypatch):
    private = competitor(session, "Private Co")
    session.rollback()
    monkeypatch.setattr(main, "find_funding", delete_competitor_during(
        db_conn, private.id, funding.FundingProfile(None, [funding.FundingRound("Seed", None, 1, None, None, "u")])))
    assert client.post(f"/market/competitors/{private.id}/funding").status_code == 404


def test_price_refresh_of_a_competitor_deleted_meanwhile_is_404(session, company, db_conn, monkeypatch):
    private = competitor(session, "Private Co")
    source = Source(competitor_id=private.id, source_type="pricing", url="https://p.co/pricing")
    session.add(source)
    session.flush()
    session.add(Snapshot(source_id=source.id, content="pro $10/month", content_hash="h1"))
    session.commit()
    monkeypatch.setattr(main, "extract_price_plans", delete_competitor_during(
        db_conn, private.id, [pricing.PricePlan("Pro", 10, "USD", "month", 10, None)]))
    assert client.post(f"/market/competitors/{private.id}/prices").status_code == 404


def test_latest_snapshot_is_deterministic_when_two_share_a_timestamp(session, company):
    # find.md #32: ordering by fetched_at alone let a tie pick either snapshot.
    private = competitor(session, "Private Co")
    source = Source(competitor_id=private.id, source_type="pricing", url="https://p.co/pricing")
    session.add(source)
    session.flush()
    at = datetime(2030, 1, 1, tzinfo=timezone.utc)
    high, low = uuid.UUID(int=2**128 - 1), uuid.UUID(int=1)
    for order in ((high, low), (low, high)):  # whichever order they were written in
        session.execute(Snapshot.__table__.delete().where(Snapshot.source_id == source.id))
        for snapshot_id in order:
            session.add(Snapshot(id=snapshot_id, source_id=source.id, content="x",
                                 content_hash="h-high" if snapshot_id == high else "h-low", fetched_at=at))
            session.flush()
        session.commit()
        assert [h for _, h, _ in main._latest_pricing_snapshots(private.id)] == ["h-high"]


# --- find.md #26: a pricing page with no plans isn't sent to the AI again ---------------------


def test_a_pricing_page_with_no_plans_is_not_re_extracted_until_it_changes(session, company, monkeypatch):
    private = competitor(session, "Private Co")
    source = Source(competitor_id=private.id, source_type="pricing", url="https://p.co/pricing")
    session.add(source)
    session.flush()
    session.add(Snapshot(source_id=source.id, content="talk to sales", content_hash="h1"))
    session.commit()
    calls = []
    monkeypatch.setattr(main, "extract_price_plans", lambda name, text: calls.append(text) or [])

    main.refresh_company_prices(company)
    main.refresh_company_prices(company)
    assert calls == ["talk to sales"]

    session.add(Snapshot(source_id=source.id, content="pro $9", content_hash="h2",
                         fetched_at=datetime(2030, 1, 1, tzinfo=timezone.utc)))
    session.commit()
    main.refresh_company_prices(company)
    assert calls == ["talk to sales", "pro $9"]


def test_a_failed_extraction_is_retried_next_time(session, company, monkeypatch):
    # Only a real "found nothing" is remembered; an AI error must not be.
    private = competitor(session, "Private Co")
    source = Source(competitor_id=private.id, source_type="pricing", url="https://p.co/pricing")
    session.add(source)
    session.flush()
    session.add(Snapshot(source_id=source.id, content="pro $9", content_hash="h1"))
    session.commit()
    calls = []

    def flaky(name, text):
        calls.append(text)
        if len(calls) == 1:
            raise RuntimeError("llm down")
        return []

    monkeypatch.setattr(main, "extract_price_plans", flaky)
    main.refresh_company_prices(company)
    main.refresh_company_prices(company)
    assert len(calls) == 2


# --- find.md #27: funding is checked again after a while ----------------------------------------


def test_funding_is_rechecked_after_30_days(session, company, monkeypatch):
    now = datetime.now(timezone.utc)
    stale, fresh, today = (competitor(session, n) for n in ("Private Co", "Public Co", "Broken Co"))
    stale.funding_checked_at = now - main.FUNDING_RECHECK_AFTER - timedelta(days=1)
    fresh.funding_checked_at = now - timedelta(days=1)
    today.funding_checked_at = now
    session.commit()
    looked_up = []
    monkeypatch.setattr(main, "find_funding", lambda name, website: looked_up.append(name) or funding.FundingProfile(None, []))
    main.lookup_missing_funding(company)
    assert looked_up == ["Private Co"]


# --- find.md #28: a ticker filled in automatically can be corrected automatically --------------


def test_an_automatic_ticker_is_corrected_by_a_later_lookup(session, company, monkeypatch):
    private = competitor(session, "Private Co")
    session.rollback()
    for ticker in ("WRONG", "RIGHT"):
        monkeypatch.setattr(main, "find_funding", lambda name, website, t=ticker: funding.FundingProfile(t, []))
        client.post(f"/market/competitors/{private.id}/funding")
    assert competitor(session, "Private Co").stock_ticker == "RIGHT"

    # A lookup that finds no ticker (a search glitch) doesn't erase it.
    monkeypatch.setattr(main, "find_funding", lambda name, website: funding.FundingProfile(None, []))
    client.post(f"/market/competitors/{private.id}/funding")
    assert competitor(session, "Private Co").stock_ticker == "RIGHT"


def test_a_ticker_the_user_typed_is_never_replaced(session, db_conn, make_user, monkeypatch):
    owner = make_user()
    company_id, competitor_id = uuid.uuid4(), uuid.uuid4()
    db_conn.execute("INSERT INTO target_companies (id, name, owner_id) VALUES (%s, 'A', %s)", (company_id, owner))
    db_conn.execute("INSERT INTO competitors (id, target_company_id, name) VALUES (%s, %s, 'C')", (competitor_id, company_id))
    monkeypatch.setattr(main, "find_funding", lambda name, website: funding.FundingProfile("AUTO", []))
    client.post(f"/market/competitors/{competitor_id}/funding")
    with as_user(db_conn, owner):  # the founder corrects it in the app
        db_conn.execute("UPDATE competitors SET stock_ticker = 'MINE' WHERE id = %s", (competitor_id,))
    monkeypatch.setattr(main, "find_funding", lambda name, website: funding.FundingProfile("OTHER", []))
    client.post(f"/market/competitors/{competitor_id}/funding")
    assert db_conn.execute("SELECT stock_ticker FROM competitors WHERE id = %s", (competitor_id,)).fetchone()[0] == "MINE"


def test_plans_near_the_bottom_of_a_long_pricing_page_are_kept(monkeypatch):
    # find.md #29: everything after the first 9,000 characters used to be dropped.
    filler = "feature comparison row. " * 500  # ~12,000 characters
    page = f"starter $9 per month. {filler} enterprise $99 per month."
    seen = []

    def fake(system, user, max_tokens=2048):
        seen.append(user)
        plans = []
        if "starter $9" in user:
            plans.append({"plan": "Starter", "price": 9, "currency": "USD", "billing_period": "month"})
        if "enterprise $99" in user:
            plans.append({"plan": "Enterprise", "price": 99, "currency": "USD", "billing_period": "month"})
        return {"plans": plans}

    monkeypatch.setattr(pricing, "complete_json", fake)
    plans = pricing.extract_price_plans("Acme", page)
    assert [p.plan for p in plans] == ["Starter", "Enterprise"]
    assert all(len(u) < pricing.MAX_PAGE_CHARS + 500 for u in seen)  # each prompt stays bounded


def test_a_short_pricing_page_is_one_ai_call(monkeypatch):
    calls = []
    monkeypatch.setattr(pricing, "complete_json", lambda s, u, max_tokens=2048: calls.append(u) or {"plans": []})
    pricing.extract_price_plans("Acme", "pro $10 per month")
    assert len(calls) == 1


def test_a_ticker_the_user_removed_stays_removed(session, db_conn, make_user, monkeypatch):
    # The founder deletes a wrong automatic ticker (e.g. a private company matched to a listed
    # namesake). The next lookup, including the 30-day recheck, must not put it back.
    owner = make_user()
    company_id, competitor_id = uuid.uuid4(), uuid.uuid4()
    db_conn.execute("INSERT INTO target_companies (id, name, owner_id) VALUES (%s, 'A', %s)", (company_id, owner))
    db_conn.execute("INSERT INTO competitors (id, target_company_id, name) VALUES (%s, %s, 'C')", (competitor_id, company_id))
    monkeypatch.setattr(main, "find_funding", lambda name, website: funding.FundingProfile("AUTO", []))
    client.post(f"/market/competitors/{competitor_id}/funding")
    with as_user(db_conn, owner):
        db_conn.execute("UPDATE competitors SET stock_ticker = NULL WHERE id = %s", (competitor_id,))
    client.post(f"/market/competitors/{competitor_id}/funding")
    assert db_conn.execute("SELECT stock_ticker FROM competitors WHERE id = %s", (competitor_id,)).fetchone()[0] is None

    # Typing one in again later is still the founder's choice.
    with as_user(db_conn, owner):
        db_conn.execute("UPDATE competitors SET stock_ticker = 'MINE' WHERE id = %s", (competitor_id,))
    client.post(f"/market/competitors/{competitor_id}/funding")
    assert db_conn.execute("SELECT stock_ticker FROM competitors WHERE id = %s", (competitor_id,)).fetchone()[0] == "MINE"
