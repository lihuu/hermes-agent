from types import SimpleNamespace
from unittest.mock import Mock

from gateway.config import GatewayConfig
from gateway.session import SessionStore


def test_session_store_uses_gateway_persistence_factory(tmp_path, monkeypatch):
    primary = object()
    index = object()
    mirror = object()
    transcript = SimpleNamespace(primary_store=primary)
    factory = Mock(
        return_value=SimpleNamespace(
            primary_store=primary,
            gateway_index_store=index,
            transcript_mirror_store=mirror,
            transcript_store=transcript,
        )
    )
    monkeypatch.setattr("gateway.session.create_gateway_persistence", factory)

    store = SessionStore(sessions_dir=tmp_path, config=GatewayConfig())

    factory.assert_called_once()
    kwargs = factory.call_args.kwargs
    assert kwargs["sessions_dir"] == tmp_path
    assert store._db is primary
    assert store._index_store is index
    assert store._transcript_mirror is mirror
    assert store._transcript_store is transcript


def test_session_store_passes_sessions_storage_config_to_factory(tmp_path, monkeypatch):
    primary = object()
    factory = Mock(
        return_value=SimpleNamespace(
            primary_store=primary,
            gateway_index_store=object(),
            transcript_mirror_store=object(),
            transcript_store=SimpleNamespace(primary_store=primary),
        )
    )
    monkeypatch.setattr("gateway.session.create_gateway_persistence", factory)
    monkeypatch.setattr(
        "gateway.session.load_config",
        lambda: {"sessions": {"storage": {"backend": "sqlite", "transcript_mirror": "none"}}},
    )

    SessionStore(sessions_dir=tmp_path, config=GatewayConfig())

    assert factory.call_args.kwargs["storage_config"] == {
        "backend": "sqlite",
        "transcript_mirror": "none",
    }
