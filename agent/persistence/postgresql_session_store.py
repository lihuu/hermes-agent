"""PostgreSQL session/message persistence backend."""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from typing import Any, Dict, List, Optional

from agent.memory_manager import sanitize_context

logger = logging.getLogger(__name__)

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:
    psycopg = None
    dict_row = None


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
    parent_session_id TEXT REFERENCES sessions(id),
    started_at DOUBLE PRECISION NOT NULL,
    ended_at DOUBLE PRECISION,
    end_reason TEXT,
    message_count INTEGER NOT NULL DEFAULT 0,
    tool_call_count INTEGER NOT NULL DEFAULT 0,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    reasoning_tokens INTEGER NOT NULL DEFAULT 0,
    billing_provider TEXT,
    billing_base_url TEXT,
    billing_mode TEXT,
    estimated_cost_usd DOUBLE PRECISION,
    actual_cost_usd DOUBLE PRECISION,
    cost_status TEXT,
    cost_source TEXT,
    pricing_version TEXT,
    title TEXT,
    api_call_count INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS messages (
    id BIGSERIAL PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    content TEXT,
    tool_call_id TEXT,
    tool_calls TEXT,
    tool_name TEXT,
    timestamp DOUBLE PRECISION NOT NULL,
    token_count INTEGER,
    finish_reason TEXT,
    reasoning TEXT,
    reasoning_content TEXT,
    reasoning_details TEXT,
    codex_reasoning_items TEXT,
    codex_message_items TEXT
);

CREATE TABLE IF NOT EXISTS state_meta (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE INDEX IF NOT EXISTS idx_pg_sessions_source ON sessions(source);
CREATE INDEX IF NOT EXISTS idx_pg_sessions_parent ON sessions(parent_session_id);
CREATE INDEX IF NOT EXISTS idx_pg_sessions_started ON sessions(started_at DESC);
CREATE INDEX IF NOT EXISTS idx_pg_messages_session ON messages(session_id, timestamp, id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_pg_sessions_title_unique ON sessions(title) WHERE title IS NOT NULL;
"""


class PostgreSQLSessionStore:
    _CONTENT_JSON_PREFIX = "\x00json:"
    MAX_TITLE_LENGTH = 100
    SCHEMA_VERSION = 1

    def __init__(self, *, dsn: str | None = None):
        if psycopg is None:
            raise ImportError(
                "PostgreSQL session storage requires psycopg. Install hermes-agent[postgres]."
            )
        resolved_dsn = dsn or os.environ.get("HERMES_POSTGRESQL_DSN") or os.environ.get("DATABASE_URL")
        if not resolved_dsn:
            raise ValueError("PostgreSQL session storage requires a non-empty DSN")
        self.dsn = resolved_dsn
        self._lock = threading.Lock()
        self._conn = psycopg.connect(self.dsn, autocommit=False, row_factory=dict_row)
        self._init_schema()

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def _execute_write(self, fn):
        with self._lock:
            try:
                result = fn(self._conn)
                self._conn.commit()
                return result
            except Exception:
                self._conn.rollback()
                raise

    def _init_schema(self) -> None:
        def _do(conn):
            with conn.cursor() as cur:
                cur.execute(SCHEMA_SQL)
                cur.execute("SELECT version FROM schema_version LIMIT 1")
                row = cur.fetchone()
                if row is None:
                    cur.execute("INSERT INTO schema_version (version) VALUES (%s)", (self.SCHEMA_VERSION,))
                else:
                    cur.execute("UPDATE schema_version SET version = %s", (self.SCHEMA_VERSION,))
        self._execute_write(_do)

    def _insert_session_row(
        self,
        session_id: str,
        source: str,
        model: str = None,
        model_config: Dict[str, Any] = None,
        system_prompt: str = None,
        user_id: str = None,
        parent_session_id: str = None,
    ) -> None:
        def _do(conn):
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO sessions (
                           id, source, user_id, model, model_config, system_prompt, parent_session_id, started_at
                       ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                       ON CONFLICT (id) DO NOTHING""",
                    (
                        session_id,
                        source,
                        user_id,
                        model,
                        json.dumps(model_config) if model_config else None,
                        system_prompt,
                        parent_session_id,
                        time.time(),
                    ),
                )
        self._execute_write(_do)

    def create_session(self, session_id: str, source: str, **kwargs: Any) -> str:
        self._insert_session_row(session_id, source, **kwargs)
        return session_id

    def ensure_session(self, session_id: str, source: str = "unknown", model: str | None = None, **kwargs: Any) -> str:
        self._insert_session_row(session_id, source, model=model, **kwargs)
        return session_id

    def end_session(self, session_id: str, end_reason: str) -> None:
        def _do(conn):
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE sessions SET ended_at = %s, end_reason = %s WHERE id = %s AND ended_at IS NULL",
                    (time.time(), end_reason, session_id),
                )
        self._execute_write(_do)

    def reopen_session(self, session_id: str) -> None:
        def _do(conn):
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE sessions SET ended_at = NULL, end_reason = NULL WHERE id = %s",
                    (session_id,),
                )
        self._execute_write(_do)

    def get_session(self, session_id: str) -> Dict[str, Any] | None:
        with self._lock:
            with self._conn.cursor() as cur:
                cur.execute("SELECT * FROM sessions WHERE id = %s", (session_id,))
                row = cur.fetchone()
        return dict(row) if row else None

    def update_system_prompt(self, session_id: str, system_prompt: str) -> None:
        def _do(conn):
            with conn.cursor() as cur:
                cur.execute("UPDATE sessions SET system_prompt = %s WHERE id = %s", (system_prompt, session_id))
        self._execute_write(_do)

    def update_token_counts(self, session_id: str, **kwargs: Any) -> None:
        model = kwargs.get("model")
        self._insert_session_row(session_id, "unknown", model=model)
        absolute = bool(kwargs.get("absolute", False))
        input_tokens = int(kwargs.get("input_tokens", 0) or 0)
        output_tokens = int(kwargs.get("output_tokens", 0) or 0)
        cache_read_tokens = int(kwargs.get("cache_read_tokens", 0) or 0)
        cache_write_tokens = int(kwargs.get("cache_write_tokens", 0) or 0)
        reasoning_tokens = int(kwargs.get("reasoning_tokens", 0) or 0)
        estimated_cost_usd = kwargs.get("estimated_cost_usd")
        actual_cost_usd = kwargs.get("actual_cost_usd")
        cost_status = kwargs.get("cost_status")
        cost_source = kwargs.get("cost_source")
        pricing_version = kwargs.get("pricing_version")
        billing_provider = kwargs.get("billing_provider")
        billing_base_url = kwargs.get("billing_base_url")
        billing_mode = kwargs.get("billing_mode")
        api_call_count = int(kwargs.get("api_call_count", 0) or 0)
        if absolute:
            sql = """UPDATE sessions SET
                   input_tokens = %s,
                   output_tokens = %s,
                   cache_read_tokens = %s,
                   cache_write_tokens = %s,
                   reasoning_tokens = %s,
                   estimated_cost_usd = COALESCE(%s, 0),
                   actual_cost_usd = CASE WHEN %s IS NULL THEN actual_cost_usd ELSE %s END,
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
                   estimated_cost_usd = COALESCE(estimated_cost_usd, 0) + COALESCE(%s, 0),
                   actual_cost_usd = CASE WHEN %s IS NULL THEN actual_cost_usd ELSE COALESCE(actual_cost_usd, 0) + %s END,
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
        def _do(conn):
            with conn.cursor() as cur:
                cur.execute(sql, params)
        self._execute_write(_do)

    @classmethod
    def _encode_content(cls, content: Any) -> Any:
        if content is None or isinstance(content, (str, bytes, int, float)):
            return content
        try:
            return cls._CONTENT_JSON_PREFIX + json.dumps(content)
        except (TypeError, ValueError):
            return str(content)

    @classmethod
    def _decode_content(cls, content: Any) -> Any:
        if isinstance(content, str) and content.startswith(cls._CONTENT_JSON_PREFIX):
            try:
                return json.loads(content[len(cls._CONTENT_JSON_PREFIX):])
            except (json.JSONDecodeError, TypeError):
                logger.warning("Failed to decode JSON-encoded message content; returning raw string")
                return content
        return content

    def append_message(self, session_id: str, role: str, content: Any = None, **kwargs: Any) -> int | None:
        tool_calls = kwargs.get("tool_calls")
        num_tool_calls = len(tool_calls) if isinstance(tool_calls, list) else (1 if tool_calls is not None else 0)
        def _do(conn):
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO messages (
                           session_id, role, content, tool_call_id, tool_calls, tool_name, timestamp, token_count,
                           finish_reason, reasoning, reasoning_content, reasoning_details, codex_reasoning_items, codex_message_items
                       ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                       RETURNING id""",
                    (
                        session_id,
                        role,
                        self._encode_content(content),
                        kwargs.get("tool_call_id"),
                        json.dumps(tool_calls) if tool_calls else None,
                        kwargs.get("tool_name"),
                        time.time(),
                        kwargs.get("token_count"),
                        kwargs.get("finish_reason"),
                        kwargs.get("reasoning"),
                        kwargs.get("reasoning_content"),
                        json.dumps(kwargs.get("reasoning_details")) if kwargs.get("reasoning_details") else None,
                        json.dumps(kwargs.get("codex_reasoning_items")) if kwargs.get("codex_reasoning_items") else None,
                        json.dumps(kwargs.get("codex_message_items")) if kwargs.get("codex_message_items") else None,
                    ),
                )
                msg_id = cur.fetchone()["id"]
                if num_tool_calls > 0:
                    cur.execute(
                        "UPDATE sessions SET message_count = message_count + 1, tool_call_count = tool_call_count + %s WHERE id = %s",
                        (num_tool_calls, session_id),
                    )
                else:
                    cur.execute("UPDATE sessions SET message_count = message_count + 1 WHERE id = %s", (session_id,))
                return msg_id
        return self._execute_write(_do)

    def replace_messages(self, session_id: str, messages: List[Dict[str, Any]]) -> None:
        def _do(conn):
            with conn.cursor() as cur:
                cur.execute("DELETE FROM messages WHERE session_id = %s", (session_id,))
                cur.execute("UPDATE sessions SET message_count = 0, tool_call_count = 0 WHERE id = %s", (session_id,))
                now_ts = time.time()
                total_messages = 0
                total_tool_calls = 0
                for msg in messages:
                    tool_calls = msg.get("tool_calls")
                    cur.execute(
                        """INSERT INTO messages (
                               session_id, role, content, tool_call_id, tool_calls, tool_name, timestamp, token_count,
                               finish_reason, reasoning, reasoning_content, reasoning_details, codex_reasoning_items, codex_message_items
                           ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                        (
                            session_id,
                            msg.get("role", "unknown"),
                            self._encode_content(msg.get("content")),
                            msg.get("tool_call_id"),
                            json.dumps(tool_calls) if tool_calls else None,
                            msg.get("tool_name"),
                            now_ts,
                            msg.get("token_count"),
                            msg.get("finish_reason"),
                            msg.get("reasoning") if msg.get("role") == "assistant" else None,
                            msg.get("reasoning_content") if msg.get("role") == "assistant" else None,
                            json.dumps(msg.get("reasoning_details")) if msg.get("role") == "assistant" and msg.get("reasoning_details") else None,
                            json.dumps(msg.get("codex_reasoning_items")) if msg.get("role") == "assistant" and msg.get("codex_reasoning_items") else None,
                            json.dumps(msg.get("codex_message_items")) if msg.get("role") == "assistant" and msg.get("codex_message_items") else None,
                        ),
                    )
                    total_messages += 1
                    if tool_calls is not None:
                        total_tool_calls += len(tool_calls) if isinstance(tool_calls, list) else 1
                    now_ts += 1e-6
                cur.execute(
                    "UPDATE sessions SET message_count = %s, tool_call_count = %s WHERE id = %s",
                    (total_messages, total_tool_calls, session_id),
                )
        self._execute_write(_do)

    def get_messages(self, session_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            with self._conn.cursor() as cur:
                cur.execute("SELECT * FROM messages WHERE session_id = %s ORDER BY timestamp, id", (session_id,))
                rows = cur.fetchall()
        messages = []
        for row in rows:
            msg = dict(row)
            msg["content"] = self._decode_content(msg.get("content"))
            if msg.get("tool_calls"):
                try:
                    msg["tool_calls"] = json.loads(msg["tool_calls"])
                except (json.JSONDecodeError, TypeError):
                    msg["tool_calls"] = []
            messages.append(msg)
        return messages

    def get_messages_as_conversation(self, session_id: str, include_ancestors: bool = False) -> List[Dict[str, Any]]:
        session_ids = self._session_lineage_root_to_tip(session_id) if include_ancestors else [session_id]
        placeholders = ", ".join(["%s"] * len(session_ids))
        with self._lock:
            with self._conn.cursor() as cur:
                cur.execute(
                    f"SELECT role, content, tool_call_id, tool_calls, tool_name, finish_reason, reasoning, reasoning_content, reasoning_details, codex_reasoning_items, codex_message_items FROM messages WHERE session_id IN ({placeholders}) ORDER BY timestamp, id",
                    tuple(session_ids),
                )
                rows = cur.fetchall()
        messages = []
        for row in rows:
            content = self._decode_content(row["content"])
            if row["role"] in {"user", "assistant"} and isinstance(content, str):
                content = sanitize_context(content).strip()
            msg = {"role": row["role"], "content": content}
            if row["tool_call_id"]:
                msg["tool_call_id"] = row["tool_call_id"]
            if row["tool_name"]:
                msg["tool_name"] = row["tool_name"]
            if row["tool_calls"]:
                msg["tool_calls"] = json.loads(row["tool_calls"])
            if row["role"] == "assistant":
                if row["finish_reason"]:
                    msg["finish_reason"] = row["finish_reason"]
                if row["reasoning"]:
                    msg["reasoning"] = row["reasoning"]
                if row["reasoning_content"] is not None:
                    msg["reasoning_content"] = row["reasoning_content"]
                if row["reasoning_details"]:
                    msg["reasoning_details"] = json.loads(row["reasoning_details"])
                if row["codex_reasoning_items"]:
                    msg["codex_reasoning_items"] = json.loads(row["codex_reasoning_items"])
                if row["codex_message_items"]:
                    msg["codex_message_items"] = json.loads(row["codex_message_items"])
            if include_ancestors and self._is_duplicate_replayed_user_message(messages, msg):
                continue
            messages.append(msg)
        return messages

    def _session_lineage_root_to_tip(self, session_id: str) -> List[str]:
        if not session_id:
            return [session_id]
        chain = []
        current = session_id
        seen = set()
        with self._lock:
            with self._conn.cursor() as cur:
                for _ in range(100):
                    if not current or current in seen:
                        break
                    seen.add(current)
                    chain.append(current)
                    cur.execute("SELECT parent_session_id FROM sessions WHERE id = %s", (current,))
                    row = cur.fetchone()
                    if row is None:
                        break
                    current = row["parent_session_id"]
        return list(reversed(chain)) or [session_id]

    @staticmethod
    def _is_duplicate_replayed_user_message(messages: List[Dict[str, Any]], msg: Dict[str, Any]) -> bool:
        if msg.get("role") != "user":
            return False
        content = msg.get("content")
        if not isinstance(content, str) or not content:
            return False
        for prev in reversed(messages):
            if prev.get("role") == "user" and prev.get("content") == content:
                return True
            if prev.get("role") == "assistant" and (prev.get("content") or prev.get("tool_calls")):
                return False
        return False

    def clear_messages(self, session_id: str) -> None:
        def _do(conn):
            with conn.cursor() as cur:
                cur.execute("DELETE FROM messages WHERE session_id = %s", (session_id,))
                cur.execute("UPDATE sessions SET message_count = 0, tool_call_count = 0 WHERE id = %s", (session_id,))
        self._execute_write(_do)

    def message_count(self, session_id: str | None = None) -> int:
        with self._lock:
            with self._conn.cursor() as cur:
                if session_id:
                    cur.execute("SELECT COUNT(*) AS count FROM messages WHERE session_id = %s", (session_id,))
                else:
                    cur.execute("SELECT COUNT(*) AS count FROM messages")
                row = cur.fetchone()
        return int(row["count"])

    def session_count(self, source: str | None = None) -> int:
        with self._lock:
            with self._conn.cursor() as cur:
                if source:
                    cur.execute("SELECT COUNT(*) AS count FROM sessions WHERE source = %s", (source,))
                else:
                    cur.execute("SELECT COUNT(*) AS count FROM sessions")
                row = cur.fetchone()
        return int(row["count"])

    def get_compression_tip(self, session_id: str) -> str | None:
        current = session_id
        with self._lock:
            with self._conn.cursor() as cur:
                for _ in range(100):
                    cur.execute(
                        """
                        SELECT id
                        FROM sessions
                        WHERE parent_session_id = %s
                          AND started_at >= (
                              SELECT ended_at FROM sessions WHERE id = %s AND end_reason = 'compression'
                          )
                        ORDER BY started_at DESC, id DESC
                        LIMIT 1
                        """,
                        (current, current),
                    )
                    row = cur.fetchone()
                    if row is None:
                        return current
                    current = row["id"]
        return current

    def _get_session_rich_row(self, session_id: str) -> Dict[str, Any] | None:
        with self._lock:
            with self._conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT s.*,
                           COALESCE((
                               SELECT SUBSTRING(REPLACE(REPLACE(COALESCE(m.content, ''), CHR(10), ' '), CHR(13), ' ') FROM 1 FOR 63)
                               FROM messages m
                               WHERE m.session_id = s.id AND m.role = 'user' AND m.content IS NOT NULL
                               ORDER BY m.timestamp, m.id
                               LIMIT 1
                           ), '') AS _preview_raw,
                           COALESCE((SELECT MAX(m2.timestamp) FROM messages m2 WHERE m2.session_id = s.id), s.started_at) AS last_active
                    FROM sessions s
                    WHERE s.id = %s
                    """,
                    (session_id,),
                )
                row = cur.fetchone()
        if row is None:
            return None
        session = dict(row)
        raw_preview = str(session.pop("_preview_raw", "") or "").strip()
        session["preview"] = raw_preview[:60] + ("..." if len(raw_preview) > 60 else "") if raw_preview else ""
        return session

    def list_sessions_rich(
        self,
        source: str = None,
        exclude_sources: List[str] = None,
        limit: int = 20,
        offset: int = 0,
        include_children: bool = False,
        project_compression_tips: bool = True,
        order_by_last_active: bool = False,
    ) -> List[Dict[str, Any]]:
        where_clauses = []
        params: list[Any] = []
        if not include_children:
            where_clauses.append(
                "(s.parent_session_id IS NULL OR EXISTS (SELECT 1 FROM sessions p WHERE p.id = s.parent_session_id AND p.end_reason = 'branched' AND s.started_at >= p.ended_at))"
            )
        if source:
            where_clauses.append("s.source = %s")
            params.append(source)
        if exclude_sources:
            placeholders = ", ".join(["%s"] * len(exclude_sources))
            where_clauses.append(f"s.source NOT IN ({placeholders})")
            params.extend(exclude_sources)
        where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
        query = f"""
            SELECT s.*,
                COALESCE((SELECT SUBSTRING(REPLACE(REPLACE(COALESCE(m.content, ''), CHR(10), ' '), CHR(13), ' ') FROM 1 FOR 63)
                          FROM messages m WHERE m.session_id = s.id AND m.role = 'user' AND m.content IS NOT NULL
                          ORDER BY m.timestamp, m.id LIMIT 1), '') AS _preview_raw,
                COALESCE((SELECT MAX(m2.timestamp) FROM messages m2 WHERE m2.session_id = s.id), s.started_at) AS last_active
            FROM sessions s
            {where_sql}
            ORDER BY s.started_at DESC
        """
        with self._lock:
            with self._conn.cursor() as cur:
                cur.execute(query, tuple(params))
                rows = cur.fetchall()
        sessions = []
        for row in rows:
            session = dict(row)
            raw = str(session.pop("_preview_raw", "") or "").strip()
            session["preview"] = raw[:60] + ("..." if len(raw) > 60 else "") if raw else ""
            sessions.append(session)
        if project_compression_tips and not include_children:
            projected = []
            for session in sessions:
                tip_id = self.get_compression_tip(session["id"]) if session.get("end_reason") == "compression" else session["id"]
                tip_row = self._get_session_rich_row(tip_id) if tip_id and tip_id != session["id"] else None
                if not tip_row:
                    session["_effective_last_active"] = session.get("last_active") or session.get("started_at")
                    projected.append(session)
                    continue
                merged = dict(session)
                for key in (
                    "id",
                    "ended_at",
                    "end_reason",
                    "message_count",
                    "tool_call_count",
                    "title",
                    "last_active",
                    "preview",
                    "model",
                    "system_prompt",
                ):
                    if key in tip_row:
                        merged[key] = tip_row[key]
                merged["_lineage_root_id"] = session["id"]
                merged["_effective_last_active"] = tip_row.get("last_active") or tip_row.get("started_at")
                projected.append(merged)
            sessions = projected
        else:
            for session in sessions:
                tip_id = self.get_compression_tip(session["id"]) if session.get("end_reason") == "compression" else session["id"]
                tip_row = self._get_session_rich_row(tip_id) if tip_id and tip_id != session["id"] else None
                session["_effective_last_active"] = (
                    (tip_row.get("last_active") or tip_row.get("started_at")) if tip_row else (session.get("last_active") or session.get("started_at"))
                )
        if order_by_last_active:
            sessions.sort(
                key=lambda session: (
                    float(session.get("_effective_last_active") or session.get("started_at") or 0),
                    float(session.get("started_at") or 0),
                    str(session.get("id") or ""),
                ),
                reverse=True,
            )
        else:
            sessions.sort(
                key=lambda session: (
                    float(session.get("started_at") or 0),
                    str(session.get("id") or ""),
                ),
                reverse=True,
            )
        for session in sessions:
            session.pop("_effective_last_active", None)
        return sessions[offset : offset + limit]

    def search_sessions(self, source: str = None, limit: int = 20, offset: int = 0, **_: Any) -> List[Dict[str, Any]]:
        params: list[Any] = []
        where_sql = ""
        if source:
            where_sql = "WHERE s.source = %s"
            params.append(source)
        query = f"""
            SELECT s.*, COALESCE(m.last_active, s.started_at) AS last_active
            FROM sessions s
            LEFT JOIN (
                SELECT session_id, MAX(timestamp) AS last_active
                FROM messages GROUP BY session_id
            ) m ON m.session_id = s.id
            {where_sql}
            ORDER BY last_active DESC, s.started_at DESC, s.id DESC
            LIMIT %s OFFSET %s
        """
        params.extend([limit, offset])
        with self._lock:
            with self._conn.cursor() as cur:
                cur.execute(query, tuple(params))
                return [dict(row) for row in cur.fetchall()]

    def resolve_resume_session_id(self, session_id: str) -> str:
        if not session_id:
            return session_id
        with self._lock:
            with self._conn.cursor() as cur:
                try:
                    cur.execute("SELECT 1 FROM messages WHERE session_id = %s LIMIT 1", (session_id,))
                    if cur.fetchone() is not None:
                        return session_id
                    current = session_id
                    seen = {current}
                    for _ in range(32):
                        cur.execute(
                            "SELECT id FROM sessions WHERE parent_session_id = %s ORDER BY started_at DESC, id DESC LIMIT 1",
                            (current,),
                        )
                        child_row = cur.fetchone()
                        if child_row is None:
                            return session_id
                        child_id = child_row["id"]
                        if not child_id or child_id in seen:
                            return session_id
                        seen.add(child_id)
                        cur.execute("SELECT 1 FROM messages WHERE session_id = %s LIMIT 1", (child_id,))
                        if cur.fetchone() is not None:
                            return child_id
                        current = child_id
                except Exception:
                    return session_id
        return session_id

    @staticmethod
    def _escape_like_term(term: str) -> str:
        return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

    @classmethod
    def _tokenize_search_query(cls, query: str) -> list[dict[str, str]]:
        tokens: list[dict[str, str]] = []
        for match in re.finditer(r'"([^"]+)"|(\S+)', query or ""):
            phrase = match.group(1)
            raw_token = phrase if phrase is not None else match.group(2)
            if not raw_token:
                continue
            if phrase is None and raw_token.upper() in {"AND", "OR", "NOT"}:
                tokens.append({"type": "operator", "value": raw_token.upper()})
            else:
                tokens.append({"type": "term", "value": raw_token})
        return tokens

    @classmethod
    def _build_search_predicate(cls, query: str) -> tuple[str | None, list[Any], str | None]:
        tokens = cls._tokenize_search_query(query)
        groups: list[list[tuple[str, bool]]] = []
        current_group: list[tuple[str, bool]] = []
        negate_next = False
        first_term: str | None = None
        for token in tokens:
            if token["type"] == "operator":
                operator = token["value"]
                if operator == "OR":
                    if current_group:
                        groups.append(current_group)
                        current_group = []
                    negate_next = False
                elif operator == "NOT":
                    negate_next = True
                continue
            value = token["value"].strip()
            if not value:
                continue
            if first_term is None:
                first_term = value
            current_group.append((value, negate_next))
            negate_next = False
        if current_group:
            groups.append(current_group)
        if not groups:
            return None, [], None
        params: list[Any] = []
        group_clauses: list[str] = []
        for group in groups:
            term_clauses: list[str] = []
            for value, negated in group:
                pattern = f"%{cls._escape_like_term(value)}%"
                clause = "(COALESCE(m.content, '') ILIKE %s ESCAPE '\\' OR COALESCE(m.tool_name, '') ILIKE %s ESCAPE '\\' OR COALESCE(m.tool_calls, '') ILIKE %s ESCAPE '\\')"
                term_clauses.append(f"NOT {clause}" if negated else clause)
                params.extend([pattern, pattern, pattern])
            group_clauses.append("(" + " AND ".join(term_clauses) + ")")
        return "(" + " OR ".join(group_clauses) + ")", params, first_term

    def search_messages(
        self,
        query: str,
        source_filter: List[str] = None,
        exclude_sources: List[str] = None,
        role_filter: List[str] = None,
        limit: int = 20,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        if not query or not query.strip():
            return []
        search_clause, params, snippet_term = self._build_search_predicate(query.strip())
        if not search_clause:
            return []
        where_clauses = [search_clause]
        if source_filter:
            placeholders = ", ".join(["%s"] * len(source_filter))
            where_clauses.append(f"s.source IN ({placeholders})")
            params.extend(source_filter)
        if exclude_sources:
            placeholders = ", ".join(["%s"] * len(exclude_sources))
            where_clauses.append(f"s.source NOT IN ({placeholders})")
            params.extend(exclude_sources)
        if role_filter:
            placeholders = ", ".join(["%s"] * len(role_filter))
            where_clauses.append(f"m.role IN ({placeholders})")
            params.extend(role_filter)
        params.extend([limit, offset])
        sql = f"""
            SELECT m.id, m.session_id, m.role,
                   SUBSTRING(COALESCE(m.content, '') FROM GREATEST(1, POSITION(%s IN COALESCE(m.content, '')) - 40) FOR 120) AS snippet,
                   m.content, m.timestamp, m.tool_name, s.source, s.model, s.started_at AS session_started
            FROM messages m
            JOIN sessions s ON s.id = m.session_id
            WHERE {' AND '.join(where_clauses)}
            ORDER BY m.timestamp DESC, m.id DESC
            LIMIT %s OFFSET %s
        """
        params = [snippet_term or ""] + params
        with self._lock:
            with self._conn.cursor() as cur:
                cur.execute(sql, tuple(params))
                matches = [dict(row) for row in cur.fetchall()]
        for match in matches:
            with self._lock:
                with self._conn.cursor() as cur:
                    cur.execute(
                        """WITH target AS (
                               SELECT session_id, timestamp, id FROM messages WHERE id = %s
                           )
                           SELECT role, content FROM (
                               SELECT m.id, m.timestamp, m.role, m.content
                               FROM messages m JOIN target t ON t.session_id = m.session_id
                               WHERE (m.timestamp < t.timestamp) OR (m.timestamp = t.timestamp AND m.id < t.id)
                               ORDER BY m.timestamp DESC, m.id DESC LIMIT 1
                           ) previous_message
                           UNION ALL
                           SELECT role, content FROM messages WHERE id = %s
                           UNION ALL
                           SELECT role, content FROM (
                               SELECT m.id, m.timestamp, m.role, m.content
                               FROM messages m JOIN target t ON t.session_id = m.session_id
                               WHERE (m.timestamp > t.timestamp) OR (m.timestamp = t.timestamp AND m.id > t.id)
                               ORDER BY m.timestamp ASC, m.id ASC LIMIT 1
                           ) next_message""",
                        (match["id"], match["id"]),
                    )
                    context = []
                    for row in cur.fetchall():
                        decoded = self._decode_content(row["content"])
                        if isinstance(decoded, list):
                            text_parts = [part.get("text", "") for part in decoded if isinstance(part, dict) and part.get("type") == "text"]
                            preview = " ".join(text for text in text_parts if text).strip() or "[multimodal content]"
                        elif isinstance(decoded, str):
                            preview = decoded
                        else:
                            preview = ""
                        context.append({"role": row["role"], "content": preview[:200]})
            match["context"] = context
            match.pop("content", None)
        return matches

    def get_meta(self, key: str) -> str | None:
        with self._lock:
            with self._conn.cursor() as cur:
                cur.execute("SELECT value FROM state_meta WHERE key = %s", (key,))
                row = cur.fetchone()
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        def _do(conn):
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO state_meta (key, value) VALUES (%s, %s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                    (key, value),
                )
        self._execute_write(_do)
