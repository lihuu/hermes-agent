import json
import time
import threading
from typing import List, Dict, Any, Optional

# --- 1. Mocking the System Components ---

def mock_read_file(path: str, offset: int = 1, limit: int = 500) -> str:
    """Simulates the optimized read_file tool we just built."""
    # Simulate a tiny delay for execution
    time.sleep(0.01) 
    return f"RESULT: Read {path} from line {offset}"

class IncrementalToolExecutor:
    def __init__(self):
        self.executed_calls = set() # Track by call ID to avoid double execution
        self.results = {}
        self.lock = threading.Lock()

    def try_trigger(self, tool_call: Dict[str, Any]):
        call_id = tool_call.get("id")
        if not call_id or call_id in self.executed_calls:
            return

        name = tool_call.get("function", {}).get("name")
        args_str = tool_call.get("function", {}).get("arguments", "")
        
        # Check if JSON is complete (naive but effective for PoC)
        try:
            args = json.loads(args_str)
            # If we are here, JSON is valid! Trigger execution.
            with self.lock:
                self.executed_calls.add(call_id)
            
            print(f"\n[⚡ TRIGGER] Starting {name}({args}) ...")
            
            def run():
                res = mock_read_file(**args)
                with self.lock:
                    self.results[call_id] = res
                print(f"[✅ DONE] {name} (ID: {call_id}) -> {res}")

                # Check if this was the last tool and we finished earlier than the stream
            threading.Thread(target=run, daemon=True).start()

        except json.JSONDecodeError:
            # Arguments JSON is still streaming (incomplete)
            pass

# --- 2. Simulating the LLM Stream ---

def simulate_streaming_response():
    """
    Simulates an OpenAI-like stream containing 3 tool calls.
    Total streaming time: ~3 seconds.
    """
    chunks = [
        {"id": "call_001", "function": {"name": "read_file", "arguments": '{"path": "config.py"'}},
        {"id": "call_001", "function": {"arguments": ', "offset": 1}'}}, # call_001 finishes here
        {"id": "call_002", "function": {"name": "read_file", "arguments": '{"path": "main.py"'}},
        {"id": "call_002", "function": {"arguments": ', "limit": 100}'}}, # call_002 finishes here
        {"id": "call_003", "function": {"name": "read_file", "arguments": '{"path": "utils.py"'}},
        {"id": "call_003", "function": {"arguments": '}'}}, # call_003 finishes here
        {"content": "I have read all the files for you."} # Final text content
    ]
    
    executor = IncrementalToolExecutor()
    full_message = {"tool_calls": []}
    tool_calls_map = {}

    print("--- STARTING STREAM ---")
    start_time = time.time()

    for i, chunk in enumerate(chunks):
        # Simulate network latency between chunks
        time.sleep(0.5) 
        elapsed = time.time() - start_time
        
        if "id" in chunk:
            cid = chunk["id"]
            if cid not in tool_calls_map:
                tool_calls_map[cid] = {"id": cid, "function": {"name": "", "arguments": ""}}
            
            tc = tool_calls_map[cid]
            if "name" in chunk["function"]:
                tc["function"]["name"] = chunk["function"]["name"]
            tc["function"]["arguments"] += chunk["function"]["arguments"]
            
            # Attempt to trigger as soon as this specific tool call is ready
            executor.try_trigger(tc)
        
        print(f"Chunk {i} received at {elapsed:.1f}s...")

    print(f"--- STREAM FINISHED at {time.time() - start_time:.1f}s ---")
    
    # Wait a bit for the last background thread
    time.sleep(0.5)
    print(f"\nFinal Results collected: {len(executor.results)}")

if __name__ == "__main__":
    simulate_streaming_response()
