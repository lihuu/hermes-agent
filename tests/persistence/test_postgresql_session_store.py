from agent.persistence.interfaces import MessageHistoryStore, SessionMetadataStore
from agent.persistence.postgresql_session_store import PostgreSQLSessionStore


def test_postgresql_session_store_exposes_session_and_message_contracts():
    store = object.__new__(PostgreSQLSessionStore)

    assert isinstance(store, SessionMetadataStore)
    assert isinstance(store, MessageHistoryStore)