"""
Session Storage for Hermes Agent.

Provides persistent session storage with FTS5 full-text search. This module
is the public API layer — it creates the storage backend connection and
delegates all operations to the backend abstraction.

The actual SQLite-specific logic lives in ``session_storage.sqlite_backend``.
New storage backends (PostgreSQL, etc.) can be implemented by subclassing
``session_storage.base.SessionDBBackend``.

Key design decisions:
- WAL mode for concurrent readers + one writer (gateway multi-platform)
- FTS5 virtual table for fast text search across all session messages
- Compression-triggered session splitting via parent_session_id chains
- Session source tagging ('cli', 'telegram', 'discord', etc.) for filtering
"""

import logging
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from hermes_constants import get_hermes_home
from session_storage.base import SessionDBBackend
from session_storage.sqlite_backend import (
    SQLiteBackend,
    SCHEMA_SQL,
    SCHEMA_VERSION,
    apply_wal_with_fallback,
)

logger = logging.getLogger(__name__)

DEFAULT_DB_PATH = get_hermes_home() / "state.db"

# ---------------------------------------------------------------------------
# WAL-compatibility fallback (shared with kanban_db, plugins)
# ---------------------------------------------------------------------------
# These markers are used by apply_wal_with_fallback (re-exported from
# session_storage.sqlite_backend) and referenced by test fixtures.
_WAL_INCOMPAT_MARKERS = (
    "locking protocol",
    "not authorized",
)

# Per-process init error tracking — surfaced in /resume error messages.
_last_init_error: Optional[str] = None
_last_init_error_lock = threading.Lock()

# WAL-fallback warning dedup — shared state with sqlite_backend
from session_storage.sqlite_backend import (
    _wal_fallback_warned_paths,
    _wal_fallback_warned_lock,
)


def _set_last_init_error(msg: Optional[str]) -> None:
    """Record (or clear) the most recent state.db init failure."""
    global _last_init_error
    with _last_init_error_lock:
        _last_init_error = msg


def get_last_init_error() -> Optional[str]:
    """Return the most recent state.db init failure, if any."""
    return _last_init_error


def format_session_db_unavailable(prefix: str = "Session database not available") -> str:
    """Format a user-facing 'session DB unavailable' message with cause."""
    cause = get_last_init_error()
    if not cause:
        return f"{prefix}."
    hint = ""
    if any(marker in cause.lower() for marker in _WAL_INCOMPAT_MARKERS):
        hint = " (state.db may be on NFS/SMB/FUSE — see https://www.sqlite.org/wal.html)"
    return f"{prefix}: {cause}{hint}."


# ---------------------------------------------------------------------------
# SessionDB — public API
# ---------------------------------------------------------------------------


class SessionDB:
    """
    Session storage with pluggable backends.

    This is the public API class. It delegates all operations to a
    :class:`SessionDBBackend` instance (SQLite by default).

    **Backend selection** via ``HERMES_DATABASE_URL``:

    - ``sqlite:///path/to/state.db``  — SQLite (explicit path)
    - ``sqlite:///:memory:``          — SQLite in-memory
    - ``postgresql://host/db``        — PostgreSQL
    - (unset)                         — SQLite at ``~/.hermes/state.db``

    For alternative backends, instantiate directly with a pre-built backend::

        from session_storage.base import SessionDBBackend
        class MyBackend(SessionDBBackend): ...
        db = SessionDB.__new__(SessionDB)
        db._backend = MyBackend(...)
    """

    MAX_TITLE_LENGTH = 100

    def __init__(self, db_path: Path = None, read_only: bool = False):
        self.db_path = db_path or DEFAULT_DB_PATH
        self.read_only = read_only
        self._backend: Optional[SessionDBBackend] = None

        # --- Backend selection via HERMES_DATABASE_URL ---
        db_url = os.environ.get("HERMES_DATABASE_URL", "").strip()
        if db_url:
            try:
                self._init_from_url(db_url, read_only)
                return
            except Exception as exc:
                _set_last_init_error(f"Database URL connection failed: {exc}")
                logger.warning(
                    "HERMES_DATABASE_URL connection failed (%s), falling back to default SQLite",
                    exc,
                )
                # Fall through to default SQLite

        try:
            if read_only:
                # Read-only mode: skip schema init entirely.
                conn = sqlite3.connect(
                    f"file:{self.db_path}?mode=ro",
                    uri=True,
                    check_same_thread=False,
                    timeout=1.0,
                    isolation_level=None,
                )
                conn.row_factory = sqlite3.Row
                self._backend = SQLiteBackend(
                    conn, self.db_path, fts_enabled=False,
                    _sqlite3_module=sqlite3,
                )
                return

            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(
                str(self.db_path),
                check_same_thread=False,
                # Short timeout (1s) — application-level retry with random jitter
                # handles contention instead of sitting in SQLite's internal
                # busy handler for up to 30s.
                timeout=1.0,
                isolation_level=None,
            )
            conn.row_factory = sqlite3.Row
            apply_wal_with_fallback(conn, db_label="state.db")
            conn.execute("PRAGMA foreign_keys=ON")

            backend = SQLiteBackend(conn, self.db_path, _sqlite3_module=sqlite3)
            backend.init_schema()
            self._backend = backend
            # Store backend's original _execute_write for delegation.
            self._backend_write = backend._execute_write
            # Replace backend's _execute_write so internal calls route through
            # SessionDB._execute_write. This lets test patches on db._execute_write
            # propagate to backend operations.
            backend._execute_write = lambda fn: self._execute_write(fn)
        except Exception as exc:
            _set_last_init_error(f"{type(exc).__name__}: {exc}")
            raise

    def _init_from_url(self, url: str, read_only: bool = False) -> None:
        """Initialize backend from a database URL.

        Supported schemes:
            sqlite:///path/to/db   — SQLite with explicit path
            sqlite:///:memory:     — SQLite in-memory
            postgresql://...       — PostgreSQL
        """
        from urllib.parse import urlparse, unquote

        parsed = urlparse(url)
        scheme = parsed.scheme.lower().replace("+", "").split(":")[0]

        if scheme == "sqlite":
            # sqlite:///absolute/path or sqlite://relative/path
            # The path component after sqlite://
            db_path_str = unquote(parsed.path)
            if parsed.netloc:
                # sqlite:///path → netloc is empty, path is /path
                # sqlite://path → netloc is "path", path is empty
                db_path_str = parsed.netloc + db_path_str

            if db_path_str == ":memory:" or db_path_str.endswith(":memory:"):
                self.db_path = Path(":memory:")
            else:
                self.db_path = Path(db_path_str)

            import sqlite3 as sqlite3_mod
            conn = sqlite3_mod.connect(
                str(self.db_path),
                check_same_thread=False,
                timeout=1.0,
                isolation_level=None,
            )
            conn.row_factory = sqlite3_mod.Row
            apply_wal_with_fallback(conn, db_label=str(self.db_path))
            conn.execute("PRAGMA foreign_keys=ON")
            backend = SQLiteBackend(conn, self.db_path, _sqlite3_module=sqlite3_mod)
            backend.init_schema()
            self._backend = backend
            self._backend_write = backend._execute_write
            backend._execute_write = lambda fn: self._execute_write(fn)
            logger.info("SessionDB: using SQLite (%s)", self.db_path)
            return

        if scheme in ("postgresql", "postgres"):
            import psycopg
            from session_storage.postgres_backend import PostgresBackend
            conn = psycopg.connect(url)
            backend = PostgresBackend(conn, db_path=self.db_path)
            backend.init_schema()
            self._backend = backend
            logger.info("SessionDB: using Postgres (%s)", parsed.hostname or url)
            return

        raise ValueError(f"Unsupported database URL scheme: '{scheme}' (from {url})")

    # ── Properties ─────────────────────────────────────────────────────

    @property
    def _fts_enabled(self) -> bool:
        return getattr(self._backend, "_fts_enabled", False)

    @property
    def _conn(self):
        """Expose connection for backward compatibility (doctor.py, backup.py)."""
        return getattr(self._backend, "_conn", None)

    @property
    def _lock(self):
        """Expose lock for backward compatibility."""
        return getattr(self._backend, "_lock", threading.Lock())

    def _fts_table_exists(self, name: str) -> bool:
        """Check if an FTS5 virtual table exists. Proxy for test compatibility."""
        if hasattr(self._backend, "_fts_table_exists"):
            return self._backend._fts_table_exists(name)
        return False

    def _execute_write(self, fn):
        """Execute a write transaction. Proxy for test compatibility.

        Delegates to the backend's _execute_write by default. Tests can
        replace this method on the instance to intercept writes.
        """
        return self._backend_write(fn)

    # ── Close ──────────────────────────────────────────────────────────

    def close(self):
        """Close the database connection."""
        if self._backend:
            self._backend.close()

    # ── Session lifecycle ──────────────────────────────────────────────

    def create_session(self, session_id: str, source: str, **kwargs) -> str:
        """Create a new session record. Returns the session_id."""
        return self._backend.create_session(session_id, source, **kwargs)

    def end_session(self, session_id: str, end_reason: str) -> None:
        """Mark a session as ended."""
        self._backend.end_session(session_id, end_reason)

    def reopen_session(self, session_id: str) -> None:
        """Clear ended_at/end_reason so a session can be resumed."""
        self._backend.reopen_session(session_id)

    def update_session_cwd(self, session_id: str, cwd: str) -> None:
        """Persist the session working directory."""
        self._backend.update_session_cwd(session_id, cwd)

    def update_session_meta(
        self, session_id: str, model_config_json: str, model: Optional[str] = None,
    ) -> None:
        """Update model_config and optionally model for a session."""
        self._backend.update_session_meta(session_id, model_config_json, model)

    def update_system_prompt(self, session_id: str, system_prompt: str) -> None:
        """Store the full assembled system prompt snapshot."""
        self._backend.update_system_prompt(session_id, system_prompt)

    def update_session_model(self, session_id: str, model: str) -> None:
        """Unconditionally set the model for a session."""
        self._backend.update_session_model(session_id, model)

    def update_token_counts(self, session_id: str, **kwargs) -> None:
        """Update token counters and backfill model if not already set."""
        self._backend.update_token_counts(session_id, **kwargs)

    def ensure_session(
        self, session_id: str, source: str = "unknown", model: str = None, **kwargs,
    ) -> str:
        """Ensure a session row exists (INSERT OR IGNORE)."""
        return self._backend.ensure_session(session_id, source, model=model, **kwargs)

    def get_session(self, session_id: str) -> Optional[Dict[str, Any]]:
        """Get a session by ID."""
        return self._backend.get_session(session_id)

    def resolve_session_id(self, session_id_or_prefix: str) -> Optional[str]:
        """Resolve an exact or uniquely prefixed session ID."""
        return self._backend.resolve_session_id(session_id_or_prefix)

    # ── Title management ───────────────────────────────────────────────

    @staticmethod
    def sanitize_title(title: Optional[str]) -> Optional[str]:
        """Validate and sanitize a session title."""
        return SessionDBBackend.sanitize_title(title)

    def set_session_title(self, session_id: str, title: str) -> bool:
        """Set or update a session's title."""
        return self._backend.set_session_title(session_id, title)

    def get_session_title(self, session_id: str) -> Optional[str]:
        """Get the title for a session, or None."""
        return self._backend.get_session_title(session_id)

    def set_session_archived(self, session_id: str, archived: bool) -> bool:
        """Archive or unarchive a session."""
        return self._backend.set_session_archived(session_id, archived)

    def get_session_by_title(self, title: str) -> Optional[Dict[str, Any]]:
        """Look up a session by exact title."""
        return self._backend.get_session_by_title(title)

    def resolve_session_by_title(self, title: str) -> Optional[str]:
        """Resolve a title to a session ID."""
        return self._backend.resolve_session_by_title(title)

    def get_next_title_in_lineage(self, base_title: str) -> str:
        """Generate the next title in a lineage."""
        return self._backend.get_next_title_in_lineage(base_title)

    def get_compression_tip(self, session_id: str) -> Optional[str]:
        """Walk the compression chain forward and return the tip."""
        return self._backend.get_compression_tip(session_id)

    # ── Compression locks ──────────────────────────────────────────────

    def try_acquire_compression_lock(
        self, session_id: str, holder: str, ttl_seconds: float = 300.0,
    ) -> bool:
        """Try to atomically acquire the compression lock."""
        return self._backend.try_acquire_compression_lock(session_id, holder, ttl_seconds)

    def release_compression_lock(self, session_id: str, holder: str) -> None:
        """Release the compression lock iff we own it."""
        self._backend.release_compression_lock(session_id, holder)

    def get_compression_lock_holder(self, session_id: str) -> Optional[str]:
        """Return the current lock holder, or None."""
        return self._backend.get_compression_lock_holder(session_id)

    # ── Session listing ────────────────────────────────────────────────

    def list_sessions_rich(
        self,
        source: str = None,
        exclude_sources: List[str] = None,
        limit: int = 20,
        offset: int = 0,
        include_children: bool = False,
        min_message_count: int = 0,
        project_compression_tips: bool = True,
        order_by_last_active: bool = False,
        include_archived: bool = False,
        archived_only: bool = False,
        id_query: str = None,
    ) -> List[Dict[str, Any]]:
        """List sessions with preview and last-active timestamp."""
        return self._backend.list_sessions_rich(
            source=source, exclude_sources=exclude_sources, limit=limit,
            offset=offset, include_children=include_children,
            min_message_count=min_message_count,
            project_compression_tips=project_compression_tips,
            order_by_last_active=order_by_last_active,
            include_archived=include_archived, archived_only=archived_only,
            id_query=id_query,
        )

    def session_count(
        self,
        source: str = None,
        min_message_count: int = 0,
        include_archived: bool = False,
        archived_only: bool = False,
        exclude_children: bool = False,
    ) -> int:
        """Count sessions, optionally filtered."""
        return self._backend.session_count(
            source=source, min_message_count=min_message_count,
            include_archived=include_archived, archived_only=archived_only,
            exclude_children=exclude_children,
        )

    def prune_empty_ghost_sessions(self, sessions_dir=None) -> int:
        """Remove empty ghost sessions."""
        return self._backend.prune_empty_ghost_sessions(sessions_dir)

    def finalize_orphaned_compression_sessions(self) -> int:
        """Mark orphaned compression sessions as ended."""
        return self._backend.finalize_orphaned_compression_sessions()

    # ── Message storage ────────────────────────────────────────────────

    def append_message(
        self,
        session_id: str,
        role: str = None,
        content: str = None,
        tool_name: str = None,
        tool_calls: Any = None,
        tool_call_id: str = None,
        token_count: int = None,
        finish_reason: str = None,
        reasoning: str = None,
        reasoning_content: str = None,
        reasoning_details: Any = None,
        codex_reasoning_items: Any = None,
        codex_message_items: Any = None,
        platform_message_id: str = None,
        observed: bool = False,
    ) -> int:
        """Append a message to a session. Returns the message row ID."""
        # Encode content here (not in backend) so monkeypatching works.
        import json as _json
        stored_content = self._encode_content(content)
        tool_calls_json = _json.dumps(tool_calls) if tool_calls else None
        reasoning_details_json = (
            _json.dumps(reasoning_details) if reasoning_details else None
        )
        codex_items_json = (
            _json.dumps(codex_reasoning_items) if codex_reasoning_items else None
        )
        codex_message_items_json = (
            _json.dumps(codex_message_items) if codex_message_items else None
        )
        return self._backend._raw_append_message(
            session_id=session_id, role=role, content=stored_content,
            tool_name=tool_name, tool_calls_json=tool_calls_json,
            tool_call_id=tool_call_id, token_count=token_count,
            finish_reason=finish_reason, reasoning=reasoning,
            reasoning_content=reasoning_content,
            reasoning_details_json=reasoning_details_json,
            codex_reasoning_items_json=codex_items_json,
            codex_message_items_json=codex_message_items_json,
            platform_message_id=platform_message_id, observed=observed,
        )

    def replace_messages(self, session_id: str, messages: List[Dict[str, Any]]) -> None:
        """Atomically replace every message for a session."""
        # Encode content here (not in backend) so monkeypatching
        # SessionDB._encode_content works for tests.
        import json as _json
        raw_messages = []
        for msg in messages:
            role = msg.get("role", "unknown")
            raw = dict(msg)
            raw["content"] = self._encode_content(msg.get("content"))
            if msg.get("tool_calls"):
                raw["tool_calls_json"] = _json.dumps(msg["tool_calls"])
            if msg.get("reasoning_details") and role == "assistant":
                raw["reasoning_details_json"] = _json.dumps(msg["reasoning_details"])
            if msg.get("codex_reasoning_items") and role == "assistant":
                raw["codex_reasoning_items_json"] = _json.dumps(msg["codex_reasoning_items"])
            if msg.get("codex_message_items") and role == "assistant":
                raw["codex_message_items_json"] = _json.dumps(msg["codex_message_items"])
            raw_messages.append(raw)
        self._backend._raw_replace_messages(session_id, raw_messages)

    def get_messages(
        self, session_id: str, include_inactive: bool = False,
    ) -> List[Dict[str, Any]]:
        """Load messages for a session in insertion order."""
        # Get raw messages from backend, then decode content and JSON fields.
        result = self._backend._raw_get_messages(session_id, include_inactive)
        for msg in result:
            if "content" in msg:
                msg["content"] = self._decode_content(msg["content"])
            if msg.get("tool_calls"):
                try:
                    import json as _json
                    msg["tool_calls"] = _json.loads(msg["tool_calls"])
                except (ValueError, TypeError):
                    msg["tool_calls"] = []
        return result

    def get_messages_around(
        self, session_id: str, around_message_id: int, window: int = 5,
    ) -> Dict[str, Any]:
        """Load a window of messages anchored on a message id."""
        result = self._backend.get_messages_around(session_id, around_message_id, window)
        # Decode content and deserialize JSON fields for callers
        for msg in result.get("window", []):
            if "content" in msg:
                msg["content"] = SessionDBBackend._decode_content(msg["content"])
            if msg.get("tool_calls"):
                try:
                    import json
                    msg["tool_calls"] = json.loads(msg["tool_calls"])
                except (ValueError, TypeError):
                    msg["tool_calls"] = []
        return result

    def get_anchored_view(
        self,
        session_id: str,
        around_message_id: int,
        window: int = 5,
        bookend: int = 3,
        keep_roles: Optional[Tuple[str, ...]] = ("user", "assistant"),
    ) -> Dict[str, Any]:
        """Return an anchored window plus session bookends."""
        return self._backend.get_anchored_view(
            session_id, around_message_id, window, bookend, keep_roles,
        )

    def resolve_resume_session_id(self, session_id: str) -> str:
        """Resolve the session to resume, following compression chains."""
        return self._backend.resolve_resume_session_id(session_id)

    def get_messages_as_conversation(
        self,
        session_id: str,
        include_ancestors: bool = False,
        include_inactive: bool = False,
    ) -> List[Dict[str, Any]]:
        """Load messages in OpenAI conversation format."""
        return self._backend.get_messages_as_conversation(
            session_id, include_ancestors, include_inactive,
        )

    def list_recent_user_messages(
        self, session_id: str, limit: int = 20, include_inactive: bool = False,
    ) -> List[Dict[str, Any]]:
        """Return the most-recent user messages with decoded previews."""
        return self._backend.list_recent_user_messages(
            session_id, limit=limit, include_inactive=include_inactive,
        )

    def message_count(self, session_id: str = None) -> int:
        """Count messages, optionally for a specific session."""
        return self._backend.message_count(session_id)

    # ── Rewind ─────────────────────────────────────────────────────────

    def rewind_to_message(
        self, session_id: str, target_message_id: int,
    ) -> Dict[str, Any]:
        """Soft-delete messages >= target."""
        return self._backend.rewind_to_message(session_id, target_message_id)

    def restore_rewound(self, session_id: str, since_message_id: int) -> int:
        """Restore inactive messages >= since_message_id."""
        return self._backend.restore_rewound(session_id, since_message_id)

    # ── Search ─────────────────────────────────────────────────────────

    _CONTENT_JSON_PREFIX = "\x00json:"

    @classmethod
    def _encode_content(cls, content):
        """Serialize structured content for storage."""
        return SessionDBBackend._encode_content(content)

    @classmethod
    def _decode_content(cls, content):
        """Reverse _encode_content; returns scalars unchanged."""
        return SessionDBBackend._decode_content(content)

    @staticmethod
    def _parse_schema_columns(schema_sql: str) -> Dict[str, Dict[str, str]]:
        """Extract expected columns per table from SCHEMA_SQL."""
        from session_storage.sqlite_backend import SQLiteBackend
        return SQLiteBackend._parse_schema_columns(schema_sql)

    @staticmethod
    def _sanitize_fts5_query(query: str) -> str:
        """Sanitize user input for FTS5 MATCH queries."""
        return SessionDBBackend._sanitize_fts5_query(query)

    @staticmethod
    def _is_cjk_codepoint(cp: int) -> bool:
        return SessionDBBackend._is_cjk_codepoint(cp)

    @staticmethod
    def _contains_cjk(text: str) -> bool:
        return SessionDBBackend._contains_cjk(text)

    @classmethod
    def _count_cjk(cls, text: str) -> int:
        return SessionDBBackend._count_cjk(text)

    def search_messages(
        self,
        query: str,
        source_filter: List[str] = None,
        exclude_sources: List[str] = None,
        role_filter: List[str] = None,
        limit: int = 20,
        offset: int = 0,
        sort: str = None,
        include_inactive: bool = False,
    ) -> List[Dict[str, Any]]:
        """Full-text search across session messages."""
        return self._backend.search_messages(
            query=query, source_filter=source_filter,
            exclude_sources=exclude_sources, role_filter=role_filter,
            limit=limit, offset=offset, sort=sort,
            include_inactive=include_inactive,
        )

    def search_sessions_by_id(
        self, query: str, limit: int = 20, include_archived: bool = True,
    ) -> List[Dict[str, Any]]:
        """Search sessions by exact/prefix/substring session id."""
        return self._backend.search_sessions_by_id(
            query=query, limit=limit, include_archived=include_archived,
        )

    def search_sessions(
        self, source: str = None, limit: int = 20, offset: int = 0,
    ) -> List[Dict[str, Any]]:
        """List sessions with last_active enrichment."""
        return self._backend.search_sessions(source=source, limit=limit, offset=offset)

    # ── Export / cleanup ───────────────────────────────────────────────

    def export_session(self, session_id: str) -> Optional[Dict[str, Any]]:
        """Export a single session with all its messages."""
        return self._backend.export_session(session_id)

    def export_all(self, source: str = None) -> List[Dict[str, Any]]:
        """Export all sessions with messages."""
        return self._backend.export_all(source)

    def clear_messages(self, session_id: str) -> None:
        """Delete all messages for a session and reset counters."""
        self._backend.clear_messages(session_id)

    def delete_session(self, session_id: str, sessions_dir=None) -> bool:
        """Delete a session and all its messages."""
        return self._backend.delete_session(session_id, sessions_dir)

    def delete_sessions(self, session_ids: List[str], sessions_dir=None) -> int:
        """Delete multiple sessions in one transaction."""
        return self._backend.delete_sessions(session_ids, sessions_dir)

    def prune_sessions(self, older_than_days=90, source=None, sessions_dir=None) -> int:
        """Delete sessions older than N days."""
        return self._backend.prune_sessions(older_than_days, source, sessions_dir)

    def count_empty_sessions(self) -> int:
        """Count empty, ended, non-archived sessions."""
        return self._backend.count_empty_sessions()

    def delete_empty_sessions(self, sessions_dir=None) -> int:
        """Delete all empty, ended, non-archived sessions."""
        return self._backend.delete_empty_sessions(sessions_dir)

    # ── Meta key/value ─────────────────────────────────────────────────

    def get_meta(self, key: str) -> Optional[str]:
        """Read a value from the state_meta key/value store."""
        return self._backend.get_meta(key)

    def set_meta(self, key: str, value: str) -> None:
        """Write a value to the state_meta key/value store."""
        self._backend.set_meta(key, value)

    # ── Telegram topic mode ────────────────────────────────────────────

    def apply_telegram_topic_migration(self) -> None:
        self._backend.apply_telegram_topic_migration()

    def enable_telegram_topic_mode(self, **kwargs) -> None:
        self._backend.enable_telegram_topic_mode(**kwargs)

    def disable_telegram_topic_mode(self, **kwargs) -> None:
        self._backend.disable_telegram_topic_mode(**kwargs)

    def is_telegram_topic_mode_enabled(self, **kwargs) -> bool:
        return self._backend.is_telegram_topic_mode_enabled(**kwargs)

    def get_telegram_topic_binding(self, **kwargs):
        return self._backend.get_telegram_topic_binding(**kwargs)

    def list_telegram_topic_bindings_for_chat(self, **kwargs):
        return self._backend.list_telegram_topic_bindings_for_chat(**kwargs)

    def get_telegram_topic_binding_by_session(self, **kwargs):
        return self._backend.get_telegram_topic_binding_by_session(**kwargs)

    def bind_telegram_topic(self, **kwargs) -> None:
        self._backend.bind_telegram_topic(**kwargs)

    def is_telegram_session_linked_to_topic(self, **kwargs) -> bool:
        return self._backend.is_telegram_session_linked_to_topic(**kwargs)

    def list_unlinked_telegram_sessions_for_user(self, **kwargs):
        return self._backend.list_unlinked_telegram_sessions_for_user(**kwargs)

    # ── Handoff ────────────────────────────────────────────────────────

    def request_handoff(self, session_id: str, platform: str) -> bool:
        return self._backend.request_handoff(session_id, platform)

    def get_handoff_state(self, session_id: str):
        return self._backend.get_handoff_state(session_id)

    def list_pending_handoffs(self):
        return self._backend.list_pending_handoffs()

    def claim_handoff(self, session_id: str) -> bool:
        return self._backend.claim_handoff(session_id)

    def complete_handoff(self, session_id: str) -> None:
        self._backend.complete_handoff(session_id)

    def fail_handoff(self, session_id: str, error: str) -> None:
        self._backend.fail_handoff(session_id, error)

    # ── Maintenance ────────────────────────────────────────────────────

    def optimize_fts(self) -> int:
        return self._backend.optimize_fts()

    def vacuum(self) -> int:
        return self._backend.vacuum()

    def maybe_auto_prune_and_vacuum(self, **kwargs):
        return self._backend.maybe_auto_prune_and_vacuum(**kwargs)
