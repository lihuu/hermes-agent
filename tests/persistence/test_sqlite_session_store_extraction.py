from types import SimpleNamespace


def test_sessiondb_is_a_composition_facade_over_sqlite_session_store(tmp_path):
    from hermes_state import SessionDB
    from agent.persistence.sqlite_session_store import SQLiteSessionStore


    assert not issubclass(SessionDB, SQLiteSessionStore)

    db = SessionDB(db_path=tmp_path / "state.db")
    try:
        assert isinstance(db._store, SQLiteSessionStore)
        assert db.get_session("missing") is None
    finally:
        db.close()


def test_get_session_db_for_recall_uses_sqlite_session_store(monkeypatch):
    import hermes_state
    from run_agent import AIAgent
    import agent.persistence.sqlite_session_store as sqlite_store_module

    class FakeSQLiteSessionStore:
        def __init__(self):
            self.marker = "sqlite-store"

    def fail_if_legacy_sessiondb_used(*args, **kwargs):
        raise AssertionError("legacy SessionDB import should not be used here")

    monkeypatch.setattr(sqlite_store_module, "SQLiteSessionStore", FakeSQLiteSessionStore)
    monkeypatch.setattr(hermes_state, "SessionDB", fail_if_legacy_sessiondb_used)

    agent = SimpleNamespace(_session_db=None)

    db = AIAgent._get_session_db_for_recall(agent)

    assert isinstance(db, FakeSQLiteSessionStore)
    assert agent._session_db is db


def test_mcp_serve_get_session_db_uses_configured_session_store(monkeypatch):
    import hermes_state
    import mcp_serve
    import agent.persistence.factory as factory_module

    fake_store = object()

    def fail_if_legacy_sessiondb_used(*args, **kwargs):
        raise AssertionError("legacy SessionDB import should not be used here")

    monkeypatch.setattr(factory_module, "create_configured_session_store", lambda: fake_store)
    monkeypatch.setattr(hermes_state, "SessionDB", fail_if_legacy_sessiondb_used)

    assert mcp_serve._get_session_db() is fake_store


def test_oneshot_session_db_uses_configured_session_store(monkeypatch):
    import hermes_state
    from hermes_cli import oneshot
    import agent.persistence.factory as factory_module

    fake_store = object()

    def fail_if_legacy_sessiondb_used(*args, **kwargs):
        raise AssertionError("legacy SessionDB import should not be used here")

    monkeypatch.setattr(factory_module, "create_configured_session_store", lambda: fake_store)
    monkeypatch.setattr(hermes_state, "SessionDB", fail_if_legacy_sessiondb_used)

    assert oneshot._create_session_db_for_oneshot() is fake_store


def test_goal_manager_db_uses_configured_session_store(monkeypatch, tmp_path):
    import hermes_constants
    import hermes_state
    from hermes_cli import goals
    import agent.persistence.factory as factory_module

    fake_store = object()

    def fail_if_legacy_sessiondb_used(*args, **kwargs):
        raise AssertionError("legacy SessionDB import should not be used here")

    goals._DB_CACHE.clear()
    monkeypatch.setattr(hermes_constants, "get_hermes_home", lambda: tmp_path)
    monkeypatch.setattr(factory_module, "create_configured_session_store", lambda: fake_store)
    monkeypatch.setattr(hermes_state, "SessionDB", fail_if_legacy_sessiondb_used)

    assert goals._get_session_db() is fake_store


def test_session_search_uses_configured_session_store(monkeypatch):
    import hermes_state
    from tools.session_search_tool import session_search
    import agent.persistence.factory as factory_module

    class FakeStore:
        def list_sessions_rich(self, **kwargs):
            return []

    fake_store = FakeStore()

    def fail_if_legacy_sessiondb_used(*args, **kwargs):
        raise AssertionError("legacy SessionDB import should not be used here")

    monkeypatch.setattr(factory_module, "create_configured_session_store", lambda: fake_store)
    monkeypatch.setattr(hermes_state, "SessionDB", fail_if_legacy_sessiondb_used)

    result = session_search(query="", limit=3)

    assert '"success": true' in result