"""Composite transcript persistence over a primary store and JSONL mirror."""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


class CompositeTranscriptStore:
    """Coordinate primary message persistence with a legacy transcript mirror."""

    def __init__(
        self,
        primary_store: Any = None,
        mirror_store: Any = None,
        *,
        prefer_longer_mirror: bool = True,
    ):
        self.primary_store = primary_store
        self.mirror_store = mirror_store
        self.prefer_longer_mirror = prefer_longer_mirror

    def append_message(
        self,
        session_id: str,
        message: Dict[str, Any],
        *,
        skip_primary: bool = False,
    ) -> None:
        if self.primary_store is not None and not skip_primary:
            try:
                kwargs = {}
                for key in ("tool_name", "tool_calls", "tool_call_id"):
                    if message.get(key) is not None:
                        kwargs[key] = message.get(key)
                if message.get("role") == "assistant":
                    for key in (
                        "reasoning",
                        "reasoning_content",
                        "reasoning_details",
                        "codex_reasoning_items",
                        "codex_message_items",
                    ):
                        if message.get(key) is not None:
                            kwargs[key] = message.get(key)
                self.primary_store.append_message(
                    session_id=session_id,
                    role=message.get("role", "unknown"),
                    content=message.get("content"),
                    **kwargs,
                )
            except Exception as exc:
                logger.debug("Primary transcript append failed: %s", exc)

        if self.mirror_store is not None:
            self.mirror_store.append_to_transcript(session_id, message)

    def replace_messages(self, session_id: str, messages: List[Dict[str, Any]]) -> None:
        if self.primary_store is not None:
            try:
                self.primary_store.replace_messages(session_id, messages)
            except Exception as exc:
                logger.debug("Primary transcript rewrite failed: %s", exc)

        if self.mirror_store is not None:
            self.mirror_store.rewrite_transcript(session_id, messages)

    def load_messages(self, session_id: str) -> List[Dict[str, Any]]:
        primary_messages = self._load_primary(session_id)
        mirror_messages = self._load_mirror(session_id)

        if self.prefer_longer_mirror and len(mirror_messages) > len(primary_messages):
            if primary_messages:
                logger.debug(
                    "Session %s: mirror transcript has %d messages vs primary %d; using mirror",
                    session_id,
                    len(mirror_messages),
                    len(primary_messages),
                )
            return mirror_messages

        return primary_messages

    def _load_primary(self, session_id: str) -> List[Dict[str, Any]]:
        if self.primary_store is None:
            return []
        try:
            return self.primary_store.get_messages_as_conversation(session_id)
        except Exception as exc:
            logger.debug("Could not load messages from primary transcript store: %s", exc)
            return []

    def _load_mirror(self, session_id: str) -> List[Dict[str, Any]]:
        if self.mirror_store is None:
            return []
        return self.mirror_store.load_transcript(session_id)

    def get_mirror_path(self, session_id: str) -> Optional[Any]:
        if self.mirror_store is None:
            return None
        return self.mirror_store.get_transcript_path(session_id)
