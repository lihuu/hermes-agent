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
