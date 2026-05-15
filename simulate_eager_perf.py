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
    eager_points = defaultdict(dict) # session -> {tool_name: start_ts}
    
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
                if sid != "PERF" and sid != "PERF_EAGER":
                    current_sid = sid
            
            # 2. Extract Normal PERF
            match = PERF_REGEX.search(line)
            if match:
                data = match.groupdict()
                sessions[current_sid].append({
                    'step': data['step'],
                    'start': float(data['start']),
                    'end': float(data['end']),
                    'dur': int(data['dur']),
                    'tool': line.split('tool="')[1].split('"')[0] if 'tool="' in line else None
                })
            
            # 3. Extract Eager PERF
            e_match = EAGER_REGEX.search(line)
            if e_match:
                e_data = e_match.groupdict()
                # Store the first time we see this tool in this session
                if e_data['tool'] not in eager_points[current_sid]:
                    eager_points[current_sid][e_data['tool']] = float(e_data['start'])
                    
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
        if s['step'] == 'tool_exec' and s['tool'] in eager:
            real_start = s['start']
            eager_start = eager[s['tool']]
            saving = int((real_start - eager_start) * 1000)
            
            if saving > 0:
                total_saving += saving
                print(f"{s['tool']:<25} | {real_start - first_start:10.3f}s | {eager_start - first_start:10.3f}s | {saving:>8}ms ✅")
            else:
                print(f"{s['tool']:<25} | {real_start - first_start:10.3f}s | N/A (Late)   | {'-':>8}")
    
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
        sids = sorted(sessions.keys())
        if sids:
            last_sid = sids[-1]
            print_simulated_report(last_sid, sessions[last_sid], eager_points.get(last_sid, {}))
