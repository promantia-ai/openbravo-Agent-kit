#!/usr/bin/env python3
"""PostToolUse hook (Edit|Write|MultiEdit): when a file under <custom module>/web/<x>/** changes, copy it to
WebContent/web/<x>/** and to the live webapp (the same mapping as ant build.web.folder.base), then tell Claude
whether a browser reload is enough or Tomcat must restart. Never builds, never restarts, never fails the edit."""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ob_deploy  # noqa: E402


def handle(path, cfg):
    real = os.path.realpath(path)
    for _, mod_real, pkg in ob_deploy.custom_modules(cfg):
        if real.startswith(mod_real.rstrip(os.sep) + os.sep):
            rel = os.path.relpath(real, mod_real)
            kind = ob_deploy.classify(rel)
            if kind == "web":
                rt = ob_deploy.live_runtime(cfg)
                copied = ob_deploy.sync_one(cfg, real, rel, rt)
                if not copied:
                    return f"{pkg}/{rel} not synced: WebContent/web is missing (run a first build)."
                live = any(not c.startswith(str(Path(cfg["openbravo_root"], "WebContent"))) for c in copied)
                where = ("WebContent and the live webapp" if live else
                         f"WebContent only (the live webapp belongs to another instance, {rt['live_webapp_foreign']})"
                         if rt.get("live_webapp_foreign") else "WebContent only (no live webapp found)")
                if (cfg.get("instance") or {}).get("deploy_mode") == "war":
                    return f"Synced {rel} to {where}, but deploy.mode=war: run /ob-deploy to rebuild the war."
                if pkg in (cfg.get("in_development") or []):
                    return f"Synced {rel} to {where}. {pkg} is In Development: reload the browser to see it."
                return (f"Synced {rel} to {where}. {pkg} is not In Development, so Openbravo serves cached JS: "
                        "Tomcat restart needed for it to show (/ob-deploy).")
            if kind in ("build", "db", "skin"):
                return f"{pkg}/{rel} is a {kind} change: run /ob-deploy when the change is complete."
            return None
    return None


def main():
    try:
        data = json.load(sys.stdin)
        ti = data.get("tool_input") or {}
        path = ti.get("file_path")
        cfg = ob_deploy.load_cfg()
        if not path or not cfg.get("openbravo_root"):
            return 0
        if not os.path.isabs(path):
            path = os.path.join(data.get("cwd") or os.getcwd(), path)
        msg = handle(path, cfg)
    except Exception as e:  # a sync problem must never break editing
        msg = f"ob_sync skipped: {e.__class__.__name__}: {e}"
    if msg:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": msg}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
