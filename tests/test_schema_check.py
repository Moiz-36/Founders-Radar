"""find.md #1: code deployed before infra/sql/schema.sql was applied fails later with
"column/relation does not exist". The backend now compares the live database with what the
code expects, at startup and in /health."""

from fastapi.testclient import TestClient

from backend import main
from backend.db.schema_check import expected_schema, schema_problems
from backend.db.session import engine


def test_reports_missing_tables_and_columns():
    expected = {
        "price_plans": {"plan", "price", "not_in_db"},
        "no_such_table": {"id"},
        "competitors": {"name"},
    }
    assert schema_problems(engine, expected) == [  # sorted by table name
        "missing table no_such_table",
        "missing column price_plans.not_in_db",
    ]


def test_code_and_schema_sql_agree():
    # The test database is built from infra/sql/schema.sql, so this fails when a model (or a
    # frontend table the code uses) gains a column that schema.sql doesn't create.
    assert schema_problems(engine, expected_schema()) == []


def test_expected_schema_covers_frontend_only_tables():
    # The backend models don't include tables only the frontend uses, like dashboard_widgets,
    # whose `size` column was the newest change.
    expected = expected_schema()
    assert "size" in expected["dashboard_widgets"]
    assert "email" in expected["report_shares"]
    assert "source_hash" in expected["price_plans"]  # from the backend models


def test_health_and_startup_report_schema_problems(monkeypatch, caplog):
    monkeypatch.setattr(main, "expected_schema", lambda: {"price_plans": {"plan", "brand_new_column"}})
    monkeypatch.setattr(main, "_schema_problems", [])  # restored afterwards, so other tests see a clean result
    with caplog.at_level("WARNING", logger="founders_radar.pipeline"), TestClient(main.app) as client:
        body = client.get("/health").json()
    assert body == {"status": "schema_behind", "schema_problems": ["missing column price_plans.brand_new_column"]}
    assert any("infra/sql/schema.sql" in r.getMessage() and "brand_new_column" in r.getMessage()
               for r in caplog.records if r.levelname == "WARNING")


def test_tables_only_the_frontend_uses_are_checked_too():
    # The API routes' usage limits need audit_events (find.md #25/#37); new columns the backend
    # reads need to be there before it starts.
    from backend.db.schema_check import expected_schema

    expected = expected_schema()
    assert {"user_id", "action", "subject_id", "created_at"} <= expected["audit_events"]
    assert "ticker_auto" in expected["competitors"] and "prices_checked_hash" in expected["sources"]
