import pytest
import time

from agent.persistence.interfaces import MessageHistoryStore, SessionMetadataStore
from agent.persistence.sqlite_session_store import SQLiteSessionStore


@pytest.fixture()
def store(tmp_path):
    session_store = SQLiteSessionStore(db_path=tmp_path / "state.db")
    yield session_store
    session_store.close()


def test_sqlite_session_store_exposes_session_and_message_contracts(store):
    assert isinstance(store, SessionMetadataStore)
    assert isinstance(store, MessageHistoryStore)


def test_sqlite_session_store_creates_and_gets_session(store):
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


def test_sqlite_session_store_ensure_session_is_idempotent(store):
    first = store.ensure_session("session-1", source="cli", model="first-model")
    second = store.ensure_session("session-1", source="gateway", model="second-model")

    assert first == "session-1"
    assert second == "session-1"
    assert store.session_count() == 1

    session = store.get_session("session-1")
    assert session is not None
    assert session["source"] == "cli"
    assert session["model"] == "first-model"


def test_sqlite_session_store_counts_sessions_by_source(store):
    store.create_session("session-1", source="cli")
    store.create_session("session-2", source="gateway")
    store.create_session("session-3", source="cli")

    assert store.session_count() == 3
    assert store.session_count("cli") == 2
    assert store.session_count("gateway") == 1


def test_sqlite_session_store_end_session_is_first_writer_wins(store):
    store.create_session("session-1", source="cli")

    store.end_session("session-1", end_reason="compression")
    first_end = store.get_session("session-1")
    assert first_end is not None

    store.end_session("session-1", end_reason="resumed_other")

    session = store.get_session("session-1")
    assert session is not None
    assert session["end_reason"] == "compression"
    assert session["ended_at"] == first_end["ended_at"]


def test_sqlite_session_store_reopen_session_allows_re_end(store):
    store.create_session("session-1", source="cli")
    store.end_session("session-1", end_reason="compression")

    store.reopen_session("session-1")

    reopened = store.get_session("session-1")
    assert reopened is not None
    assert reopened["ended_at"] is None
    assert reopened["end_reason"] is None

    store.end_session("session-1", end_reason="user_exit")

    session = store.get_session("session-1")
    assert session is not None
    assert session["end_reason"] == "user_exit"
    assert session["ended_at"] is not None


def test_sqlite_session_store_appends_messages_and_loads_conversation(store):
    store.create_session("session-1", source="cli")

    first_id = store.append_message("session-1", role="user", content="Hello")
    second_id = store.append_message("session-1", role="assistant", content="Hi there")

    assert first_id is not None
    assert second_id is not None

    messages = store.get_messages("session-1")
    assert [message["role"] for message in messages] == ["user", "assistant"]
    assert [message["content"] for message in messages] == ["Hello", "Hi there"]

    conversation = store.get_messages_as_conversation("session-1")
    assert conversation == [
        {"role": "user", "content": "Hello"},
        {"role": "assistant", "content": "Hi there"},
    ]


def test_sqlite_session_store_replace_messages_rewrites_transcript(store):
    store.create_session("session-1", source="cli")
    store.append_message("session-1", role="user", content="old user")
    store.append_message("session-1", role="assistant", content="old assistant")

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


def test_sqlite_session_store_clear_messages_removes_transcript_and_resets_counts(store):
    store.create_session("session-1", source="cli")
    store.append_message("session-1", role="user", content="Hello")
    store.append_message(
        "session-1",
        role="assistant",
        content="Calling tool",
        tool_calls=[{"id": "call-1", "function": {"name": "web_search", "arguments": "{}"}}],
    )

    store.clear_messages("session-1")

    assert store.get_messages("session-1") == []
    assert store.get_messages_as_conversation("session-1") == []
    assert store.message_count("session-1") == 0

    session = store.get_session("session-1")
    assert session is not None
    assert session["message_count"] == 0
    assert session["tool_call_count"] == 0


def test_sqlite_session_store_updates_token_counts_incrementally(store):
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


def test_sqlite_session_store_updates_token_counts_in_absolute_mode(store):
    store.create_session("session-1", source="telegram")
    store.update_token_counts(
        "session-1",
        input_tokens=100,
        output_tokens=40,
        actual_cost_usd=0.05,
        api_call_count=1,
    )

    store.update_token_counts(
        "session-1",
        input_tokens=250,
        output_tokens=90,
        cache_read_tokens=20,
        cache_write_tokens=6,
        reasoning_tokens=14,
        estimated_cost_usd=0.31,
        actual_cost_usd=0.25,
        api_call_count=5,
        model="openai/gpt-5.4",
        absolute=True,
    )

    session = store.get_session("session-1")
    assert session is not None
    assert session["input_tokens"] == 250
    assert session["output_tokens"] == 90
    assert session["cache_read_tokens"] == 20
    assert session["cache_write_tokens"] == 6
    assert session["reasoning_tokens"] == 14
    assert session["estimated_cost_usd"] == pytest.approx(0.31)
    assert session["actual_cost_usd"] == pytest.approx(0.25)
    assert session["api_call_count"] == 5
    assert session["model"] == "openai/gpt-5.4"


def test_sqlite_session_store_update_token_counts_preserves_existing_model(store):
    store.create_session("session-1", source="cli", model="anthropic/claude-opus-4.6")

    store.update_token_counts(
        "session-1",
        input_tokens=10,
        output_tokens=5,
        model="openai/gpt-5.4",
    )

    session = store.get_session("session-1")
    assert session is not None
    assert session["model"] == "anthropic/claude-opus-4.6"


def test_sqlite_session_store_preserves_assistant_reasoning_fields_in_conversation(store):
    store.create_session("session-1", source="cli")

    store.append_message(
        "session-1",
        role="assistant",
        content="Final answer",
        finish_reason="stop",
        reasoning="hidden reasoning summary",
        reasoning_content="visible reasoning",
        reasoning_details={"type": "summary", "steps": ["inspect", "answer"]},
    )

    conversation = store.get_messages_as_conversation("session-1")
    assert conversation == [
        {
            "role": "assistant",
            "content": "Final answer",
            "finish_reason": "stop",
            "reasoning": "hidden reasoning summary",
            "reasoning_content": "visible reasoning",
            "reasoning_details": {"type": "summary", "steps": ["inspect", "answer"]},
        }
    ]


def test_sqlite_session_store_list_sessions_rich_preserves_preview_and_newest_order(store):
    store.create_session("session-old", source="cli")
    store.append_message("session-old", role="system", content="system prompt")
    store.append_message("session-old", role="user", content="old user request about refactoring")

    time.sleep(0.01)

    store.create_session("session-new", source="cli")
    store.append_message("session-new", role="user", content="new user request about deployment")

    sessions = store.list_sessions_rich(limit=5)
    assert [session["id"] for session in sessions[:2]] == ["session-new", "session-old"]

    old_session = next(session for session in sessions if session["id"] == "session-old")
    assert "old user request about refactoring" in old_session["preview"]
    assert "system prompt" not in old_session["preview"]


def test_sqlite_session_store_list_sessions_rich_respects_source_filters(store):
    store.create_session("session-cli", source="cli")
    store.create_session("session-tool", source="tool")
    store.create_session("session-telegram", source="telegram")

    tool_sessions = store.list_sessions_rich(source="tool")
    assert [session["id"] for session in tool_sessions] == ["session-tool"]

    filtered_sessions = store.list_sessions_rich(exclude_sources=["tool"])
    filtered_ids = {session["id"] for session in filtered_sessions}
    assert "session-cli" in filtered_ids
    assert "session-telegram" in filtered_ids
    assert "session-tool" not in filtered_ids


def test_sqlite_session_store_search_messages_returns_matches_with_context(store):
    store.create_session("session-1", source="cli")
    store.append_message("session-1", role="user", content="How do I deploy with Docker?")
    store.append_message("session-1", role="assistant", content="Docker Compose is a good start.")

    results = store.search_messages("Docker")

    assert results
    assert {result["session_id"] for result in results} == {"session-1"}
    assert any(result["source"] == "cli" for result in results)
    assert any(isinstance(result.get("context"), list) for result in results)
    assert any(
        "docker" in (result.get("snippet") or "").lower()
        or "docker" in (result.get("content") or "").lower()
        for result in results
    )


def test_sqlite_session_store_search_messages_respects_basic_filters(store):
    store.create_session("session-cli", source="cli")
    store.append_message("session-cli", role="user", content="Python deployment question")
    store.append_message("session-cli", role="assistant", content="Python deployment answer")

    store.create_session("session-tool", source="tool")
    store.append_message("session-tool", role="assistant", content="Python automated answer")

    assistant_cli_results = store.search_messages(
        "Python",
        source_filter=["cli"],
        role_filter=["assistant"],
    )
    assert assistant_cli_results
    assert all(result["source"] == "cli" for result in assistant_cli_results)
    assert all(result["role"] == "assistant" for result in assistant_cli_results)

    excluded_results = store.search_messages("Python", exclude_sources=["tool"])
    excluded_sources = {result["source"] for result in excluded_results}
    assert "cli" in excluded_sources
    assert "tool" not in excluded_sources


def test_sqlite_session_store_search_messages_returns_empty_for_blank_query(store):
    assert store.search_messages("") == []
    assert store.search_messages("   ") == []