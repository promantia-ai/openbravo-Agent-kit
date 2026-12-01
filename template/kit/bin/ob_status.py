#!/usr/bin/env python3
"""Which /ob-start (Codex: $ob-start) steps are still open. ob_hook.py puts reminder() into every session start; silent when none are.

  ob_status.py          the open steps as a plain checklist
  ob_status.py --done   /ob-start step 7: record that the doctor, first build and login were done

Only file checks (no Java, Tomcat or DB), so it stays fast.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path


def section(text, heading):
    """Lines under `heading` up to the next heading of the same level."""
    level = heading.split(" ")[0] + " "
    out, inside = [], False
    for line in text.splitlines():
        if inside and line.startswith(level):
            break
        if inside:
            out.append(line)
        inside = inside or line.strip() == heading
    return out


PROFILE = "ob-profile.json"


def profile_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()[:16]


def profiles(kit):
    """Setup profiles present here: .openbravo-kit/ first (where install --profile puts it), then the instance root."""
    return [p for p in (kit / PROFILE, kit.parent / PROFILE) if p.is_file()]


def pending_profile(kit, cfg):
    """The first setup profile not applied here yet (export marks its own file as applied)."""
    return next((p for p in profiles(kit) if profile_hash(p) != cfg.get("profile_applied")), None)


def open_steps(kit, arch):
    cfg = json.loads((kit / "config.json").read_text())
    todo = []
    prof = pending_profile(kit, cfg)
    if prof:
        todo.append(f"apply the setup profile {prof.relative_to(kit.parent)}")
    pending = [p for p, r in (cfg.get("repos") or {}).items() if not r.get("confirmed")]
    if pending:
        todo.append(f"confirm the role of {len(pending)} repo(s) (read-only until then)")
    mmap = kit / "module-map.md"
    custom = re.findall(r"^\| `([^`]+)` \|", "\n".join(section(mmap.read_text(), "## Custom modules")), re.M) \
        if mmap.is_file() else []
    roles = (kit / "module-roles.md").read_text() if (kit / "module-roles.md").is_file() else ""
    missing = [m for m in custom if f"`{m}`" not in roles]
    if missing:
        todo.append(f"write the role of {len(missing)} custom module(s)")
    if not cfg.get("setup_done"):
        todo.append("environment check, first build and login")
    b = cfg.get("browser") or {}
    if b.get("enabled") and not b.get("login_done"):
        pos = (b.get("pos") or {}).get("choice", "none") != "none"
        todo.append("log in once in the agent's browser" + (" and link a POS terminal" if pos else ""))
    ctx = section(arch.read_text(), "## Project context") if arch.is_file() else ["### ?"]
    empty, body = 0, None
    for line in ctx + ["### end"]:
        if line.startswith("### "):
            empty += body is not None and not any(b.strip() for b in body)
            body = []
        elif body is not None:
            body.append(line)
    if empty:
        todo.append(f"project context interview ({empty} heading(s) empty)")
    return todo


def reminder(project):
    """One line for the user at session start, or "" when setup is complete."""
    todo = open_steps(Path(project) / ".openbravo-kit", Path(project) / "docs/ob/architecture.md")
    return ("Openbravo setup not finished: " + "; ".join(todo) + ". Run /ob-start (Codex: $ob-start) to continue.") if todo else ""


def main(argv):
    project = Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
    kit = project / ".openbravo-kit"
    if argv[:1] == ["--done"]:
        f = kit / "config.json"
        cfg = json.loads(f.read_text())
        cfg["setup_done"] = True
        f.write_text(json.dumps(cfg, indent=2))
        print("Setup marked done; sessions no longer show the /ob-start (Codex: $ob-start) reminder unless something new is open.")
        return 0
    todo = open_steps(kit, project / "docs/ob/architecture.md")
    print("\n".join(["Openbravo setup: still open"] + [f"  - {t}" for t in todo] + ["Run /ob-start (Codex: $ob-start) to continue."])
          if todo else "Openbravo setup: complete, nothing open.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
