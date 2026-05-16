# Performance Monitoring Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement a surgical performance monitoring system using a context manager to track the end-to-end latency of agent conversations, including support for parallel tool calls.

**Architecture:** A `perf_track` context manager in `hermes_logging.py` captures absolute timestamps and durations, logging them with a `[PERF]` prefix. A standalone `perf_analyzer.py` script parses these logs to generate session-based waterfall reports.

**Tech Stack:** Python (Standard Library), `logging`, `time`, `re`.

---

### Task 1: Core Infrastructure (`perf_track`)

**Files:**
- Modify: `hermes_logging.py`
- Test: `tests/test_perf_tracker.py`

- [ ] **Step 1: Write the failing test for `perf_track`**
```python
import logging
import pytest
from hermes_logging import perf_track

def test_perf_track_logs_correctly(caplog):
    caplog.set_level(logging.INFO)
    with perf_track("test_step", meta="data"):
        pass
    assert "[PERF] step=\"test_step\"" in caplog.text
    assert "duration_ms=" in caplog.text
    assert "meta=\"data\"" in caplog.text
```

- [ ] **Step 2: Run test to verify it fails**
Run: `pytest tests/test_perf_tracker.py`
Expected: FAIL (ImportError or AttributeError)

- [ ] **Step 3: Implement `perf_track` in `hermes_logging.py`**
```python
import time
# ... existing imports

class perf_track:
    """Context manager for surgical performance monitoring."""
    def __init__(self, step_name: str, **metadata):
        self.step_name = step_name
        self.metadata = metadata
        self.start_ts = None
        self.start_mono = None

    def __enter__(self):
        self.start_ts = time.time()
        self.start_mono = time.monotonic()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        end_ts = time.time()
        duration_ms = int((time.monotonic() - self.start_mono) * 1000)
        status = "success" if exc_type is None else "error"
        
        # Use the base logger to ensure it goes to agent.log
        perf_logger = logging.getLogger("hermes.perf")
        meta_str = " ".join([f'{k}="{v}"' for k, v in self.metadata.items()])
        perf_logger.info(
            f"[PERF] step=\"{self.step_name}\" "
            f"start_ts={self.start_ts:.3f} end_ts={end_ts:.3f} "
            f"duration_ms={duration_ms} status=\"{status}\" {meta_str}"
        )
```

- [ ] **Step 4: Run test to verify it passes**
Run: `pytest tests/test_perf_tracker.py`
Expected: PASS

- [ ] **Step 5: Commit**
```bash
git add hermes_logging.py tests/test_perf_tracker.py
git commit -m "feat(perf): add core perf_track context manager"
```

---

### Task 2: Instrument Core Agent Loop

**Files:**
- Modify: `environments/agent_loop.py`

- [ ] **Step 1: Instrument LLM calls**
Wrap the `server.chat_completion` call:
```python
from hermes_logging import perf_track
# ...
            with perf_track("llm_call", turn=turn + 1, model=getattr(self.server, "model", "unknown")):
                response = await self.server.chat_completion(**chat_kwargs)
```

- [ ] **Step 2: Instrument Tool calls**
Wrap the `handle_function_call` dispatch:
```python
# Inside the tool execution loop
                        with perf_track("tool_exec", tool=tool_name, task_id=self.task_id):
                            tool_result = await loop.run_in_executor(...)
```

- [ ] **Step 3: Instrument State Persistence**
Wrap the `maybe_persist_tool_result` and message appending:
```python
                    with perf_track("state_persist", session_id=self.task_id):
                        tool_result = maybe_persist_tool_result(...)
                        messages.append(...)
```

- [ ] **Step 4: Commit**
```bash
git add environments/agent_loop.py
git commit -m "feat(perf): instrument agent loop (LLM, tools, state)"
```

---

### Task 3: Instrument Gateway & Storage

**Files:**
- Modify: `hermes_state.py`
- Modify: `gateway/run.py`
- Modify: `gateway/delivery.py`

- [ ] **Step 1: Instrument Context Loading in `hermes_state.py`**
In `get_messages_as_conversation`:
```python
        with perf_track("db_load_context", session_id=session_id):
            # ... existing query logic
```

- [ ] **Step 2: Instrument Message Reception in `gateway/run.py`**
Locate the message entry point (e.g., in the platform loop):
```python
            with perf_track("msg_receive", platform=platform.value):
                # ... existing processing
```

- [ ] **Step 3: Instrument Delivery in `gateway/delivery.py`**
In the delivery methods:
```python
        with perf_track("msg_delivery", platform=self.platform.value):
            # ... existing delivery logic
```

- [ ] **Step 4: Commit**
```bash
git add hermes_state.py gateway/run.py gateway/delivery.py
git commit -m "feat(perf): instrument gateway and storage layers"
```

---

### Task 4: Analysis Script (`perf_analyzer.py`)

**Files:**
- Create: `perf_analyzer.py`

- [x] **Step 1: Implement the Log Parser**
```python
import re
import sys
import os
from datetime import datetime

def parse_perf_logs(log_path, session_id=None):
    # Regex to capture: [session_id] [PERF] step="..." start_ts=... end_ts=...
    pattern = r'\[(?P<sid>.*?)\] \[PERF\] step="(?P<step>.*?)" start_ts=(?P<start>[\d\.]+) end_ts=(?P<end>[\d\.]+) duration_ms=(?P<dur>\d+)'
    results = []
    # ... logic to read file and find matches
    return results
```

- [x] **Step 2: Implement Waterfall Calculation**
```python
def generate_report(events):
    if not events: return "No data found."
    base_ts = min(e['start'] for e in events)
    # ... calculate offsets and parallelism
    # ... print table
```

- [x] **Step 3: Add CLI interface**
```python
if __name__ == "__main__":
    # Handle args, find default log path
    # ...
```

- [x] **Step 4: Verify with a manual run against a fake log**
```bash
echo "[test_session] [PERF] step=\"test\" start_ts=100.0 end_ts=101.0 duration_ms=1000" > fake.log
python perf_analyzer.py --log fake.log --session_id test_session
```

- [x] **Step 5: Commit**
```bash
git add perf_analyzer.py
git commit -m "feat(perf): add perf_analyzer CLI tool"
```

---

### Task 5: End-to-End Verification

- [ ] **Step 1: Run a mock conversation (or existing tests)**
- [ ] **Step 2: Check `~/.hermes/logs/agent.log` for `[PERF]` entries**
- [ ] **Step 3: Run `python perf_analyzer.py` and verify the output**
