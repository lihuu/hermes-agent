# Design Spec: Hermes Agent Performance Monitoring

**Date**: 2026-05-14
**Topic**: Performance Bottleneck Analysis for Agent Conversations
**Status**: Draft (Approved in principle)

## 1. Problem Statement
Hermes Agent users need a way to identify performance bottlenecks during multi-turn conversations. A typical conversation involves message receiving, context loading, multiple LLM turns, tool executions, and final message delivery. Currently, only basic timing is logged, making it difficult to analyze overlapping events or specific IO overheads.

## 2. Goals
- Instrument the core agent loop and gateway with high-precision timing.
- Capture structured performance data in the existing `agent.log`.
- Support analysis of parallel tool executions using absolute timestamps.
- Provide a CLI tool to generate human-readable performance reports.

## 3. Architecture

### 3.1 Core Infrastructure (`perf_track`)
A surgical context manager will be added to `hermes_logging.py` to facilitate easy instrumentation.

```python
class perf_track:
    def __init__(self, step_name: str, **metadata):
        self.step_name = step_name
        self.metadata = metadata

    def __enter__(self):
        self.start_ts = time.time()
        self.start_mono = time.monotonic()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.end_ts = time.time()
        duration_ms = int((time.monotonic() - self.start_mono) * 1000)
        status = "success" if exc_type is None else "error"
        # Log format: [PERF] step="..." start_ts=... end_ts=... duration_ms=... status="..." key="val"
```

### 3.2 Instrumentation Points
| Step | Location | Metadata |
| :--- | :--- | :--- |
| `msg_receive` | `gateway/run.py` | `platform`, `chat_type` |
| `db_load_context` | `hermes_state.py` | `session_id` |
| `prompt_assembly` | `agent/prompt_builder.py` | `num_messages` |
| `llm_call` | `environments/agent_loop.py` | `model`, `turn` |
| `tool_exec` | `environments/agent_loop.py` | `tool`, `parallel=True/False` |
| `state_persist` | `environments/agent_loop.py` | `session_id` |
| `msg_delivery` | `gateway/delivery.py` | `platform` |

### 3.3 Data Storage
Performance data will be written to `~/.hermes/logs/agent.log` using the `[PERF]` prefix. This ensures data is profile-aware and redacted for secrets.

## 4. Analysis Script (`perf_analyzer.py`)
A standalone script will be provided to parse the logs and generate reports.

### 4.1 Features
- **Session Filtering**: Filter performance data by `session_id`.
- **Parallelism Analysis**: Identify overlapping tool calls using `start_ts` and `end_ts`.
- **Waterfall Visualization**: Generate an ASCII waterfall chart showing the sequence and overlap of events.
- **Wall-Clock vs CPU Time**: Report the actual elapsed time vs the sum of all step durations.

### 4.2 Sample Output
```text
Analysis for Session: 20260514_123456
Total Wall-Clock Time: 4.50s

STEP                OFFSET(s)  DUR(ms)   PARALLEL
--------------------------------------------------
msg_receive         0.00       100       No
db_load_context     0.10       300       No
prompt_assembly     0.40       200       No
llm_call (turn 1)   0.60       2500      No
tool_exec (cmd1)    3.10       800       Yes
tool_exec (cmd2)    3.15       750       Yes
llm_call (turn 2)   3.90       400       No
msg_delivery        4.40       100       No
```

## 5. Alternatives Considered
- **OpenTelemetry**: Rejected due to external dependency overhead and complexity.
- **Dedicated JSON File**: Rejected to avoid fragmenting logs. Sticking to `agent.log` simplifies log rotation and management.

## 6. Success Criteria
- User can run `python perf_analyzer.py` and see a detailed breakdown of their last conversation.
- Parallel tool calls are correctly identified and represented in the report.
- Zero impact on core agent functionality when monitoring is idle.
