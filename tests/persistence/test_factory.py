from agent.persistence import (
    CompositeTranscriptStore,
    FileGatewaySessionIndexStore,
    FileTranscriptStore,
)
from agent.persistence.factory import create_configured_session_store, create_gateway_persistence
import agent.persistence.factory as factory_module


class PrimaryStore:
    def get_messages_as_conversation(self, session_id):
        return []

    def append_message(self, *args, **kwargs):
        return 1

    def replace_messages(self, session_id, messages):
        return None


def test_create_gateway_persistence_wires_all_gateway_stores(tmp_path):
    primary = PrimaryStore()

    persistence = create_gateway_persistence(
        sessions_dir=tmp_path,
        entry_from_dict=lambda data: data,
        entry_to_dict=lambda entry: entry,
        primary_store_factory=lambda: primary,
    )

    assert persistence.primary_store is primary
    assert isinstance(persistence.gateway_index_store, FileGatewaySessionIndexStore)
    assert isinstance(persistence.transcript_mirror_store, FileTranscriptStore)
    assert isinstance(persistence.transcript_store, CompositeTranscriptStore)
    assert persistence.transcript_store.primary_store is primary
    assert persistence.transcript_store.mirror_store is persistence.transcript_mirror_store


def test_create_gateway_persistence_keeps_mirror_when_primary_store_fails(tmp_path):
    errors = []

    def fail_primary():
        raise RuntimeError("db unavailable")

    persistence = create_gateway_persistence(
        sessions_dir=tmp_path,
        entry_from_dict=lambda data: data,
        entry_to_dict=lambda entry: entry,
        primary_store_factory=fail_primary,
        on_primary_unavailable=lambda exc: errors.append(str(exc)),
    )

    assert persistence.primary_store is None
    assert isinstance(persistence.transcript_mirror_store, FileTranscriptStore)
    assert persistence.transcript_store.primary_store is None
    assert errors == ["db unavailable"]


def test_create_gateway_persistence_can_disable_transcript_mirror(tmp_path):
    primary = PrimaryStore()

    persistence = create_gateway_persistence(
        sessions_dir=tmp_path,
        entry_from_dict=lambda data: data,
        entry_to_dict=lambda entry: entry,
        primary_store_factory=lambda: primary,
        storage_config={"backend": "sqlite", "transcript_mirror": "none"},
    )

    assert persistence.primary_store is primary
    assert persistence.transcript_mirror_store is None
    assert persistence.transcript_store.mirror_store is None


def test_create_gateway_persistence_supports_postgresql_backend(tmp_path, monkeypatch):
    captured = {}

    class FakePostgreSQLStore:
        def __init__(self, *, dsn):
            captured["dsn"] = dsn

        def get_messages_as_conversation(self, session_id):
            return []

        def append_message(self, *args, **kwargs):
            return 1

        def replace_messages(self, session_id, messages):
            return None

    monkeypatch.setattr(factory_module, "PostgreSQLSessionStore", FakePostgreSQLStore)

    persistence = create_gateway_persistence(
        sessions_dir=tmp_path,
        entry_from_dict=lambda data: data,
        entry_to_dict=lambda entry: entry,
        storage_config={
            "backend": "postgresql",
            "postgresql": {"dsn": "postgresql://hermes:test@localhost:5432/hermes"},
        },
    )

    assert isinstance(persistence.primary_store, FakePostgreSQLStore)
    assert captured["dsn"] == "postgresql://hermes:test@localhost:5432/hermes"


def test_create_configured_session_store_supports_sqlite_backend(monkeypatch):
    class FakeSQLiteStore:
        def __init__(self):
            self.marker = "sqlite"

    monkeypatch.setattr(factory_module, "SQLiteSessionStore", FakeSQLiteStore)

    store = create_configured_session_store(
        config={"sessions": {"storage": {"backend": "sqlite"}}}
    )

    assert isinstance(store, FakeSQLiteStore)


def test_create_configured_session_store_supports_postgresql_backend(monkeypatch):
    captured = {}

    class FakePostgreSQLStore:
        def __init__(self, *, dsn):
            captured["dsn"] = dsn

    monkeypatch.setattr(factory_module, "PostgreSQLSessionStore", FakePostgreSQLStore)

    store = create_configured_session_store(
        config={
            "sessions": {
                "storage": {
                    "backend": "postgresql",
                    "postgresql": {"dsn": "postgresql://cfg-user:cfg-pass@localhost:5432/hermes"},
                }
            }
        }
    )

    assert isinstance(store, FakePostgreSQLStore)
    assert captured["dsn"] == "postgresql://cfg-user:cfg-pass@localhost:5432/hermes"


def test_create_gateway_persistence_rejects_unsupported_backend(tmp_path):
    try:
        create_gateway_persistence(
            sessions_dir=tmp_path,
            entry_from_dict=lambda data: data,
            entry_to_dict=lambda entry: entry,
            storage_config={"backend": "duckdb"},
        )
    except ValueError as exc:
        assert "Unsupported session storage backend" in str(exc)
    else:
        raise AssertionError("expected unsupported backend to raise")


def test_create_gateway_persistence_rejects_unsupported_transcript_mirror(tmp_path):
    try:
        create_gateway_persistence(
            sessions_dir=tmp_path,
            entry_from_dict=lambda data: data,
            entry_to_dict=lambda entry: entry,
            storage_config={"backend": "sqlite", "transcript_mirror": "database"},
        )
    except ValueError as exc:
        assert "Unsupported transcript mirror" in str(exc)
    else:
        raise AssertionError("expected unsupported transcript mirror to raise")


def test_create_gateway_persistence_passes_longer_transcript_preference(tmp_path):
    persistence = create_gateway_persistence(
        sessions_dir=tmp_path,
        entry_from_dict=lambda data: data,
        entry_to_dict=lambda entry: entry,
        primary_store_factory=lambda: PrimaryStore(),
        storage_config={
            "backend": "sqlite",
            "transcript_mirror": "jsonl",
            "prefer_longer_transcript_on_load": False,
        },
    )

    assert persistence.transcript_store.prefer_longer_mirror is False
