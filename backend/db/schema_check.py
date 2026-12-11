"""Does the live database have every table and column the code uses?

New code deployed before infra/sql/schema.sql is applied to Supabase otherwise fails only
when a feature touches the new table or column ("column ... does not exist"), far from the
cause (find.md #1). Checked once at startup; the result is logged and shown by /health.
"""

from sqlalchemy import inspect
from sqlalchemy.engine import Engine

from backend.db.models import Base

# Tables only the frontend reads/writes (through Supabase), so the backend models don't
# describe them. Keep in step with infra/sql/schema.sql when the frontend starts using a
# new column.
FRONTEND_ONLY_TABLES: dict[str, set[str]] = {
    "dashboard_widgets": {
        "id", "owner_id", "target_company_id", "competitor_id", "source_type", "display", "title",
        "position", "created_at", "group_by", "competitor_ids", "size",
    },
    "report_shares": {"id", "report_id", "email", "invited_at"},
    # Written by record_action() and audit triggers; the API routes' usage limits need it.
    "audit_events": {"id", "user_id", "action", "subject_id", "detail", "created_at"},
    # Demo mode: the backend reads is_demo to skip the demo company and keep its chat stateless.
    "profiles": {"id", "is_demo"},
}


def expected_schema() -> dict[str, set[str]]:
    expected = {table.name: {column.name for column in table.columns} for table in Base.metadata.tables.values()}
    for table, columns in FRONTEND_ONLY_TABLES.items():
        expected[table] = expected.get(table, set()) | columns
    return expected


def schema_problems(engine: Engine, expected: dict[str, set[str]]) -> list[str]:
    """One line per missing table or column; empty when the database has everything."""
    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())
    problems = []
    for table in sorted(expected):
        if table not in existing_tables:
            problems.append(f"missing table {table}")
            continue
        existing_columns = {column["name"] for column in inspector.get_columns(table)}
        problems.extend(f"missing column {table}.{column}" for column in sorted(expected[table] - existing_columns))
    return problems
