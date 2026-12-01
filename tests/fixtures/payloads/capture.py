#!/usr/bin/env python3
"""Live spike helper (plan Task 0): record the raw hook payload an agent sends, change nothing.

  capture.py <agent> <event> <out_dir>

Writes stdin to <out_dir>/<agent>/<event>-<tool>-<n>.json. Prints nothing (Antigravity PreToolUse: `{"decision": "ask"}`, since `{}` denies),
always exits 0, so the agent behaves exactly as without the hook."""
import json
import sys
import time
from pathlib import Path


def tool_of(data):
    call = data.get("toolCall") or {}
    return data.get("tool_name") or call.get("name") or data.get("hook_event_name") or "none"


def main(argv):
    agent, event, out = argv[:3]
    raw = sys.stdin.read()
    try:
        tool = tool_of(json.loads(raw))
    except ValueError:
        tool = "unparsed"
    d = Path(out) / agent
    d.mkdir(parents=True, exist_ok=True)
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in str(tool))[:40]
    (d / f"{event}-{safe}-{time.time_ns()}.json").write_text(raw)
    if agent == "antigravity":  # PreToolUse: "{}" means deny; "ask" should defer to the normal permission flow (spike)
        print('{"decision": "ask"}' if event == "pre" else "{}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Exception:  # a capture problem must never affect the agent
        sys.exit(0)
