"""File-backed gateway session index persistence."""

from __future__ import annotations

import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, Mapping

from utils import atomic_replace

logger = logging.getLogger(__name__)


class FileGatewaySessionIndexStore:
    """Persist gateway session-key mappings to ``sessions.json``."""

    def __init__(
        self,
        sessions_dir: Path,
        *,
        entry_from_dict: Callable[[Dict[str, Any]], Any],
        entry_to_dict: Callable[[Any], Dict[str, Any]],
    ):
        self.sessions_dir = Path(sessions_dir)
        self.entry_from_dict = entry_from_dict
        self.entry_to_dict = entry_to_dict

    @property
    def sessions_file(self) -> Path:
        return self.sessions_dir / "sessions.json"

    def load_entries(self) -> Dict[str, Any]:
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        if not self.sessions_file.exists():
            return {}

        try:
            with self.sessions_file.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
        except Exception as exc:
            print(f"[gateway] Warning: Failed to load sessions: {exc}")
            return {}

        entries: Dict[str, Any] = {}
        for key, entry_data in data.items():
            try:
                entries[key] = self.entry_from_dict(entry_data)
            except (ValueError, KeyError):
                continue
        return entries

    def save_entries(self, entries: Mapping[str, Any]) -> None:
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        data = {key: self.entry_to_dict(entry) for key, entry in entries.items()}
        fd, tmp_path = tempfile.mkstemp(
            dir=str(self.sessions_dir),
            suffix=".tmp",
            prefix=".sessions_",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            atomic_replace(tmp_path, self.sessions_file)
        except BaseException:
            try:
                os.unlink(tmp_path)
            except OSError as exc:
                logger.debug("Could not remove temp file %s: %s", tmp_path, exc)
            raise
