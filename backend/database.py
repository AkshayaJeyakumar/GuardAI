"""
GuardAI — Database Layer

Provides:
  - SQLAlchemy engine (SQLite by default)
  - Shared declarative Base (imported by models.py)
  - SessionLocal factory
  - get_db() FastAPI dependency (yield-based)
  - init_db() called at application startup
"""

from __future__ import annotations

import os
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, sessionmaker

# ── Connection URL ─────────────────────────────────────────────────────────────
# Defaults to a local guardai.db file next to the project root.
# Override via DATABASE_URL environment variable for tests or production.
_DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "guardai.db"
DATABASE_URL: str = os.getenv(
    "DATABASE_URL", f"sqlite:///{_DEFAULT_DB_PATH}"
)

# ── Engine ─────────────────────────────────────────────────────────────────────
engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False},  # required for SQLite + FastAPI
    echo=False,
)

# ── Connection pragmas ────────────────────────────────────────────────────────
# journal_mode=DELETE (the SQLite default) is used instead of WAL so that
# every committed transaction is written atomically to guardai.db directly.
# There is no separate WAL file, which means records survive SIGKILL and any
# abrupt process termination without needing an explicit checkpoint step.
@event.listens_for(engine, "connect")
def _set_sqlite_pragma(dbapi_conn, _connection_record) -> None:
    cursor = dbapi_conn.cursor()
    cursor.execute("PRAGMA journal_mode=DELETE")   # writes go directly to .db file
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA synchronous=FULL")      # full fsync on every commit
    cursor.close()


# ── Declarative Base ───────────────────────────────────────────────────────────
class Base(DeclarativeBase):
    """Shared declarative base for all ORM models."""


# ── Session Factory ────────────────────────────────────────────────────────────
SessionLocal = sessionmaker(
    autocommit=False,
    autoflush=False,
    bind=engine,
)


# ── FastAPI Dependency ─────────────────────────────────────────────────────────
def get_db():
    """
    Yield a database session and guarantee it is closed afterwards.

    Usage in FastAPI routes::

        @app.get("/example")
        def example(db: Session = Depends(get_db)):
            ...
    """
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# ── Table Creation ─────────────────────────────────────────────────────────────
def init_db() -> None:
    """
    Create all tables defined in the ORM models (idempotent — safe to call
    multiple times; existing tables are not dropped or altered).

    Also runs a lightweight SQLite migration to add the ``tool_result``
    column to ``audit_logs`` if it does not already exist (handles databases
    created before Phase 3).

    Called once at application startup via the FastAPI lifespan handler.
    """
    # Import models to register them with Base.metadata before create_all
    import models  # noqa: F401 — side-effect import to populate metadata

    Base.metadata.create_all(bind=engine)

    # Phase 3 migration: add tool_result to audit_logs for pre-existing DBs.
    # SQLite raises OperationalError when the column already exists; we
    # silently ignore that error so this is safe to call repeatedly.
    from sqlalchemy import text
    with engine.connect() as conn:
        for stmt in [
            # Phase 3 migration
            "ALTER TABLE audit_logs ADD COLUMN tool_result TEXT",
            # Phase 5 migrations — LLM trace columns on agent_actions
            "ALTER TABLE agent_actions ADD COLUMN user_message TEXT",
            "ALTER TABLE agent_actions ADD COLUMN proposed_action TEXT",
            "ALTER TABLE agent_actions ADD COLUMN model_name VARCHAR(100)",
        ]:
            try:
                conn.execute(text(stmt))
                conn.commit()
            except Exception:
                pass  # column already exists — nothing to do


def checkpoint_wal() -> None:
    """
    No-op stub retained for backward compatibility with main.py imports.

    Previously used to flush WAL writes to the main DB file.  No longer
    needed because GuardAI now uses journal_mode=DELETE, which writes
    every committed transaction directly to guardai.db without a WAL file.
    """
    pass  # nothing to do in DELETE mode
