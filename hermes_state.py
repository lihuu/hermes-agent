#!/usr/bin/env python3
"""Backward-compatible facade for the default SQLite session store."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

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


class SessionDB:
    """Backward-compatible facade for the default SQLite session backend."""

    MAX_TITLE_LENGTH = SQLiteSessionStore.MAX_TITLE_LENGTH
    _CONTENT_JSON_PREFIX = SQLiteSessionStore._CONTENT_JSON_PREFIX
    _parse_schema_columns = staticmethod(SQLiteSessionStore._parse_schema_columns)
    sanitize_title = staticmethod(SQLiteSessionStore.sanitize_title)
    _sanitize_fts5_query = staticmethod(SQLiteSessionStore._sanitize_fts5_query)
    _contains_cjk = staticmethod(SQLiteSessionStore._contains_cjk)
    _is_cjk_codepoint = staticmethod(SQLiteSessionStore._is_cjk_codepoint)
    _count_cjk = classmethod(SQLiteSessionStore._count_cjk.__func__)
    _encode_content = classmethod(SQLiteSessionStore._encode_content.__func__)
    _decode_content = classmethod(SQLiteSessionStore._decode_content.__func__)
    _DELEGATE_CLASS_ATTRS = (
        "MAX_TITLE_LENGTH",
        "_CONTENT_JSON_PREFIX",
        "_parse_schema_columns",
        "sanitize_title",
        "_sanitize_fts5_query",
        "_contains_cjk",
        "_is_cjk_codepoint",
        "_count_cjk",
        "_encode_content",
        "_decode_content",
    )

    def __init__(self, db_path: Path = None):
        # Keep the historical 30s SQLite lock-wait contract in the concrete backend.
        _sqlite_session_store_impl.sqlite3 = sqlite3
        self._store = SQLiteSessionStore(db_path=db_path or DEFAULT_DB_PATH)
        self._sync_delegate_class_attrs()

    def _sync_delegate_class_attrs(self) -> None:
        delegate_cls = type(self._store)
        for attr_name in self._DELEGATE_CLASS_ATTRS:
            if attr_name in type(self).__dict__:
                setattr(delegate_cls, attr_name, type(self).__dict__[attr_name])

    def __getattr__(self, name: str) -> Any:
        self._sync_delegate_class_attrs()
        return getattr(self._store, name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name == "_store" or "_store" not in self.__dict__:
            object.__setattr__(self, name, value)
            return
        if name in type(self).__dict__:
            object.__setattr__(self, name, value)
            self._sync_delegate_class_attrs()
            return
        setattr(self._store, name, value)

    def __dir__(self) -> list[str]:
        base = set(super().__dir__())
        if "_store" in self.__dict__:
            base.update(dir(self._store))
        return sorted(base)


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
