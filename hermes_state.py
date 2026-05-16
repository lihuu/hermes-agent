#!/usr/bin/env python3
"""Backward-compatible facade for the default SQLite session store."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from agent.persistence import _sqlite_session_store_impl
from agent.persistence.sqlite_session_store import (
    DEFAULT_DB_PATH,
    FTS_SQL,
    FTS_TRIGRAM_SQL,
    SCHEMA_VERSION,
    SCHEMA_SQL,
    SQLiteSessionStore,
    _WAL_INCOMPAT_MARKERS,
    _wal_fallback_warned_paths,
    _set_last_init_error,
    apply_wal_with_fallback,
    format_session_db_unavailable,
    get_last_init_error,
)


class SessionDB(SQLiteSessionStore):
    """Backward-compatible facade for the default SQLite session backend."""

    def __init__(self, db_path: Path = None):
        # Keep the historical 30s SQLite lock-wait contract in the concrete backend.
        _sqlite_session_store_impl.sqlite3 = sqlite3
        super().__init__(db_path=db_path or DEFAULT_DB_PATH)


__all__ = [
    "DEFAULT_DB_PATH",
    "SCHEMA_VERSION",
    "SCHEMA_SQL",
    "FTS_SQL",
    "FTS_TRIGRAM_SQL",
    "_WAL_INCOMPAT_MARKERS",
    "_wal_fallback_warned_paths",
    "_set_last_init_error",
    "get_last_init_error",
    "format_session_db_unavailable",
    "apply_wal_with_fallback",
    "SessionDB",
]
