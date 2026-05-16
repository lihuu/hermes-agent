"""JSONL-backed legacy transcript mirror persistence."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Dict, List

logger = logging.getLogger(__name__)


class FileTranscriptStore:
    """Persist legacy gateway transcripts as one JSON object per line."""

    def __init__(self, sessions_dir: Path):
        self.sessions_dir = Path(sessions_dir)

    def get_transcript_path(self, session_id: str) -> Path:
        return self.sessions_dir / f"{session_id}.jsonl"

    def append_to_transcript(self, session_id: str, message: Dict[str, Any]) -> None:
        transcript_path = self.get_transcript_path(session_id)
        transcript_path.parent.mkdir(parents=True, exist_ok=True)
        with transcript_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(message, ensure_ascii=False) + "\n")

    def rewrite_transcript(self, session_id: str, messages: List[Dict[str, Any]]) -> None:
        transcript_path = self.get_transcript_path(session_id)
        transcript_path.parent.mkdir(parents=True, exist_ok=True)
        with transcript_path.open("w", encoding="utf-8") as handle:
            for message in messages:
                handle.write(json.dumps(message, ensure_ascii=False) + "\n")

    def load_transcript(self, session_id: str) -> List[Dict[str, Any]]:
        transcript_path = self.get_transcript_path(session_id)
        if not transcript_path.exists():
            return []

        messages: List[Dict[str, Any]] = []
        with transcript_path.open("r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    messages.append(json.loads(line))
                except json.JSONDecodeError:
                    logger.warning(
                        "Skipping corrupt line in transcript %s: %s",
                        session_id,
                        line[:120],
                    )
        return messages
