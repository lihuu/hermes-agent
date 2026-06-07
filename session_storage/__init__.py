"""
Session storage backend abstraction layer.

Provides a backend-agnostic interface for session persistence, allowing
different storage implementations (SQLite, PostgreSQL, etc.) to be used
interchangeably.

Usage:
    from session_storage import SessionDBBackend, SQLiteBackend

    # Create a SQLite backend directly
    backend = SQLiteBackend(conn, db_path)

    # Or use via SessionDB (hermes_state.py) which defaults to SQLite
    from hermes_state import SessionDB
    db = SessionDB(db_path=my_path)
"""

from session_storage.base import SessionDBBackend
from session_storage.sqlite_backend import (
    SQLiteBackend,
    SCHEMA_SQL,
    SCHEMA_VERSION,
    apply_wal_with_fallback,
)
from session_storage.postgres_backend import PostgresBackend

__all__ = [
    "SessionDBBackend",
    "SQLiteBackend",
    "PostgresBackend",
    "SCHEMA_SQL",
    "SCHEMA_VERSION",
    "apply_wal_with_fallback",
]
