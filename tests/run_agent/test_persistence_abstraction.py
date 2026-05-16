from types import SimpleNamespace
from unittest.mock import MagicMock


def test_persist_session_uses_abstraction_named_flush_boundary():
    from run_agent import AIAgent

    agent = SimpleNamespace(
        _drop_trailing_empty_response_scaffolding=MagicMock(),
        _apply_persist_user_message_override=MagicMock(),
        _save_session_log=MagicMock(),
        _flush_messages_to_persistence=MagicMock(),
    )
    messages = [{"role": "user", "content": "hello"}]
    conversation_history = [{"role": "system", "content": "prompt"}]

    AIAgent._persist_session(agent, messages, conversation_history)

    agent._drop_trailing_empty_response_scaffolding.assert_called_once_with(messages)
    agent._apply_persist_user_message_override.assert_called_once_with(messages)
    agent._save_session_log.assert_called_once_with(messages)
    agent._flush_messages_to_persistence.assert_called_once_with(messages, conversation_history)
    assert agent._session_messages == messages


def test_sqlite_named_flush_method_delegates_to_abstraction_boundary():
    from run_agent import AIAgent

    agent = SimpleNamespace(_flush_messages_to_persistence=MagicMock())
    messages = [{"role": "assistant", "content": "hi"}]
    conversation_history = [{"role": "user", "content": "hello"}]

    AIAgent._flush_messages_to_session_db(agent, messages, conversation_history)

    agent._flush_messages_to_persistence.assert_called_once_with(messages, conversation_history)