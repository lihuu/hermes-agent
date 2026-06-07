"""Tests for PostgresBackend Telegram topic mode."""

import pytest


def test_apply_telegram_topic_migration(db):
    """Migration should be idempotent."""
    db.apply_telegram_topic_migration()
    db.apply_telegram_topic_migration()  # second call should not error


def test_enable_disable_topic_mode(db):
    db.apply_telegram_topic_migration()
    db.enable_telegram_topic_mode(chat_id="123", user_id="u1")
    assert db.is_telegram_topic_mode_enabled(chat_id="123", user_id="u1") is True

    db.disable_telegram_topic_mode(chat_id="123")
    assert db.is_telegram_topic_mode_enabled(chat_id="123", user_id="u1") is False


def test_bind_telegram_topic(db):
    db.create_session("s1", source="telegram")
    db.apply_telegram_topic_migration()
    db.enable_telegram_topic_mode(chat_id="123", user_id="u1")
    db.bind_telegram_topic(
        chat_id="123", thread_id="t1", user_id="u1",
        session_key="k1", session_id="s1",
    )

    binding = db.get_telegram_topic_binding(chat_id="123", thread_id="t1")
    assert binding is not None
    assert binding["session_id"] == "s1"
    assert binding["user_id"] == "u1"


def test_get_telegram_topic_binding_nonexistent(db):
    db.apply_telegram_topic_migration()
    assert db.get_telegram_topic_binding(chat_id="nope", thread_id="nope") is None


def test_list_telegram_topic_bindings_for_chat(db):
    db.create_session("s1", source="telegram")
    db.create_session("s2", source="telegram")
    db.apply_telegram_topic_migration()
    db.enable_telegram_topic_mode(chat_id="123", user_id="u1")
    db.bind_telegram_topic(
        chat_id="123", thread_id="t1", user_id="u1",
        session_key="k1", session_id="s1",
    )
    db.bind_telegram_topic(
        chat_id="123", thread_id="t2", user_id="u1",
        session_key="k2", session_id="s2",
    )
    bindings = db.list_telegram_topic_bindings_for_chat(chat_id="123")
    assert len(bindings) == 2


def test_get_telegram_topic_binding_by_session(db):
    db.create_session("s1", source="telegram")
    db.apply_telegram_topic_migration()
    db.enable_telegram_topic_mode(chat_id="123", user_id="u1")
    db.bind_telegram_topic(
        chat_id="123", thread_id="t1", user_id="u1",
        session_key="k1", session_id="s1",
    )
    binding = db.get_telegram_topic_binding_by_session(session_id="s1")
    assert binding is not None
    assert binding["chat_id"] == "123"
    assert binding["thread_id"] == "t1"


def test_is_telegram_session_linked_to_topic(db):
    db.create_session("s1", source="telegram")
    db.apply_telegram_topic_migration()
    assert db.is_telegram_session_linked_to_topic(session_id="s1") is False

    db.enable_telegram_topic_mode(chat_id="123", user_id="u1")
    db.bind_telegram_topic(
        chat_id="123", thread_id="t1", user_id="u1",
        session_key="k1", session_id="s1",
    )
    assert db.is_telegram_session_linked_to_topic(session_id="s1") is True


def test_bind_rejects_session_already_linked_to_different_topic(db):
    db.create_session("s1", source="telegram")
    db.apply_telegram_topic_migration()
    db.enable_telegram_topic_mode(chat_id="123", user_id="u1")
    db.bind_telegram_topic(
        chat_id="123", thread_id="t1", user_id="u1",
        session_key="k1", session_id="s1",
    )
    with pytest.raises(ValueError, match="already linked"):
        db.bind_telegram_topic(
            chat_id="456", thread_id="t2", user_id="u2",
            session_key="k2", session_id="s1",
        )


def test_list_unlinked_telegram_sessions_for_user(db):
    db.create_session("s1", source="telegram", user_id="u1")
    db.enable_telegram_topic_mode(chat_id="123", user_id="u1")

    unlinked = db.list_unlinked_telegram_sessions_for_user(
        chat_id="123", user_id="u1",
    )
    assert len(unlinked) == 1
    assert unlinked[0]["id"] == "s1"


def test_disable_topic_mode_clears_bindings(db):
    db.create_session("s1", source="telegram")
    db.apply_telegram_topic_migration()
    db.enable_telegram_topic_mode(chat_id="123", user_id="u1")
    db.bind_telegram_topic(
        chat_id="123", thread_id="t1", user_id="u1",
        session_key="k1", session_id="s1",
    )
    db.disable_telegram_topic_mode(chat_id="123", clear_bindings=True)
    bindings = db.list_telegram_topic_bindings_for_chat(chat_id="123")
    assert len(bindings) == 0
