#!/usr/bin/env python3
"""PreToolUse hook: block Edit/Write on Openbravo core, vendor modules and deployed copies.
Paths come from .claude/openbravo/guard.json (written by ob_scan.py).
Bypass for one session: start Claude with OB_ALLOW_CORE_EDIT=1.
Shell writes (sed -i, cp, patch, ...) into the same paths are handled by guard_bash.py, which asks instead."""
import json
import os
import sys
from pathlib import Path


def blocked_reason(path, entries):
    real = os.path.realpath(path)
    for e in entries:
        base = e["path"]
        if real == base or real.startswith(base.rstrip(os.sep) + os.sep):
            return e["reason"]
    return None


def main():
    if os.environ.get("OB_ALLOW_CORE_EDIT") == "1":
        return 0
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return 0
    ti = data.get("tool_input") or {}
    path = ti.get("file_path") or ti.get("notebook_path")
    project = os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or "."
    guard = Path(project) / ".claude/openbravo/guard.json"
    if not path or not guard.is_file():
        return 0
    if not os.path.isabs(path):
        path = os.path.join(data.get("cwd") or project, path)
    reason = blocked_reason(path, json.loads(guard.read_text()))
    if reason:
        print(f"Blocked edit of {path}: {reason}", file=sys.stderr)
        return 2  # exit 2 = block the tool call and show stderr to Claude
    return 0


if __name__ == "__main__":
    sys.exit(main())
