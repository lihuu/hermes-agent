"""Factories for composing Hermes persistence stores."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional

from .composite_transcript_store import CompositeTranscriptStore
from .file_gateway_index_store import FileGatewaySessionIndexStore
from .file_transcript_store import FileTranscriptStore
from .postgresql_session_store import PostgreSQLSessionStore
from .sqlite_session_store import SQLiteSessionStore


@dataclass
class GatewayPersistence:
    primary_store: Any
    gateway_index_store: FileGatewaySessionIndexStore
    transcript_mirror_store: FileTranscriptStore
    transcript_store: CompositeTranscriptStore


def _normalize_storage_config(storage_config: Optional[Mapping[str, Any]]) -> Mapping[str, Any]:
    return storage_config or {}


def _create_primary_store_factory(storage_config: Mapping[str, Any]) -> Callable[[], Any]:
    backend = str(storage_config.get("backend", "sqlite")).strip().lower()
    if backend not in {"sqlite", "postgresql", "postgres"}:
        raise ValueError(
            f"Unsupported session storage backend '{backend}'. "
            "Use 'sqlite' or 'postgresql'."
        )
    if backend == "sqlite":
        return SQLiteSessionStore

    postgres_config = storage_config.get("postgresql") or {}
    dsn = str(
        postgres_config.get("dsn") or storage_config.get("postgresql_dsn") or ""
    ).strip()

    def _create_postgres_store() -> PostgreSQLSessionStore:
        return PostgreSQLSessionStore(dsn=dsn or None)

    return _create_postgres_store


def create_configured_session_store(
    *,
    storage_config: Optional[Mapping[str, Any]] = None,
    config: Optional[Mapping[str, Any]] = None,
) -> Any:
    """Create the primary session store selected by config.

    When `storage_config` is omitted, this lazily loads `config.yaml` via
    `hermes_cli.config.load_config()` and uses `sessions.storage`.
    """
    resolved_storage_config = storage_config
    if resolved_storage_config is None:
        resolved_config = config
        if resolved_config is None:
            from hermes_cli.config import load_config

            resolved_config = load_config()
        sessions_config = resolved_config.get("sessions") or {}
        resolved_storage_config = sessions_config.get("storage") or {}

    primary_store_factory = _create_primary_store_factory(
        _normalize_storage_config(resolved_storage_config)
    )
    return primary_store_factory()


def create_gateway_persistence(
    *,
    sessions_dir: Path,
    entry_from_dict: Callable[[Dict[str, Any]], Any],
    entry_to_dict: Callable[[Any], Dict[str, Any]],
    primary_store_factory: Callable[[], Any] | None = None,
    on_primary_unavailable: Callable[[Exception], None] | None = None,
    storage_config: Optional[Mapping[str, Any]] = None,
) -> GatewayPersistence:
    """Build the persistence stores needed by `gateway.session.SessionStore`."""
    storage_config = _normalize_storage_config(storage_config)
    backend = str(storage_config.get("backend", "sqlite")).strip().lower()
    transcript_mirror = (
        str(storage_config.get("transcript_mirror", "jsonl")).strip().lower()
    )
    prefer_longer = storage_config.get("prefer_longer_transcript_on_load", True)
    if isinstance(prefer_longer, str):
        prefer_longer = prefer_longer.strip().lower() not in {
            "false",
            "0",
            "no",
            "off",
        }
    else:
        prefer_longer = bool(prefer_longer)

    _create_primary_store_factory(storage_config)
    if transcript_mirror not in {"jsonl", "none", "off", "disabled"}:
        raise ValueError(
            f"Unsupported transcript mirror '{transcript_mirror}'. "
            "Use 'jsonl' or 'none'."
        )

    if primary_store_factory is None:
        primary_store_factory = _create_primary_store_factory(storage_config)

    primary_store = None
    try:
        primary_store = primary_store_factory()
    except Exception as exc:
        if on_primary_unavailable is not None:
            on_primary_unavailable(exc)

    gateway_index_store = FileGatewaySessionIndexStore(
        sessions_dir=sessions_dir,
        entry_from_dict=entry_from_dict,
        entry_to_dict=entry_to_dict,
    )
    transcript_mirror_store = (
        FileTranscriptStore(sessions_dir)
        if transcript_mirror == "jsonl"
        else None
    )
    transcript_store = CompositeTranscriptStore(
        primary_store=primary_store,
        mirror_store=transcript_mirror_store,
        prefer_longer_mirror=prefer_longer,
    )
    return GatewayPersistence(
        primary_store=primary_store,
        gateway_index_store=gateway_index_store,
        transcript_mirror_store=transcript_mirror_store,
        transcript_store=transcript_store,
    )
