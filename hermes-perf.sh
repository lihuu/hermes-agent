#!/usr/bin/env bash

# hermes-perf.sh: Improved wrapper for perf_analyzer.py
# Uses original perf_analyzer.py without modifications.

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
PERF_PY="$SCRIPT_DIR/perf_analyzer.py"

# Default log path
LOG_PATH="$HOME/.hermes/logs/agent.log"
if [ ! -f "$LOG_PATH" ]; then
    LOG_PATH="logs/agent.log"
fi

show_help() {
    echo "Usage: $0 [options]"
    echo ""
    echo "Options:"
    echo "  -h, --hours X       Analyze sessions from the last X hours"
    echo "  -r, --range S E     Analyze sessions in range [S, E] (Format: \"YYYY-MM-DD HH:MM:SS\")"
    echo "  -i, --interactive   Interactive mode to select a session"
    echo "  -l, --latest        Analyze the latest session (default)"
    echo "  -a, --all           Show reports for all sessions in the selected range"
    echo "  --log PATH          Path to the log file"
    echo "  --help              Show this help"
}

HOURS=""
SINCE=""
UNTIL=""
INTERACTIVE=false
SHOW_ALL=false

while [[ $# -gt 0 ]]; do
    case $1 in
        -h|--hours)
            HOURS="$2"
            shift 2
            ;;
        -r|--range)
            SINCE="$2"
            UNTIL="$3"
            shift 3
            ;;
        -i|--interactive)
            INTERACTIVE=true
            shift
            ;;
        -a|--all)
            SHOW_ALL=true
            shift
            ;;
        -l|--latest)
            shift
            ;;
        --log)
            LOG_PATH="$2"
            shift 2
            ;;
        --help)
            show_help
            exit 0
            ;;
        *)
            echo "Unknown option: $1"
            show_help
            exit 1
            ;;
    esac
done

if [ ! -f "$LOG_PATH" ]; then
    echo "Error: Log file not found at $LOG_PATH"
    exit 1
fi

# Helper to get session list with timestamps using a minimal Python one-liner
# This doesn't modify the original script, just extracts info from log.
GET_SESSIONS_PY="
import sys, re, datetime
sessions = {} # sid -> [first_ts, count]
# Matches: 2024-05-15 10:00:00,123 ... [sid] ... [PERF]
line_re = re.compile(r'^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d{3}.*?\[([\w\-_]+)\].*?\[PERF\]')
with open(sys.argv[1], 'r') as f:
    for line in f:
        m = line_re.search(line)
        if m:
            ts, sid = m.groups()
            if sid == 'PERF': continue
            if sid not in sessions: sessions[sid] = [ts, 0]
            sessions[sid][1] += 1

# Filter by time if requested
since = sys.argv[2] if len(sys.argv) > 2 and sys.argv[2] else None
until = sys.argv[3] if len(sys.argv) > 3 and sys.argv[3] else None
hours = sys.argv[4] if len(sys.argv) > 4 and sys.argv[4] else None

if hours:
    since = (datetime.datetime.now() - datetime.timedelta(hours=float(hours))).strftime('%Y-%m-%d %H:%M:%S')

res = []
for sid, (ts, count) in sessions.items():
    if since and ts < since: continue
    if until and ts > until: continue
    res.append((ts, sid, count))

# Sort by time desc
res.sort(reverse=True)
for ts, sid, count in res:
    print(f'{sid}|{ts}|{count}')
"

# Get session list: sid|ts|count
SESSION_LIST=$(python3 -c "$GET_SESSIONS_PY" "$LOG_PATH" "$SINCE" "$UNTIL" "$HOURS")

if [ -z "$SESSION_LIST" ]; then
    echo "No sessions found."
    exit 0
fi

if [ "$INTERACTIVE" = true ]; then
    if command -v fzf >/dev/null 2>&1; then
        SELECTED=$(echo "$SESSION_LIST" | fzf --header "Select a session (ID | Start Time | Events)" --reverse)
        if [ -n "$SELECTED" ]; then
            SID=$(echo "$SELECTED" | cut -d'|' -f1)
            python3 "$PERF_PY" --log "$LOG_PATH" --session_id "$SID"
        fi
    else
        echo "Sessions found:"
        echo "--------------------------------------------------------------------------------"
        echo "$SESSION_LIST" | awk -F'|' '{print NR") " $1 " | " $2 " | " $3 " events"}'
        echo "--------------------------------------------------------------------------------"
        read -p "Select session number: " CHOICE
        SID=$(echo "$SESSION_LIST" | sed -n "${CHOICE}p" | cut -d'|' -f1)
        if [ -n "$SID" ]; then
            python3 "$PERF_PY" --log "$LOG_PATH" --session_id "$SID"
        else
            echo "Invalid selection."
        fi
    fi
else
    if [ "$SHOW_ALL" = true ]; then
        SIDS=$(echo "$SESSION_LIST" | cut -d'|' -f1)
        for SID in $SIDS; do
            python3 "$PERF_PY" --log "$LOG_PATH" --session_id "$SID"
            echo -e "\n$(printf '=%.0s' {1..80})\n"
        done
    else
        # Default: just the latest one
        SID=$(echo "$SESSION_LIST" | head -n 1 | cut -d'|' -f1)
        python3 "$PERF_PY" --log "$LOG_PATH" --session_id "$SID"
    fi
fi
