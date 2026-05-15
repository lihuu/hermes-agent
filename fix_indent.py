
import sys
import os

file_path = '/Users/lihu/MyFiles/Workspace/research/hermes-agent/run_agent.py'
if not os.path.exists(file_path):
    print(f"File {file_path} not found")
    sys.exit(1)

with open(file_path, 'r') as f:
    lines = f.readlines()

# Line numbers from my research (1-indexed)
start_line_num = 12140 
end_line_num = 15319 

start_idx = start_line_num - 1 # 0-indexed
end_idx = end_line_num - 1 # 0-indexed

print(f"Indenting lines {start_line_num} to {end_line_num}...")

for i in range(start_idx, end_idx + 1):
    if i < len(lines):
        # Indent by 4 spaces
        lines[i] = '    ' + lines[i]

with open(file_path, 'w') as f:
    f.writelines(lines)

print("Done.")
