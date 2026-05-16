"""SQLite session/message persistence backend."""

from agent.persistence._sqlite_session_store_impl import (
    DEFAULT_DB_PATH,
    FTS_SQL,
    FTS_TRIGRAM_SQL,
    SCHEMA_VERSION,
    SCHEMA_SQL,
    SessionDB,
    SQLiteSessionStore,
    _WAL_INCOMPAT_MARKERS,
    _wal_fallback_warned_paths,
    _set_last_init_error,
    apply_wal_with_fallback,
    format_session_db_unavailable,
    get_last_init_error,
)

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
    "SQLiteSessionStore",
    "SessionDB",
]
