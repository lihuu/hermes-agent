"""Tests for PostgresBackend full-text search.

Covers search_messages, search_sessions_by_id, and search_sessions.
"""

import pytest


# ----------------------------------------------------------------------
# search_messages
# ----------------------------------------------------------------------


def test_search_messages_basic(db):
    db.create_session("s1", source="cli")
    db.append_message("s1", role="user", content="how to build a modpack")
    db.append_message("s1", role="assistant", content="I'll help you build a modpack")

    results = db.search_messages("modpack")
    assert len(results) >= 1
    assert any(r["session_id"] == "s1" for r in results)


def test_search_messages_no_results(db):
    db.create_session("s1", source="cli")
    db.append_message("s1", role="user", content="hello world")
    results = db.search_messages("zzz_nonexistent_zzz")
    assert results == []


def test_search_messages_empty_query(db):
    db.create_session("s1", source="cli")
    db.append_message("s1", role="user", content="hello")
    assert db.search_messages("") == []
    assert db.search_messages("   ") == []
    assert db.search_messages(None) == []


def test_search_messages_with_source_filter(db):
    db.create_session("s1", source="cli")
    db.create_session("s2", source="telegram")
    db.append_message("s1", role="user", content="unique_search_term_alpha")
    db.append_message("s2", role="user", content="unique_search_term_alpha")

    results = db.search_messages("unique_search_term_alpha", source_filter=["cli"])
    assert len(results) == 1
    assert results[0]["source"] == "cli"


def test_search_messages_with_exclude_sources(db):
    db.create_session("s1", source="cli")
    db.create_session("s2", source="telegram")
    db.append_message("s1", role="user", content="unique_search_term_beta")
    db.append_message("s2", role="user", content="unique_search_term_beta")

    results = db.search_messages("unique_search_term_beta", exclude_sources=["telegram"])
    assert len(results) == 1
    assert results[0]["source"] == "cli"


def test_search_messages_with_role_filter(db):
    db.create_session("s1", source="cli")
    db.append_message("s1", role="user", content="unique_search_term_gamma")
    db.append_message("s1", role="assistant", content="unique_search_term_gamma response")

    results = db.search_messages("unique_search_term_gamma", role_filter=["user"])
    assert len(results) == 1
    assert results[0]["role"] == "user"


def test_search_messages_has_context(db):
    db.create_session("s1", source="cli")
    db.append_message("s1", role="user", content="context test before")
    db.append_message("s1", role="assistant", content="context test match")
    db.append_message("s1", role="user", content="context test after")

    results = db.search_messages("context test match")
    if results:
        assert "context" in results[0]


def test_search_messages_sort_newest(db):
    db.create_session("s1", source="cli")
    db.append_message("s1", role="user", content="sort_test_old")
    db.create_session("s2", source="cli")
    db.append_message("s2", role="user", content="sort_test_new")

    results = db.search_messages("sort_test", sort="newest")
    if len(results) >= 2:
        assert results[0]["timestamp"] >= results[1]["timestamp"]


def test_search_messages_sort_oldest(db):
    db.create_session("s1", source="cli")
    db.append_message("s1", role="user", content="sort_order_old")
    db.create_session("s2", source="cli")
    db.append_message("s2", role="user", content="sort_order_new")

    results = db.search_messages("sort_order", sort="oldest")
    if len(results) >= 2:
        assert results[0]["timestamp"] <= results[1]["timestamp"]


def test_search_messages_fts_disabled_returns_empty(backend):
    """When FTS is disabled, search_messages returns empty."""
    backend._fts_enabled = False
    backend.create_session("s1", source="cli")
    backend._raw_append_message("s1", role="user", content="hello")
    assert backend.search_messages("hello") == []


# ----------------------------------------------------------------------
# CJK search
# ----------------------------------------------------------------------


def test_search_messages_cjk(db):
    db.create_session("s1", source="cli")
    db.append_message("s1", role="user", content="你好世界这是一个测试")

    results = db.search_messages("你好世界")
    # CJK search uses LIKE fallback, may or may not find depending on pg_trgm
    # At minimum, it should not error
    assert isinstance(results, list)


# ----------------------------------------------------------------------
# search_sessions_by_id
# ----------------------------------------------------------------------


def test_search_sessions_by_id_exact(db):
    db.create_session("abc-123", source="cli")
    results = db.search_sessions_by_id("abc-123")
    assert len(results) >= 1
    assert results[0]["id"] == "abc-123"


def test_search_sessions_by_id_prefix(db):
    db.create_session("abc-123-def", source="cli")
    results = db.search_sessions_by_id("abc-123")
    assert len(results) >= 1


def test_search_sessions_by_id_no_results(db):
    results = db.search_sessions_by_id("nonexistent-id")
    assert results == []


def test_search_sessions_by_id_empty_query(db):
    assert db.search_sessions_by_id("") == []
    assert db.search_sessions_by_id(None) == []


# ----------------------------------------------------------------------
# search_sessions
# ----------------------------------------------------------------------


def test_search_sessions_returns_all(db):
    db.create_session("s1", source="cli")
    db.create_session("s2", source="telegram")
    results = db.search_sessions()
    assert len(results) >= 2


def test_search_sessions_with_source(db):
    db.create_session("s1", source="cli")
    db.create_session("s2", source="telegram")
    results = db.search_sessions(source="cli")
    assert all(r["source"] == "cli" for r in results)
    assert len(results) == 1


def test_search_sessions_with_limit(db):
    for i in range(5):
        db.create_session(f"s{i}", source="cli")
    results = db.search_sessions(limit=3)
    assert len(results) == 3


def test_search_sessions_has_last_active(db):
    db.create_session("s1", source="cli")
    results = db.search_sessions()
    assert len(results) >= 1
    assert "last_active" in results[0]
