"""find.md #25 (per-user limits on expensive actions) and #37 (a record of who ran, shared or
deleted what), both on the audit_events table in infra/sql/schema.sql."""

import uuid

import psycopg
import pytest

from tests.conftest import as_user
from tests.test_rls import world  # noqa: F401 - fixture


def record(conn, action, subject=None):
    return conn.execute("SELECT record_action(%s, %s)", (action, subject)).fetchone()[0]


def events(conn, action=None):
    rows = conn.execute("SELECT user_id, action, subject_id, detail FROM audit_events ORDER BY id").fetchall()
    return [r for r in rows if action is None or r[1] == action]


def test_expensive_actions_are_limited_per_user_per_hour(db_conn, make_user):
    alice, bob = make_user(), make_user()
    limit = db_conn.execute("SELECT action_limit_per_hour('discover_competitors')").fetchone()[0]
    with as_user(db_conn, alice):
        assert all(record(db_conn, "discover_competitors") for _ in range(limit))
        assert record(db_conn, "discover_competitors") is False
        assert record(db_conn, "prices") is True  # a different action has its own budget
    with as_user(db_conn, bob):
        assert record(db_conn, "discover_competitors") is True  # someone else's limit is theirs


def test_old_actions_no_longer_count(db_conn, make_user):
    alice = make_user()
    limit = db_conn.execute("SELECT action_limit_per_hour('run')").fetchone()[0]
    db_conn.execute("INSERT INTO audit_events (user_id, action, created_at) "
                    "SELECT %s, 'run', now() - interval '61 minutes' FROM generate_series(1, %s)", (alice, limit))
    with as_user(db_conn, alice):
        assert record(db_conn, "run") is True


def test_signed_out_and_unknown_actions_are_refused(db_conn, make_user):
    with as_user(db_conn, None, role="anon"):
        assert record(db_conn, "run") is False
    with as_user(db_conn, make_user()), pytest.raises(psycopg.errors.RaiseException):
        record(db_conn, "mine_bitcoin")


def test_users_read_only_their_own_events_and_cannot_tamper(db_conn, make_user):
    alice, bob = make_user(), make_user()
    with as_user(db_conn, alice):
        record(db_conn, "prices")
    with as_user(db_conn, bob):
        record(db_conn, "prices")
        assert db_conn.execute("SELECT count(*) FROM audit_events").fetchone()[0] == 1
        # Deleting or editing your own history would reset your limit: not allowed.
        assert db_conn.execute("DELETE FROM audit_events").rowcount == 0
        assert db_conn.execute("UPDATE audit_events SET created_at = now() - interval '1 day'").rowcount == 0
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            db_conn.execute("INSERT INTO audit_events (user_id, action) VALUES (%s, 'x')", (bob,))
    assert len(events(db_conn)) == 2


def test_sharing_visibility_and_deletes_are_recorded_with_who_did_it(db_conn, world):  # noqa: F811
    owner = world["owner"]
    with as_user(db_conn, owner):
        db_conn.execute("INSERT INTO report_shares (report_id, email) VALUES (%s, 'friend@x.com')", (world["report"],))
        db_conn.execute("UPDATE reports SET visibility = 'public' WHERE id = %s", (world["report"],))
        db_conn.execute("DELETE FROM report_shares WHERE report_id = %s", (world["report"],))
        db_conn.execute("DELETE FROM target_companies WHERE id = %s", (world["company"],))
    actions = [(e[0], e[1], e[2]) for e in events(db_conn)]
    assert (owner, "share_report", world["report"]) in actions
    assert (owner, "report_visibility", world["report"]) in actions
    assert (owner, "unshare_report", world["report"]) in actions
    assert (owner, "delete_company", world["company"]) in actions
    share = events(db_conn, "share_report")[0]
    assert share[3]["email"] == "friend@x.com"
    assert events(db_conn, "report_visibility")[0][3] == {"from": "private", "to": "public"}
    assert events(db_conn, "delete_company")[0][3]["name"] == "Acme"
