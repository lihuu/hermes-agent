# SQLite Structural Extraction Design

**Date:** 2026-05-16
**Status:** Proposed

## Goal

Restructure the current SQLite-backed session store so the real SQLite implementation lives in `agent/persistence/sqlite_session_store.py`, while `hermes_state.py` becomes a backward-compatible facade. This is a structural extraction step, not a backend replacement.

## Non-Goals

- Do not implement Postgres or any other new backend in this change.
- Do not migrate broad consumer surfaces from `SessionDB()` to factory access.
- Do not change search semantics, session IDs, transcript fallback behavior, or storage locations.
- Do not remove the public import `from hermes_state import SessionDB`.

## Decision Summary

Chosen approach: medium-scope extraction.

This change will:

1. Move the concrete SQLite implementation body out of `hermes_state.py`.
2. Keep `hermes_state.SessionDB` as a compatibility facade.
3. Update only a very small set of low-risk, abstraction-adjacent internal call sites to prefer `SQLiteSessionStore` directly where it clarifies ownership.

This change will not:

1. Sweep the codebase for all direct `SessionDB()` users.
2. Convert CLI/TUI/Web/ACP/MCP/search helpers to the factory in the same slice.
3. Mix storage extraction with new-backend delivery.

## Background

Phase 1 persistence abstraction work is already complete enough to begin backend replacement work:

- Persistence interfaces exist in `agent/persistence/interfaces.py`.
- Gateway transcript/session persistence already routes through the abstraction.
- `run_agent.py` already persists through `_flush_messages_to_persistence()`.
- Behavioral contract tests exist for the SQLite-backed store.

However, the actual SQLite implementation still resides in `hermes_state.py`, and `agent/persistence/sqlite_session_store.py` is only a wrapper subclass around `SessionDB`. That means the code structure still communicates "SQLite lives in the legacy module" even though the architecture now treats SQLite as just one backend.

## Why Now

This extraction is now low enough risk because:

- The behavioral surface is locked down by contract tests.
- The load-bearing gateway and run-agent paths already depend on the abstraction seam.
- The remaining work is largely mechanical organization rather than behavior design.

This extraction is still worth doing before a new backend if codebase clarity matters, because it makes the backend boundary explicit and reduces the chance that future work keeps reinforcing `hermes_state.py` as the de facto home of storage logic.

## Design Goals

1. Make `agent/persistence/sqlite_session_store.py` the canonical home of the SQLite backend implementation.
2. Preserve `hermes_state.SessionDB` import compatibility without broad call-site churn.
3. Keep the diff focused on structure and ownership, not storage behavior.
4. Use existing persistence and run-agent tests as the safety net.

## Target Architecture

After this change, the ownership model should be:

### `agent/persistence/sqlite_session_store.py`

Owns the real SQLite backend implementation:

- SQLite connection lifecycle
- WAL handling and retry logic used by the backend
- schema/FTS setup needed by the backend
- session lifecycle and message history behavior
- search/listing logic
- maintenance methods tied to the SQLite backend

Primary class:

```python
class SQLiteSessionStore(...):
    ...
```

### `hermes_state.py`

Becomes a compatibility module whose purpose is stability for existing imports.

It should keep only:

- the public `SessionDB` name
- compatibility-facing helpers that external callers or tests still import directly
- any re-exported constants/functions that must remain available under `hermes_state`

Recommended shape:

```python
from agent.persistence.sqlite_session_store import SQLiteSessionStore


class SessionDB(SQLiteSessionStore):
    """Backward-compatible facade for the default SQLite session backend."""
```

## Scope of Internal Caller Updates

This design intentionally limits direct caller cleanup.

### In Scope

- `agent/persistence/factory.py` continues to instantiate `SQLiteSessionStore` as the explicit backend.
- a very small number of internal call sites that are already abstraction-adjacent may switch from `SessionDB` to `SQLiteSessionStore` if doing so makes ownership clearer with near-zero risk

Candidate examples:

- internal fallback/recall code in `run_agent.py`
- persistence-adjacent code paths that already conceptually mean "default SQLite backend" rather than "legacy facade"

### Out of Scope

- CLI/TUI/Web/ACP broad churn
- `tools/session_search_tool.py` migration to factory access
- sweeping direct `SessionDB()` replacement across the codebase

If a candidate call site is not obviously lower risk than leaving it alone, leave it alone.

## Extraction Strategy

### Step 1: Move the implementation body

Move the `SessionDB` class body from `hermes_state.py` into `agent/persistence/sqlite_session_store.py` with the smallest possible behavior change.

This includes any SQLite-specific private helpers that are only meaningful as part of the backend implementation.

### Step 2: Rebuild the compatibility facade

Reduce `hermes_state.py` to:

- imports/re-exports needed for compatibility
- `SessionDB` facade class
- compatibility helper functions/constants that must remain importable from this module

### Step 3: Adjust a few low-risk internal imports

Only where it clearly improves ownership and does not expand the test surface much, change direct imports to `SQLiteSessionStore`.

### Step 4: Leave broader migration alone

Do not fold in broader factory migration. That belongs to a different slice.

## Data Flow After Extraction

Runtime behavior should remain unchanged:

- gateway factory paths still create/use the SQLite backend through `SQLiteSessionStore`
- `run_agent.py` still writes through `_flush_messages_to_persistence()`
- legacy direct callers still instantiate `SessionDB()` and receive the same SQLite backend behavior via the facade

The only intended change is where the implementation lives and which name internal, low-risk callers prefer.

## Compatibility Requirements

The following must remain true after the refactor:

1. `from hermes_state import SessionDB` still works.
2. `SessionDB()` still opens the default SQLite-backed store with the same defaults.
3. Existing tests that monkeypatch or instantiate `SessionDB` continue to work unchanged unless they are explicitly updated as part of the low-risk internal caller cleanup.
4. Existing gateway JSONL fallback behavior remains unchanged.
5. Existing resume/search/list/listing behavior remains unchanged.

## Error Handling and Risk Controls

### Import/Cycle Risk

The main mechanical risk is creating an import cycle between `hermes_state.py` and `agent/persistence/sqlite_session_store.py`.

Mitigation:

- the new `sqlite_session_store.py` must not import `SessionDB` from `hermes_state.py`
- dependency direction should become one-way: `hermes_state.py` depends on `sqlite_session_store.py`, not the reverse

### Behavior Drift Risk

Moving a large class can accidentally change behavior through missed helpers, import-order changes, or changed module-level state.

Mitigation:

- keep the refactor mechanical
- avoid logic cleanup while moving the class
- rely on the already-expanded contract and run-agent/gateway suites

### Scope Creep Risk

The most likely failure mode is turning this into a codebase-wide `SessionDB` cleanup.

Mitigation:

- pre-commit rule for this slice: if a direct caller is not clearly lower risk and abstraction-adjacent, do not migrate it

## Test Plan

Minimum verification for this refactor:

```bash
scripts/run_tests.sh tests/persistence tests/hermes_cli/test_config.py::TestLoadConfigDefaults tests/gateway/test_session.py tests/gateway/test_session_store_prune.py tests/gateway/test_retry_replacement.py tests/gateway/test_resume_command.py tests/gateway/test_title_command.py tests/run_agent/test_persistence_abstraction.py tests/run_agent/test_860_dedup.py tests/run_agent/test_compression_persistence.py tests/run_agent/test_empty_response_recovery_persistence.py

scripts/run_tests.sh tests/cli/test_branch_command.py tests/hermes_state/test_resolve_resume_session_id.py tests/tools/test_session_search.py tests/test_hermes_state.py -k 'search_messages or list_sessions_rich'

.venv/bin/python -m compileall run_agent.py agent/persistence gateway/session.py hermes_cli/config.py hermes_state.py
```

Recommended extra confidence check if the move touches many imports:

```bash
scripts/run_tests.sh tests/test_hermes_state.py
```

## Rollback Strategy

If the extraction causes import or behavior regressions:

1. revert the implementation-body move
2. keep the Phase 1 abstraction and contract-test work intact
3. postpone structural extraction until the new backend implementation is underway

This rollback is safe because the current wrapper-based structure is already working.

## Success Criteria

This refactor is successful when:

1. `SQLiteSessionStore` contains the real SQLite backend implementation.
2. `hermes_state.SessionDB` remains a working compatibility facade.
3. No broad caller migration was needed.
4. Focused persistence, gateway, run-agent, branch, and search verification passes.
5. The resulting code structure makes it obvious that SQLite is one backend implementation behind the persistence abstraction, not the architectural center.

## Follow-Up

After this design is implemented, the project should choose between two next steps:

1. begin implementing the replacement backend behind the existing abstraction seam
2. perform a separate, explicitly scoped cleanup of remaining direct `SessionDB()` callers if that cleanup still looks worthwhile
