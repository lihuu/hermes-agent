"""
PostgreSQL backend for session storage.

Implements the :class:`SessionDBBackend` ABC using psycopg (v3) with
JSONB columns for structured data, tsvector/tsquery for full-text search,
and pg_trgm for CJK/trigram support.  All Postgres-specific code (schema
DDL, FTS setup, query syntax) lives here; pure business logic stays in
the ABC.
"""

import json
import logging
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, TypeVar

import psycopg
import psycopg.rows

from session_storage.base import SessionDBBackend

logger = logging.getLogger(__name__)

T = TypeVar("T")

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

SCHEMA_VERSION = 1

# Postgres DDL — mirrors SQLite schema with Postgres types
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    user_id TEXT,
    model TEXT,
    model_config TEXT,
    system_prompt TEXT,
    parent_session_id TEXT,
    started_at DOUBLE PRECISION NOT NULL,
    ended_at DOUBLE PRECISION,
    end_reason TEXT,
    message_count INTEGER DEFAULT 0,
    tool_call_count INTEGER DEFAULT 0,
    input_tokens INTEGER DEFAULT 0,
    output_tokens INTEGER DEFAULT 0,
    cache_read_tokens INTEGER DEFAULT 0,
    cache_write_tokens INTEGER DEFAULT 0,
    reasoning_tokens INTEGER DEFAULT 0,
    cwd TEXT,
    billing_provider TEXT,
    billing_base_url TEXT,
    billing_mode TEXT,
    estimated_cost_usd DOUBLE PRECISION,
    actual_cost_usd DOUBLE PRECISION,
    cost_status TEXT,
    cost_source TEXT,
    pricing_version TEXT,
    title TEXT,
    api_call_count INTEGER DEFAULT 0,
    handoff_state TEXT,
    handoff_platform TEXT,
    handoff_error TEXT,
    rewind_count INTEGER NOT NULL DEFAULT 0,
    archived INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (parent_session_id) REFERENCES sessions(id)
);

CREATE TABLE IF NOT EXISTS messages (
    id SERIAL PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    role TEXT NOT NULL,
    content TEXT,
    tool_call_id TEXT,
    tool_calls JSONB,
    tool_name TEXT,
    timestamp DOUBLE PRECISION NOT NULL,
    token_count INTEGER,
    finish_reason TEXT,
    reasoning TEXT,
    reasoning_content TEXT,
    reasoning_details JSONB,
    codex_reasoning_items JSONB,
    codex_message_items JSONB,
    platform_message_id TEXT,
    observed INTEGER DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS state_meta (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS compression_locks (
    session_id TEXT PRIMARY KEY,
    holder TEXT NOT NULL,
    acquired_at DOUBLE PRECISION NOT NULL,
    expires_at DOUBLE PRECISION NOT NULL
);
"""

INDEXES_SQL = """
CREATE INDEX IF NOT EXISTS idx_sessions_source ON sessions(source);
CREATE INDEX IF NOT EXISTS idx_sessions_parent ON sessions(parent_session_id);
CREATE INDEX IF NOT EXISTS idx_sessions_started ON sessions(started_at DESC);
CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, timestamp);
CREATE INDEX IF NOT EXISTS idx_messages_session_active ON messages(session_id, active, timestamp);
CREATE INDEX IF NOT EXISTS idx_compression_locks_expires ON compression_locks(expires_at);
"""

# Partial index for platform_message_id (Postgres syntax)
PLATFORM_MSG_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_messages_platform_msg_id
    ON messages(session_id, platform_message_id)
    WHERE platform_message_id IS NOT NULL;
"""

TITLE_UNIQUE_INDEX_SQL = """
CREATE UNIQUE INDEX IF NOT EXISTS idx_sessions_title_unique
    ON sessions(title) WHERE title IS NOT NULL;
"""

# FTS: tsvector column + GIN index for pg_trgm
FTS_SETUP_SQL = """
ALTER TABLE messages ADD COLUMN IF NOT EXISTS content_tsv tsvector;

CREATE INDEX IF NOT EXISTS idx_messages_content_tsv ON messages USING GIN(content_tsv);

CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE INDEX IF NOT EXISTS idx_messages_content_trgm ON messages USING GIN(content gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_messages_tool_name_trgm ON messages USING GIN(tool_name gin_trgm_ops);

CREATE OR REPLACE FUNCTION messages_tsv_trigger() RETURNS trigger AS $$
BEGIN
    NEW.content_tsv := to_tsvector('english',
        COALESCE(NEW.content, '') || ' ' ||
        COALESCE(NEW.tool_name, '') || ' ' ||
        COALESCE(NEW.tool_calls::text, '')
    );
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS tsvector_update ON messages;
CREATE TRIGGER tsvector_update
    BEFORE INSERT OR UPDATE ON messages
    FOR EACH ROW EXECUTE FUNCTION messages_tsv_trigger();
"""

# Telegram topic tables
TELEGRAM_TOPIC_SQL = """
CREATE TABLE IF NOT EXISTS telegram_dm_topic_mode (
    chat_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    activated_at DOUBLE PRECISION NOT NULL,
    updated_at DOUBLE PRECISION NOT NULL,
    has_topics_enabled INTEGER,
    allows_users_to_create_topics INTEGER,
    capability_checked_at DOUBLE PRECISION,
    intro_message_id TEXT,
    pinned_message_id TEXT
);

CREATE TABLE IF NOT EXISTS telegram_dm_topic_bindings (
    chat_id TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    session_key TEXT NOT NULL,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    managed_mode TEXT NOT NULL DEFAULT 'auto',
    linked_at DOUBLE PRECISION NOT NULL,
    updated_at DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (chat_id, thread_id)
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_telegram_dm_topic_bindings_session
    ON telegram_dm_topic_bindings(session_id);

CREATE INDEX IF NOT EXISTS idx_telegram_dm_topic_bindings_user
    ON telegram_dm_topic_bindings(user_id, chat_id);
"""


def _run_sql_batch(conn, sql_text):
    """Execute a block of SQL statements separated by semicolons.

    Handles Postgres dollar-quoted strings ($$...$$) by not splitting
    on semicolons inside them.
    """
    statements = []
    current = []
    in_dollar_quote = False
    i = 0
    text = sql_text.strip()
    while i < len(text):
        if i + 1 < len(text) and text[i] == '$' and text[i + 1] == '$':
            in_dollar_quote = not in_dollar_quote
            current.append('$$')
            i += 2
            continue
        if text[i] == ';' and not in_dollar_quote:
            stmt = ''.join(current).strip()
            if stmt:
                statements.append(stmt)
            current = []
            i += 1
            continue
        current.append(text[i])
        i += 1
    stmt = ''.join(current).strip()
    if stmt:
        statements.append(stmt)
    for statement in statements:
        conn.execute(statement)


# ---------------------------------------------------------------------------
# PostgreSQL backend
# ---------------------------------------------------------------------------


class PostgresBackend(SessionDBBackend):
    """PostgreSQL-backed session storage with tsvector FTS.

    Uses psycopg (v3) for database access. Thread-safety is handled by
    Postgres's MVCC — no application-level locks needed.
    """

    # ------------------------------------------------------------------ init

    def __init__(self, conn, db_path=None):
        self._conn = conn
        self.db_path = db_path
        self._fts_enabled = False

    def _dict_cursor(self):
        """Return a cursor that returns rows as dicts."""
        return self._conn.cursor(row_factory=psycopg.rows.dict_row)

    # ------------------------------------------------------------------ schema init

    def init_schema(self) -> None:
        """Create tables, indexes, and FTS setup. Called externally."""
        self._init_schema()

    def _init_schema(self) -> None:
        cur = self._dict_cursor()

        # Create core tables
        _run_sql_batch(cur, SCHEMA_SQL)

        # Create indexes
        _run_sql_batch(cur, INDEXES_SQL)

        # Platform message partial index
        try:
            cur.execute(PLATFORM_MSG_INDEX_SQL)
        except psycopg.Error as exc:
            logger.debug("idx_messages_platform_msg_id create skipped: %s", exc)

        # Title unique index
        try:
            cur.execute(TITLE_UNIQUE_INDEX_SQL)
        except psycopg.Error:
            pass

        # Schema version
        cur.execute("SELECT version FROM schema_version LIMIT 1")
        row = cur.fetchone()
        if row is None:
            cur.execute(
                "INSERT INTO schema_version (version) VALUES (%s)",
                (SCHEMA_VERSION,),
            )
        else:
            current_version = row["version"]
            if current_version < SCHEMA_VERSION:
                cur.execute(
                    "UPDATE schema_version SET version = %s",
                    (SCHEMA_VERSION,),
                )

        # FTS setup
        try:
            _run_sql_batch(cur, FTS_SETUP_SQL)
            self._fts_enabled = True
        except psycopg.Error as exc:
            logger.warning("Postgres FTS setup failed: %s", exc)
            self._fts_enabled = False

        # Backfill tsvector for existing messages
        if self._fts_enabled:
            try:
                cur.execute("""
                    UPDATE messages SET content_tsv = to_tsvector('english',
                        COALESCE(content, '') || ' ' ||
                        COALESCE(tool_name, '') || ' ' ||
                        COALESCE(tool_calls::text, '')
                    ) WHERE content_tsv IS NULL
                """)
            except psycopg.Error:
                pass

        self._conn.commit()

    # ------------------------------------------------------------------ write helper

    def _execute_write(self, fn: Callable[[Any], T]) -> T:
        """Execute a write function in a transaction.

        Postgres handles concurrency via MVCC — no retry logic needed.
        """
        cur = self._dict_cursor()
        try:
            result = fn(cur)
            self._conn.commit()
            return result
        except Exception:
            try:
                self._conn.rollback()
            except Exception:
                pass
            raise

    # ------------------------------------------------------------------ lifecycle

    def close(self) -> None:
        if self._conn:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None

    # =========================================================================
    # Session CRUD
    # =========================================================================

    def _insert_session_row(
        self,
        session_id: str,
        source: str,
        model: str = None,
        model_config: Dict[str, Any] = None,
        system_prompt: str = None,
        user_id: str = None,
        parent_session_id: str = None,
        cwd: str = None,
    ) -> None:
        def _do(cur):
            cur.execute(
                """INSERT INTO sessions (id, source, user_id, model, model_config,
                   system_prompt, parent_session_id, cwd, started_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (id) DO NOTHING""",
                (
                    session_id,
                    source,
                    user_id,
                    model,
                    json.dumps(model_config) if model_config else None,
                    system_prompt,
                    parent_session_id,
                    cwd,
                    time.time(),
                ),
            )
        self._execute_write(_do)

    def create_session(
        self,
        session_id: str,
        source: str,
        model: str = None,
        model_config: Dict[str, Any] = None,
        system_prompt: str = None,
        user_id: str = None,
        parent_session_id: str = None,
        cwd: str = None,
    ) -> str:
        self._insert_session_row(
            session_id, source, model=model, model_config=model_config,
            system_prompt=system_prompt, user_id=user_id,
            parent_session_id=parent_session_id, cwd=cwd,
        )
        return session_id

    def end_session(self, session_id: str, end_reason: str) -> None:
        def _do(cur):
            cur.execute(
                "UPDATE sessions SET ended_at = %s, end_reason = %s "
                "WHERE id = %s AND ended_at IS NULL",
                (time.time(), end_reason, session_id),
            )
        self._execute_write(_do)

    def reopen_session(self, session_id: str) -> None:
        def _do(cur):
            cur.execute(
                "UPDATE sessions SET ended_at = NULL, end_reason = NULL WHERE id = %s",
                (session_id,),
            )
        self._execute_write(_do)

    def get_session(self, session_id: str) -> Optional[Dict[str, Any]]:
        cur = self._dict_cursor()
        cur.execute("SELECT * FROM sessions WHERE id = %s", (session_id,))
        row = cur.fetchone()
        return dict(row) if row else None

    def resolve_session_id(self, session_id_or_prefix: str) -> Optional[str]:
        exact = self.get_session(session_id_or_prefix)
        if exact:
            return exact["id"]

        escaped = (
            session_id_or_prefix
            .replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
        )
        cur = self._dict_cursor()
        cur.execute(
            "SELECT id FROM sessions WHERE id LIKE %s ESCAPE '\\' "
            "ORDER BY started_at DESC LIMIT 2",
            (f"{escaped}%",),
        )
        matches = [row["id"] for row in cur.fetchall()]
        if len(matches) == 1:
            return matches[0]
        return None

    def update_session_cwd(self, session_id: str, cwd: str) -> None:
        if not session_id or not cwd:
            return

        def _do(cur):
            cur.execute(
                "UPDATE sessions SET cwd = %s WHERE id = %s", (cwd, session_id)
            )
        self._execute_write(_do)

    def update_session_meta(
        self,
        session_id: str,
        model_config_json: str,
        model: Optional[str] = None,
    ) -> None:
        def _do(cur):
            cur.execute(
                "UPDATE sessions SET model_config = %s, model = COALESCE(%s, model) WHERE id = %s",
                (model_config_json, model, session_id),
            )
        self._execute_write(_do)

    def update_system_prompt(self, session_id: str, system_prompt: str) -> None:
        def _do(cur):
            cur.execute(
                "UPDATE sessions SET system_prompt = %s WHERE id = %s",
                (system_prompt, session_id),
            )
        self._execute_write(_do)

    def update_session_model(self, session_id: str, model: str) -> None:
        def _do(cur):
            cur.execute(
                "UPDATE sessions SET model = %s WHERE id = %s",
                (model, session_id),
            )
        self._execute_write(_do)

    def update_token_counts(
        self,
        session_id: str,
        input_tokens: int = 0,
        output_tokens: int = 0,
        model: str = None,
        cache_read_tokens: int = 0,
        cache_write_tokens: int = 0,
        reasoning_tokens: int = 0,
        estimated_cost_usd: Optional[float] = None,
        actual_cost_usd: Optional[float] = None,
        cost_status: Optional[str] = None,
        cost_source: Optional[str] = None,
        pricing_version: Optional[str] = None,
        billing_provider: Optional[str] = None,
        billing_base_url: Optional[str] = None,
        billing_mode: Optional[str] = None,
        api_call_count: int = 0,
        absolute: bool = False,
    ) -> None:
        self._insert_session_row(session_id, "unknown", model=model)
        if absolute:
            sql = """UPDATE sessions SET
                   input_tokens = %s,
                   output_tokens = %s,
                   cache_read_tokens = %s,
                   cache_write_tokens = %s,
                   reasoning_tokens = %s,
                   estimated_cost_usd = COALESCE(%s::double precision, 0),
                   actual_cost_usd = CASE
                       WHEN %s::double precision IS NULL THEN actual_cost_usd
                       ELSE %s::double precision
                   END,
                   cost_status = COALESCE(%s, cost_status),
                   cost_source = COALESCE(%s, cost_source),
                   pricing_version = COALESCE(%s, pricing_version),
                   billing_provider = COALESCE(billing_provider, %s),
                   billing_base_url = COALESCE(billing_base_url, %s),
                   billing_mode = COALESCE(billing_mode, %s),
                   model = COALESCE(model, %s),
                   api_call_count = %s
                   WHERE id = %s"""
        else:
            sql = """UPDATE sessions SET
                   input_tokens = input_tokens + %s,
                   output_tokens = output_tokens + %s,
                   cache_read_tokens = cache_read_tokens + %s,
                   cache_write_tokens = cache_write_tokens + %s,
                   reasoning_tokens = reasoning_tokens + %s,
                   estimated_cost_usd = COALESCE(estimated_cost_usd, 0) + COALESCE(%s::double precision, 0),
                   actual_cost_usd = CASE
                       WHEN %s::double precision IS NULL THEN actual_cost_usd
                       ELSE COALESCE(actual_cost_usd, 0) + %s::double precision
                   END,
                   cost_status = COALESCE(%s, cost_status),
                   cost_source = COALESCE(%s, cost_source),
                   pricing_version = COALESCE(%s, pricing_version),
                   billing_provider = COALESCE(billing_provider, %s),
                   billing_base_url = COALESCE(billing_base_url, %s),
                   billing_mode = COALESCE(billing_mode, %s),
                   model = COALESCE(model, %s),
                   api_call_count = COALESCE(api_call_count, 0) + %s
                   WHERE id = %s"""
        params = (
            input_tokens,
            output_tokens,
            cache_read_tokens,
            cache_write_tokens,
            reasoning_tokens,
            estimated_cost_usd,
            actual_cost_usd,
            actual_cost_usd,
            cost_status,
            cost_source,
            pricing_version,
            billing_provider,
            billing_base_url,
            billing_mode,
            model,
            api_call_count,
            session_id,
        )
        def _do(cur):
            cur.execute(sql, params)
        self._execute_write(_do)

    def set_session_title(self, session_id: str, title: str) -> bool:
        title = self.sanitize_title(title)
        def _do(cur):
            if title:
                cur.execute(
                    "SELECT id FROM sessions WHERE title = %s AND id != %s",
                    (title, session_id),
                )
                conflict = cur.fetchone()
                if conflict:
                    raise ValueError(
                        f"Title '{title}' is already in use by session {conflict['id']}"
                    )
            cur.execute(
                "UPDATE sessions SET title = %s WHERE id = %s",
                (title, session_id),
            )
            return cur.rowcount
        rowcount = self._execute_write(_do)
        return rowcount > 0

    def get_session_title(self, session_id: str) -> Optional[str]:
        cur = self._dict_cursor()
        cur.execute("SELECT title FROM sessions WHERE id = %s", (session_id,))
        row = cur.fetchone()
        return row["title"] if row else None

    def set_session_archived(self, session_id: str, archived: bool) -> bool:
        def _do(cur):
            cur.execute(
                "UPDATE sessions SET archived = %s WHERE id = %s",
                (1 if archived else 0, session_id),
            )
            return cur.rowcount
        rowcount = self._execute_write(_do)
        return rowcount > 0

    def get_session_by_title(self, title: str) -> Optional[Dict[str, Any]]:
        cur = self._dict_cursor()
        cur.execute("SELECT * FROM sessions WHERE title = %s", (title,))
        row = cur.fetchone()
        return dict(row) if row else None

    def resolve_session_by_title(self, title: str) -> Optional[str]:
        exact = self.get_session_by_title(title)

        escaped = title.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        cur = self._dict_cursor()
        cur.execute(
            "SELECT id, title, started_at FROM sessions "
            "WHERE title LIKE %s ESCAPE '\\' ORDER BY started_at DESC",
            (f"{escaped} #%",),
        )
        numbered = cur.fetchall()

        if numbered:
            return numbered[0]["id"]
        elif exact:
            return exact["id"]
        return None

    def get_next_title_in_lineage(self, base_title: str) -> str:
        import re as _re
        match = _re.match(r'^(.*?) #(\d+)$', base_title)
        if match:
            base = match.group(1)
        else:
            base = base_title

        escaped = base.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        cur = self._dict_cursor()
        cur.execute(
            "SELECT title FROM sessions WHERE title = %s OR title LIKE %s ESCAPE '\\'",
            (base, f"{escaped} #%"),
        )
        existing = [row["title"] for row in cur.fetchall()]

        if not existing:
            return base

        max_num = 1
        for t in existing:
            m = _re.match(r'^.* #(\d+)$', t)
            if m:
                max_num = max(max_num, int(m.group(1)))

        return f"{base} #{max_num + 1}"

    def get_compression_tip(self, session_id: str) -> Optional[str]:
        current = session_id
        for _ in range(100):
            cur = self._dict_cursor()
            cur.execute(
                "SELECT id FROM sessions "
                "WHERE parent_session_id = %s "
                "  AND started_at >= ("
                "      SELECT ended_at FROM sessions "
                "      WHERE id = %s AND end_reason = 'compression'"
                "  ) "
                "ORDER BY started_at DESC LIMIT 1",
                (current, current),
            )
            row = cur.fetchone()
            if row is None:
                return current
            current = row["id"]
        return current

    # =========================================================================
    # Compression locks
    # =========================================================================

    def try_acquire_compression_lock(
        self,
        session_id: str,
        holder: str,
        ttl_seconds: float = 300.0,
    ) -> bool:
        if not session_id:
            return False
        now = time.time()
        expires_at = now + ttl_seconds

        def _do(cur):
            cur.execute(
                "DELETE FROM compression_locks "
                "WHERE session_id = %s AND expires_at < %s",
                (session_id, now),
            )
            cur.execute(
                "INSERT INTO compression_locks "
                "(session_id, holder, acquired_at, expires_at) "
                "VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (session_id) DO NOTHING",
                (session_id, holder, now, expires_at),
            )
            cur.execute(
                "SELECT holder FROM compression_locks WHERE session_id = %s",
                (session_id,),
            )
            row = cur.fetchone()
            return row is not None and row["holder"] == holder

        try:
            return bool(self._execute_write(_do))
        except psycopg.Error as exc:
            logger.warning(
                "try_acquire_compression_lock(%s) failed: %s",
                session_id, exc,
            )
            return False

    def release_compression_lock(self, session_id: str, holder: str) -> None:
        if not session_id:
            return

        def _do(cur):
            cur.execute(
                "DELETE FROM compression_locks "
                "WHERE session_id = %s AND holder = %s",
                (session_id, holder),
            )

        try:
            self._execute_write(_do)
        except psycopg.Error as exc:
            logger.warning(
                "release_compression_lock(%s) failed: %s",
                session_id, exc,
            )

    def get_compression_lock_holder(self, session_id: str) -> Optional[str]:
        if not session_id:
            return None
        now = time.time()
        cur = self._dict_cursor()
        cur.execute(
            "SELECT holder FROM compression_locks "
            "WHERE session_id = %s AND expires_at >= %s",
            (session_id, now),
        )
        row = cur.fetchone()
        if row is None:
            return None
        return row["holder"]

    # =========================================================================
    # Session listing / counting
    # =========================================================================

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
        where_clauses = []
        params = []

        if not include_children:
            where_clauses.append(
                "(s.parent_session_id IS NULL"
                " OR s.model_config::jsonb -> '_branched_from' IS NOT NULL"
                " OR EXISTS (SELECT 1 FROM sessions p"
                "            WHERE p.id = s.parent_session_id"
                "            AND p.end_reason = 'branched'"
                "            AND s.started_at >= p.ended_at))"
            )

        if source:
            where_clauses.append("s.source = %s")
            params.append(source)
        if exclude_sources:
            where_clauses.append("s.source != ALL(%s)")
            params.append(exclude_sources)
        if min_message_count > 0:
            where_clauses.append("s.message_count >= %s")
            params.append(min_message_count)
        if archived_only:
            where_clauses.append("s.archived = 1")
        elif not include_archived:
            where_clauses.append("s.archived = 0")

        where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

        id_needle = (id_query or "").strip().lower()
        if order_by_last_active:
            outer_where = where_sql
            id_params: List[Any] = []
            if id_needle:
                id_clause = (
                    "EXISTS (SELECT 1 FROM chain cq"
                    "        WHERE cq.root_id = s.id"
                    "          AND LOWER(cq.cur_id) LIKE %s ESCAPE '\\')"
                )
                like_pattern = (
                    "%"
                    + id_needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                    + "%"
                )
                id_params = [like_pattern]
                outer_where = (
                    f"{where_sql} AND {id_clause}" if where_sql else f"WHERE {id_clause}"
                )
            query = f"""
                WITH RECURSIVE chain(root_id, cur_id) AS (
                    SELECT s.id, s.id FROM sessions s {where_sql}
                    UNION ALL
                    SELECT c.root_id, child.id
                    FROM chain c
                    JOIN sessions parent ON parent.id = c.cur_id
                    JOIN sessions child ON child.parent_session_id = c.cur_id
                    WHERE parent.end_reason = 'compression'
                      AND child.started_at >= parent.ended_at
                ),
                chain_max AS (
                    SELECT
                        root_id,
                        MAX(COALESCE(
                            (SELECT MAX(m.timestamp) FROM messages m WHERE m.session_id = cur_id),
                            (SELECT started_at FROM sessions ss WHERE ss.id = cur_id)
                        )) AS effective_last_active
                    FROM chain
                    GROUP BY root_id
                )
                SELECT s.*,
                    COALESCE(
                        (SELECT SUBSTRING(REPLACE(REPLACE(m.content, E'\\n', ' '), E'\\r', ' '), 1, 63)
                         FROM messages m
                         WHERE m.session_id = s.id AND m.role = 'user' AND m.content IS NOT NULL
                         ORDER BY m.timestamp, m.id LIMIT 1),
                        ''
                    ) AS _preview_raw,
                    COALESCE(
                        (SELECT MAX(m2.timestamp) FROM messages m2 WHERE m2.session_id = s.id),
                        s.started_at
                    ) AS last_active,
                    COALESCE(cm.effective_last_active, s.started_at) AS _effective_last_active
                FROM sessions s
                LEFT JOIN chain_max cm ON cm.root_id = s.id
                {outer_where}
                ORDER BY _effective_last_active DESC, s.started_at DESC, s.id DESC
                LIMIT %s OFFSET %s
            """
            params = params + params + id_params + [limit, offset]
        else:
            query = f"""
                SELECT s.*,
                    COALESCE(
                        (SELECT SUBSTRING(REPLACE(REPLACE(m.content, E'\\n', ' '), E'\\r', ' '), 1, 63)
                         FROM messages m
                         WHERE m.session_id = s.id AND m.role = 'user' AND m.content IS NOT NULL
                         ORDER BY m.timestamp, m.id LIMIT 1),
                        ''
                    ) AS _preview_raw,
                    COALESCE(
                        (SELECT MAX(m2.timestamp) FROM messages m2 WHERE m2.session_id = s.id),
                        s.started_at
                    ) AS last_active
                FROM sessions s
                {where_sql}
                ORDER BY s.started_at DESC
                LIMIT %s OFFSET %s
            """
            params.extend([limit, offset])

        cur = self._dict_cursor()
        cur.execute(query, params)
        rows = cur.fetchall()

        sessions = []
        for row in rows:
            s = dict(row)
            raw = s.pop("_preview_raw", "").strip()
            if raw:
                text = raw[:60]
                s["preview"] = text + ("..." if len(raw) > 60 else "")
            else:
                s["preview"] = ""
            s.pop("_effective_last_active", None)
            sessions.append(s)

        if project_compression_tips and not include_children:
            projected = []
            for s in sessions:
                if s.get("end_reason") != "compression":
                    projected.append(s)
                    continue
                tip_id = self.get_compression_tip(s["id"])
                if tip_id == s["id"]:
                    projected.append(s)
                    continue
                tip_row = self._get_session_rich_row(tip_id)
                if not tip_row:
                    projected.append(s)
                    continue
                merged = dict(s)
                for key in (
                    "id", "ended_at", "end_reason", "message_count",
                    "tool_call_count", "title", "last_active", "preview",
                    "model", "system_prompt", "cwd",
                ):
                    if key in tip_row:
                        merged[key] = tip_row[key]
                merged["_lineage_root_id"] = s["id"]
                projected.append(merged)
            sessions = projected

        return sessions

    def _get_session_rich_row(self, session_id: str) -> Optional[Dict[str, Any]]:
        query = """
            SELECT s.*,
                COALESCE(
                    (SELECT SUBSTRING(REPLACE(REPLACE(m.content, E'\\n', ' '), E'\\r', ' '), 1, 63)
                     FROM messages m
                     WHERE m.session_id = s.id AND m.role = 'user' AND m.content IS NOT NULL
                     ORDER BY m.timestamp, m.id LIMIT 1),
                    ''
                ) AS _preview_raw,
                COALESCE(
                    (SELECT MAX(m2.timestamp) FROM messages m2 WHERE m2.session_id = s.id),
                    s.started_at
                ) AS last_active
            FROM sessions s
            WHERE s.id = %s
        """
        cur = self._dict_cursor()
        cur.execute(query, (session_id,))
        row = cur.fetchone()
        if not row:
            return None
        s = dict(row)
        raw = s.pop("_preview_raw", "").strip()
        if raw:
            text = raw[:60]
            s["preview"] = text + ("..." if len(raw) > 60 else "")
        else:
            s["preview"] = ""
        return s

    def session_count(
        self,
        source: str = None,
        min_message_count: int = 0,
        include_archived: bool = False,
        archived_only: bool = False,
        exclude_children: bool = False,
    ) -> int:
        where_clauses = []
        params = []

        if exclude_children:
            where_clauses.append(
                "(s.parent_session_id IS NULL"
                " OR EXISTS (SELECT 1 FROM sessions p"
                "            WHERE p.id = s.parent_session_id"
                "            AND p.end_reason = 'branched'"
                "            AND s.started_at >= p.ended_at))"
            )
        if source:
            where_clauses.append("s.source = %s")
            params.append(source)
        if min_message_count > 0:
            where_clauses.append("s.message_count >= %s")
            params.append(min_message_count)
        if archived_only:
            where_clauses.append("s.archived = 1")
        elif not include_archived:
            where_clauses.append("s.archived = 0")

        where_sql = f" WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

        cur = self._dict_cursor()
        cur.execute(f"SELECT COUNT(*) FROM sessions s{where_sql}", params)
        return cur.fetchone()["count"]

    def prune_empty_ghost_sessions(self, sessions_dir: Optional[Path] = None) -> int:
        cutoff = time.time() - 86400

        def _do(cur):
            cur.execute("""
                SELECT id FROM sessions
                WHERE source = 'tui'
                  AND title IS NULL
                  AND ended_at IS NOT NULL
                  AND started_at < %s
                  AND NOT EXISTS (
                      SELECT 1 FROM messages WHERE messages.session_id = sessions.id
                  )
            """, (cutoff,))
            rows = cur.fetchall()
            ids = [r["id"] for r in rows]
            if ids:
                cur.execute(
                    "DELETE FROM sessions WHERE id = ANY(%s)", (ids,)
                )
            return ids

        removed_ids = self._execute_write(_do) or []
        if sessions_dir and removed_ids:
            for sid in removed_ids:
                self._remove_session_files(sessions_dir, sid)
        return len(removed_ids)

    def finalize_orphaned_compression_sessions(self) -> int:
        cutoff = time.time() - 604800

        def _do(cur):
            now = time.time()
            cur.execute(
                """
                UPDATE sessions
                SET ended_at = %s,
                    end_reason = 'orphaned_compression'
                WHERE api_call_count = 0
                  AND end_reason IS NULL
                  AND ended_at IS NULL
                  AND started_at < %s
                  AND parent_session_id IS NOT NULL
                  AND EXISTS (
                      SELECT 1 FROM sessions p
                      WHERE p.id = sessions.parent_session_id
                        AND p.end_reason = 'compression'
                        AND p.ended_at IS NOT NULL
                  )
                  AND EXISTS (
                      SELECT 1 FROM messages m
                      WHERE m.session_id = sessions.id
                  )
                """,
                (now, cutoff),
            )
            return cur.rowcount

        return self._execute_write(_do) or 0

    # =========================================================================
    # Message storage
    # =========================================================================

    def _raw_append_message(
        self,
        session_id: str,
        role: str,
        content: Any = None,
        tool_name: str = None,
        tool_calls_json: str = None,
        tool_call_id: str = None,
        token_count: int = None,
        finish_reason: str = None,
        reasoning: str = None,
        reasoning_content: str = None,
        reasoning_details_json: str = None,
        codex_reasoning_items_json: str = None,
        codex_message_items_json: str = None,
        platform_message_id: str = None,
        observed: bool = False,
    ) -> int:
        num_tool_calls = 0
        if tool_calls_json is not None:
            try:
                parsed = json.loads(tool_calls_json)
                num_tool_calls = len(parsed) if isinstance(parsed, list) else 1
            except (json.JSONDecodeError, TypeError):
                num_tool_calls = 1

        def _do(cur):
            cur.execute(
                """INSERT INTO messages (session_id, role, content, tool_call_id,
                   tool_calls, tool_name, timestamp, token_count, finish_reason,
                   reasoning, reasoning_content, reasoning_details, codex_reasoning_items,
                   codex_message_items, platform_message_id, observed)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                   RETURNING id""",
                (
                    session_id,
                    role,
                    content,
                    tool_call_id,
                    tool_calls_json,
                    tool_name,
                    time.time(),
                    token_count,
                    finish_reason,
                    reasoning,
                    reasoning_content,
                    reasoning_details_json,
                    codex_reasoning_items_json,
                    codex_message_items_json,
                    platform_message_id,
                    1 if observed else 0,
                ),
            )
            msg_id = cur.fetchone()["id"]

            if num_tool_calls > 0:
                cur.execute(
                    """UPDATE sessions SET message_count = message_count + 1,
                       tool_call_count = tool_call_count + %s WHERE id = %s""",
                    (num_tool_calls, session_id),
                )
            else:
                cur.execute(
                    "UPDATE sessions SET message_count = message_count + 1 WHERE id = %s",
                    (session_id,),
                )
            return msg_id

        return self._execute_write(_do)

    def _raw_replace_messages(
        self, session_id: str, raw_messages: List[Dict[str, Any]],
    ) -> None:
        def _do(cur):
            cur.execute(
                "DELETE FROM messages WHERE session_id = %s", (session_id,)
            )
            cur.execute(
                "UPDATE sessions SET message_count = 0, tool_call_count = 0 WHERE id = %s",
                (session_id,),
            )

            now_ts = time.time()
            total_messages = 0
            total_tool_calls = 0
            for msg in raw_messages:
                role = msg.get("role", "unknown")

                tool_calls_json = msg.get("tool_calls_json")
                if tool_calls_json is None:
                    tc = msg.get("tool_calls")
                    if isinstance(tc, str):
                        tool_calls_json = tc
                    elif tc is not None:
                        tool_calls_json = json.dumps(tc)

                reasoning_details_json = msg.get("reasoning_details_json")
                if reasoning_details_json is None:
                    rd = msg.get("reasoning_details") if role == "assistant" else None
                    if rd is not None and not isinstance(rd, str):
                        reasoning_details_json = json.dumps(rd)
                    else:
                        reasoning_details_json = rd

                codex_items_json = msg.get("codex_reasoning_items_json")
                if codex_items_json is None:
                    ci = msg.get("codex_reasoning_items") if role == "assistant" else None
                    if ci is not None and not isinstance(ci, str):
                        codex_items_json = json.dumps(ci)
                    else:
                        codex_items_json = ci

                codex_message_items_json = msg.get("codex_message_items_json")
                if codex_message_items_json is None:
                    cm = msg.get("codex_message_items") if role == "assistant" else None
                    if cm is not None and not isinstance(cm, str):
                        codex_message_items_json = json.dumps(cm)
                    else:
                        codex_message_items_json = cm

                platform_msg_id = (
                    msg.get("platform_message_id") or msg.get("message_id")
                )

                cur.execute(
                    """INSERT INTO messages (session_id, role, content, tool_call_id,
                       tool_calls, tool_name, timestamp, token_count, finish_reason,
                       reasoning, reasoning_content, reasoning_details, codex_reasoning_items,
                       codex_message_items, platform_message_id, observed)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                    (
                        session_id,
                        role,
                        msg.get("content"),
                        msg.get("tool_call_id"),
                        tool_calls_json,
                        msg.get("tool_name"),
                        now_ts,
                        msg.get("token_count"),
                        msg.get("finish_reason"),
                        msg.get("reasoning") if role == "assistant" else None,
                        msg.get("reasoning_content") if role == "assistant" else None,
                        reasoning_details_json,
                        codex_items_json,
                        codex_message_items_json,
                        platform_msg_id,
                        1 if msg.get("observed") else 0,
                    ),
                )
                total_messages += 1
                tc_check = msg.get("tool_calls")
                if tc_check is not None:
                    total_tool_calls += (
                        len(tc_check) if isinstance(tc_check, list) else 1
                    )
                now_ts += 1e-6

            cur.execute(
                "UPDATE sessions SET message_count = %s, tool_call_count = %s WHERE id = %s",
                (total_messages, total_tool_calls, session_id),
            )

        self._execute_write(_do)

    def _raw_get_messages(
        self, session_id: str, include_inactive: bool = False,
    ) -> List[Dict[str, Any]]:
        active_clause = "" if include_inactive else " AND active = 1"
        cur = self._dict_cursor()
        cur.execute(
            f"SELECT * FROM messages WHERE session_id = %s"
            f"{active_clause} ORDER BY id",
            (session_id,),
        )
        rows = cur.fetchall()
        return [self._pg_row_to_dict(row) for row in rows]

    def _pg_row_to_dict(self, row) -> Dict[str, Any]:
        """Convert a dict_row result to a plain dict with JSONB fields as strings."""
        d = dict(row)
        # JSONB columns come back as Python objects from psycopg;
        # the ABC expects them as strings for _raw_* methods.
        for key in ("tool_calls", "reasoning_details", "codex_reasoning_items", "codex_message_items"):
            if key in d and d[key] is not None and not isinstance(d[key], str):
                d[key] = json.dumps(d[key])
        return d

    def get_messages_around(
        self,
        session_id: str,
        around_message_id: int,
        window: int = 5,
    ) -> Dict[str, Any]:
        if window < 0:
            window = 0
        cur = self._dict_cursor()
        cur.execute(
            "SELECT 1 FROM messages WHERE id = %s AND session_id = %s LIMIT 1",
            (around_message_id, session_id),
        )
        anchor_exists = cur.fetchone()
        if not anchor_exists:
            return {"window": [], "messages_before": 0, "messages_after": 0}

        cur.execute(
            "SELECT * FROM messages "
            "WHERE session_id = %s AND id <= %s "
            "ORDER BY id DESC LIMIT %s",
            (session_id, around_message_id, window + 1),
        )
        before_rows = cur.fetchall()

        cur.execute(
            "SELECT * FROM messages "
            "WHERE session_id = %s AND id > %s "
            "ORDER BY id ASC LIMIT %s",
            (session_id, around_message_id, window),
        )
        after_rows = cur.fetchall()

        rows = list(reversed(before_rows)) + list(after_rows)
        result = [self._pg_row_to_dict(row) for row in rows]

        messages_before = max(0, len(before_rows) - 1)
        messages_after = len(after_rows)
        return {
            "window": result,
            "messages_before": messages_before,
            "messages_after": messages_after,
        }

    def _raw_get_messages_by_ids(
        self, message_ids: List[int],
    ) -> Dict[int, Dict[str, Any]]:
        if not message_ids:
            return {}
        cur = self._dict_cursor()
        cur.execute(
            "SELECT * FROM messages WHERE id = ANY(%s)",
            (list(message_ids),),
        )
        rows = cur.fetchall()
        result: Dict[int, Dict[str, Any]] = {}
        for row in rows:
            msg = self._pg_row_to_dict(row)
            result[msg["id"]] = msg
        return result

    def resolve_resume_session_id(self, session_id: str) -> str:
        if not session_id:
            return session_id

        cur = self._dict_cursor()
        try:
            cur.execute(
                "SELECT 1 FROM messages WHERE session_id = %s LIMIT 1",
                (session_id,),
            )
            row = cur.fetchone()
        except Exception:
            return session_id
        if row is not None:
            return session_id

        current = session_id
        seen = {current}
        for _ in range(32):
            try:
                cur.execute(
                    "SELECT id FROM sessions "
                    "WHERE parent_session_id = %s "
                    "ORDER BY started_at DESC, id DESC LIMIT 1",
                    (current,),
                )
                child_row = cur.fetchone()
            except Exception:
                return session_id
            if child_row is None:
                return session_id
            child_id = child_row["id"]
            if not child_id or child_id in seen:
                return session_id
            seen.add(child_id)
            try:
                cur.execute(
                    "SELECT 1 FROM messages WHERE session_id = %s LIMIT 1",
                    (child_id,),
                )
                msg_row = cur.fetchone()
            except Exception:
                return session_id
            if msg_row is not None:
                return child_id
            current = child_id
        return session_id

    def _raw_list_recent_user_messages(
        self,
        session_id: str,
        limit: int = 20,
        include_inactive: bool = False,
    ) -> List[Dict[str, Any]]:
        active_clause = "" if include_inactive else " AND active = 1"
        cur = self._dict_cursor()
        cur.execute(
            "SELECT id, timestamp, content FROM messages "
            "WHERE session_id = %s AND role = 'user'"
            f"{active_clause} "
            "ORDER BY id DESC LIMIT %s",
            (session_id, int(limit)),
        )
        rows = cur.fetchall()

        result: List[Dict[str, Any]] = []
        for row in rows:
            result.append({
                "id": row["id"],
                "timestamp": row["timestamp"],
                "content": row["content"],
            })
        return result

    def message_count(self, session_id: str = None) -> int:
        cur = self._dict_cursor()
        if session_id:
            cur.execute(
                "SELECT COUNT(*) FROM messages WHERE session_id = %s", (session_id,)
            )
        else:
            cur.execute("SELECT COUNT(*) FROM messages")
        return cur.fetchone()["count"]

    def _fetch_bookend_messages(
        self,
        session_id: str,
        max_id: int = None,
        min_id: int = None,
        limit: int = 3,
        direction: str = "start",
        keep_roles: Optional[Tuple[str, ...]] = ("user", "assistant"),
    ) -> List[Dict[str, Any]]:
        cur = self._dict_cursor()
        role_clause = ""
        role_params: list = []
        if keep_roles is not None:
            role_clause = " AND role = ANY(%s)"
            role_params = [list(keep_roles)]

        if direction == "start" and max_id is not None:
            cur.execute(
                f"SELECT * FROM messages "
                f"WHERE session_id = %s AND id < %s{role_clause} "
                f"AND length(content) > 0 "
                f"ORDER BY id ASC LIMIT %s",
                (session_id, max_id, *role_params, limit),
            )
            rows = cur.fetchall()
        elif direction == "end" and min_id is not None:
            cur.execute(
                f"SELECT * FROM messages "
                f"WHERE session_id = %s AND id > %s{role_clause} "
                f"AND length(content) > 0 "
                f"ORDER BY id DESC LIMIT %s",
                (session_id, min_id, *role_params, limit),
            )
            rows = list(reversed(cur.fetchall()))
        else:
            rows = []

        return [self._pg_row_to_dict(row) for row in rows]

    # =========================================================================
    # Rewind
    # =========================================================================

    def rewind_to_message(
        self, session_id: str, target_message_id: int,
    ) -> Dict[str, Any]:
        cur = self._dict_cursor()
        cur.execute(
            "SELECT * FROM messages WHERE id = %s AND session_id = %s",
            (target_message_id, session_id),
        )
        row = cur.fetchone()
        if row is None:
            raise ValueError(
                f"message {target_message_id} not found in session {session_id}"
            )
        target_row = self._pg_row_to_dict(row)
        if target_row.get("role") != "user":
            raise ValueError(
                f"rewind target must be a 'user' message (got role="
                f"{target_row.get('role')!r}, id={target_message_id})"
            )

        target_row["content"] = self._decode_content(target_row.get("content"))

        def _do(cur2):
            cur2.execute(
                "SELECT id FROM messages "
                "WHERE session_id = %s AND id >= %s AND active = 1",
                (session_id, target_message_id),
            )
            ids = [r["id"] for r in cur2.fetchall()]
            if ids:
                cur2.execute(
                    "UPDATE messages SET active = 0 WHERE id = ANY(%s)",
                    (ids,),
                )
            cur2.execute(
                "UPDATE sessions SET rewind_count = COALESCE(rewind_count, 0) + 1 "
                "WHERE id = %s",
                (session_id,),
            )
            return ids

        rewound = self._execute_write(_do)

        cur.execute(
            "SELECT MAX(id) FROM messages WHERE session_id = %s AND active = 1",
            (session_id,),
        )
        head_row = cur.fetchone()
        new_head_id = head_row["max"] if head_row and head_row["max"] is not None else None

        return {
            "rewound_count": len(rewound),
            "target_message": target_row,
            "new_head_id": new_head_id,
        }

    def restore_rewound(self, session_id: str, since_message_id: int) -> int:
        def _do(cur):
            cur.execute(
                "SELECT id FROM messages "
                "WHERE session_id = %s AND id >= %s AND active = 0",
                (session_id, since_message_id),
            )
            ids = [r["id"] for r in cur.fetchall()]
            if ids:
                cur.execute(
                    "UPDATE messages SET active = 1 WHERE id = ANY(%s)",
                    (ids,),
                )
            return len(ids)

        return self._execute_write(_do)

    # =========================================================================
    # Search
    # =========================================================================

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
        if not self._fts_enabled:
            return []

        if not query or not query.strip():
            return []

        query_clean = query.strip()

        if isinstance(sort, str):
            sort_norm = sort.strip().lower()
            if sort_norm not in ("newest", "oldest"):
                sort_norm = None
        else:
            sort_norm = None

        if sort_norm == "newest":
            order_by_sql = "ORDER BY m.timestamp DESC, ts_rank(m.content_tsv, query) DESC"
        elif sort_norm == "oldest":
            order_by_sql = "ORDER BY m.timestamp ASC, ts_rank(m.content_tsv, query) DESC"
        else:
            order_by_sql = "ORDER BY ts_rank(m.content_tsv, query) DESC"

        is_cjk = self._contains_cjk(query_clean)

        if is_cjk:
            escaped_query = query_clean.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            where_parts = [
                "(m.content LIKE %s ESCAPE '\\' OR m.tool_name LIKE %s ESCAPE '\\' OR m.tool_calls::text LIKE %s ESCAPE '\\')"
            ]
            search_params = [f"%{escaped_query}%", f"%{escaped_query}%", f"%{escaped_query}%"]
            order_by_sql = "ORDER BY m.timestamp DESC"
        else:
            where_parts = ["m.content_tsv @@ plainto_tsquery('english', %s)"]
            search_params = [query_clean]

        if not include_inactive:
            where_parts.append("m.active = 1")

        if source_filter is not None:
            where_parts.append("s.source = ANY(%s)")
            search_params.append(source_filter)

        if exclude_sources is not None:
            where_parts.append("s.source != ALL(%s)")
            search_params.append(exclude_sources)

        if role_filter:
            where_parts.append("m.role = ANY(%s)")
            search_params.append(role_filter)

        where_sql = " AND ".join(where_parts)

        if is_cjk:
            sql = f"""
                SELECT
                    m.id,
                    m.session_id,
                    m.role,
                    SUBSTRING(m.content FROM 1 FOR 120) AS snippet,
                    m.content,
                    m.timestamp,
                    m.tool_name,
                    s.source,
                    s.model,
                    s.started_at AS session_started
                FROM messages m
                JOIN sessions s ON s.id = m.session_id
                WHERE {where_sql}
                {order_by_sql}
                LIMIT %s OFFSET %s
            """
        else:
            sql = f"""
                SELECT
                    m.id,
                    m.session_id,
                    m.role,
                    ts_headline('english', m.content, plainto_tsquery('english', %s),
                                'StartSel=>>>, StopSel=<<<, MaxWords=40, MinWords=20') AS snippet,
                    m.content,
                    m.timestamp,
                    m.tool_name,
                    s.source,
                    s.model,
                    s.started_at AS session_started
                FROM messages m
                JOIN sessions s ON s.id = m.session_id,
                     plainto_tsquery('english', %s) query
                WHERE {where_sql}
                {order_by_sql}
                LIMIT %s OFFSET %s
            """
            search_params = [query_clean, query_clean] + search_params

        search_params.extend([limit, offset])

        cur = self._dict_cursor()
        try:
            cur.execute(sql, search_params)
        except psycopg.Error:
            return []
        matches = [dict(row) for row in cur.fetchall()]

        # Enrich with context messages
        for match in matches:
            try:
                cur2 = self._dict_cursor()
                cur2.execute(
                    """WITH target AS (
                           SELECT session_id, timestamp, id
                           FROM messages
                           WHERE id = %s
                       )
                       SELECT role, content
                       FROM (
                           SELECT m2.id, m2.timestamp, m2.role, m2.content
                           FROM messages m2
                           JOIN target t ON t.session_id = m2.session_id
                           WHERE (m2.timestamp < t.timestamp)
                              OR (m2.timestamp = t.timestamp AND m2.id < t.id)
                           ORDER BY m2.timestamp DESC, m2.id DESC
                           LIMIT 1
                       ) prev
                       UNION ALL
                       SELECT role, content
                       FROM messages
                       WHERE id = %s
                       UNION ALL
                       SELECT role, content
                       FROM (
                           SELECT m2.id, m2.timestamp, m2.role, m2.content
                           FROM messages m2
                           JOIN target t ON t.session_id = m2.session_id
                           WHERE (m2.timestamp > t.timestamp)
                              OR (m2.timestamp = t.timestamp AND m2.id > t.id)
                           ORDER BY m2.timestamp ASC, m2.id ASC
                           LIMIT 1
                       ) next""",
                    (match["id"], match["id"]),
                )
                context_msgs = []
                for r in cur2.fetchall():
                    raw = r["content"]
                    decoded = self._decode_content(raw)
                    if isinstance(decoded, list):
                        text_parts = [
                            p.get("text", "") for p in decoded
                            if isinstance(p, dict) and p.get("type") == "text"
                        ]
                        text = " ".join(t for t in text_parts if t).strip()
                        preview = text or "[multimodal content]"
                    elif isinstance(decoded, str):
                        preview = decoded
                    else:
                        preview = ""
                    context_msgs.append(
                        {"role": r["role"], "content": preview[:200]}
                    )
                match["context"] = context_msgs
            except Exception:
                match["context"] = []

        for match in matches:
            match.pop("content", None)

        return matches

    def search_sessions_by_id(
        self,
        query: str,
        limit: int = 20,
        include_archived: bool = True,
    ) -> List[Dict[str, Any]]:
        needle = (query or "").strip().lower()
        if not needle or limit <= 0:
            return []

        candidates = self.list_sessions_rich(
            limit=max(limit * 4, limit),
            offset=0,
            include_archived=include_archived,
            order_by_last_active=True,
            id_query=needle,
        )

        def score(row: Dict[str, Any]) -> int:
            ids = [str(row.get("id") or ""), str(row.get("_lineage_root_id") or "")]
            normalized = [value.lower() for value in ids if value]
            if any(value == needle for value in normalized):
                return 0
            if any(value.startswith(needle) for value in normalized):
                return 1
            return 2

        ranked = sorted(
            enumerate(candidates),
            key=lambda item: (score(item[1]), item[0]),
        )
        return [row for _, row in ranked[:limit]]

    def search_sessions(
        self,
        source: str = None,
        limit: int = 20,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        select_with_last_active = (
            "SELECT s.*, COALESCE(m.last_active, s.started_at) AS last_active "
            "FROM sessions s "
            "LEFT JOIN ("
            "SELECT session_id, MAX(timestamp) AS last_active "
            "FROM messages GROUP BY session_id"
            ") m ON m.session_id = s.id "
        )
        cur = self._dict_cursor()
        if source:
            cur.execute(
                f"{select_with_last_active}"
                "WHERE s.source = %s "
                "ORDER BY last_active DESC, s.started_at DESC, s.id DESC LIMIT %s OFFSET %s",
                (source, limit, offset),
            )
        else:
            cur.execute(
                f"{select_with_last_active}"
                "ORDER BY last_active DESC, s.started_at DESC, s.id DESC LIMIT %s OFFSET %s",
                (limit, offset),
            )
        return [dict(row) for row in cur.fetchall()]

    # =========================================================================
    # Export / cleanup
    # =========================================================================

    @staticmethod
    def _remove_session_files(sessions_dir: Optional[Path], session_id: str) -> None:
        if sessions_dir is None:
            return
        for suffix in (".json", ".jsonl"):
            p = sessions_dir / f"{session_id}{suffix}"
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass
        try:
            for p in sessions_dir.glob(f"request_dump_{session_id}_*.json"):
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    pass
        except OSError:
            pass

    def delete_session(
        self,
        session_id: str,
        sessions_dir: Optional[Path] = None,
    ) -> bool:
        def _do(cur):
            cur.execute(
                "SELECT COUNT(*) FROM sessions WHERE id = %s", (session_id,)
            )
            if cur.fetchone()["count"] == 0:
                return False
            cur.execute(
                "UPDATE sessions SET parent_session_id = NULL "
                "WHERE parent_session_id = %s",
                (session_id,),
            )
            cur.execute("DELETE FROM messages WHERE session_id = %s", (session_id,))
            cur.execute("DELETE FROM sessions WHERE id = %s", (session_id,))
            return True

        deleted = self._execute_write(_do)
        if deleted:
            self._remove_session_files(sessions_dir, session_id)
        return deleted

    def delete_sessions(
        self,
        session_ids: List[str],
        sessions_dir: Optional[Path] = None,
    ) -> int:
        if not session_ids:
            return 0
        unique_ids = list({sid for sid in session_ids if isinstance(sid, str) and sid})
        if not unique_ids:
            return 0

        removed_ids: list[str] = []

        def _do(cur):
            cur.execute(
                "SELECT id FROM sessions WHERE id = ANY(%s)",
                (unique_ids,),
            )
            existing = [row["id"] for row in cur.fetchall()]
            if not existing:
                return 0

            cur.execute(
                "UPDATE sessions SET parent_session_id = NULL "
                "WHERE parent_session_id = ANY(%s)",
                (existing,),
            )
            cur.execute(
                "DELETE FROM messages WHERE session_id = ANY(%s)",
                (existing,),
            )
            cur.execute(
                "DELETE FROM sessions WHERE id = ANY(%s)",
                (existing,),
            )
            removed_ids.extend(existing)
            return len(existing)

        count = self._execute_write(_do)
        for sid in removed_ids:
            self._remove_session_files(sessions_dir, sid)
        return count

    def prune_sessions(
        self,
        older_than_days: int = 90,
        source: str = None,
        sessions_dir: Optional[Path] = None,
    ) -> int:
        cutoff = time.time() - (older_than_days * 86400)
        removed_ids: list[str] = []

        def _do(cur):
            if source:
                cur.execute(
                    """SELECT id FROM sessions
                       WHERE started_at < %s AND ended_at IS NOT NULL AND source = %s""",
                    (cutoff, source),
                )
            else:
                cur.execute(
                    "SELECT id FROM sessions WHERE started_at < %s AND ended_at IS NOT NULL",
                    (cutoff,),
                )
            session_ids = {row["id"] for row in cur.fetchall()}

            if not session_ids:
                return 0

            sid_list = list(session_ids)
            cur.execute(
                "UPDATE sessions SET parent_session_id = NULL "
                "WHERE parent_session_id = ANY(%s)",
                (sid_list,),
            )

            for sid in sid_list:
                cur.execute("DELETE FROM messages WHERE session_id = %s", (sid,))
                cur.execute("DELETE FROM sessions WHERE id = %s", (sid,))
                removed_ids.append(sid)
            return len(sid_list)

        count = self._execute_write(_do)
        for sid in removed_ids:
            self._remove_session_files(sessions_dir, sid)
        return count

    def count_empty_sessions(self) -> int:
        cur = self._dict_cursor()
        cur.execute(
            "SELECT COUNT(*) FROM sessions "
            "WHERE message_count = 0 "
            "AND ended_at IS NOT NULL "
            "AND archived = 0"
        )
        return cur.fetchone()["count"]

    def delete_empty_sessions(
        self,
        sessions_dir: Optional[Path] = None,
    ) -> int:
        removed_ids: list[str] = []

        def _do(cur):
            cur.execute(
                "SELECT id FROM sessions "
                "WHERE message_count = 0 "
                "AND ended_at IS NOT NULL "
                "AND archived = 0"
            )
            session_ids = {row["id"] for row in cur.fetchall()}

            if not session_ids:
                return 0

            sid_list = list(session_ids)
            cur.execute(
                "UPDATE sessions SET parent_session_id = NULL "
                "WHERE parent_session_id = ANY(%s)",
                (sid_list,),
            )

            for sid in sid_list:
                cur.execute(
                    "DELETE FROM messages WHERE session_id = %s", (sid,)
                )
                cur.execute("DELETE FROM sessions WHERE id = %s", (sid,))
                removed_ids.append(sid)
            return len(sid_list)

        count = self._execute_write(_do)
        for sid in removed_ids:
            self._remove_session_files(sessions_dir, sid)
        return count

    # =========================================================================
    # Meta key/value
    # =========================================================================

    def get_meta(self, key: str) -> Optional[str]:
        cur = self._dict_cursor()
        cur.execute("SELECT value FROM state_meta WHERE key = %s", (key,))
        row = cur.fetchone()
        if row is None:
            return None
        return row["value"]

    def set_meta(self, key: str, value: str) -> None:
        def _do(cur):
            cur.execute(
                "INSERT INTO state_meta (key, value) VALUES (%s, %s) "
                "ON CONFLICT(key) DO UPDATE SET value = EXCLUDED.value",
                (key, value),
            )
        self._execute_write(_do)

    # =========================================================================
    # Telegram topic mode
    # =========================================================================

    def apply_telegram_topic_migration(self) -> None:
        def _do(cur):
            _run_sql_batch(cur, TELEGRAM_TOPIC_SQL)

            cur.execute(
                "SELECT value FROM state_meta WHERE key = %s",
                ("telegram_dm_topic_schema_version",),
            )
            current = cur.fetchone()
            current_version = int(current["value"]) if current and str(current["value"]).isdigit() else 0
            if current_version < 2:
                cur.execute(
                    "INSERT INTO state_meta (key, value) VALUES (%s, %s) "
                    "ON CONFLICT(key) DO UPDATE SET value = EXCLUDED.value",
                    ("telegram_dm_topic_schema_version", "2"),
                )
        self._execute_write(_do)

    def enable_telegram_topic_mode(
        self,
        *,
        chat_id: str,
        user_id: str,
        has_topics_enabled: Optional[bool] = None,
        allows_users_to_create_topics: Optional[bool] = None,
    ) -> None:
        self.apply_telegram_topic_migration()
        now = time.time()

        def _to_int(value: Optional[bool]) -> Optional[int]:
            if value is None:
                return None
            return 1 if value else 0

        def _do(cur):
            cur.execute(
                """
                INSERT INTO telegram_dm_topic_mode (
                    chat_id, user_id, enabled, activated_at, updated_at,
                    has_topics_enabled, allows_users_to_create_topics,
                    capability_checked_at
                ) VALUES (%s, %s, 1, %s, %s, %s, %s, %s)
                ON CONFLICT(chat_id) DO UPDATE SET
                    user_id = EXCLUDED.user_id,
                    enabled = 1,
                    updated_at = EXCLUDED.updated_at,
                    has_topics_enabled = EXCLUDED.has_topics_enabled,
                    allows_users_to_create_topics = EXCLUDED.allows_users_to_create_topics,
                    capability_checked_at = EXCLUDED.capability_checked_at
                """,
                (
                    str(chat_id),
                    str(user_id),
                    now,
                    now,
                    _to_int(has_topics_enabled),
                    _to_int(allows_users_to_create_topics),
                    now,
                ),
            )
        self._execute_write(_do)

    def disable_telegram_topic_mode(
        self,
        *,
        chat_id: str,
        clear_bindings: bool = True,
    ) -> None:
        def _do(cur):
            cur.execute(
                "UPDATE telegram_dm_topic_mode SET enabled = 0, updated_at = %s "
                "WHERE chat_id = %s",
                (time.time(), str(chat_id)),
            )
            if clear_bindings:
                cur.execute(
                    "DELETE FROM telegram_dm_topic_bindings WHERE chat_id = %s",
                    (str(chat_id),),
                )
        self._execute_write(_do)

    def is_telegram_topic_mode_enabled(self, *, chat_id: str, user_id: str) -> bool:
        try:
            cur = self._dict_cursor()
            cur.execute(
                """
                SELECT enabled FROM telegram_dm_topic_mode
                WHERE chat_id = %s AND user_id = %s
                """,
                (str(chat_id), str(user_id)),
            )
            row = cur.fetchone()
        except psycopg.Error:
            return False
        if row is None:
            return False
        return bool(row["enabled"])

    def get_telegram_topic_binding(
        self,
        *,
        chat_id: str,
        thread_id: str,
    ) -> Optional[Dict[str, Any]]:
        try:
            cur = self._dict_cursor()
            cur.execute(
                """
                SELECT * FROM telegram_dm_topic_bindings
                WHERE chat_id = %s AND thread_id = %s
                """,
                (str(chat_id), str(thread_id)),
            )
            row = cur.fetchone()
        except psycopg.Error:
            return None
        return dict(row) if row else None

    def list_telegram_topic_bindings_for_chat(
        self,
        *,
        chat_id: str,
    ) -> List[Dict[str, Any]]:
        try:
            cur = self._dict_cursor()
            cur.execute(
                "SELECT * FROM telegram_dm_topic_bindings "
                "WHERE chat_id = %s ORDER BY updated_at DESC",
                (str(chat_id),),
            )
            rows = cur.fetchall()
        except psycopg.Error:
            return []
        return [dict(row) for row in rows]

    def get_telegram_topic_binding_by_session(
        self,
        *,
        session_id: str,
    ) -> Optional[Dict[str, Any]]:
        try:
            cur = self._dict_cursor()
            cur.execute(
                """
                SELECT * FROM telegram_dm_topic_bindings
                WHERE session_id = %s
                """,
                (str(session_id),),
            )
            row = cur.fetchone()
        except psycopg.Error:
            return None
        return dict(row) if row else None

    def bind_telegram_topic(
        self,
        *,
        chat_id: str,
        thread_id: str,
        user_id: str,
        session_key: str,
        session_id: str,
        managed_mode: str = "auto",
    ) -> None:
        self.apply_telegram_topic_migration()
        now = time.time()
        chat_id = str(chat_id)
        thread_id = str(thread_id)
        user_id = str(user_id)
        session_key = str(session_key)
        session_id = str(session_id)

        def _do(cur):
            cur.execute(
                """
                SELECT chat_id, thread_id FROM telegram_dm_topic_bindings
                WHERE session_id = %s
                """,
                (session_id,),
            )
            existing_session = cur.fetchone()
            if existing_session is not None:
                linked_chat = existing_session["chat_id"]
                linked_thread = existing_session["thread_id"]
                if str(linked_chat) != chat_id or str(linked_thread) != thread_id:
                    raise ValueError("session is already linked to another Telegram topic")

            cur.execute(
                """
                INSERT INTO telegram_dm_topic_bindings (
                    chat_id, thread_id, user_id, session_key, session_id,
                    managed_mode, linked_at, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT(chat_id, thread_id) DO UPDATE SET
                    user_id = EXCLUDED.user_id,
                    session_key = EXCLUDED.session_key,
                    session_id = EXCLUDED.session_id,
                    managed_mode = EXCLUDED.managed_mode,
                    updated_at = EXCLUDED.updated_at
                """,
                (
                    chat_id,
                    thread_id,
                    user_id,
                    session_key,
                    session_id,
                    managed_mode,
                    now,
                    now,
                ),
            )
        self._execute_write(_do)

    def is_telegram_session_linked_to_topic(self, *, session_id: str) -> bool:
        try:
            cur = self._dict_cursor()
            cur.execute(
                """
                SELECT 1 FROM telegram_dm_topic_bindings
                WHERE session_id = %s
                LIMIT 1
                """,
                (str(session_id),),
            )
            row = cur.fetchone()
        except psycopg.Error:
            return False
        return row is not None

    def list_unlinked_telegram_sessions_for_user(
        self,
        *,
        chat_id: str,
        user_id: str,
        limit: int = 10,
    ) -> List[Dict[str, Any]]:
        try:
            cur = self._dict_cursor()
            cur.execute(
                """
                SELECT s.*,
                    COALESCE(
                        (SELECT SUBSTRING(REPLACE(REPLACE(m.content, E'\\n', ' '), E'\\r', ' '), 1, 63)
                         FROM messages m
                         WHERE m.session_id = s.id AND m.role = 'user' AND m.content IS NOT NULL
                         ORDER BY m.timestamp, m.id LIMIT 1),
                        ''
                    ) AS _preview_raw,
                    COALESCE(
                        (SELECT MAX(m2.timestamp) FROM messages m2 WHERE m2.session_id = s.id),
                        s.started_at
                    ) AS last_active
                FROM sessions s
                WHERE s.source = 'telegram'
                  AND s.user_id = %s
                  AND NOT EXISTS (
                      SELECT 1 FROM telegram_dm_topic_bindings b
                      WHERE b.session_id = s.id
                  )
                ORDER BY last_active DESC, s.started_at DESC
                LIMIT %s
                """,
                (str(user_id), int(limit)),
            )
            rows = cur.fetchall()
        except psycopg.Error:
            rows = []

        sessions: List[Dict[str, Any]] = []
        for row in rows:
            session = dict(row)
            raw = str(session.pop("_preview_raw", "") or "").strip()
            session["preview"] = raw[:60] + ("..." if len(raw) > 60 else "") if raw else ""
            sessions.append(session)
        return sessions

    # =========================================================================
    # Handoff (cross-platform session transfer)
    # =========================================================================

    def request_handoff(self, session_id: str, platform: str) -> bool:
        def _do(cur):
            cur.execute(
                "UPDATE sessions "
                "SET handoff_state = 'pending', "
                "    handoff_platform = %s, "
                "    handoff_error = NULL "
                "WHERE id = %s AND (handoff_state IS NULL "
                "                  OR handoff_state IN ('completed', 'failed'))",
                (platform, session_id),
            )
            return cur.rowcount > 0
        return self._execute_write(_do)

    def get_handoff_state(self, session_id: str) -> Optional[Dict[str, Any]]:
        try:
            cur = self._dict_cursor()
            cur.execute(
                "SELECT handoff_state, handoff_platform, handoff_error "
                "FROM sessions WHERE id = %s",
                (session_id,),
            )
            row = cur.fetchone()
            if not row:
                return None
            return {
                "state": row["handoff_state"],
                "platform": row["handoff_platform"],
                "error": row["handoff_error"],
            }
        except Exception:
            return None

    def list_pending_handoffs(self) -> List[Dict[str, Any]]:
        try:
            cur = self._dict_cursor()
            cur.execute(
                "SELECT * FROM sessions "
                "WHERE handoff_state = 'pending' "
                "ORDER BY started_at ASC"
            )
            return [dict(r) for r in cur.fetchall()]
        except Exception:
            return []

    def claim_handoff(self, session_id: str) -> bool:
        def _do(cur):
            cur.execute(
                "UPDATE sessions SET handoff_state = 'running' "
                "WHERE id = %s AND handoff_state = 'pending'",
                (session_id,),
            )
            return cur.rowcount > 0
        return self._execute_write(_do)

    def complete_handoff(self, session_id: str) -> None:
        def _do(cur):
            cur.execute(
                "UPDATE sessions SET handoff_state = 'completed', "
                "handoff_error = NULL WHERE id = %s",
                (session_id,),
            )
        self._execute_write(_do)

    def fail_handoff(self, session_id: str, error: str) -> None:
        def _do(cur):
            cur.execute(
                "UPDATE sessions SET handoff_state = 'failed', "
                "handoff_error = %s WHERE id = %s",
                (error[:500], session_id),
            )
        self._execute_write(_do)

    # =========================================================================
    # Maintenance
    # =========================================================================

    def optimize_fts(self) -> int:
        return 0

    def vacuum(self) -> int:
        old_autocommit = self._conn.autocommit
        try:
            self._conn.autocommit = True
            cur = self._conn.cursor()
            cur.execute("VACUUM ANALYZE")
        except psycopg.Error as exc:
            logger.warning("VACUUM ANALYZE failed: %s", exc)
        finally:
            self._conn.autocommit = old_autocommit
        return 0

    def maybe_auto_prune_and_vacuum(
        self,
        retention_days: int = 90,
        min_interval_hours: int = 24,
        vacuum: bool = True,
        sessions_dir: Optional[Path] = None,
    ) -> Dict[str, Any]:
        result: Dict[str, Any] = {"skipped": False, "pruned": 0, "vacuumed": False}
        try:
            last_raw = self.get_meta("last_auto_prune")
            now = time.time()
            if last_raw:
                try:
                    last_ts = float(last_raw)
                    if now - last_ts < min_interval_hours * 3600:
                        result["skipped"] = True
                        return result
                except (TypeError, ValueError):
                    pass

            pruned = self.prune_sessions(
                older_than_days=retention_days,
                sessions_dir=sessions_dir,
            )
            result["pruned"] = pruned

            if vacuum and pruned > 0:
                try:
                    self.vacuum()
                    result["vacuumed"] = True
                except Exception as exc:
                    logger.warning("VACUUM failed: %s", exc)

            self.set_meta("last_auto_prune", str(now))

            if pruned > 0:
                logger.info(
                    "auto-maintenance: pruned %d session(s) older than %d days%s",
                    pruned,
                    retention_days,
                    " + VACUUM" if result["vacuumed"] else "",
                )
        except Exception as exc:
            logger.warning("auto-maintenance failed: %s", exc)
            result["error"] = str(exc)

        return result
