#!/usr/bin/env python3
import re
import argparse
import sys
from pathlib import Path
from collections import defaultdict
from typing import List, Dict, Any

# Regex to extract performance data from logs.
# Handles format: %(asctime)s %(levelname)s%(session_tag)s %(name)s: %(message)s
# where session_tag is either " [sid]" or ""
PERF_REGEX = re.compile(
    r'.*? \[PERF\] '
    r'step="(?P<step>.*?)" '
    r'start_ts=(?P<start>[\d\.]+) '
    r'end_ts=(?P<end>[\d\.]+) '
    r'duration_ms=(?P<dur>\d+)'
)
# Separate regex to find the session ID in the same line
# FORMAT: 2024-05-15 10:00:00,123 INFO [20260515_...] ...
SID_REGEX = re.compile(r' (?:INFO|DEBUG|WARNING|ERROR) \[(?P<sid>.*?)\] ')

def parse_logs(log_path: Path) -> Dict[str, List[Dict[str, Any]]]:
    sessions = defaultdict(list)
    if not log_path.exists():
        print(f"Error: Log file not found at {log_path}", file=sys.stderr)
        return sessions

    current_sid = "unknown"
    with open(log_path, 'r') as f:
        for line in f:
            # 1. Update current_sid from ANY line (to handle PERF lines that might lack it)
            sid_match = SID_REGEX.search(line)
            if sid_match:
                sid = sid_match.group('sid')
                if sid != "PERF":
                    current_sid = sid

            # 2. Extract performance data
            match = PERF_REGEX.search(line)
            if match:
                data = match.groupdict()
                
                # Use SID from this line if found, otherwise fallback to current_sid
                # This ensures we attribute correctly even if SID is missing in some PERF lines.
                # If the line HAS a sid, we already updated current_sid above.
                
                sessions[current_sid].append({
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

# ANSI color codes
COLORS = {
    'RESET': '\033[0m',
    'RED': '\033[91m',
    'YELLOW': '\033[93m',
    'GREEN': '\033[92m',
    'CYAN': '\033[96m',
}

def get_color_for_dur(dur_ms: int) -> str:
    if dur_ms < 1000:
        return COLORS['GREEN']
    elif dur_ms < 5000:
        return COLORS['YELLOW']
    else:
        return COLORS['RED']

def print_report(sid: str, steps: List[Dict[str, Any]]):
    if not steps:
        print(f"No performance data found for session: {sid}")
        return

    analyze_parallelism(steps)
    
    first_start = steps[0]['start']
    last_end = max(s['end'] for s in steps)
    total_wall_clock = last_end - first_start

    print(f"\nAnalysis for Session: {COLORS['CYAN']}{sid}{COLORS['RESET']}")
    print(f"Total Wall-Clock Time: {COLORS['YELLOW']}{total_wall_clock:.2f}s{COLORS['RESET']}")

    # 1. Aggregate Summary Chart
    print("\nAggregate Summary (Duration by Category):")
    print("-" * 80)
    stats = defaultdict(lambda: {'count': 0, 'total_dur': 0})
    for s in steps:
        if s['step'] == 'agent_run': continue # Don't include total in relative stats
        stats[s['step']]['count'] += 1
        stats[s['step']]['total_dur'] += s['dur']
    
    if stats:
        max_dur = max(data['total_dur'] for data in stats.values())
        chart_width = 40
        for step_type in sorted(stats.keys(), key=lambda k: stats[k]['total_dur'], reverse=True):
            data = stats[step_type]
            bar_len = int((data['total_dur'] / max_dur) * chart_width)
            # Use avg duration for color category
            avg_dur = data['total_dur'] / data['count']
            color = get_color_for_dur(avg_dur)
            print(f"{step_type:<20} |{color}{'█' * bar_len}{COLORS['RESET']} {data['total_dur']}ms ({data['count']} calls)")
    print("-" * 80)

    # 2. Detailed Step Table
    print("\nDetailed Step Breakdown:")
    header = f"{'STEP':<25} {'OFFSET(s)':<10} {'DUR(ms)':<10} {'PARALLEL':<10}"
    print(header)
    print("-" * len(header))

    for step in steps:
        offset = step['start'] - first_start
        parallel_str = "Yes" if step['parallel'] else "No"
        color = get_color_for_dur(step['dur'])
        print(f"{step['step']:<25} {offset:<10.2f} {color}{step['dur']:<10}{COLORS['RESET']} {parallel_str:<10}")

    # 3. Waterfall Chart
    print("\nWaterfall Chart (Timeline):")
    print("-" * 80)
    
    chart_width = 50
    for step in steps:
        offset = step['start'] - first_start
        duration = (step['end'] - step['start'])
        
        start_pos = int((offset / total_wall_clock) * chart_width) if total_wall_clock > 0 else 0
        length = int((duration / total_wall_clock) * chart_width) if total_wall_clock > 0 else 1
        if length == 0: length = 1
        
        color = get_color_for_dur(step['dur'])
        bar = " " * start_pos + color + "█" * length + COLORS['RESET']
        print(f"{step['step']:<20} |{bar}")
    
    print("-" * 80)
    print(f"{'0s':<22} {' ' * (chart_width-4)} {total_wall_clock:.1f}s")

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
        try:
            from hermes_constants import get_hermes_home
            log_path = get_hermes_home() / "logs" / "agent.log"
        except ImportError:
            log_path = Path.home() / ".hermes" / "logs" / "agent.log"

    sessions = parse_logs(log_path)

    if not sessions:
        print("No performance data found.")
        return

    if args.list_sessions:
        print("Sessions found in log:")
        for sid in sorted(sessions.keys()):
            if sid == "unknown": continue
            print(f"  - {sid} ({len(sessions[sid])} events)")
        return

    if args.session_id:
        if args.session_id in sessions:
            print_report(args.session_id, sessions[args.session_id])
        else:
            print(f"Session ID {args.session_id} not found.")
    else:
        # Report for the most recent session if multiple, or all if just one
        real_sessions = [s for s in sessions.keys() if s != "unknown"]
        if real_sessions:
            # Sort sessions by their last event time to find the most recent
            sorted_sids = sorted(real_sessions, key=lambda k: sessions[k][-1]['end'], reverse=True)
            print(f"Found {len(real_sessions)} sessions. Showing most recent: {sorted_sids[0]}")
            print_report(sorted_sids[0], sessions[sorted_sids[0]])
            if len(real_sessions) > 1:
                print(f"\nUse --session_id to view others, or --list_sessions to see all.")
        elif "unknown" in sessions:
             print_report("unknown", sessions["unknown"])

if __name__ == "__main__":
    main()
