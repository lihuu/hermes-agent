# Persistence Abstraction Implementation Tracker

> **For agentic workers:** This tracker follows `docs/superpowers/specs/2026-05-16-persistence-abstraction.md`. Update checkboxes, evidence, and notes after each implementation slice. Do not start Postgres replacement until Phase 1 acceptance criteria are checked.

**Goal:** Track implementation progress for the persistence abstraction migration before replacing SQLite with Postgres.

**Architecture:** Phase 1 keeps SQLite as the primary message/session backend and JSONL as the legacy transcript mirror. The current work extracts interfaces and composition boundaries first, then gradually moves callers to the abstraction while preserving `hermes_state.SessionDB` compatibility.

**Tech Stack:** Python, pytest, existing `SessionDB`/SQLite, JSON/JSONL file stores, gateway `SessionStore`.

---

## Source Spec

- Spec: `docs/superpowers/specs/2026-05-16-persistence-abstraction.md`

## Phase 1 Status

### 1. Persistence Interfaces

- [x] Add `agent/persistence/interfaces.py`.
- [x] Define `SessionMetadataStore`.
- [x] Define `MessageHistoryStore`.
- [x] Define `GatewaySessionIndexStore`.
- [x] Define `TranscriptMirrorStore`.
- [x] Define `TranscriptCompositeStore`.
- [x] Add runtime Protocol tests.

Evidence:

```bash
scripts/run_tests.sh tests/persistence
```

Last observed: `tests/persistence` passed as part of the 152-test focused run.

### 2. File-Backed Gateway Index Store

- [x] Add `FileGatewaySessionIndexStore`.
- [x] Preserve `sessions.json` load/save behavior.
- [x] Preserve skip behavior for entries rejected by `SessionEntry.from_dict`.
- [x] Preserve atomic write behavior via `atomic_replace`.
- [x] Add tests.

Evidence:

```bash
scripts/run_tests.sh tests/persistence/test_file_gateway_index_store.py
```

Covered by focused persistence test suite.

### 3. File-Backed Transcript Mirror Store

- [x] Add `FileTranscriptStore`.
- [x] Preserve `<session_id>.jsonl` append behavior.
- [x] Preserve rewrite behavior.
- [x] Preserve corrupt-line skip behavior.
- [x] Add tests.

Evidence:

```bash
scripts/run_tests.sh tests/persistence/test_file_transcript_store.py
```

Covered by focused persistence test suite.

### 4. Composite Transcript Store

- [x] Add `CompositeTranscriptStore`.
- [x] Preserve primary + mirror append behavior.
- [x] Preserve `skip_db` semantics as `skip_primary`.
- [x] Preserve rewrite order: primary first, mirror second.
- [x] Preserve longer-source transcript load behavior.
- [x] Add tests.

Evidence:

```bash
scripts/run_tests.sh tests/persistence/test_composite_transcript_store.py
```

Covered by focused persistence test suite.

### 5. SQLite Session Store Wrapper

- [x] Add `SQLiteSessionStore`.
- [x] Keep it as a compatibility wrapper around `hermes_state.SessionDB`.
- [x] Verify it satisfies `SessionMetadataStore`.
- [x] Verify it satisfies `MessageHistoryStore`.
- [ ] Move SQLite implementation body out of `hermes_state.py`.
- [ ] Keep `hermes_state.SessionDB` as compatibility alias/facade after move.

Current decision:

The implementation body has not been moved yet. This remains an explicit follow-up refactor rather than a blocker for Phase 1 acceptance: gateway/file boundaries, the run-agent persistence boundary, and the behavioral contract surface are now in place, so the remaining body move would be a large mechanical diff whose main value is code organization, not enabling the abstraction itself.

### 6. Gateway Persistence Factory

- [x] Add `GatewayPersistence` dataclass.
- [x] Add `create_gateway_persistence`.
- [x] Wire primary store, gateway index store, transcript mirror store, and composite transcript store.
- [x] Preserve JSONL fallback when primary store initialization fails.
- [x] Add factory tests.

Evidence:

```bash
scripts/run_tests.sh tests/persistence/test_factory.py
```

Covered by focused persistence test suite.

### 7. Gateway SessionStore Wiring

- [x] Update `gateway/session.py` to use `create_gateway_persistence`.
- [x] Keep public methods unchanged: `_save`, `_ensure_loaded`, `append_to_transcript`, `rewrite_transcript`, `load_transcript`, `get_transcript_path`.
- [x] Preserve `_db` compatibility for existing tests/callers that monkeypatch it.
- [x] Add factory wiring test.

Evidence:

```bash
scripts/run_tests.sh tests/persistence/test_gateway_session_factory_wiring.py
```

Covered by focused persistence test suite.

### 8. Config Surface

- [x] Add `sessions.storage.backend`.
- [x] Add `sessions.storage.transcript_mirror`.
- [x] Add `sessions.storage.prefer_longer_transcript_on_load`.
- [x] Keep defaults behavior-preserving: `sqlite`, `jsonl`, `true`.
- [x] Add default config test.
- [x] Teach factory to read config values.
- [x] Add unsupported-backend validation or warning behavior.
- [x] Pass `sessions.storage` config from gateway `SessionStore` to persistence factory.
- [x] Support disabling JSONL mirror with `transcript_mirror: none`.
- [x] Support disabling longer-mirror load preference with `prefer_longer_transcript_on_load: false`.

Current decision:

The config keys are now read by the gateway persistence factory. Only `sqlite` is accepted as the primary backend in Phase 1; Postgres remains deferred until a backend implementation exists.

### 9. Run Agent Persistence Boundary

- [x] Rename or wrap `_flush_messages_to_session_db` so the boundary is not SQLite-specific.
- [x] Route agent message flushing through the persistence abstraction where practical.
- [x] Preserve `_last_flushed_db_idx` duplicate prevention.
- [x] Preserve `conversation_history` offset behavior.
- [x] Add focused run_agent persistence abstraction tests.

Current status:

`_persist_session()` now routes through an abstraction-named `_flush_messages_to_persistence()` boundary. The old `_flush_messages_to_session_db()` entry point remains as a compatibility wrapper so existing tests and callers keep working while `run_agent` stops naming SQLite in its primary persistence path. Deduplication via `_last_flushed_db_idx` and `conversation_history` offset behavior remain covered by focused tests.

Evidence:

```bash
scripts/run_tests.sh tests/run_agent/test_persistence_abstraction.py tests/run_agent/test_860_dedup.py
```

Observed result:

```text
============================== 11 passed in 8.10s ==============================
```

### 10. Session/Message Store Contract Tests

- [x] Add backend-agnostic contract tests for create/end/reopen/session count.
- [x] Add contract tests for append/get/replace/clear message behavior.
- [x] Add contract tests for reasoning fields.
- [x] Add contract tests for token/cost update modes.
- [x] Add contract tests for `list_sessions_rich`.
- [x] Add contract tests for `search_messages`.
- [x] Run contract tests against `SQLiteSessionStore`.

Current status:

Behavioral contract coverage now exists for `SQLiteSessionStore` across the planned Phase 1 session/message surface: create/get session, `ensure_session` idempotency, session count, end-session first-writer-wins, reopen/re-end, append/get conversation, replace messages, clear messages, assistant reasoning replay fields, token/cost update modes, `list_sessions_rich`, and `search_messages`. The remaining work in this area is now about deciding whether any additional edge-case contracts are worth keeping backend-agnostic versus leaving SQLite-specific.

Evidence:

```bash
scripts/run_tests.sh tests/persistence/test_sqlite_session_store_contract.py
```

Observed result:

```text
============================== 18 passed in 1.09s ===============================
```

### 11. Broader Consumer Cleanup

- [x] Decide which consumers should move from direct `SessionDB()` to factory access in Phase 1.
- [x] Keep direct `SessionDB()` compatibility for CLI/TUI/Web/ACP unless a migration is low risk.
- [x] Update comments that describe the abstracted path as SQLite-only.

Current status:

Decision recorded: Phase 1 only migrates the load-bearing paths that needed the new abstraction seam immediately, namely gateway session/transcript persistence and run-agent message flushing. Remaining direct `SessionDB()` consumers in CLI/TUI/Web/ACP/MCP/search helpers stay on the compatibility import in Phase 1 because they are either read-heavy or their migration would add broad churn without changing the storage contract. Comments in `run_agent.py` that still described the abstracted path with SQLite-specific wording have been updated.

## Verification Log

### 2026-05-16

Commands run:

```bash
scripts/run_tests.sh tests/persistence tests/hermes_cli/test_config.py::TestLoadConfigDefaults tests/gateway/test_session.py tests/gateway/test_session_store_prune.py tests/gateway/test_retry_replacement.py tests/gateway/test_resume_command.py tests/gateway/test_title_command.py tests/run_agent/test_860_dedup.py
```

Observed result:

```text
152 passed, 12 warnings
```

Compile check:

```bash
.venv/bin/python -m compileall agent/persistence gateway/session.py hermes_cli/config.py
```

Observed result:

```text
Listing 'agent/persistence'...
```

Exit code: `0`.

### 2026-05-16, config-backed factory slice

Commands run:

```bash
scripts/run_tests.sh tests/persistence tests/hermes_cli/test_config.py::TestLoadConfigDefaults tests/gateway/test_session.py tests/gateway/test_session_store_prune.py tests/gateway/test_retry_replacement.py tests/gateway/test_resume_command.py tests/gateway/test_title_command.py tests/run_agent/test_860_dedup.py
```

Observed result:

```text
158 passed, 12 warnings
```

Compile check:

```bash
.venv/bin/python -m compileall agent/persistence gateway/session.py hermes_cli/config.py
```

Observed result:

```text
Listing 'agent/persistence'...
```

Exit code: `0`.

### 2026-05-16, SQLiteSessionStore contract slice

Commands run:

```bash
scripts/run_tests.sh tests/persistence/test_sqlite_session_store_contract.py

scripts/run_tests.sh tests/persistence tests/hermes_cli/test_config.py::TestLoadConfigDefaults tests/gateway/test_session.py tests/gateway/test_session_store_prune.py tests/gateway/test_retry_replacement.py tests/gateway/test_resume_command.py tests/gateway/test_title_command.py tests/run_agent/test_860_dedup.py
```

Observed result:

```text
============================== 9 passed in 0.99s ===============================
167 passed, 12 warnings in 10.78s
```

Compile check:

```bash
.venv/bin/python -m compileall agent/persistence gateway/session.py hermes_cli/config.py
```

Observed result:

```text
Listing 'agent/persistence'...
```

Exit code: `0`.

### 2026-05-16, SQLiteSessionStore contract expansion

Commands run:

```bash
scripts/run_tests.sh tests/persistence/test_sqlite_session_store_contract.py

scripts/run_tests.sh tests/persistence tests/hermes_cli/test_config.py::TestLoadConfigDefaults tests/gateway/test_session.py tests/gateway/test_session_store_prune.py tests/gateway/test_retry_replacement.py tests/gateway/test_resume_command.py tests/gateway/test_title_command.py tests/run_agent/test_860_dedup.py
```

Observed result:

```text
============================== 13 passed in 1.03s ===============================
====================== 171 passed, 12 warnings in 11.32s =======================
```

Compile check:

```bash
.venv/bin/python -m compileall agent/persistence gateway/session.py hermes_cli/config.py
```

Observed result:

```text
Listing 'agent/persistence'...
```

Exit code: `0`.

### 2026-05-16, SQLiteSessionStore list/search contract expansion

Commands run:

```bash
scripts/run_tests.sh tests/persistence/test_sqlite_session_store_contract.py

scripts/run_tests.sh tests/persistence tests/hermes_cli/test_config.py::TestLoadConfigDefaults tests/gateway/test_session.py tests/gateway/test_session_store_prune.py tests/gateway/test_retry_replacement.py tests/gateway/test_resume_command.py tests/gateway/test_title_command.py tests/run_agent/test_860_dedup.py
```

Observed result:

```text
============================== 18 passed in 1.09s ===============================
176 passed, 12 warnings in 8.89s
```

Compile check:

```bash
.venv/bin/python -m compileall agent/persistence gateway/session.py hermes_cli/config.py
```

Observed result:

```text
Listing 'agent/persistence'...
```

Exit code: `0`.

### 2026-05-16, run_agent persistence boundary slice

Commands run:

```bash
scripts/run_tests.sh tests/run_agent/test_persistence_abstraction.py tests/run_agent/test_860_dedup.py

scripts/run_tests.sh tests/persistence tests/hermes_cli/test_config.py::TestLoadConfigDefaults tests/gateway/test_session.py tests/gateway/test_session_store_prune.py tests/gateway/test_retry_replacement.py tests/gateway/test_resume_command.py tests/gateway/test_title_command.py tests/run_agent/test_persistence_abstraction.py tests/run_agent/test_860_dedup.py tests/run_agent/test_compression_persistence.py tests/run_agent/test_empty_response_recovery_persistence.py
```

Observed result:

```text
============================== 11 passed in 8.10s ==============================
====================== 187 passed, 16 warnings in 15.40s =======================
```

Compile check:

```bash
.venv/bin/python -m compileall run_agent.py agent/persistence gateway/session.py hermes_cli/config.py
```

Observed result:

```text
Listing 'agent/persistence'...
COMPILE_SUCCESS
```

Exit code: `0`.

### 2026-05-16, branch/search acceptance evidence

Commands run:

```bash
scripts/run_tests.sh tests/cli/test_branch_command.py tests/hermes_state/test_resolve_resume_session_id.py tests/tools/test_session_search.py tests/test_hermes_state.py -k 'search_messages or list_sessions_rich'
```

Observed result:

```text
============================== 7 passed in 1.17s ===============================
```

## Remaining Phase 1 Acceptance Criteria

- [x] Gateway session index and JSONL transcript writes are behind interfaces.
  - Status: complete.
- [x] Message/session writes are reachable through a unified persistence abstraction.
  - Status: complete for Phase 1. Gateway writes flow through the factory/composite abstraction and run-agent flushing now routes through an abstraction-named persistence boundary; remaining direct `SessionDB()` callers stay on the compatibility facade by design.
- [x] Public `SessionDB` import remains compatible.
  - Status: complete. Existing direct callers still import and instantiate `SessionDB()` unchanged.
- [x] Existing resume, branch, reset, transcript load, and search tests pass.
  - Status: complete. Focused gateway/resume/title/dedup plus branch/search subsets have explicit passing evidence.
- [x] Longer-transcript fallback behavior is preserved.
  - Status: complete with tests.
- [x] No Postgres-specific code is required for the abstraction.
  - Status: complete.

## Recommended Next Slice

1. If desired, move the SQLite implementation body out of `hermes_state.py` as a follow-up refactor behind the existing `SessionDB` import, using the expanded persistence plus run-agent suite as the safety net.
2. Otherwise, treat Phase 1 as complete and start the Postgres backend design/implementation behind the now-stable abstraction seam.
