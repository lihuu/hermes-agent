"""SQLite session/message persistence backend."""

from __future__ import annotations

from hermes_state import SessionDB


class SQLiteSessionStore(SessionDB):
    """SQLite-backed session store.

    This is a compatibility wrapper around the current `hermes_state.SessionDB`
    implementation. The implementation can move here later without changing
    callers that depend on the persistence abstraction.
    """
