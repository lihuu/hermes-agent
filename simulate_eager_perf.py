#!/usr/bin/env python3
import re
import argparse
import sys
import os
from pathlib import Path
from collections import defaultdict
from typing import List, Dict, Any

# --- Original Regex ---
PERF_REGEX = re.compile(
    r'.*? \[PERF\] '
    r'step="(?P<step>.*?)" '
    r'start_ts=(?P<start>[\d\.]+) '
    r'end_ts=(?P<end>[\d\.]+) '
    r'duration_ms=(?P<dur>\d+)'
)

# --- Eager Regex ---
# Expected: [PERF_EAGER] tool_id='...' tool='read_file' eager_start_ts=123.456
EAGER_REGEX = re.compile(
    r'.*? \[PERF_EAGER\] '
    r"tool_id='(?P<tid>.*?)' "
    r"tool='(?P<tool>.*?)' "
    r"eager_start_ts=(?P<start>[\d\.]+)"
)

SID_REGEX_ALT = re.compile(r' (?:INFO|DEBUG|WARNING|ERROR) \[(?P<sid>.*?)\] ')

def parse_logs(log_path: Path):
    sessions = defaultdict(list)
    eager_points = defaultdict(dict) # session -> {tool_id: start_ts}
    
    if not log_path.exists():
        print(f"Error: Log file not found at {log_path}", file=sys.stderr)
        return sessions, eager_points

    current_sid = "unknown"
    with open(log_path, 'r') as f:
        for line in f:
            # 1. Extract SID
            sid_match = SID_REGEX_ALT.search(line)
            if not sid_match:
                sid_match = re.search(r' \[(?P<sid>.*?)\] ', line)
            
            if sid_match:
                sid = sid_match.group('sid')
                if sid not in ("PERF", "PERF_EAGER", "SSL_TRACE"):
                    current_sid = sid
            
            # 2. Extract Normal PERF
            match = PERF_REGEX.search(line)
            if match:
                data = match.groupdict()
                tool_id_match = re.search(r'tool_id="(?P<tid>.*?)"', line)
                tool_match = re.search(r'tool="(?P<tool>.*?)"', line)
                
                sessions[current_sid].append({
                    'step': data['step'],
                    'start': float(data['start']),
                    'end': float(data['end']),
                    'dur': int(data['dur']),
                    'tool': tool_match.group('tool') if tool_match else None,
                    'tool_id': tool_id_match.group('tid') if tool_id_match else None
                })
            
            # 3. Extract Eager PERF
            e_match = EAGER_REGEX.search(line)
            if e_match:
                e_data = e_match.groupdict()
                # Store by tool_id for precise matching
                eager_points[current_sid][e_data['tid']] = float(e_data['start'])
                    
    return sessions, eager_points

def print_simulated_report(sid: str, steps: List[Dict[str, Any]], eager: Dict[str, float]):
    if not steps:
        print(f"No data for {sid}")
        return

    first_start = min(s['start'] for s in steps)
    
    print(f"\n=== Performance Simulation for Session: {sid} ===")
    print(f"{'STEP':<25} | {'REAL START':<12} | {'EAGER START':<12} | {'SAVING (ms)':<10}")
    print("-" * 75)
    
    total_saving = 0
    
    for s in steps:
        if s['step'] == 'tool_exec':
            tid = s.get('tool_id')
            tool_name = s.get('tool') or "unknown_tool"
            
            if tid and tid in eager:
                real_start = s['start']
                eager_start = eager[tid]
                saving = int((real_start - eager_start) * 1000)
                
                if saving > 0:
                    total_saving += saving
                    print(f"{tool_name:<25} | {real_start - first_start:10.3f}s | {eager_start - first_start:10.3f}s | {saving:>8}ms ✅")
                else:
                    print(f"{tool_name:<25} | {real_start - first_start:10.3f}s | N/A (Late)   | {'-':>8}")
            else:
                 # Tool exec present but no eager trigger found
                 print(f"{tool_name:<25} | {s['start'] - first_start:10.3f}s | No Eager Trg | {'-':>8}")
    
    print("-" * 75)
    print(f"Total Theoretical Wall-Clock Saving: {total_saving}ms")
    print(f"Note: This assumes tool dependencies are not violated.")

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--log", default=str(Path.home() / ".hermes/logs/agent.log"))
    parser.add_argument("--session_id")
    args = parser.parse_args()

    sessions, eager_points = parse_logs(Path(args.log))
    
    if args.session_id:
        print_simulated_report(args.session_id, sessions.get(args.session_id, []), eager_points.get(args.session_id, {}))
    else:
        # Show last session
        real_sids = [sid for sid in sessions.keys() if sid != "unknown"]
        if real_sids:
            last_sid = sorted(real_sids, key=lambda k: sessions[k][-1]['end'])[-1]
            print_simulated_report(last_sid, sessions[last_sid], eager_points.get(last_sid, {}))
