"""find.md section 8: demo mode. One shared, read-only demo account."""

import uuid

import psycopg
import pytest

from tests.conftest import as_user


@pytest.fixture
def demo(db_conn, make_user):
    """The demo user with a company, competitor, source, report, share and widget."""
    uid = make_user("demo@foundersradar.app")
    db_conn.execute("INSERT INTO profiles (id, is_demo) VALUES (%s, true) "
                    "ON CONFLICT (id) DO UPDATE SET is_demo = true", (uid,))
    ids = {k: uuid.uuid4() for k in ("company", "competitor", "source", "report", "widget")}
    q = db_conn.execute
    q("INSERT INTO target_companies (id, name, owner_id) VALUES (%s, 'Demo Co', %s)", (ids["company"], uid))
    q("INSERT INTO competitors (id, target_company_id, name) VALUES (%s, %s, 'Rival')", (ids["competitor"], ids["company"]))
    q("INSERT INTO sources (id, competitor_id, source_type, url) VALUES (%s, %s, 'pricing', 'https://r/p')",
      (ids["source"], ids["competitor"]))
    q("INSERT INTO reports (id, target_company_id, week_start, week_end) VALUES (%s, %s, '2026-01-01', '2026-01-08')",
      (ids["report"], ids["company"]))
    q("INSERT INTO dashboard_widgets (id, owner_id, target_company_id, display, title) VALUES (%s, %s, %s, 'bar', 'W')",
      (ids["widget"], uid, ids["company"]))
    return {"user": uid, **ids}


def test_demo_user_reads_its_own_data(db_conn, demo):
    with as_user(db_conn, demo["user"]):
        for table in ("target_companies", "competitors", "sources", "reports", "dashboard_widgets"):
            assert db_conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 1, table


WRITES = [
    "INSERT INTO target_companies (name, owner_id) VALUES ('x', '{user}')",
    "UPDATE target_companies SET name = 'x' WHERE id = '{company}'",
    "DELETE FROM target_companies WHERE id = '{company}'",
    "INSERT INTO competitors (target_company_id, name) VALUES ('{company}', 'x')",
    "UPDATE competitors SET stock_ticker = 'X' WHERE id = '{competitor}'",
    "DELETE FROM competitors WHERE id = '{competitor}'",
    "INSERT INTO sources (competitor_id, source_type, url) VALUES ('{competitor}', 'pricing', 'u')",
    "UPDATE sources SET url = 'x' WHERE id = '{source}'",
    "DELETE FROM sources WHERE id = '{source}'",
    "UPDATE reports SET visibility = 'public' WHERE id = '{report}'",
    "INSERT INTO report_shares (report_id, email) VALUES ('{report}', 'a@b.c')",
    "INSERT INTO dashboard_widgets (owner_id, target_company_id, display, title) VALUES ('{user}', '{company}', 'bar', 'x')",
    "UPDATE dashboard_widgets SET size = 'large' WHERE id = '{widget}'",
    "DELETE FROM dashboard_widgets WHERE id = '{widget}'",
    "UPDATE profiles SET company_name = 'x' WHERE id = '{user}'",
    "UPDATE profiles SET is_demo = false WHERE id = '{user}'",
]


@pytest.mark.parametrize("statement", WRITES)
def test_demo_user_cannot_write_anything(db_conn, demo, statement):
    with as_user(db_conn, demo["user"]):
        try:
            changed = db_conn.execute(statement.format(**demo)).rowcount
        except psycopg.errors.InsufficientPrivilege:
            return  # refused outright (inserts)
        assert changed == 0  # updates/deletes match no row they're allowed to touch


def test_demo_user_gets_no_paid_actions(db_conn, demo):
    with as_user(db_conn, demo["user"]):
        assert db_conn.execute("SELECT record_action('prices')").fetchone()[0] is False


def test_nobody_can_make_their_own_account_the_demo(db_conn, make_user):
    # Otherwise "Try the demo" could sign visitors into an attacker's account.
    uid = make_user()
    db_conn.execute("INSERT INTO profiles (id) VALUES (%s) ON CONFLICT DO NOTHING", (uid,))
    with as_user(db_conn, uid):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            db_conn.execute("UPDATE profiles SET is_demo = true WHERE id = %s", (uid,))


def test_ordinary_users_still_write_their_own_data(db_conn, make_user):
    uid = make_user()
    with as_user(db_conn, uid):
        db_conn.execute("INSERT INTO target_companies (name, owner_id) VALUES ('Mine', %s)", (uid,))
        db_conn.execute("UPDATE profiles SET company_name = 'Mine' WHERE id = %s", (uid,))


# --- The seed script -----------------------------------------------------------------------

from datetime import datetime, timedelta, timezone  # noqa: E402

from backend.db import demo_seed  # noqa: E402

DEMO_EMAIL = "demo@foundersradar.app"


def counts(db_conn, user_id):
    one = lambda sql: db_conn.execute(sql, (user_id,)).fetchone()[0]  # noqa: E731
    company = "SELECT id FROM target_companies WHERE owner_id = %s"
    return {
        "companies": one("SELECT count(*) FROM target_companies WHERE owner_id = %s"),
        "competitors": one(f"SELECT count(*) FROM competitors WHERE target_company_id IN ({company})"),
        "reports": one(f"SELECT count(*) FROM reports WHERE target_company_id IN ({company})"),
        "signals": one(f"SELECT count(*) FROM signals s JOIN sources so ON so.id = s.source_id "
                       f"JOIN competitors c ON c.id = so.competitor_id WHERE c.target_company_id IN ({company})"),
        "plans": one(f"SELECT count(*) FROM price_plans p JOIN competitors c ON c.id = p.competitor_id "
                     f"WHERE c.target_company_id IN ({company})"),
        "rounds": one(f"SELECT count(*) FROM funding_rounds f JOIN competitors c ON c.id = f.competitor_id "
                      f"WHERE c.target_company_id IN ({company})"),
        "widgets": one("SELECT count(DISTINCT display) FROM dashboard_widgets WHERE owner_id = %s"),
    }


def test_seed_fills_the_demo_account_and_is_safe_to_rerun(session, db_conn, make_user):
    uid = make_user(DEMO_EMAIL)
    demo_seed.seed_demo(session, DEMO_EMAIL)
    first = counts(db_conn, uid)
    demo_seed.seed_demo(session, DEMO_EMAIL.upper())  # re-run: replaced, not duplicated
    assert counts(db_conn, uid) == first
    assert first["companies"] == 1 and first["competitors"] >= 4 and first["reports"] >= 3
    assert first["signals"] >= 8 and first["plans"] >= 6 and first["rounds"] >= 3
    assert first["widgets"] == 12  # one of every display type
    assert db_conn.execute("SELECT is_demo FROM profiles WHERE id = %s", (uid,)).fetchone()[0] is True


def test_seed_dates_look_recent(session, db_conn, make_user):
    uid = make_user(DEMO_EMAIL)
    demo_seed.seed_demo(session, DEMO_EMAIL)
    latest = db_conn.execute("SELECT max(r.created_at) FROM reports r JOIN target_companies t "
                             "ON t.id = r.target_company_id WHERE t.owner_id = %s", (uid,)).fetchone()[0]
    assert datetime.now(timezone.utc) - latest < timedelta(days=8)


def test_every_report_lists_signals_that_exist(session, db_conn, make_user):
    uid = make_user(DEMO_EMAIL)
    demo_seed.seed_demo(session, DEMO_EMAIL)
    missing = db_conn.execute(
        "SELECT count(*) FROM reports r JOIN target_companies t ON t.id = r.target_company_id, "
        "unnest(r.signal_ids) sid WHERE t.owner_id = %s AND NOT EXISTS (SELECT 1 FROM signals WHERE id = sid)",
        (uid,)).fetchone()[0]
    assert missing == 0


def test_seed_needs_the_demo_login_to_exist_first(session):
    with pytest.raises(demo_seed.DemoUserMissing):
        demo_seed.seed_demo(session, "nobody@example.com")


def test_seed_leaves_other_accounts_alone(session, db_conn, make_user, make_company):
    other = make_user()
    make_company(name="Someone else's", owner_id=other)
    make_user(DEMO_EMAIL)
    demo_seed.seed_demo(session, DEMO_EMAIL)
    demo_seed.seed_demo(session, DEMO_EMAIL)
    assert db_conn.execute("SELECT count(*) FROM target_companies WHERE owner_id = %s", (other,)).fetchone()[0] == 1


# --- Backend: runs, sign-in token, chat ------------------------------------------------------

from fastapi.testclient import TestClient  # noqa: E402

from backend import main  # noqa: E402
from tests.test_api import fake_chat  # noqa: E402, F401 - fixture

client = TestClient(main.app)


@pytest.fixture
def seeded(session, make_user):
    uid = make_user(DEMO_EMAIL)
    return uid, demo_seed.seed_demo(session, DEMO_EMAIL)


def test_the_daily_pass_never_runs_the_demo_company(seeded, db_conn, monkeypatch):
    # Its sources are invented; a run would only spend money on funding lookups.
    db_conn.execute("UPDATE reports SET created_at = now() - interval '30 days'")
    db_conn.execute("UPDATE sources SET last_checked_at = now() - interval '30 days'")  # long overdue
    ran = []
    monkeypatch.setattr(main, "execute_claimed_run", lambda company_id, run_id: ran.append(company_id) or {})
    main.run_pipeline_for_all_active_companies()
    assert seeded[1] not in ran


def test_the_demo_company_cannot_be_run(seeded):
    assert client.post(f"/run/{seeded[1]}").status_code == 403


class FakeSupabaseAdmin:
    def __init__(self):
        self.calls = []

    def __call__(self, url, json, headers, timeout):
        self.calls.append((url, json, headers))

        class R:
            status_code = 200

            def raise_for_status(self):
                pass

            def json(self):
                return {"id": "u", "email": DEMO_EMAIL, "hashed_token": "hashed-123"}  # GoTrue REST shape

        return R()


def test_demo_session_hands_out_a_one_time_sign_in_token(seeded, monkeypatch):
    admin = FakeSupabaseAdmin()
    monkeypatch.setattr(main.requests, "post", admin)
    body = client.post("/demo/session").json()
    assert body == {"token_hash": "hashed-123"}
    url, payload, headers = admin.calls[0]
    assert url.endswith("/auth/v1/admin/generate_link")
    assert payload == {"type": "magiclink", "email": DEMO_EMAIL}
    assert headers["Authorization"] == "Bearer test-key-not-real"


def test_demo_session_without_a_demo_account_is_503(monkeypatch):
    monkeypatch.setattr(main.requests, "post", FakeSupabaseAdmin())
    assert client.post("/demo/session").status_code == 503


def ask(subject, user, scope="company"):
    return client.post(f"/chat/{scope}/{subject}", json={"question": "who raised prices?", "user_id": str(user)})


def test_demo_chat_answers_live_but_keeps_no_history(seeded, db_conn, fake_chat):
    uid, company_id = seeded
    assert ask(company_id, uid).text == "Answer text."
    assert ask(company_id, uid).status_code == 200
    # Visitors share the account: nothing is stored for the next visitor to see...
    assert db_conn.execute("SELECT count(*) FROM chat_messages WHERE user_id = %s", (uid,)).fetchone()[0] == 0
    # ...and nothing earlier is sent to the AI.
    assert len(fake_chat[1]) == len(fake_chat[0]) == 2  # system + question only


def test_demo_chat_has_a_shared_hourly_cap(seeded, fake_chat, monkeypatch):
    uid, company_id = seeded
    monkeypatch.setattr(main, "DEMO_CHAT_LIMIT_PER_HOUR", 2)
    assert [ask(company_id, uid).status_code for _ in range(3)] == [200, 200, 429]


# --- Edge-case hardening (2026-12-11) --------------------------------------------------------


def test_seed_refuses_an_account_that_owns_real_data(session, db_conn, make_user):
    # A typo'd email or the wrong .env must not wipe a real user's companies.
    uid = make_user("founder@realco.com")
    db_conn.execute("INSERT INTO target_companies (name, owner_id) VALUES ('Real Co', %s)", (uid,))
    with pytest.raises(demo_seed.DemoAccountInUse):
        demo_seed.seed_demo(session, "founder@realco.com")
    session.rollback()
    assert db_conn.execute("SELECT count(*) FROM target_companies WHERE owner_id = %s", (uid,)).fetchone()[0] == 1
    assert db_conn.execute("SELECT count(*) FROM profiles WHERE id = %s AND is_demo", (uid,)).fetchone()[0] == 0


def test_seed_can_be_forced_onto_an_account_with_data(session, db_conn, make_user):
    uid = make_user("old-demo@foundersradar.app")
    db_conn.execute("INSERT INTO target_companies (name, owner_id) VALUES ('Old', %s)", (uid,))
    demo_seed.seed_demo(session, "old-demo@foundersradar.app", force=True)
    assert db_conn.execute("SELECT count(*) FROM profiles WHERE id = %s AND is_demo", (uid,)).fetchone()[0] == 1


def test_demo_chat_also_has_a_shared_per_minute_cap(seeded, fake_chat, monkeypatch):
    # The hourly cap alone lets 40 questions land in one minute, starving real users of Groq
    # tokens and request slots.
    uid, company_id = seeded
    monkeypatch.setattr(main, "DEMO_CHAT_LIMIT_PER_MINUTE", 2)
    responses = [ask(company_id, uid) for _ in range(3)]
    assert [r.status_code for r in responses] == [200, 200, 429]
    assert "minute" in responses[2].json()["detail"]


def test_demo_pdfs_have_a_shared_per_minute_cap(seeded, db_conn, monkeypatch, make_user):
    monkeypatch.setattr(main, "render_report_pdf", lambda session, report: b"%PDF-fake")
    monkeypatch.setattr(main, "DEMO_PDF_LIMIT_PER_MINUTE", 1)
    demo_report = db_conn.execute("SELECT id FROM reports WHERE target_company_id = %s LIMIT 1", (seeded[1],)).fetchone()[0]
    assert [client.get(f"/reports/{demo_report}/pdf").status_code for _ in range(2)] == [200, 429]

    # Real users' PDFs are never limited by demo traffic.
    owner = make_user()
    company_id = uuid.uuid4()
    db_conn.execute("INSERT INTO target_companies (id, name, owner_id) VALUES (%s, 'Real', %s)", (company_id, owner))
    report_id = db_conn.execute(
        "INSERT INTO reports (target_company_id, week_start, week_end) VALUES (%s, '2026-01-01', '2026-01-08') RETURNING id",
        (company_id,)).fetchone()[0]
    assert [client.get(f"/reports/{report_id}/pdf").status_code for _ in range(3)] == [200, 200, 200]
