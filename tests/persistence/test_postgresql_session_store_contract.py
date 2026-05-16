import os
import urllib.parse
import uuid

import pytest

psycopg = pytest.importorskip("psycopg")
from psycopg import sql

from agent.persistence.interfaces import MessageHistoryStore, SessionMetadataStore
from agent.persistence.postgresql_session_store import PostgreSQLSessionStore

BASE_DSN = os.environ.get("HERMES_TEST_POSTGRES_DSN", "").strip()
if not BASE_DSN:
    pytest.skip("HERMES_TEST_POSTGRES_DSN is required for PostgreSQL contract tests", allow_module_level=True)


def _dsn_with_search_path(base_dsn: str, schema: str) -> str:
    parsed = urllib.parse.urlsplit(base_dsn)
    query = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    query.append(("options", f"-csearch_path={schema}"))
    return urllib.parse.urlunsplit(parsed._replace(query=urllib.parse.urlencode(query)))


@pytest.fixture()
def store():
    schema = f"hermes_test_{uuid.uuid4().hex}"
    with psycopg.connect(BASE_DSN, autocommit=True) as admin_conn:
        with admin_conn.cursor() as cur:
            cur.execute(sql.SQL("CREATE SCHEMA {}") .format(sql.Identifier(schema)))

    session_store = PostgreSQLSessionStore(dsn=_dsn_with_search_path(BASE_DSN, schema))
    yield session_store
    session_store.close()

    with psycopg.connect(BASE_DSN, autocommit=True) as admin_conn:
        with admin_conn.cursor() as cur:
            cur.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def test_postgresql_session_store_exposes_session_and_message_contracts(store):
    assert isinstance(store, SessionMetadataStore)
    assert isinstance(store, MessageHistoryStore)


def test_postgresql_session_store_creates_and_gets_session(store):
    session_id = store.create_session(
        session_id="session-1",
        source="cli",
        model="test-model",
        system_prompt="system prompt",
    )

    assert session_id == "session-1"

    session = store.get_session("session-1")
    assert session is not None
    assert session["id"] == "session-1"
    assert session["source"] == "cli"
    assert session["model"] == "test-model"
    assert session["system_prompt"] == "system prompt"
    assert session["ended_at"] is None


def test_postgresql_session_store_ensure_session_is_idempotent(store):
    first = store.ensure_session("session-1", source="cli", model="first-model")
    second = store.ensure_session("session-1", source="gateway", model="second-model")

    assert first == "session-1"
    assert second == "session-1"
    assert store.session_count() == 1

    session = store.get_session("session-1")
    assert session is not None
    assert session["source"] == "cli"
    assert session["model"] == "first-model"


def test_postgresql_session_store_end_and_reopen_session(store):
    store.create_session("session-1", source="cli")
    store.end_session("session-1", end_reason="compression")
    first_end = store.get_session("session-1")

    store.end_session("session-1", end_reason="resumed_other")

    session = store.get_session("session-1")
    assert session is not None
    assert session["end_reason"] == "compression"
    assert session["ended_at"] == first_end["ended_at"]

    store.reopen_session("session-1")
    reopened = store.get_session("session-1")
    assert reopened is not None
    assert reopened["ended_at"] is None
    assert reopened["end_reason"] is None


def test_postgresql_session_store_appends_and_rewrites_messages(store):
    store.create_session("session-1", source="cli")
    store.append_message("session-1", role="user", content="Hello")
    store.append_message("session-1", role="assistant", content="Hi there")

    assert store.get_messages_as_conversation("session-1") == [
        {"role": "user", "content": "Hello"},
        {"role": "assistant", "content": "Hi there"},
    ]

    replacement = [
        {"role": "system", "content": "system prompt"},
        {"role": "user", "content": "new user"},
        {
            "role": "assistant",
            "content": "new assistant",
            "tool_calls": [
                {"id": "call-1", "function": {"name": "web_search", "arguments": "{}"}}
            ],
        },
    ]
    store.replace_messages("session-1", replacement)

    messages = store.get_messages("session-1")
    assert [message["role"] for message in messages] == ["system", "user", "assistant"]
    assert [message["content"] for message in messages] == [
        "system prompt",
        "new user",
        "new assistant",
    ]

    session = store.get_session("session-1")
    assert session is not None
    assert session["message_count"] == 3
    assert session["tool_call_count"] == 1

    store.clear_messages("session-1")
    assert store.get_messages("session-1") == []
    assert store.message_count("session-1") == 0


def test_postgresql_session_store_updates_token_counts(store):
    store.create_session("session-1", source="cli")

    store.update_token_counts(
        "session-1",
        input_tokens=120,
        output_tokens=45,
        cache_read_tokens=10,
        cache_write_tokens=3,
        reasoning_tokens=7,
        estimated_cost_usd=0.11,
        actual_cost_usd=0.08,
        api_call_count=1,
    )
    store.update_token_counts(
        "session-1",
        input_tokens=30,
        output_tokens=5,
        cache_read_tokens=2,
        cache_write_tokens=1,
        reasoning_tokens=4,
        estimated_cost_usd=0.02,
        actual_cost_usd=0.01,
        api_call_count=2,
    )

    session = store.get_session("session-1")
    assert session is not None
    assert session["input_tokens"] == 150
    assert session["output_tokens"] == 50
    assert session["cache_read_tokens"] == 12
    assert session["cache_write_tokens"] == 4
    assert session["reasoning_tokens"] == 11
    assert session["estimated_cost_usd"] == pytest.approx(0.13)
    assert session["actual_cost_usd"] == pytest.approx(0.09)
    assert session["api_call_count"] == 3


def test_postgresql_session_store_lists_and_searches_messages(store):
    store.create_session("session-1", source="cli", model="test-model")
    store.append_message("session-1", role="user", content="How do I deploy postgres?")
    store.append_message("session-1", role="assistant", content="Use docker compose")

    sessions = store.list_sessions_rich(limit=5)
    assert len(sessions) == 1
    assert sessions[0]["id"] == "session-1"
    assert sessions[0]["preview"] == "How do I deploy postgres?"

    results = store.search_messages("deploy postgres")
    assert len(results) == 1
    assert results[0]["session_id"] == "session-1"
    assert results[0]["source"] == "cli"

    assert store.search_messages("   ") == []


def _set_started_at(store, session_id: str, started_at: float) -> None:
    with store._lock:
        with store._conn.cursor() as cur:
            cur.execute(
                "UPDATE sessions SET started_at = %s WHERE id = %s",
                (started_at, session_id),
            )
        store._conn.commit()


def _set_message_timestamp(store, session_id: str, content: str, timestamp: float) -> None:
    with store._lock:
        with store._conn.cursor() as cur:
            cur.execute(
                "UPDATE messages SET timestamp = %s WHERE session_id = %s AND content = %s",
                (timestamp, session_id, content),
            )
        store._conn.commit()


def _build_compression_chain(store, t0: float):
    store.create_session("root1", "cli")
    _set_started_at(store, "root1", t0)
    store.append_message("root1", "user", "help me refactor auth")

    store.create_session("delegate1", "cli", parent_session_id="root1")
    with store._lock:
        with store._conn.cursor() as cur:
            cur.execute(
                "UPDATE sessions SET started_at = %s, ended_at = %s WHERE id = %s",
                (t0 + 600, t0 + 650, "delegate1"),
            )
        store._conn.commit()
    store.append_message("delegate1", "user", "delegate task")

    t_compress_root = t0 + 1800
    with store._lock:
        with store._conn.cursor() as cur:
            cur.execute(
                "UPDATE sessions SET ended_at = %s, end_reason = %s WHERE id = %s",
                (t_compress_root, "compression", "root1"),
            )
        store._conn.commit()

    store.create_session("mid1", "cli", parent_session_id="root1")
    _set_started_at(store, "mid1", t_compress_root + 1)
    store.append_message("mid1", "user", "continuing")

    t_compress_mid = t_compress_root + 1800
    with store._lock:
        with store._conn.cursor() as cur:
            cur.execute(
                "UPDATE sessions SET ended_at = %s, end_reason = %s WHERE id = %s",
                (t_compress_mid, "compression", "mid1"),
            )
        store._conn.commit()

    store.create_session("tip1", "cli", parent_session_id="mid1")
    _set_started_at(store, "tip1", t_compress_mid + 1)
    store.append_message("tip1", "user", "latest message")


def test_postgresql_session_store_resolve_resume_session_id_walks_to_descendant_with_messages(store):
    base = 1_709_500_000.0
    for index, (session_id, parent_id) in enumerate(
        [
            ("head", None),
            ("mid1", "head"),
            ("mid2", "mid1"),
            ("bulk", "mid2"),
            ("tail", "bulk"),
        ]
    ):
        store.create_session(session_id, source="cli", parent_session_id=parent_id)
        _set_started_at(store, session_id, base + index * 100)

    for index in range(5):
        store.append_message("bulk", role="user", content=f"msg {index}")

    assert store.resolve_resume_session_id("head") == "bulk"
    assert store.resolve_resume_session_id("mid1") == "bulk"


def test_postgresql_session_store_get_compression_tip_walks_full_chain_and_skips_delegate(store):
    _build_compression_chain(store, 1_709_500_000.0)

    assert store.get_compression_tip("root1") == "tip1"
    assert store.get_compression_tip("mid1") == "tip1"
    assert store.get_compression_tip("tip1") == "tip1"


def test_postgresql_session_store_list_sessions_rich_projects_tip_and_hides_children(store):
    _build_compression_chain(store, 1_709_500_000.0)
    store.create_session("solo", "cli")
    store.append_message("solo", "user", "standalone")

    sessions = store.list_sessions_rich(source="cli", limit=20)
    ids = [session["id"] for session in sessions]

    assert "tip1" in ids
    assert "solo" in ids
    assert "root1" not in ids
    assert "mid1" not in ids
    assert "delegate1" not in ids

    tip_row = next(session for session in sessions if session["id"] == "tip1")
    assert tip_row["_lineage_root_id"] == "root1"
    assert tip_row["preview"].startswith("latest message")
    assert tip_row["ended_at"] is None
    assert tip_row["end_reason"] is None


def test_postgresql_session_store_order_by_last_active_uses_compression_tip_activity(store):
    t0 = 1_709_500_000.0
    _build_compression_chain(store, t0)

    for index in range(3):
        session_id = f"newer{index}"
        store.create_session(session_id, "cli")
        _set_started_at(store, session_id, t0 + 500 + index)
        store.append_message(session_id, "user", f"msg {index}")
        _set_message_timestamp(store, session_id, f"msg {index}", t0 + 500 + index)

    _set_message_timestamp(store, "tip1", "latest message", t0 + 10_000)

    top = store.list_sessions_rich(limit=1, order_by_last_active=True)
    assert len(top) == 1
    assert top[0]["id"] == "tip1"
    assert top[0]["_lineage_root_id"] == "root1"


def test_postgresql_session_store_search_messages_preserves_quoted_phrase_matching(store):
    store.create_session("session-1", source="cli")
    store.append_message("session-1", role="user", content="docker networking is complex")
    store.append_message("session-1", role="assistant", content="networking docker tips")

    results = store.search_messages('"docker networking"')

    assert len(results) == 1
    assert results[0]["session_id"] == "session-1"
    assert "docker networking" in (results[0]["snippet"] or "").lower()


def test_postgresql_session_store_search_messages_handles_short_cjk_or_query_with_filters(store):
    store.create_session("s1", source="cli")
    store.create_session("s2", source="telegram")
    store.append_message("s1", role="user", content="广西旅游攻略cli")
    store.append_message("s2", role="user", content="广西旅游攻略telegram")

    results = store.search_messages("广西 OR 旅游", source_filter=["telegram"])

    assert len(results) == 1
    assert results[0]["source"] == "telegram"
