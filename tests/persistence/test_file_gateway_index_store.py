from dataclasses import dataclass

from agent.persistence.file_gateway_index_store import FileGatewaySessionIndexStore


@dataclass
class Entry:
    session_id: str

    def to_dict(self):
        return {"session_id": self.session_id}


def _from_dict(data):
    if data.get("session_id") == "bad":
        raise ValueError("unknown platform")
    return Entry(session_id=data["session_id"])


def test_load_entries_returns_empty_mapping_when_sessions_json_is_missing(tmp_path):
    store = FileGatewaySessionIndexStore(
        sessions_dir=tmp_path,
        entry_from_dict=_from_dict,
        entry_to_dict=lambda entry: entry.to_dict(),
    )

    assert store.load_entries() == {}


def test_save_entries_round_trips_through_sessions_json(tmp_path):
    store = FileGatewaySessionIndexStore(
        sessions_dir=tmp_path,
        entry_from_dict=_from_dict,
        entry_to_dict=lambda entry: entry.to_dict(),
    )

    store.save_entries({"key": Entry(session_id="sess-1")})

    assert store.load_entries() == {"key": Entry(session_id="sess-1")}


def test_load_entries_skips_entries_rejected_by_deserializer(tmp_path):
    (tmp_path / "sessions.json").write_text(
        '{"good": {"session_id": "sess-1"}, "bad": {"session_id": "bad"}}',
        encoding="utf-8",
    )
    store = FileGatewaySessionIndexStore(
        sessions_dir=tmp_path,
        entry_from_dict=_from_dict,
        entry_to_dict=lambda entry: entry.to_dict(),
    )

    assert store.load_entries() == {"good": Entry(session_id="sess-1")}
