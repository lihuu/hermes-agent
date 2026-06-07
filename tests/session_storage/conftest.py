"""Fixtures for Postgres backend tests.

Uses pytest-postgresql to spin up an ephemeral Postgres instance per test.
"""

import pytest
import psycopg2
import psycopg2.extras

from session_storage.postgres_backend import PostgresBackend
from hermes_state import SessionDB


@pytest.fixture
def pg_conn(postgresql):
    """Provide a psycopg2 connection to the ephemeral Postgres instance.

    ``postgresql`` is a fixture from pytest-postgresql that returns a
    psycopg2 connection already connected to a fresh database.
    """
    conn = postgresql
    conn.autocommit = False
    yield conn
    conn.close()


@pytest.fixture
def backend(pg_conn):
    """Create and initialize a PostgresBackend."""
    be = PostgresBackend(pg_conn)
    be.init_schema()
    return be


@pytest.fixture
def db(backend):
    """Create a SessionDB instance backed by PostgresBackend.

    Mirrors the SQLite fixture pattern:
        @pytest.fixture
        def db(tmp_path):
            return SessionDB(tmp_path / "state.db")
    """
    db_instance = SessionDB.__new__(SessionDB)
    db_instance._backend = backend
    db_instance.db_path = None
    db_instance.read_only = False
    return db_instance
