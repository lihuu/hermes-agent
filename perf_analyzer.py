#!/usr/bin/env python3
import re
import argparse
import sys
from pathlib import Path
from collections import defaultdict
from typing import List, Dict, Any

# Regex to extract performance data from logs.
# Expected format: ... [sid] ... [PERF] step="name" start_ts=123.456 end_ts=123.789 duration_ms=333 ...
PERF_REGEX = re.compile(
    r'\[(?P<sid>.*?)\] .*?\[PERF\] '
    r'step="(?P<step>.*?)" '
    r'start_ts=(?P<start>[\d\.]+) '
    r'end_ts=(?P<end>[\d\.]+) '
    r'duration_ms=(?P<dur>\d+)'
)

def parse_logs(log_path: Path) -> Dict[str, List[Dict[str, Any]]]:
    sessions = defaultdict(list)
    if not log_path.exists():
        print(f"Error: Log file not found at {log_path}", file=sys.stderr)
        return sessions

    with open(log_path, 'r') as f:
        for line in f:
            match = PERF_REGEX.search(line)
            if match:
                data = match.groupdict()
                sessions[data['sid']].append({
                    'step': data['step'],
                    'start': float(data['start']),
                    'end': float(data['end']),
                    'dur': int(data['dur'])
                })
    
    # Sort steps within each session by start time
    for sid in sessions:
        sessions[sid].sort(key=lambda x: x['start'])
        
    return sessions

def analyze_parallelism(steps: List[Dict[str, Any]]):
    for i, step in enumerate(steps):
        is_parallel = False
        for j, other in enumerate(steps):
            if i == j:
                continue
            # Overlap check: max(start1, start2) < min(end1, end2)
            if max(step['start'], other['start']) < min(step['end'], other['end']):
                is_parallel = True
                break
        step['parallel'] = is_parallel

def print_report(sid: str, steps: List[Dict[str, Any]]):
    if not steps:
        print(f"No performance data found for session: {sid}")
        return

    analyze_parallelism(steps)
    
    first_start = steps[0]['start']
    last_end = max(s['end'] for s in steps)
    total_wall_clock = last_end - first_start

    print(f"\nAnalysis for Session: {sid}")
    print(f"Total Wall-Clock Time: {total_wall_clock:.2f}s")
    print("")
    header = f"{'STEP':<25} {'OFFSET(s)':<10} {'DUR(ms)':<10} {'PARALLEL':<10}"
    print(header)
    print("-" * len(header))

    for step in steps:
        offset = step['start'] - first_start
        parallel_str = "Yes" if step['parallel'] else "No"
        print(f"{step['step']:<25} {offset:<10.2f} {step['dur']:<10} {parallel_str:<10}")

def main():
    parser = argparse.ArgumentParser(description="Analyze Hermes Agent performance logs.")
    parser.add_argument("--log", type=str, help="Path to the agent.log file")
    parser.add_argument("--session_id", type=str, help="Filter by session ID")
    parser.add_argument("--list_sessions", action="store_true", help="List all session IDs found in the log")
    
    args = parser.parse_args()

    # Default log path
    if args.log:
        log_path = Path(args.log)
    else:
        # Try to find hermes home
        from hermes_constants import get_hermes_home
        log_path = get_hermes_home() / "logs" / "agent.log"

    sessions = parse_logs(log_path)

    if not sessions:
        print("No performance data found.")
        return

    if args.list_sessions:
        print("Sessions found in log:")
        for sid in sorted(sessions.keys()):
            print(f"  - {sid} ({len(sessions[sid])} events)")
        return

    if args.session_id:
        if args.session_id in sessions:
            print_report(args.session_id, sessions[args.session_id])
        else:
            print(f"Session ID {args.session_id} not found.")
    else:
        # Report for the most recent session if multiple, or all if just one
        if len(sessions) > 1:
            # Sort sessions by their last event time to find the most recent
            sorted_sids = sorted(sessions.keys(), key=lambda k: sessions[k][-1]['end'], reverse=True)
            print(f"Found {len(sessions)} sessions. Showing most recent: {sorted_sids[0]}")
            print_report(sorted_sids[0], sessions[sorted_sids[0]])
            print(f"\nUse --session_id to view others, or --list_sessions to see all.")
        elif len(sessions) == 1:
            sid = list(sessions.keys())[0]
            print_report(sid, sessions[sid])

if __name__ == "__main__":
    main()
