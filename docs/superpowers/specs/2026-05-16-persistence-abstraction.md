# Persistence Abstraction Migration Spec

**Date:** 2026-05-16

**Goal:** Introduce a unified persistence abstraction for Hermes session state, message history, gateway session mappings, and legacy transcript writes before replacing SQLite with Postgres.

**Non-goal:** This phase does not replace SQLite with Postgres. It creates the seam, preserves existing behavior, and adds tests strong enough to make the later backend swap low risk.

## Background

Hermes currently persists conversation/session data through two parallel paths:

1. SQLite-backed `SessionDB` in `hermes_state.py`, stored by default at `~/.hermes/state.db`.
2. File-backed JSON/JSONL writes, especially:
   - `gateway/session.py` writes `sessions.json` for `session_key -> session_id` mappings.
   - `gateway/session.py` writes `<session_id>.jsonl` transcripts as a legacy/fallback transcript store.
   - `run_agent.py` writes `logs/session_<session_id>.json` raw session logs.
   - `tui_gateway/server.py` writes exported conversations and spawn-tree snapshots.

The SQLite path is the primary source for session metadata, message history, resume, search, token/cost accounting, handoff state, Telegram topic bindings, and maintenance. The JSON/JSONL path still affects runtime behavior because gateway transcript loading chooses the longer source between SQLite and legacy JSONL to avoid truncating pre-migration sessions.

This means a direct SQLite-to-Postgres replacement is too risky. The first migration must normalize all session/transcript persistence behind interfaces and lock down behavior with tests.

## Current Ownership Map

### `hermes_state.py`

Current class: `SessionDB`

Responsibilities currently mixed in one class:

- SQLite connection lifecycle and WAL handling.
- Schema creation and migrations.
- Session lifecycle: create, reopen, end, delete, prune.
- Message writes: append, replace, clear.
- Message reads: raw rows and OpenAI conversation format.
- Session listing and rich previews.
- Full-text search using SQLite FTS5 and trigram FTS5.
- Metadata key/value store.
- Telegram topic mode persistence.
- Session handoff state.
- Auto-maintenance and vacuum.

### `gateway/session.py`

Current class: `SessionStore`

Responsibilities:

- In-memory and JSON-backed mapping from gateway `SessionSource` to active `SessionEntry`.
- `sessions.json` read/write.
- Reset, switch, suspend, resume-pending, prune logic for gateway sessions.
- Transcript append/rewrite/load.
- Dual-write transcript behavior:
  - Writes SQLite unless `skip_db=True`.
  - Always attempts JSONL legacy transcript write.
  - Loads SQLite and JSONL, then returns whichever has more messages.

### `run_agent.py`

Current persistence methods:

- `_persist_session()`: saves JSON session log and flushes new messages to `SessionDB`.
- `_save_session_log()`: writes raw debug session JSON.
- `_flush_messages_to_session_db()`: appends unflushed messages to `SessionDB`.

### Other Consumers

Known direct `SessionDB()` consumers include:

- `cli.py`
- `run_agent.py`
- `gateway/session.py`
- `gateway/run.py`
- `gateway/platforms/api_server.py`
- `tui_gateway/server.py`
- `hermes_cli/web_server.py`
- `hermes_cli/main.py`
- `acp_adapter/session.py`
- `mcp_serve.py`
- `tools/session_search_tool.py`
- plugins/tests that import `SessionDB`

Compatibility is important: the public import `from hermes_state import SessionDB` should continue to work during the migration.

## Target Architecture

Introduce a persistence package with explicit interfaces and backend implementations:

```text
agent/persistence/
├── __init__.py
├── interfaces.py
├── factory.py
├── sqlite_session_store.py
├── file_transcript_store.py
├── composite_store.py
└── errors.py
```

Future Postgres phase will add:

```text
agent/persistence/
├── postgres_session_store.py
├── postgres_schema.py
└── postgres_migrations.py
```

### Core Interfaces

Use Python protocols or ABCs in `agent/persistence/interfaces.py`.

#### `SessionMetadataStore`

Owns durable session rows and queryable metadata.

Required methods for phase 1:

```python
class SessionMetadataStore(Protocol):
    def create_session(self, session_id: str, source: str, **kwargs) -> str: ...
    def ensure_session(self, session_id: str, source: str = "unknown", model: str | None = None, **kwargs) -> str: ...
    def end_session(self, session_id: str, end_reason: str) -> None: ...
    def reopen_session(self, session_id: str) -> None: ...
    def get_session(self, session_id: str) -> dict[str, Any] | None: ...
    def update_system_prompt(self, session_id: str, system_prompt: str) -> None: ...
    def update_token_counts(self, session_id: str, **kwargs) -> None: ...
    def list_sessions_rich(self, **kwargs) -> list[dict[str, Any]]: ...
    def search_sessions(self, **kwargs) -> list[dict[str, Any]]: ...
    def session_count(self, source: str | None = None) -> int: ...
    def get_meta(self, key: str) -> str | None: ...
    def set_meta(self, key: str, value: str) -> None: ...
    def close(self) -> None: ...
```

#### `MessageHistoryStore`

Owns durable message transcript operations.

Required methods for phase 1:

```python
class MessageHistoryStore(Protocol):
    def append_message(self, session_id: str, role: str, content: Any = None, **kwargs) -> int | None: ...
    def replace_messages(self, session_id: str, messages: list[dict[str, Any]]) -> None: ...
    def get_messages(self, session_id: str) -> list[dict[str, Any]]: ...
    def get_messages_as_conversation(self, session_id: str, include_ancestors: bool = False) -> list[dict[str, Any]]: ...
    def clear_messages(self, session_id: str) -> None: ...
    def message_count(self, session_id: str | None = None) -> int: ...
    def search_messages(self, query: str, **kwargs) -> list[dict[str, Any]]: ...
```

#### `GatewaySessionIndexStore`

Owns gateway active-session mappings currently stored in `sessions.json`.

```python
class GatewaySessionIndexStore(Protocol):
    def load_entries(self) -> dict[str, SessionEntry]: ...
    def save_entries(self, entries: Mapping[str, SessionEntry]) -> None: ...
```

Phase 1 can keep the implementation file-backed. The value is that `gateway/session.py` stops knowing the file format.

#### `TranscriptMirrorStore`

Owns legacy JSONL transcript compatibility.

```python
class TranscriptMirrorStore(Protocol):
    def append_to_transcript(self, session_id: str, message: dict[str, Any]) -> None: ...
    def rewrite_transcript(self, session_id: str, messages: list[dict[str, Any]]) -> None: ...
    def load_transcript(self, session_id: str) -> list[dict[str, Any]]: ...
    def get_transcript_path(self, session_id: str) -> Path: ...
```

Phase 1 keeps JSONL as a mirror/fallback. Phase 2 can disable it by configuration after migration tooling exists.

#### `UnifiedPersistence`

High-level composition used by gateway and agent code where both DB and file stores are needed.

```python
class UnifiedPersistence:
    session_store: SessionMetadataStore
    message_store: MessageHistoryStore
    gateway_index_store: GatewaySessionIndexStore
    transcript_mirror_store: TranscriptMirrorStore | None
```

The composite layer owns dual-write semantics and fallback policy, not `gateway/session.py`.

## Compatibility Strategy

### Keep `SessionDB` as a compatibility facade

`hermes_state.SessionDB` must continue to exist. In phase 1 it can subclass or return `SQLiteSessionStore`.

Recommended shape:

```python
class SessionDB(SQLiteSessionStore):
    """Backward-compatible alias for the default session persistence backend."""
```

This avoids a large import migration in the first PR.

### Move implementation without changing behavior

Move SQLite-specific implementation to `agent/persistence/sqlite_session_store.py`.

Keep in `hermes_state.py`:

- `DEFAULT_DB_PATH`
- `SCHEMA_VERSION`
- `format_session_db_unavailable`
- `get_last_init_error`
- `apply_wal_with_fallback`
- `SessionDB` compatibility alias/facade

If moving all code at once is too noisy, phase 1A may introduce interfaces and adapters while leaving implementation in `hermes_state.py`; phase 1B moves the implementation.

### Centralize transcript dual-write

Move this policy out of `gateway/session.py`:

- Append to primary message store unless `skip_db=True`.
- Append to JSONL mirror best-effort.
- Rewrite primary store atomically first.
- Rewrite JSONL mirror second.
- Load both primary and JSONL; return the longer transcript.

This should become a method on a composite store, for example:

```python
class CompositeTranscriptStore:
    def append_message(self, session_id: str, message: dict[str, Any], skip_primary: bool = False) -> None: ...
    def replace_messages(self, session_id: str, messages: list[dict[str, Any]]) -> None: ...
    def load_messages(self, session_id: str) -> list[dict[str, Any]]: ...
```

## Configuration

Add storage configuration under `sessions` without changing defaults:

```yaml
sessions:
  storage:
    backend: sqlite
    transcript_mirror: jsonl
    prefer_longer_transcript_on_load: true
```

Phase 2 will extend this:

```yaml
sessions:
  storage:
    backend: postgres
    postgres:
      dsn_env: HERMES_SESSION_DATABASE_URL
      min_pool_size: 1
      max_pool_size: 10
```

Secret DSNs must live in `.env`, not `config.yaml`.

## Phase 1 Scope

Phase 1 should deliver these outcomes:

1. A stable persistence interface package exists.
2. SQLite remains the default backend.
3. Gateway JSON `sessions.json` and JSONL transcript logic sit behind interfaces.
4. `gateway/session.py` no longer directly owns JSON file parsing/writing for session index or transcript mirror.
5. `run_agent.py` writes through a message/session abstraction instead of directly naming SQLite in method boundaries.
6. All existing session/resume/search behavior remains unchanged.
7. Tests cover both primary SQLite persistence and JSON mirror fallback behavior.

## Phase 1 Out Of Scope

- Postgres implementation.
- Data migration from SQLite to Postgres.
- Removing JSONL transcript files.
- Changing session ID formats.
- Changing search behavior.
- Changing backup/export semantics.
- Reworking non-session JSON files such as auth tokens, config files, pairing files, or debug request dumps.
- Replacing trajectory training sample JSONL output; that is a separate artifact pipeline, not session persistence.

## Required Tests

### Interface Contract Tests

Create backend-agnostic contract tests for the session/message store. Initially run them against SQLite.

Suggested file:

```text
tests/persistence/test_session_store_contract.py
```

Coverage:

- `create_session` creates retrievable metadata.
- `ensure_session` is idempotent.
- `end_session` is first-writer-wins when already ended.
- `reopen_session` clears ended state.
- `append_message` stores role/content/tool fields and increments counts.
- `replace_messages` atomically replaces all messages and recalculates counts.
- `get_messages_as_conversation` returns provider-ready message objects.
- multimodal content is encoded/decoded consistently.
- assistant reasoning fields round-trip.
- token/cost counters support incremental and absolute modes.
- `list_sessions_rich` preserves preview and ordering behavior.
- `search_messages` returns snippets/context and respects source/role/exclude filters.

### Gateway Index Store Tests

Suggested file:

```text
tests/persistence/test_gateway_session_index_store.py
```

Coverage:

- Empty directory loads as empty mapping.
- Save then load preserves `SessionEntry` fields.
- Corrupt/unknown platform entries are skipped the same way current code skips them.
- Atomic write leaves no partial `sessions.json` on failure.

### Transcript Mirror Tests

Suggested file:

```text
tests/persistence/test_transcript_mirror_store.py
```

Coverage:

- Append writes one valid JSON object per line.
- Rewrite replaces the file.
- Load skips corrupt lines and keeps valid lines.
- Missing transcript file returns an empty list.

### Composite Transcript Tests

Suggested file:

```text
tests/persistence/test_composite_transcript_store.py
```

Coverage:

- Append writes primary and mirror.
- `skip_primary=True` writes only mirror.
- If primary append fails, mirror append is still attempted only if preserving current behavior requires it.
- Load returns primary when primary length is greater or equal.
- Load returns mirror when mirror has more messages.
- Rewrite calls primary replace first, then mirror rewrite.

### Gateway Integration Tests

Existing tests around `gateway/session.py` should still pass. Add targeted tests if gaps exist:

- `get_or_create_session` persists the gateway index through the new index store.
- `reset_session` ends the old primary session and creates a new one.
- `switch_session` reopens target session.
- `append_to_transcript`, `rewrite_transcript`, and `load_transcript` delegate to composite persistence rather than direct file/SQLite operations.

### Agent Persistence Tests

Suggested additions near existing `run_agent` tests:

```text
tests/run_agent/test_persistence_abstraction.py
```

Coverage:

- `_persist_session` invokes raw session log writer and message history store.
- `_flush_messages_to_session_db` behavior is preserved but renamed or wrapped so tests do not assert SQLite.
- Duplicate prevention via `_last_flushed_db_idx` remains intact.
- `conversation_history` offset still prevents re-writing previously loaded messages.

## Migration Steps

### Step 1: Introduce interfaces and adapters

Add:

- `agent/persistence/interfaces.py`
- `agent/persistence/errors.py`
- `agent/persistence/__init__.py`

Keep behavior unchanged.

### Step 2: Extract file-backed gateway stores

Add:

- `agent/persistence/file_gateway_index_store.py`
- `agent/persistence/file_transcript_store.py`

Update `gateway/session.py` to depend on these stores through constructor defaults.

Do not change public gateway behavior.

### Step 3: Add composite transcript persistence

Add:

- `agent/persistence/composite_transcript_store.py`

Move longer-source load policy from `gateway/session.py` into the composite class.

### Step 4: Extract SQLite store

Add:

- `agent/persistence/sqlite_session_store.py`

Move or wrap `SessionDB` implementation.

Keep `hermes_state.SessionDB` compatible.

### Step 5: Add factory

Add:

- `agent/persistence/factory.py`

Initial factory returns:

- SQLite session/message store.
- File gateway index store.
- JSONL transcript mirror store.
- Composite transcript store.

### Step 6: Update high-level consumers

Update narrowly:

- `gateway/session.py` uses injected persistence stores.
- `run_agent.py` method naming/comments stop saying SQLite where the abstraction is now generic.
- `tools/session_search_tool.py` can keep `SessionDB()` during phase 1 unless factory use is straightforward.

Avoid broad import churn in CLI/TUI/Web/ACP during this phase unless needed.

### Step 7: Run focused tests

Minimum test commands:

```bash
scripts/run_tests.sh tests/test_hermes_state.py
scripts/run_tests.sh tests/gateway/test_session.py
scripts/run_tests.sh tests/gateway/test_resume_command.py
scripts/run_tests.sh tests/gateway/test_title_command.py
scripts/run_tests.sh tests/run_agent/test_860_dedup.py
scripts/run_tests.sh tests/persistence
```

If `scripts/run_tests.sh` is too broad or slow for local iteration, run equivalent `pytest` subsets inside the project venv.

## Phase 2 Preview: Postgres Replacement

After phase 1 lands, add Postgres as a new backend behind the same interfaces.

Expected additions:

- `agent/persistence/postgres_session_store.py`
- `agent/persistence/postgres_schema.py`
- `agent/persistence/postgres_migrations.py`
- `tests/persistence/test_postgres_session_store_contract.py`

Postgres search needs explicit design because SQLite FTS5 syntax and Postgres full-text search are not identical. Do not claim search parity until tests cover:

- phrase search
- boolean OR
- prefix-ish search
- source filters
- role filters
- CJK substring behavior
- tool name/tool call argument search

## Acceptance Criteria

Phase 1 is complete when:

- SQLite remains the default and existing user data location is unchanged.
- Public `SessionDB` import remains compatible.
- Gateway session index and JSONL transcript writes are behind interfaces.
- Message/session writes are reachable through a unified persistence abstraction.
- Existing resume, branch, reset, transcript load, and search tests pass.
- New tests prove the longer-transcript fallback behavior is preserved.
- No Postgres-specific code is required to use the new abstraction.

## Risks

- `SessionDB` is large and includes unrelated responsibilities. Moving it wholesale may produce a noisy diff.
- Search behavior is the most backend-specific part and should not be generalized prematurely.
- JSONL fallback has real behavior, not just legacy compatibility. Removing or disabling it before a migration tool exists can truncate gateway history.
- Some consumers instantiate `SessionDB()` directly and may bypass the factory until a later cleanup phase.
- Tests that inspect SQLite internals should remain SQLite-specific, while new contract tests should avoid backend-specific assumptions.

## Recommended First PR Shape

First PR should be conservative:

1. Add interfaces.
2. Add file-backed gateway index and transcript mirror stores.
3. Add composite transcript store.
4. Update only `gateway/session.py` to use those abstractions.
5. Add tests for gateway index, transcript mirror, and composite transcript behavior.

Second PR:

1. Extract or wrap `SessionDB` as `SQLiteSessionStore`.
2. Add contract tests for session/message store.
3. Update comments and method names in `run_agent.py` away from SQLite-specific language where practical.

Third PR:

1. Add factory wiring and config.
2. Update selected consumers to use factory when they need the unified store.

Postgres work starts only after these PRs are green.
