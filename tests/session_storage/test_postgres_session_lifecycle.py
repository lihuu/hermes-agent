"""Tests for PostgresBackend session CRUD operations.

Covers create, end, reopen, resolve, update, title management,
archiving, and compression tip traversal.
"""

import time

import pytest


# ----------------------------------------------------------------------
# Session creation
# ----------------------------------------------------------------------


def test_create_and_get_session(db):
    sid = db.create_session("s1", source="cli", model="gpt-4")
    assert sid == "s1"
    session = db.get_session("s1")
    assert session is not None
    assert session["id"] == "s1"
    assert session["source"] == "cli"
    assert session["model"] == "gpt-4"


def test_create_session_idempotent(db):
    """ON CONFLICT DO NOTHING — second create is a no-op."""
    db.create_session("s1", source="cli", model="gpt-4")
    db.create_session("s1", source="telegram", model="claude")
    session = db.get_session("s1")
    assert session["source"] == "cli"  # original source preserved
    assert session["model"] == "gpt-4"


def test_create_session_with_parent(db):
    db.create_session("parent", source="cli")
    db.create_session("child", source="cli", parent_session_id="parent")
    child = db.get_session("child")
    assert child["parent_session_id"] == "parent"


# ----------------------------------------------------------------------
# Session lifecycle
# ----------------------------------------------------------------------


def test_end_session(db):
    db.create_session("s1", source="cli")
    db.end_session("s1", "user_exit")
    session = db.get_session("s1")
    assert session["ended_at"] is not None
    assert session["end_reason"] == "user_exit"


def test_end_session_noop_if_already_ended(db):
    db.create_session("s1", source="cli")
    db.end_session("s1", "first")
    db.end_session("s1", "second")
    session = db.get_session("s1")
    assert session["end_reason"] == "first"


def test_reopen_session(db):
    db.create_session("s1", source="cli")
    db.end_session("s1", "exit")
    db.reopen_session("s1")
    session = db.get_session("s1")
    assert session["ended_at"] is None
    assert session["end_reason"] is None


# ----------------------------------------------------------------------
# Resolve session ID
# ----------------------------------------------------------------------


def test_resolve_session_id_exact(db):
    db.create_session("abc-123", source="cli")
    assert db.resolve_session_id("abc-123") == "abc-123"


def test_resolve_session_id_prefix(db):
    db.create_session("abc-123-def", source="cli")
    assert db.resolve_session_id("abc-123") == "abc-123-def"


def test_resolve_session_id_ambiguous_returns_none(db):
    db.create_session("abc-123", source="cli")
    db.create_session("abc-456", source="cli")
    assert db.resolve_session_id("abc") is None


def test_resolve_session_id_nonexistent(db):
    assert db.resolve_session_id("nope") is None


# ----------------------------------------------------------------------
# Update methods
# ----------------------------------------------------------------------


def test_update_session_cwd(db):
    db.create_session("s1", source="cli")
    db.update_session_cwd("s1", "/home/user/project")
    session = db.get_session("s1")
    assert session["cwd"] == "/home/user/project"


def test_update_session_cwd_empty_is_noop(db):
    db.create_session("s1", source="cli")
    db.update_session_cwd("s1", "")
    session = db.get_session("s1")
    assert session["cwd"] is None


def test_update_session_meta(db):
    db.create_session("s1", source="cli")
    db.update_session_meta("s1", '{"key": "value"}', model="claude-3")
    session = db.get_session("s1")
    assert session["model_config"] == '{"key": "value"}'
    assert session["model"] == "claude-3"


def test_update_session_meta_preserves_model_when_none(db):
    db.create_session("s1", source="cli", model="gpt-4")
    db.update_session_meta("s1", '{"key": "value"}')
    session = db.get_session("s1")
    assert session["model"] == "gpt-4"


def test_update_system_prompt(db):
    db.create_session("s1", source="cli")
    db.update_system_prompt("s1", "You are a helpful assistant.")
    session = db.get_session("s1")
    assert session["system_prompt"] == "You are a helpful assistant."


def test_update_session_model(db):
    db.create_session("s1", source="cli", model="gpt-4")
    db.update_session_model("s1", "claude-3")
    session = db.get_session("s1")
    assert session["model"] == "claude-3"


# ----------------------------------------------------------------------
# Token counts
# ----------------------------------------------------------------------


def test_update_token_counts_incremental(db):
    db.create_session("s1", source="cli")
    db.update_token_counts("s1", input_tokens=100, output_tokens=50)
    db.update_token_counts("s1", input_tokens=200, output_tokens=100)
    session = db.get_session("s1")
    assert session["input_tokens"] == 300
    assert session["output_tokens"] == 150


def test_update_token_counts_absolute(db):
    db.create_session("s1", source="cli")
    db.update_token_counts("s1", input_tokens=100, output_tokens=50)
    db.update_token_counts("s1", input_tokens=500, output_tokens=200, absolute=True)
    session = db.get_session("s1")
    assert session["input_tokens"] == 500
    assert session["output_tokens"] == 200


def test_update_token_counts_backfills_model(db):
    db.create_session("s1", source="cli")
    db.update_token_counts("s1", input_tokens=10, model="gpt-4")
    session = db.get_session("s1")
    assert session["model"] == "gpt-4"


def test_update_token_counts_with_cost(db):
    db.create_session("s1", source="cli")
    db.update_token_counts(
        "s1",
        input_tokens=100,
        output_tokens=50,
        estimated_cost_usd=0.05,
        actual_cost_usd=0.04,
        cost_status="billed",
        billing_provider="openai",
    )
    session = db.get_session("s1")
    assert session["estimated_cost_usd"] == 0.05
    assert session["actual_cost_usd"] == 0.04
    assert session["cost_status"] == "billed"
    assert session["billing_provider"] == "openai"


# ----------------------------------------------------------------------
# Title management
# ----------------------------------------------------------------------


def test_set_and_get_session_title(db):
    db.create_session("s1", source="cli")
    assert db.set_session_title("s1", "My Chat") is True
    assert db.get_session_title("s1") == "My Chat"


def test_set_session_title_conflict(db):
    db.create_session("s1", source="cli")
    db.create_session("s2", source="cli")
    db.set_session_title("s1", "My Chat")
    with pytest.raises(ValueError, match="already in use"):
        db.set_session_title("s2", "My Chat")


def test_set_session_title_none_clears(db):
    db.create_session("s1", source="cli")
    db.set_session_title("s1", "My Chat")
    db.set_session_title("s1", None)
    assert db.get_session_title("s1") is None


def test_get_session_by_title(db):
    db.create_session("s1", source="cli")
    db.set_session_title("s1", "My Chat")
    session = db.get_session_by_title("My Chat")
    assert session is not None
    assert session["id"] == "s1"


def test_resolve_session_by_title_exact(db):
    db.create_session("s1", source="cli")
    db.set_session_title("s1", "My Chat")
    assert db.resolve_session_by_title("My Chat") == "s1"


def test_resolve_session_by_title_numbered(db):
    db.create_session("s1", source="cli")
    db.create_session("s2", source="cli")
    db.set_session_title("s1", "My Chat")
    db.set_session_title("s2", "My Chat #2")
    # Resolving "My Chat" should prefer the latest numbered variant
    assert db.resolve_session_by_title("My Chat") == "s2"


def test_get_next_title_in_lineage(db):
    db.create_session("s1", source="cli")
    db.set_session_title("s1", "My Chat")
    assert db.get_next_title_in_lineage("My Chat") == "My Chat #2"


def test_get_next_title_in_lineage_first(db):
    assert db.get_next_title_in_lineage("New Title") == "New Title"


# ----------------------------------------------------------------------
# Archiving
# ----------------------------------------------------------------------


def test_set_session_archived(db):
    db.create_session("s1", source="cli")
    assert db.set_session_archived("s1", True) is True
    session = db.get_session("s1")
    assert session["archived"] == 1


def test_set_session_archived_unarchive(db):
    db.create_session("s1", source="cli")
    db.set_session_archived("s1", True)
    db.set_session_archived("s1", False)
    session = db.get_session("s1")
    assert session["archived"] == 0


# ----------------------------------------------------------------------
# Compression tip
# ----------------------------------------------------------------------


def test_get_compression_tip_no_chain(db):
    db.create_session("s1", source="cli")
    assert db.get_compression_tip("s1") == "s1"


def test_get_compression_tip_follows_chain(db):
    db.create_session("s1", source="cli")
    db.end_session("s1", "compression")
    db.create_session("s2", source="cli", parent_session_id="s1")
    db.end_session("s2", "compression")
    db.create_session("s3", source="cli", parent_session_id="s2")
    assert db.get_compression_tip("s1") == "s3"


# ----------------------------------------------------------------------
# Session listing
# ----------------------------------------------------------------------


def test_session_count(db):
    db.create_session("s1", source="cli")
    db.create_session("s2", source="telegram")
    assert db.session_count() == 2
    assert db.session_count(source="cli") == 1


def test_list_sessions_rich(db):
    db.create_session("s1", source="cli")
    db.append_message("s1", role="user", content="hello")
    sessions = db.list_sessions_rich(limit=10)
    assert len(sessions) >= 1
    assert sessions[0]["id"] == "s1"


def test_list_sessions_rich_excludes_archived(db):
    db.create_session("s1", source="cli")
    db.create_session("s2", source="cli")
    db.set_session_archived("s1", True)
    sessions = db.list_sessions_rich()
    ids = [s["id"] for s in sessions]
    assert "s1" not in ids
    assert "s2" in ids


def test_list_sessions_rich_archived_only(db):
    db.create_session("s1", source="cli")
    db.create_session("s2", source="cli")
    db.set_session_archived("s1", True)
    sessions = db.list_sessions_rich(archived_only=True)
    assert len(sessions) == 1
    assert sessions[0]["id"] == "s1"


# ----------------------------------------------------------------------
# Delete / cleanup
# ----------------------------------------------------------------------


def test_delete_session(db):
    db.create_session("s1", source="cli")
    assert db.delete_session("s1") is True
    assert db.get_session("s1") is None


def test_delete_session_nonexistent(db):
    assert db.delete_session("nope") is False


def test_delete_sessions(db):
    db.create_session("s1", source="cli")
    db.create_session("s2", source="cli")
    count = db.delete_sessions(["s1", "s2"])
    assert count == 2
    assert db.get_session("s1") is None
    assert db.get_session("s2") is None


def test_count_empty_sessions(db):
    db.create_session("s1", source="cli")
    db.end_session("s1", "exit")
    assert db.count_empty_sessions() == 1


def test_delete_empty_sessions(db):
    db.create_session("s1", source="cli")
    db.end_session("s1", "exit")
    count = db.delete_empty_sessions()
    assert count == 1
    assert db.get_session("s1") is None


def test_prune_sessions(db):
    # Create a session with a very old started_at
    db.create_session("old", source="cli")
    cur = db._backend._conn.cursor()
    cur.execute(
        "UPDATE sessions SET started_at = %s, ended_at = %s WHERE id = %s",
        (time.time() - 86400 * 100, time.time() - 86400 * 99, "old"),
    )
    db._backend._conn.commit()

    count = db.prune_sessions(older_than_days=90)
    assert count == 1
    assert db.get_session("old") is None


# ----------------------------------------------------------------------
# Handoff
# ----------------------------------------------------------------------


def test_request_handoff(db):
    db.create_session("s1", source="cli")
    assert db.request_handoff("s1", "telegram") is True
    state = db.get_handoff_state("s1")
    assert state["state"] == "pending"
    assert state["platform"] == "telegram"


def test_claim_handoff(db):
    db.create_session("s1", source="cli")
    db.request_handoff("s1", "telegram")
    assert db.claim_handoff("s1") is True
    state = db.get_handoff_state("s1")
    assert state["state"] == "running"


def test_complete_handoff(db):
    db.create_session("s1", source="cli")
    db.request_handoff("s1", "telegram")
    db.claim_handoff("s1")
    db.complete_handoff("s1")
    state = db.get_handoff_state("s1")
    assert state["state"] == "completed"


def test_fail_handoff(db):
    db.create_session("s1", source="cli")
    db.request_handoff("s1", "telegram")
    db.fail_handoff("s1", "connection timeout")
    state = db.get_handoff_state("s1")
    assert state["state"] == "failed"
    assert state["error"] == "connection timeout"


def test_list_pending_handoffs(db):
    db.create_session("s1", source="cli")
    db.create_session("s2", source="cli")
    db.request_handoff("s1", "telegram")
    db.request_handoff("s2", "discord")
    pending = db.list_pending_handoffs()
    assert len(pending) == 2


def test_request_handoff_from_completed(db):
    db.create_session("s1", source="cli")
    db.request_handoff("s1", "telegram")
    db.complete_handoff("s1")
    assert db.request_handoff("s1", "discord") is True
    state = db.get_handoff_state("s1")
    assert state["platform"] == "discord"
