"""Database engine/session setup for the Supabase Postgres instance."""

import os

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.settings import env_int

DATABASE_URL = os.environ["DATABASE_URL"]

# Use Supabase's connection pooler URL in production. Sessions are kept short (none is held
# open across an AI call, find.md #20), so a small pool is enough; a request that can't get a
# connection gives up after 10s instead of hanging.
engine = create_engine(
    DATABASE_URL,
    pool_pre_ping=True,
    pool_size=env_int("DB_POOL_SIZE", 5),
    max_overflow=env_int("DB_MAX_OVERFLOW", 5),
    pool_timeout=10,
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
