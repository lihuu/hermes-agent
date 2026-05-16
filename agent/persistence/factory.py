"""Factories for composing Hermes persistence stores."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional

from .composite_transcript_store import CompositeTranscriptStore
from .file_gateway_index_store import FileGatewaySessionIndexStore
from .file_transcript_store import FileTranscriptStore
from .sqlite_session_store import SQLiteSessionStore


@dataclass
class GatewayPersistence:
    primary_store: Any
    gateway_index_store: FileGatewaySessionIndexStore
    transcript_mirror_store: FileTranscriptStore
    transcript_store: CompositeTranscriptStore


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
    storage_config = storage_config or {}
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

    if backend != "sqlite":
        raise ValueError(
            f"Unsupported session storage backend '{backend}'. "
            "Only 'sqlite' is available in this phase."
        )
    if transcript_mirror not in {"jsonl", "none", "off", "disabled"}:
        raise ValueError(
            f"Unsupported transcript mirror '{transcript_mirror}'. "
            "Use 'jsonl' or 'none'."
        )

    if primary_store_factory is None:
        primary_store_factory = SQLiteSessionStore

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
