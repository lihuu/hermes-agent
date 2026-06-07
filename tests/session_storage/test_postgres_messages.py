"""Tests for PostgresBackend message storage.

Covers append, get, replace, clear, rewind, and resolve_resume_session_id.
"""

import time

import pytest


# ----------------------------------------------------------------------
# Append message
# ----------------------------------------------------------------------


def test_append_message_returns_id(db):
    db.create_session("s1", source="cli")
    msg_id = db.append_message("s1", role="user", content="hello")
    assert isinstance(msg_id, int)
    assert msg_id > 0


def test_append_message_increments_count(db):
    db.create_session("s1", source="cli")
    db.append_message("s1", role="user", content="msg1")
    db.append_message("s1", role="assistant", content="msg2")
    session = db.get_session("s1")
    assert session["message_count"] == 2


def test_append_message_with_tool_calls(db):
    db.create_session("s1", source="cli")
    db.append_message(
        "s1",
        role="assistant",
        content=None,
        tool_calls=[{"id": "call_1", "function": {"name": "read_file"}}],
    )
    session = db.get_session("s1")
    assert session["tool_call_count"] == 1


def test_append_message_with_tool_name(db):
    db.create_session("s1", source="cli")
    msg_id = db.append_message(
        "s1",
        role="tool",
        content="file contents",
        tool_name="read_file",
        tool_call_id="call_1",
    )
    messages = db.get_messages("s1")
    assert len(messages) == 1
    assert messages[0]["tool_name"] == "read_file"
    assert messages[0]["tool_call_id"] == "call_1"


# ----------------------------------------------------------------------
# Get messages
# ----------------------------------------------------------------------


def test_get_messages_ordered(db):
    db.create_session("s1", source="cli")
    db.append_message("s1", role="user", content="first")
    db.append_message("s1", role="assistant", content="second")
    db.append_message("s1", role="user", content="third")
    messages = db.get_messages("s1")
    assert len(messages) == 3
    assert [m["content"] for m in messages] == ["first", "second", "third"]


def test_get_messages_excludes_inactive(db):
    db.create_session("s1", source="cli")
    db.append_message("s1", role="user", content="active")
    msg_id = db.append_message("s1", role="user", content="will_be_inactive")
    db.rewind_to_message("s1", msg_id)
    messages = db.get_messages("s1")
    assert len(messages) == 1
    assert messages[0]["content"] == "active"


def test_get_messages_include_inactive(db):
    db.create_session("s1", source="cli")
    db.append_message("s1", role="user", content="active")
    msg_id = db.append_message("s1", role="user", content="will_be_inactive")
    db.rewind_to_message("s1", msg_id)
    messages = db.get_messages("s1", include_inactive=True)
    assert len(messages) == 2


# ----------------------------------------------------------------------
# Replace messages
# ----------------------------------------------------------------------


def test_replace_messages_atomic(db):
    db.create_session("s1", source="cli")
    db.append_message("s1", role="user", content="old1")
    db.append_message("s1", role="assistant", content="old2")

    db.replace_messages("s1", [
        {"role": "user", "content": "new1"},
        {"role": "assistant", "content": "new2"},
        {"role": "user", "content": "new3"},
    ])
    messages = db.get_messages("s1")
    assert len(messages) == 3
    assert [m["content"] for m in messages] == ["new1", "new2", "new3"]
    session = db.get_session("s1")
    assert session["message_count"] == 3


def test_replace_messages_empty_clears(db):
    db.create_session("s1", source="cli")
    db.append_message("s1", role="user", content="hello")
    db.replace_messages("s1", [])
    messages = db.get_messages("s1")
    assert len(messages) == 0


# ----------------------------------------------------------------------
# Message count
# ----------------------------------------------------------------------


def test_message_count_specific_session(db):
    db.create_session("s1", source="cli")
    db.create_session("s2", source="cli")
    db.append_message("s1", role="user", content="a")
    db.append_message("s1", role="user", content="b")
    db.append_message("s2", role="user", content="c")
    assert db.message_count("s1") == 2
    assert db.message_count("s2") == 1


def test_message_count_total(db):
    db.create_session("s1", source="cli")
    db.create_session("s2", source="cli")
    db.append_message("s1", role="user", content="a")
    db.append_message("s2", role="user", content="b")
    assert db.message_count() == 2


# ----------------------------------------------------------------------
# Clear messages
# ----------------------------------------------------------------------


def test_clear_messages(db):
    db.create_session("s1", source="cli")
    db.append_message("s1", role="user", content="a")
    db.append_message("s1", role="user", content="b")
    db.clear_messages("s1")
    assert db.get_messages("s1") == []
    session = db.get_session("s1")
    assert session["message_count"] == 0


# ----------------------------------------------------------------------
# Rewind
# ----------------------------------------------------------------------


def test_rewind_to_message(db):
    db.create_session("s1", source="cli")
    db.append_message("s1", role="user", content="msg1")
    db.append_message("s1", role="assistant", content="msg2")
    msg_id = db.append_message("s1", role="user", content="msg3")

    result = db.rewind_to_message("s1", msg_id)
    assert result["rewound_count"] == 1  # only msg3 is deactivated
    assert result["target_message"]["content"] == "msg3"

    messages = db.get_messages("s1")
    assert len(messages) == 2
    assert [m["content"] for m in messages] == ["msg1", "msg2"]


def test_rewind_to_message_non_user_raises(db):
    db.create_session("s1", source="cli")
    msg_id = db.append_message("s1", role="assistant", content="reply")
    with pytest.raises(ValueError, match="must be a 'user' message"):
        db.rewind_to_message("s1", msg_id)


def test_restore_rewound(db):
    db.create_session("s1", source="cli")
    db.append_message("s1", role="user", content="msg1")
    msg_id = db.append_message("s1", role="user", content="msg2")
    db.rewind_to_message("s1", msg_id)

    count = db.restore_rewound("s1", msg_id)
    assert count == 1
    messages = db.get_messages("s1")
    assert len(messages) == 2


# ----------------------------------------------------------------------
# Messages around
# ----------------------------------------------------------------------


def test_get_messages_around(db):
    db.create_session("s1", source="cli")
    ids = []
    for i in range(10):
        ids.append(db.append_message("s1", role="user", content=f"msg{i}"))

    result = db.get_messages_around("s1", ids[5], window=2)
    window_ids = [m["id"] for m in result["window"]]
    assert ids[5] in window_ids
    assert result["messages_before"] > 0
    assert result["messages_after"] > 0


def test_get_messages_around_anchor_at_start(db):
    db.create_session("s1", source="cli")
    ids = []
    for i in range(5):
        ids.append(db.append_message("s1", role="user", content=f"msg{i}"))

    result = db.get_messages_around("s1", ids[0], window=3)
    assert result["messages_before"] == 0
    assert result["messages_after"] > 0


def test_get_messages_around_missing_anchor(db):
    db.create_session("s1", source="cli")
    result = db.get_messages_around("s1", 999999, window=5)
    assert result["window"] == []


# ----------------------------------------------------------------------
# Resolve resume session ID
# ----------------------------------------------------------------------


def test_resolve_resume_session_id_returns_self_with_messages(db):
    db.create_session("s1", source="cli")
    db.append_message("s1", role="user", content="hi")
    assert db.resolve_resume_session_id("s1") == "s1"


def test_resolve_resume_session_id_follows_chain(db):
    db.create_session("head", source="cli")
    db.create_session("mid", source="cli", parent_session_id="head")
    db.create_session("bulk", source="cli", parent_session_id="mid")
    db.append_message("bulk", role="user", content="msg")
    assert db.resolve_resume_session_id("head") == "bulk"


def test_resolve_resume_session_id_empty(db):
    assert db.resolve_resume_session_id("") == ""
    assert db.resolve_resume_session_id(None) is None


def test_resolve_resume_session_id_nonexistent(db):
    assert db.resolve_resume_session_id("does_not_exist") == "does_not_exist"


# ----------------------------------------------------------------------
# Recent user messages
# ----------------------------------------------------------------------


def test_list_recent_user_messages(db):
    db.create_session("s1", source="cli")
    db.append_message("s1", role="user", content="msg1")
    db.append_message("s1", role="assistant", content="reply")
    db.append_message("s1", role="user", content="msg2")
    recent = db.list_recent_user_messages("s1", limit=10)
    assert len(recent) == 2
    # Most recent first
    assert recent[0]["preview"] == "msg2"
    assert recent[1]["preview"] == "msg1"


# ----------------------------------------------------------------------
# Messages by IDs
# ----------------------------------------------------------------------


def test_get_messages_by_ids(db):
    db.create_session("s1", source="cli")
    id1 = db.append_message("s1", role="user", content="a")
    id2 = db.append_message("s1", role="user", content="b")
    result = db._backend._raw_get_messages_by_ids([id1, id2])
    assert len(result) == 2
    assert id1 in result
    assert id2 in result


def test_get_messages_by_ids_empty(db):
    assert db._backend._raw_get_messages_by_ids([]) == {}
