"""Rebuilds the local Supabase database for an end-to-end run: drops the public schema, applies
infra/sql/schema.sql from scratch (the same file production gets), deletes every auth user,
then creates and seeds the demo account. Refuses any database that isn't on localhost.

Run from the repo root: python frontend/e2e/reset_db.py
"""

import os
import pathlib
import subprocess
import sys
from urllib.parse import urlparse

import psycopg
import requests

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
DB_URL = os.environ.get("E2E_DB_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres")
SUPABASE_URL = os.environ["SUPABASE_URL"]
SERVICE_KEY = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
DEMO_EMAIL = os.environ.get("E2E_DEMO_EMAIL", "demo@e2e.test")

# Supabase grants these on its own public schema; recreating the schema loses them.
GRANTS = """
GRANT USAGE ON SCHEMA public TO anon, authenticated, service_role;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO anon, authenticated, service_role;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON SEQUENCES TO anon, authenticated, service_role;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON FUNCTIONS TO anon, authenticated, service_role;
"""


def main() -> None:
    for url in (DB_URL, SUPABASE_URL):
        if urlparse(url).hostname not in ("127.0.0.1", "localhost"):
            sys.exit(f"refusing to reset a non-local database: {url}")

    with psycopg.connect(DB_URL, autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("DELETE FROM auth.users")
        conn.execute("CREATE SCHEMA public")
        conn.execute(GRANTS)
        conn.execute((REPO_ROOT / "infra" / "sql" / "schema.sql").read_text(encoding="utf-8"))

    response = requests.post(
        f"{SUPABASE_URL}/auth/v1/admin/users",
        json={"email": DEMO_EMAIL, "password": os.urandom(16).hex(), "email_confirm": True},
        headers={"Authorization": f"Bearer {SERVICE_KEY}", "apikey": SERVICE_KEY},
        timeout=15,
    )
    response.raise_for_status()

    subprocess.run([sys.executable, "-m", "backend.db.demo_seed", DEMO_EMAIL], cwd=REPO_ROOT, check=True)


if __name__ == "__main__":
    main()
