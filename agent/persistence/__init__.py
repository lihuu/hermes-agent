"""Persistence abstractions for Hermes session and transcript state."""

from .composite_transcript_store import CompositeTranscriptStore
from .factory import (
    GatewayPersistence,
    create_configured_session_store,
    create_gateway_persistence,
)
from .file_gateway_index_store import FileGatewaySessionIndexStore
from .file_transcript_store import FileTranscriptStore
from .interfaces import (
    GatewaySessionIndexStore,
    MessageHistoryStore,
    SessionMetadataStore,
    TranscriptCompositeStore,
    TranscriptMirrorStore,
)
from .postgresql_session_store import PostgreSQLSessionStore
from .sqlite_session_store import SQLiteSessionStore

__all__ = [
    "CompositeTranscriptStore",
    "FileGatewaySessionIndexStore",
    "FileTranscriptStore",
    "GatewayPersistence",
    "GatewaySessionIndexStore",
    "MessageHistoryStore",
    "PostgreSQLSessionStore",
    "SessionMetadataStore",
    "SQLiteSessionStore",
    "TranscriptCompositeStore",
    "TranscriptMirrorStore",
    "create_configured_session_store",
    "create_gateway_persistence",
]
