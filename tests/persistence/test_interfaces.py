from agent.persistence.composite_transcript_store import CompositeTranscriptStore
from agent.persistence.file_gateway_index_store import FileGatewaySessionIndexStore
from agent.persistence.file_transcript_store import FileTranscriptStore
from agent.persistence.interfaces import (
    GatewaySessionIndexStore,
    MessageHistoryStore,
    SessionMetadataStore,
    TranscriptCompositeStore,
    TranscriptMirrorStore,
)
from agent.persistence.sqlite_session_store import SQLiteSessionStore


def test_file_gateway_index_store_satisfies_index_protocol(tmp_path):
    store = FileGatewaySessionIndexStore(
        sessions_dir=tmp_path,
        entry_from_dict=lambda data: data,
        entry_to_dict=lambda entry: entry,
    )

    assert isinstance(store, GatewaySessionIndexStore)


def test_file_transcript_store_satisfies_mirror_protocol(tmp_path):
    store = FileTranscriptStore(sessions_dir=tmp_path)

    assert isinstance(store, TranscriptMirrorStore)


def test_composite_transcript_store_satisfies_composite_protocol():
    store = CompositeTranscriptStore()

    assert isinstance(store, TranscriptCompositeStore)


def test_sqlite_session_store_satisfies_session_and_message_protocols(tmp_path):
    store = SQLiteSessionStore(db_path=tmp_path / "state.db")

    assert isinstance(store, SessionMetadataStore)
    assert isinstance(store, MessageHistoryStore)
