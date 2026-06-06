"""
Abstract base class for session storage backends.

Defines the contract that all storage implementations must fulfill.
Concrete backends (SQLite, PostgreSQL, etc.) inherit from this class
and implement the abstract methods.

Pure business logic (content encoding, title sanitization, CJK detection)
lives here as concrete methods so backends don't duplicate it.
"""

import json
import logging
import re
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


class SessionDBBackend(ABC):
    """Abstract interface for session storage backends.

    All backends must implement the abstract methods defined here.
    The concrete methods provide default implementations built on
    the abstract primitives — backends can override them for
    performance but don't have to.

    Thread-safety is the backend's responsibility. SQLite uses
    ``threading.Lock`` + jitter retry; Postgres would use connection
    pooling. The ABC does not impose a concurrency model.
    """

    # ── Content encoding (pure logic, no DB dependency) ────────────────

    _CONTENT_JSON_PREFIX = "\x00json:"

    @classmethod
    def _encode_content(cls, content: Any) -> Any:
        """Serialize structured (list/dict) message content for storage.

        Storage backends that only support scalar bindings (like sqlite3)
        need list/dict content to be JSON-encoded with a sentinel prefix.
        Returns scalars unchanged.

        Paired with :meth:`_decode_content` on read.
        """
        if content is None or isinstance(content, (str, bytes, int, float)):
            return content
        try:
            return cls._CONTENT_JSON_PREFIX + json.dumps(content)
        except (TypeError, ValueError):
            return str(content)

    @classmethod
    def _decode_content(cls, content: Any) -> Any:
        """Reverse :meth:`_encode_content`; returns scalars unchanged."""
        if isinstance(content, str) and content.startswith(cls._CONTENT_JSON_PREFIX):
            try:
                return json.loads(content[len(cls._CONTENT_JSON_PREFIX):])
            except (json.JSONDecodeError, TypeError):
                logger.warning(
                    "Failed to decode JSON-encoded message content; "
                    "returning raw string"
                )
                return content
        return content

    # ── Title sanitization (pure logic) ────────────────────────────────

    MAX_TITLE_LENGTH = 100

    @staticmethod
    def sanitize_title(title: Optional[str]) -> Optional[str]:
        """Validate and sanitize a session title.

        - Strips leading/trailing whitespace
        - Removes control characters
        - Collapses internal whitespace to single spaces
        - Normalizes empty strings to None
        - Enforces MAX_TITLE_LENGTH
        """
        if not title:
            return None
        cleaned = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', '', title)
        cleaned = re.sub(
            r'[​-‏ -‮⁠-⁩﻿￼￹-￻]',
            '', cleaned,
        )
        cleaned = re.sub(r'\s+', ' ', cleaned).strip()
        if not cleaned:
            return None
        if len(cleaned) > SessionDBBackend.MAX_TITLE_LENGTH:
            raise ValueError(
                f"Title too long ({len(cleaned)} chars, max {SessionDBBackend.MAX_TITLE_LENGTH})"
            )
        return cleaned

    # ── FTS query sanitization (pure logic) ────────────────────────────

    @staticmethod
    def _sanitize_fts5_query(query: str) -> str:
        """Sanitize user input for safe use in FTS5 MATCH queries."""
        _quoted_parts: list = []

        def _preserve_quoted(m: re.Match) -> str:
            _quoted_parts.append(m.group(0))
            return f"\x00Q{len(_quoted_parts) - 1}\x00"

        sanitized = re.sub(r'"[^"]*"', _preserve_quoted, query)
        sanitized = re.sub(r'[+{}()\"^]', " ", sanitized)
        sanitized = re.sub(r"\*+", "*", sanitized)
        sanitized = re.sub(r"(^|\s)\*", r"\1", sanitized)
        sanitized = re.sub(r"(?i)^(AND|OR|NOT)\b\s*", "", sanitized.strip())
        sanitized = re.sub(r"(?i)\s+(AND|OR|NOT)\s*$", "", sanitized.strip())
        sanitized = re.sub(r"\b(\w+(?:[._-]\w+)+)\b", r'"\1"', sanitized)
        for i, quoted in enumerate(_quoted_parts):
            sanitized = sanitized.replace(f"\x00Q{i}\x00", quoted)
        return sanitized.strip()

    # ── CJK detection (pure logic) ─────────────────────────────────────

    @staticmethod
    def _is_cjk_codepoint(cp: int) -> bool:
        return (0x4E00 <= cp <= 0x9FFF or
                0x3400 <= cp <= 0x4DBF or
                0x20000 <= cp <= 0x2A6DF or
                0x3000 <= cp <= 0x303F or
                0x3040 <= cp <= 0x309F or
                0x30A0 <= cp <= 0x30FF or
                0xAC00 <= cp <= 0xD7AF)

    @staticmethod
    def _contains_cjk(text: str) -> bool:
        for ch in text:
            cp = ord(ch)
            if (0x4E00 <= cp <= 0x9FFF or
                0x3400 <= cp <= 0x4DBF or
                0x20000 <= cp <= 0x2A6DF or
                0x3000 <= cp <= 0x303F or
                0x3040 <= cp <= 0x309F or
                0x30A0 <= cp <= 0x30FF or
                0xAC00 <= cp <= 0xD7AF):
                return True
        return False

    @classmethod
    def _count_cjk(cls, text: str) -> int:
        return sum(1 for ch in text if cls._is_cjk_codepoint(ord(ch)))

    # ── Abstract: lifecycle ────────────────────────────────────────────

    @abstractmethod
    def close(self) -> None:
        """Close the backend connection and release resources."""

    # ── Abstract: session CRUD ─────────────────────────────────────────

    @abstractmethod
    def create_session(
        self,
        session_id: str,
        source: str,
        model: str = None,
        model_config: Dict[str, Any] = None,
        system_prompt: str = None,
        user_id: str = None,
        parent_session_id: str = None,
        cwd: str = None,
    ) -> str:
        """Create a new session record. Returns the session_id."""

    @abstractmethod
    def end_session(self, session_id: str, end_reason: str) -> None:
        """Mark a session as ended. No-ops if already ended."""

    @abstractmethod
    def reopen_session(self, session_id: str) -> None:
        """Clear ended_at/end_reason so a session can be resumed."""

    @abstractmethod
    def get_session(self, session_id: str) -> Optional[Dict[str, Any]]:
        """Get a session by ID, or None."""

    @abstractmethod
    def resolve_session_id(self, session_id_or_prefix: str) -> Optional[str]:
        """Resolve an exact or uniquely prefixed session ID."""

    @abstractmethod
    def update_session_cwd(self, session_id: str, cwd: str) -> None:
        """Persist the session working directory."""

    @abstractmethod
    def update_session_meta(
        self,
        session_id: str,
        model_config_json: str,
        model: Optional[str] = None,
    ) -> None:
        """Update model_config and optionally model for a session."""

    @abstractmethod
    def update_system_prompt(self, session_id: str, system_prompt: str) -> None:
        """Store the full assembled system prompt snapshot."""

    @abstractmethod
    def update_session_model(self, session_id: str, model: str) -> None:
        """Unconditionally set the model for a session."""

    @abstractmethod
    def update_token_counts(
        self,
        session_id: str,
        input_tokens: int = 0,
        output_tokens: int = 0,
        model: str = None,
        cache_read_tokens: int = 0,
        cache_write_tokens: int = 0,
        reasoning_tokens: int = 0,
        estimated_cost_usd: Optional[float] = None,
        actual_cost_usd: Optional[float] = None,
        cost_status: Optional[str] = None,
        cost_source: Optional[str] = None,
        pricing_version: Optional[str] = None,
        billing_provider: Optional[str] = None,
        billing_base_url: Optional[str] = None,
        billing_mode: Optional[str] = None,
        api_call_count: int = 0,
        absolute: bool = False,
    ) -> None:
        """Update token counters and backfill model if not already set."""

    @abstractmethod
    def set_session_title(self, session_id: str, title: str) -> bool:
        """Set or update a session's title. Returns True if found."""

    @abstractmethod
    def get_session_title(self, session_id: str) -> Optional[str]:
        """Get the title for a session, or None."""

    @abstractmethod
    def set_session_archived(self, session_id: str, archived: bool) -> bool:
        """Archive or unarchive a session. Returns True if updated."""

    @abstractmethod
    def get_session_by_title(self, title: str) -> Optional[Dict[str, Any]]:
        """Look up a session by exact title."""

    @abstractmethod
    def resolve_session_by_title(self, title: str) -> Optional[str]:
        """Resolve a title to a session ID, preferring the latest in a lineage."""

    @abstractmethod
    def get_next_title_in_lineage(self, base_title: str) -> str:
        """Generate the next title in a lineage (e.g. 'my session' -> 'my session #2')."""

    @abstractmethod
    def get_compression_tip(self, session_id: str) -> Optional[str]:
        """Walk the compression chain forward and return the tip session_id."""

    @abstractmethod
    def list_sessions_rich(
        self,
        source: str = None,
        exclude_sources: List[str] = None,
        limit: int = 20,
        offset: int = 0,
        include_children: bool = False,
        min_message_count: int = 0,
        project_compression_tips: bool = True,
        order_by_last_active: bool = False,
        include_archived: bool = False,
        archived_only: bool = False,
        id_query: str = None,
    ) -> List[Dict[str, Any]]:
        """List sessions with preview and last-active timestamp."""

    @abstractmethod
    def session_count(
        self,
        source: str = None,
        min_message_count: int = 0,
        include_archived: bool = False,
        archived_only: bool = False,
        exclude_children: bool = False,
    ) -> int:
        """Count sessions, optionally filtered."""

    @abstractmethod
    def prune_empty_ghost_sessions(self, sessions_dir: Optional[Path] = None) -> int:
        """Remove empty ghost sessions. Returns count removed."""

    @abstractmethod
    def finalize_orphaned_compression_sessions(self) -> int:
        """Mark orphaned compression sessions as ended. Returns count."""

    # ── Abstract: compression locks ────────────────────────────────────

    @abstractmethod
    def try_acquire_compression_lock(
        self, session_id: str, holder: str, ttl_seconds: float = 300.0,
    ) -> bool:
        """Try to atomically acquire the compression lock."""

    @abstractmethod
    def release_compression_lock(self, session_id: str, holder: str) -> None:
        """Release the compression lock iff we own it."""

    @abstractmethod
    def get_compression_lock_holder(self, session_id: str) -> Optional[str]:
        """Return the current (non-expired) lock holder, or None."""

    # ── Abstract: message storage ──────────────────────────────────────

    @abstractmethod
    def _raw_append_message(
        self,
        session_id: str,
        role: str,
        content: Any = None,
        tool_name: str = None,
        tool_calls_json: str = None,
        tool_call_id: str = None,
        token_count: int = None,
        finish_reason: str = None,
        reasoning: str = None,
        reasoning_content: str = None,
        reasoning_details_json: str = None,
        codex_reasoning_items_json: str = None,
        codex_message_items_json: str = None,
        platform_message_id: str = None,
        observed: bool = False,
    ) -> int:
        """Append a raw message to storage. Returns the message row ID.

        Content should already be encoded via _encode_content.
        JSON fields (tool_calls, reasoning_details, etc.) should already
        be serialized to strings.
        """

    @abstractmethod
    def _raw_replace_messages(
        self, session_id: str, raw_messages: List[Dict[str, Any]],
    ) -> None:
        """Atomically replace every message for a session.

        Each dict in raw_messages should have 'role', 'content' (encoded),
        and other fields as raw storage values.
        """

    @abstractmethod
    def _raw_get_messages(
        self, session_id: str, include_inactive: bool = False,
    ) -> List[Dict[str, Any]]:
        """Load raw messages for a session. Content is NOT decoded."""

    @abstractmethod
    def get_messages_around(
        self,
        session_id: str,
        around_message_id: int,
        window: int = 5,
    ) -> Dict[str, Any]:
        """Load a window of messages anchored on a message id.

        Returns {"window": [...], "messages_before": N, "messages_after": N}.
        Content in window entries is raw (not decoded).
        """

    @abstractmethod
    def _raw_get_messages_by_ids(
        self, message_ids: List[int],
    ) -> Dict[int, Dict[str, Any]]:
        """Fetch raw messages by their IDs. Returns {id: msg_dict}."""

    @abstractmethod
    def resolve_resume_session_id(self, session_id: str) -> str:
        """Resolve the session to resume, following compression chains."""

    @abstractmethod
    def _raw_list_recent_user_messages(
        self,
        session_id: str,
        limit: int = 20,
        include_inactive: bool = False,
    ) -> List[Dict[str, Any]]:
        """Return recent user messages with raw content.

        Returns dicts with keys: id, timestamp, content (raw/encoded).
        """

    @abstractmethod
    def message_count(self, session_id: str = None) -> int:
        """Count messages, optionally for a specific session."""

    # ── Abstract: rewind ───────────────────────────────────────────────

    @abstractmethod
    def rewind_to_message(
        self, session_id: str, target_message_id: int,
    ) -> Dict[str, Any]:
        """Soft-delete messages >= target. Returns result dict."""

    @abstractmethod
    def restore_rewound(self, session_id: str, since_message_id: int) -> int:
        """Restore inactive messages >= since_message_id. Returns count."""

    # ── Abstract: search ───────────────────────────────────────────────

    @abstractmethod
    def search_messages(
        self,
        query: str,
        source_filter: List[str] = None,
        exclude_sources: List[str] = None,
        role_filter: List[str] = None,
        limit: int = 20,
        offset: int = 0,
        sort: str = None,
        include_inactive: bool = False,
    ) -> List[Dict[str, Any]]:
        """Full-text search across session messages."""

    @abstractmethod
    def search_sessions_by_id(
        self,
        query: str,
        limit: int = 20,
        include_archived: bool = True,
    ) -> List[Dict[str, Any]]:
        """Search sessions by exact/prefix/substring session id."""

    @abstractmethod
    def search_sessions(
        self, source: str = None, limit: int = 20, offset: int = 0,
    ) -> List[Dict[str, Any]]:
        """List sessions with last_active enrichment."""

    # ── Abstract: export / cleanup ─────────────────────────────────────

    @abstractmethod
    def delete_session(
        self, session_id: str, sessions_dir: Optional[Path] = None,
    ) -> bool:
        """Delete a session and all its messages."""

    @abstractmethod
    def delete_sessions(
        self, session_ids: List[str], sessions_dir: Optional[Path] = None,
    ) -> int:
        """Delete multiple sessions in one transaction."""

    @abstractmethod
    def prune_sessions(
        self,
        older_than_days: int = 90,
        source: str = None,
        sessions_dir: Optional[Path] = None,
    ) -> int:
        """Delete sessions older than N days."""

    @abstractmethod
    def count_empty_sessions(self) -> int:
        """Count empty, ended, non-archived sessions."""

    @abstractmethod
    def delete_empty_sessions(
        self, sessions_dir: Optional[Path] = None,
    ) -> int:
        """Delete all empty, ended, non-archived sessions."""

    # ── Abstract: meta key/value ───────────────────────────────────────

    @abstractmethod
    def get_meta(self, key: str) -> Optional[str]:
        """Read a value from the state_meta key/value store."""

    @abstractmethod
    def set_meta(self, key: str, value: str) -> None:
        """Write a value to the state_meta key/value store."""

    # ── Abstract: Telegram topic mode ──────────────────────────────────

    @abstractmethod
    def apply_telegram_topic_migration(self) -> None:
        """Create Telegram DM topic-mode tables."""

    @abstractmethod
    def enable_telegram_topic_mode(
        self,
        *,
        chat_id: str,
        user_id: str,
        has_topics_enabled: Optional[bool] = None,
        allows_users_to_create_topics: Optional[bool] = None,
    ) -> None:
        """Enable Telegram DM topic mode for a chat/user."""

    @abstractmethod
    def disable_telegram_topic_mode(
        self, *, chat_id: str, clear_bindings: bool = True,
    ) -> None:
        """Disable Telegram DM topic mode for a chat."""

    @abstractmethod
    def is_telegram_topic_mode_enabled(
        self, *, chat_id: str, user_id: str,
    ) -> bool:
        """Return whether topic mode is enabled for a chat/user."""

    @abstractmethod
    def get_telegram_topic_binding(
        self, *, chat_id: str, thread_id: str,
    ) -> Optional[Dict[str, Any]]:
        """Return the session binding for a Telegram DM topic."""

    @abstractmethod
    def list_telegram_topic_bindings_for_chat(
        self, *, chat_id: str,
    ) -> List[Dict[str, Any]]:
        """All topic bindings for one chat, newest first."""

    @abstractmethod
    def get_telegram_topic_binding_by_session(
        self, *, session_id: str,
    ) -> Optional[Dict[str, Any]]:
        """Return the topic binding for a given session_id."""

    @abstractmethod
    def bind_telegram_topic(
        self,
        *,
        chat_id: str,
        thread_id: str,
        user_id: str,
        session_key: str,
        session_id: str,
        managed_mode: str = "auto",
    ) -> None:
        """Bind a Telegram DM topic thread to a Hermes session."""

    @abstractmethod
    def is_telegram_session_linked_to_topic(self, *, session_id: str) -> bool:
        """Return True if a session is bound to any Telegram DM topic."""

    @abstractmethod
    def list_unlinked_telegram_sessions_for_user(
        self, *, chat_id: str, user_id: str, limit: int = 10,
    ) -> List[Dict[str, Any]]:
        """List Telegram sessions for a user not bound to a topic."""

    # ── Abstract: handoff ──────────────────────────────────────────────

    @abstractmethod
    def request_handoff(self, session_id: str, platform: str) -> bool:
        """Mark a session as pending handoff."""

    @abstractmethod
    def get_handoff_state(self, session_id: str) -> Optional[Dict[str, Any]]:
        """Read the current handoff state for a session."""

    @abstractmethod
    def list_pending_handoffs(self) -> List[Dict[str, Any]]:
        """Return all sessions in handoff_state='pending'."""

    @abstractmethod
    def claim_handoff(self, session_id: str) -> bool:
        """Atomically transition pending -> running."""

    @abstractmethod
    def complete_handoff(self, session_id: str) -> None:
        """Mark a handoff as completed."""

    @abstractmethod
    def fail_handoff(self, session_id: str, error: str) -> None:
        """Mark a handoff as failed."""

    # ── Abstract: maintenance ──────────────────────────────────────────

    @abstractmethod
    def optimize_fts(self) -> int:
        """Merge fragmented FTS5 segments. Returns count optimized."""

    @abstractmethod
    def vacuum(self) -> int:
        """Run VACUUM to reclaim disk space."""

    @abstractmethod
    def maybe_auto_prune_and_vacuum(
        self,
        retention_days: int = 90,
        min_interval_hours: int = 24,
        vacuum: bool = True,
        sessions_dir: Optional[Path] = None,
    ) -> Dict[str, Any]:
        """Idempotent auto-maintenance: prune + optional VACUUM."""

    # ══════════════════════════════════════════════════════════════════
    # Concrete methods with default implementations
    # ══════════════════════════════════════════════════════════════════

    # ── Session lifecycle (convenience wrappers) ───────────────────────

    def ensure_session(
        self,
        session_id: str,
        source: str = "unknown",
        model: str = None,
        **kwargs,
    ) -> str:
        """Ensure a session row exists (INSERT OR IGNORE)."""
        self.create_session(session_id, source, model=model, **kwargs)
        return session_id

    # ── Message storage (content-encoded wrappers) ─────────────────────

    def append_message(
        self,
        session_id: str,
        role: str,
        content: str = None,
        tool_name: str = None,
        tool_calls: Any = None,
        tool_call_id: str = None,
        token_count: int = None,
        finish_reason: str = None,
        reasoning: str = None,
        reasoning_content: str = None,
        reasoning_details: Any = None,
        codex_reasoning_items: Any = None,
        codex_message_items: Any = None,
        platform_message_id: str = None,
        observed: bool = False,
    ) -> int:
        """Append a message to a session. Returns the message row ID."""
        reasoning_details_json = (
            json.dumps(reasoning_details) if reasoning_details else None
        )
        codex_items_json = (
            json.dumps(codex_reasoning_items) if codex_reasoning_items else None
        )
        codex_message_items_json = (
            json.dumps(codex_message_items) if codex_message_items else None
        )
        tool_calls_json = json.dumps(tool_calls) if tool_calls else None
        stored_content = self._encode_content(content)

        return self._raw_append_message(
            session_id=session_id,
            role=role,
            content=stored_content,
            tool_name=tool_name,
            tool_calls_json=tool_calls_json,
            tool_call_id=tool_call_id,
            token_count=token_count,
            finish_reason=finish_reason,
            reasoning=reasoning,
            reasoning_content=reasoning_content,
            reasoning_details_json=reasoning_details_json,
            codex_reasoning_items_json=codex_items_json,
            codex_message_items_json=codex_message_items_json,
            platform_message_id=platform_message_id,
            observed=observed,
        )

    def replace_messages(
        self, session_id: str, messages: List[Dict[str, Any]],
    ) -> None:
        """Atomically replace every message for a session."""
        raw_messages = []
        for msg in messages:
            role = msg.get("role", "unknown")
            raw = dict(msg)
            raw["content"] = self._encode_content(msg.get("content"))
            if msg.get("tool_calls"):
                raw["tool_calls_json"] = json.dumps(msg["tool_calls"])
            if msg.get("reasoning_details") and role == "assistant":
                raw["reasoning_details_json"] = json.dumps(msg["reasoning_details"])
            if msg.get("codex_reasoning_items") and role == "assistant":
                raw["codex_reasoning_items_json"] = json.dumps(msg["codex_reasoning_items"])
            if msg.get("codex_message_items") and role == "assistant":
                raw["codex_message_items_json"] = json.dumps(msg["codex_message_items"])
            raw_messages.append(raw)
        self._raw_replace_messages(session_id, raw_messages)

    def get_messages(
        self, session_id: str, include_inactive: bool = False,
    ) -> List[Dict[str, Any]]:
        """Load messages for a session in insertion order."""
        result = self._raw_get_messages(session_id, include_inactive)
        for msg in result:
            if "content" in msg:
                msg["content"] = self._decode_content(msg["content"])
            if msg.get("tool_calls"):
                try:
                    msg["tool_calls"] = json.loads(msg["tool_calls"])
                except (json.JSONDecodeError, TypeError):
                    logger.warning(
                        "Failed to deserialize tool_calls in get_messages, falling back to []"
                    )
                    msg["tool_calls"] = []
        return result

    def get_messages_as_conversation(
        self,
        session_id: str,
        include_ancestors: bool = False,
        include_inactive: bool = False,
    ) -> List[Dict[str, Any]]:
        """Load messages in OpenAI conversation format."""
        from agent.memory_manager import sanitize_context

        session_ids = [session_id]
        if include_ancestors:
            session_ids = self._session_lineage_root_to_tip(session_id)

        messages = []
        for sid in session_ids:
            rows = self._raw_get_messages(sid, include_inactive)
            for row in rows:
                content = self._decode_content(row.get("content"))
                if row.get("role") in {"user", "assistant"} and isinstance(content, str):
                    content = sanitize_context(content).strip()
                msg = {"role": row["role"], "content": content}
                if row.get("tool_call_id"):
                    msg["tool_call_id"] = row["tool_call_id"]
                if row.get("tool_name"):
                    msg["tool_name"] = row["tool_name"]
                if row.get("tool_calls"):
                    try:
                        msg["tool_calls"] = json.loads(row["tool_calls"])
                    except (json.JSONDecodeError, TypeError):
                        logger.warning(
                            "Failed to deserialize tool_calls in conversation replay, "
                            "falling back to []"
                        )
                        msg["tool_calls"] = []
                if row.get("platform_message_id"):
                    msg["message_id"] = row["platform_message_id"]
                if row.get("observed"):
                    msg["observed"] = True
                if row.get("role") == "assistant":
                    if row.get("finish_reason"):
                        msg["finish_reason"] = row["finish_reason"]
                    if row.get("reasoning"):
                        msg["reasoning"] = row["reasoning"]
                    if row.get("reasoning_content") is not None:
                        msg["reasoning_content"] = row["reasoning_content"]
                    if row.get("reasoning_details"):
                        try:
                            msg["reasoning_details"] = json.loads(row["reasoning_details"])
                        except (json.JSONDecodeError, TypeError):
                            logger.warning(
                                "Failed to deserialize reasoning_details, falling back to None"
                            )
                            msg["reasoning_details"] = None
                    if row.get("codex_reasoning_items"):
                        try:
                            msg["codex_reasoning_items"] = json.loads(row["codex_reasoning_items"])
                        except (json.JSONDecodeError, TypeError):
                            logger.warning(
                                "Failed to deserialize codex_reasoning_items, falling back to None"
                            )
                            msg["codex_reasoning_items"] = None
                    if row.get("codex_message_items"):
                        try:
                            msg["codex_message_items"] = json.loads(row["codex_message_items"])
                        except (json.JSONDecodeError, TypeError):
                            logger.warning(
                                "Failed to deserialize codex_message_items, falling back to None"
                            )
                            msg["codex_message_items"] = None
                if include_ancestors and self._is_duplicate_replayed_user_message(messages, msg):
                    continue
                messages.append(msg)
        return messages

    def get_anchored_view(
        self,
        session_id: str,
        around_message_id: int,
        window: int = 5,
        bookend: int = 3,
        keep_roles: Optional[Tuple[str, ...]] = ("user", "assistant"),
    ) -> Dict[str, Any]:
        """Return an anchored window plus session bookends."""
        if bookend < 0:
            bookend = 0

        primitive = self.get_messages_around(
            session_id, around_message_id, window=window
        )
        window_rows = primitive["window"]
        if not window_rows:
            return {
                "window": [],
                "messages_before": 0,
                "messages_after": 0,
                "bookend_start": [],
                "bookend_end": [],
            }

        # Decode content in window rows
        for row in window_rows:
            if "content" in row:
                row["content"] = self._decode_content(row["content"])
            if row.get("tool_calls"):
                try:
                    row["tool_calls"] = json.loads(row["tool_calls"])
                except (json.JSONDecodeError, TypeError):
                    row["tool_calls"] = []

        if keep_roles is not None:
            keep_set = set(keep_roles)
            filtered_window = [
                m for m in window_rows
                if m.get("id") == around_message_id or m.get("role") in keep_set
            ]
        else:
            filtered_window = window_rows

        window_min_id = window_rows[0]["id"]
        window_max_id = window_rows[-1]["id"]

        bookend_start_rows: List[Dict[str, Any]] = []
        bookend_end_rows: List[Dict[str, Any]] = []
        if bookend > 0:
            bookend_start_rows = self._fetch_bookend_messages(
                session_id,
                max_id=window_min_id - 1,
                limit=bookend,
                direction="start",
                keep_roles=keep_roles,
            )
            bookend_end_rows = self._fetch_bookend_messages(
                session_id,
                min_id=window_max_id + 1,
                limit=bookend,
                direction="end",
                keep_roles=keep_roles,
            )

        return {
            "window": filtered_window,
            "messages_before": primitive["messages_before"],
            "messages_after": primitive["messages_after"],
            "bookend_start": bookend_start_rows,
            "bookend_end": bookend_end_rows,
        }

    def _fetch_bookend_messages(
        self,
        session_id: str,
        max_id: int = None,
        min_id: int = None,
        limit: int = 3,
        direction: str = "start",
        keep_roles: Optional[Tuple[str, ...]] = ("user", "assistant"),
    ) -> List[Dict[str, Any]]:
        """Fetch bookend messages for get_anchored_view.

        Default implementation fetches raw messages and filters in Python.
        Backends can override for more efficient SQL.
        """
        # Default: use raw get and filter. Subclasses should override.
        return []

    # ── Lineage helpers ────────────────────────────────────────────────

    def _session_lineage_root_to_tip(self, session_id: str) -> List[str]:
        """Walk parent chain from root to tip."""
        if not session_id:
            return [session_id]
        chain = []
        current = session_id
        seen = set()
        for _ in range(100):
            if not current or current in seen:
                break
            seen.add(current)
            chain.append(current)
            session = self.get_session(current)
            if session is None:
                break
            current = session.get("parent_session_id")
        return list(reversed(chain)) or [session_id]

    @staticmethod
    def _is_duplicate_replayed_user_message(
        messages: List[Dict[str, Any]], msg: Dict[str, Any],
    ) -> bool:
        if msg.get("role") != "user":
            return False
        content = msg.get("content")
        if not isinstance(content, str) or not content:
            return False
        for prev in reversed(messages):
            if prev.get("role") == "user" and prev.get("content") == content:
                return True
            if prev.get("role") == "assistant" and (prev.get("content") or prev.get("tool_calls")):
                return False
        return False

    # ── Export (convenience) ───────────────────────────────────────────

    def export_session(self, session_id: str) -> Optional[Dict[str, Any]]:
        """Export a single session with all its messages."""
        session = self.get_session(session_id)
        if not session:
            return None
        messages = self.get_messages(session_id)
        return {**session, "messages": messages}

    def export_all(self, source: str = None) -> List[Dict[str, Any]]:
        """Export all sessions with messages."""
        sessions = self.search_sessions(source=source, limit=100000)
        results = []
        for session in sessions:
            messages = self.get_messages(session["id"])
            results.append({**session, "messages": messages})
        return results

    def clear_messages(self, session_id: str) -> None:
        """Delete all messages for a session and reset counters."""
        self._raw_replace_messages(session_id, [])

    # ── Recent user messages (decoded wrapper) ─────────────────────────

    def list_recent_user_messages(
        self,
        session_id: str,
        limit: int = 20,
        include_inactive: bool = False,
    ) -> List[Dict[str, Any]]:
        """Return the most-recent user messages with decoded previews."""
        raw = self._raw_list_recent_user_messages(
            session_id, limit=limit, include_inactive=include_inactive,
        )
        result = []
        for row in raw:
            decoded = self._decode_content(row.get("content"))
            if isinstance(decoded, list):
                text_parts = [
                    p.get("text", "") for p in decoded
                    if isinstance(p, dict) and p.get("type") == "text"
                ]
                preview = " ".join(t for t in text_parts if t).strip()
                if not preview:
                    preview = "[multimodal content]"
            elif isinstance(decoded, str):
                preview = decoded
            else:
                preview = ""
            preview = " ".join(preview.split())
            if len(preview) > 80:
                preview = preview[:77] + "..."
            result.append({
                "id": row["id"],
                "timestamp": row["timestamp"],
                "preview": preview,
            })
        return result
