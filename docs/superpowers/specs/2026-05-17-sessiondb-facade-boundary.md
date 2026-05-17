# SessionDB Facade Boundary

**Date:** 2026-05-17
**Status:** Accepted for local patch stack

## Goal

Define a stable boundary between:

- `hermes_state.SessionDB` as the long-lived SQLite compatibility facade
- `agent.persistence.*` as the backend-neutral session-store abstraction and factory layer

This document exists for the local patch-stack strategy where minimizing upstream rebase conflicts matters more than maximizing architectural purity in upper layers.

## Decision Summary

Chosen approach:

1. Keep `SessionDB` as a stable compatibility shell.
2. Keep backend selection in `agent.persistence.factory` and related abstraction code.
3. Do not turn `SessionDB` itself into a config-selected multi-backend entry point.
4. Preserve the old `SessionDB` runtime method surface from `main` as the compatibility contract.

In short:

- `SessionDB` means "the historical SQLite-backed state.db facade"
- factory-backed stores mean "the configured primary session-store implementation"

## Why This Split

The repository now has real backend abstraction work in place:

- persistence interfaces in `agent/persistence/interfaces.py`
- explicit backend creation in `agent/persistence/factory.py`
- SQLite and PostgreSQL backend implementations under `agent/persistence/`

But the runtime codebase still contains a meaningful amount of SQLite-shaped usage:

- direct `_conn` access
- `db_path`-specific construction
- direct reuse of WAL helpers and SQLite-facing constants
- tests and runtime paths that patch `SessionDB` class helpers directly

Because of that, treating `SessionDB` as a fake backend-neutral entry point would hide real SQLite coupling rather than reduce it.

## Comparison With `main`

On `main`, `hermes_state.py` contained the long concrete `SessionDB` class body directly.

Method comparison against `main` shows:

- the old `SessionDB` instance-method surface had 68 methods
- those methods now still exist in `agent/persistence/_sqlite_session_store_impl.py` on `SQLiteSessionStore`
- `hermes_state.SessionDB` is now a composition-based facade over that delegate

This means the architectural change is primarily about ownership and indirection, not about removing the old runtime API surface.

### Practical implication

If this project continues with `SessionDB` as the stable facade, then the old `main`-branch runtime method surface should be treated as preserved compatibility surface unless a deliberate breaking change is approved.

## What Must Stay "Forever SQLite-Compatible"

The items below belong to the compatibility shell and should remain under `hermes_state.SessionDB` semantics.

### 1. Construction and path semantics

These remain SQLite-specific compatibility behavior:

- `SessionDB()` means open the default local `state.db`
- `SessionDB(db_path=...)` means open a specific SQLite file
- default SQLite initialization details such as timeout/WAL fallback remain tied to this path

This is not backend-neutral behavior. It is an explicit request for the historical SQLite state store.

### 2. SQLite escape-hatch shape

The following shape is part of real compatibility because runtime code still uses it:

- `_conn`
- `_lock`
- `db_path`
- `close()` on the concrete local store

Representative runtime examples:

- `cli.py` reopens sessions via direct `_conn.execute(...)`
- `acp_adapter/session.py` updates session metadata via direct `_conn`
- `agent/insights.py` stores `db._conn` and runs raw SQL over it
- `hermes_cli/web_server.py` prefers raw connection access when available

As long as these callers exist, `SessionDB` must continue to behave like a SQLite-backed object, not just like a generic protocol implementation.

### 3. SQLite helper exports from `hermes_state`

These should continue to be treated as SQLite compatibility exports, not generic backend helpers:

- `DEFAULT_DB_PATH`
- `SCHEMA_SQL`
- `FTS_SQL`
- `FTS_TRIGRAM_SQL`
- `apply_wal_with_fallback`
- `format_session_db_unavailable`
- `get_last_init_error`
- `_WAL_INCOMPAT_MARKERS`
- `_wal_fallback_warned_paths`

Representative runtime consumers include:

- `gateway/platforms/api_server.py`
- `hermes_cli/kanban_db.py`
- `plugins/memory/holographic/store.py`

### 4. Class-level compatibility helpers

These are not just internal helpers. They are part of the historical compatibility surface because runtime/tests call or patch them on `SessionDB` directly:

- `sanitize_title`
- `_parse_schema_columns`
- `_sanitize_fts5_query`
- `_contains_cjk`
- `_is_cjk_codepoint`
- `_count_cjk`
- `_encode_content`
- `_decode_content`
- `MAX_TITLE_LENGTH`
- `_CONTENT_JSON_PREFIX`

If `SessionDB` remains the stable shell, these must keep working from the facade layer even if the real implementation stays delegated.

## What Can Gradually Move To Factory / Backend Selection

The following semantics are backend-neutral enough to migrate away from `SessionDB()` call sites when the caller does not depend on SQLite shape.

### 1. High-level session/message CRUD

- `create_session`
- `ensure_session`
- `get_session`
- `append_message`
- `replace_messages`
- `clear_messages`
- `get_messages`
- `get_messages_as_conversation`
- `delete_session`
- `session_count`
- `message_count`

### 2. High-level listing and search behavior

- `search_sessions`
- `list_sessions_rich`
- `search_messages`

### 3. High-level lineage and resume behavior

- `resolve_session_id`
- `resolve_resume_session_id`
- `resolve_session_by_title`
- `get_compression_tip`
- `get_next_title_in_lineage`

### 4. High-level store maintenance behavior

Backend-neutral maintenance can migrate over time, but SQLite-only maintenance stays local to `SessionDB`:

- potentially abstractable: logical pruning / retention operations
- SQLite-only: `vacuum`, checkpoint/WAL behaviors, raw schema management

## Migration Rule

Use this rule for any future call site:

### Keep it on `SessionDB` when the caller needs:

- `_conn`
- raw SQL
- `db_path`
- SQLite helper exports
- SQLite maintenance semantics
- direct monkeypatching of `SessionDB` class helpers

### Migrate it to factory-backed store creation when the caller only needs:

- session/message persistence behavior
- search/listing behavior
- lineage/resume behavior
- configured-primary-backend selection

## Current Evidence In The Codebase

Already migrated to `create_configured_session_store()`:

- `mcp_serve.py`
- `hermes_cli/oneshot.py`
- `hermes_cli/goals.py`
- `tools/session_search_tool.py`

Already using backend-neutral persistence composition:

- `gateway/session.py` via `create_gateway_persistence()`

Still clearly SQLite-shaped and therefore should remain on `SessionDB` for now:

- `cli.py`
- `acp_adapter/session.py`
- `agent/insights.py`
- `hermes_cli/web_server.py`
- multiple slash-command and dashboard helper paths that still instantiate `SessionDB()` directly

## Important Nuance: Method Compatibility vs Class Identity Compatibility

The current composition facade preserves the old runtime instance method surface, but it does not preserve every historical reflection/property of the class object itself.

Examples:

- old shape: `issubclass(SessionDB, SQLiteSessionStore)` was true during the inheritance phase
- current shape: `SessionDB` is a facade class that delegates to an internal `SQLiteSessionStore`

So if the local policy is "keep the old `SessionDB` methods," the correct interpretation is:

- preserve the old runtime method and helper surface
- preserve SQLite-shaped behavior where callers really depend on it
- do not assume class hierarchy/reflection identity is itself part of the compatibility promise unless a caller explicitly depends on it

## Guidance For Future Work

1. Do not add new general backend-selection logic to `hermes_state.SessionDB`.
2. Do not migrate raw-SQL callers to factory-backed stores until they first stop depending on `_conn` and SQLite semantics.
3. When moving a `SessionDB()` call site, ask one question only: does this code need SQLite, or does it only need session-store behavior?
4. If the answer is "it only needs session-store behavior," move it to the factory layer instead of expanding the `SessionDB` facade.
5. If the answer is "it needs SQLite shape," keep it on `SessionDB` and treat that as intentional compatibility, not architectural failure.

## Bottom Line

For this local-maintenance strategy:

- `SessionDB` should remain the stable SQLite compatibility facade
- `agent.persistence` should remain the place where multi-backend evolution happens
- the old long `SessionDB` method surface from `main` should be treated as preserved compatibility surface
- future cleanup should migrate backend-neutral call sites away from `SessionDB`, not redefine `SessionDB` itself as backend-neutral
