#!/usr/bin/env python3
"""Edit guard used by ob_hook.py: block edits of Openbravo core, vendor modules, deployed copies and the kit itself.
Paths come from .openbravo-kit/guard.json (written by ob_scan.py) plus a fixed floor that is guarded whatever it says.
OB_ALLOW_CORE_EDIT=1 lifts the core/vendor part for one session; the kit's own files stay protected.
Shell writes (sed -i, cp, patch, ...) into the same paths are handled by guard_bash.py, which asks instead."""
from __future__ import annotations

import json
import os
from pathlib import Path

FLOOR = ("src-core", "src", "src-db", "src-wad", "src-trl", "modules_core", "lib", "build.xml")
KIT_SELF = (".openbravo-kit/bin", ".openbravo-kit/guard.json", ".openbravo-kit/config.json", ".openbravo-kit/rules.md",
            ".openbravo-kit/agent-notes", ".openbravo-kit/run/installed.json",  # not all of run/: hook-errors.log is the user's
            ".openbravo-kit/run/core-baseline.json", ".openbravo-kit/run/guard-baseline.json",  # change detection state
            ".openbravo-kit/browser", ".openbravo-kit/run/browser-ob-browser.json",  # what the browser check reads
            ".openbravo-kit/run/browser-ob-pos-browser.json", ".mcp.json",
            ".claude/settings.json", ".claude/settings.local.json", "CLAUDE.local.md",
            ".codex/hooks.json", ".codex/config.toml", ".codex/rules", ".agents/hooks.json", ".agents/rules")


def ob_root(project):
    """The Openbravo root the kit at `project` serves (the same folder, except in the v1 layout)."""
    try:
        ob = json.loads(Path(project, ".openbravo-kit/config.json").read_text()).get("openbravo_root")
    except (OSError, ValueError, AttributeError):
        ob = None
    return os.path.realpath(ob or project)


def always_guarded(project):
    """(kit self-protection, core floor) entries for the instance at `project`, independent of guard.json."""
    project, ob = os.path.realpath(project), ob_root(project)
    kit = [{"path": os.path.join(project, f), "reason": "the kit's own guard and the agents' hook/rules files are "
            "changed by install.py only"} for f in KIT_SELF]
    # also under the kit's own folder: openbravo_root comes from config.json, which must not be able to move the floor
    floor = [{"path": os.path.join(root, f), "reason": "Openbravo core (always protected)"}
             for root in dict.fromkeys((project, ob)) for f in FLOOR]
    return kit, floor


def match(path, entries):
    real = os.path.realpath(path)
    for e in entries:
        base = e["path"].rstrip(os.sep)
        if real == base or real.startswith(base + os.sep):
            return e["reason"]
    return None


def blocked_reason(path, entries, project=None, allow_core=False):
    kit, floor = always_guarded(project) if project else ([], [])
    return match(path, kit) or (None if allow_core else match(path, floor + list(entries)))
