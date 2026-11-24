#!/usr/bin/env python3
"""Install the Openbravo Claude starter pack into an instance and run the first scan.

  python3 install.py <instance root> [--custom-prefix PREFIX ...] [--catalina-home DIR] [--java-home DIR]
                     [--server-mode standalone|eclipse] [--custom PATH ...] [--openbravo PATH]

--server-mode: who runs Tomcat. standalone = Claude builds, starts and restarts it (no Eclipse needed); eclipse = Eclipse's
server runs it and Claude never starts/stops it. Asked interactively when not given; change later with
`ob_deploy.py mode`.

One install = one instance: install into the Openbravo root (folder with src-core/ and build.xml) and start `claude` there.
Repos that modules/ links into are found automatically. --custom/--openbravo keep the v1 layout working.

Everything written is local to you: the rules import goes to CLAUDE.local.md, hooks and permissions to
.claude/settings.local.json, and the kit's paths are added to .git/info/exclude (never to a tracked .gitignore).
Safe to rerun: pack files are refreshed; your settings, module-roles.md and docs/ob/ notes are merged, never replaced.
"""
import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT_SRC = Path(__file__).resolve().parent / "template"
KIT_SRC, SKILLS_SRC, AGENTS_SRC = ROOT_SRC / "kit", ROOT_SRC / "skills", ROOT_SRC / "agents"
IMPORT_LINE = "@.openbravo-kit/rules.md"
OLD_IMPORT_LINE = "@.claude/openbravo/rules.md"
_SCRIPTS = ("guard_core", "guard_bash", "ob_sync", "ob_status")
GUARD_CMD, BASH_GUARD_CMD, SYNC_CMD, STATUS_CMD = (
    f'python3 "$CLAUDE_PROJECT_DIR/.openbravo-kit/bin/{s}.py"' for s in _SCRIPTS)
HOOKS = [("PreToolUse", "Edit|Write|MultiEdit|NotebookEdit", GUARD_CMD),
         ("PreToolUse", "Bash", BASH_GUARD_CMD),
         ("PostToolUse", "Edit|Write|MultiEdit", SYNC_CMD),
         ("SessionStart", "startup|resume", STATUS_CMD)]  # reminds until /ob-start is finished
# DB-changing ant targets are deliberately absent: the Bash guard asks for them every time (also via ob_deploy.py ant).
ALLOW = ["Bash(python3 .openbravo-kit/bin/ob_scan.py:*)", "Bash(python3 .openbravo-kit/bin/ob_deploy.py:*)",
         "Bash(python3 .openbravo-kit/bin/ob_setup.py check:*)", "Bash(python3 .openbravo-kit/bin/ob_setup.py export:*)",
         "Bash(python3 .openbravo-kit/bin/ob_eclipse.py check:*)", "Bash(python3 .openbravo-kit/bin/ob_status.py:*)",
         "Bash(ant smartbuild:*)", "Bash(ant compile.development:*)", "Bash(ant compile.web:*)"]
# every hook command / allow entry an older kit wrote; later layouts extend these
LEGACY_COMMANDS = [f'python3 "$CLAUDE_PROJECT_DIR/.claude/openbravo/bin/{s}.py"' for s in _SCRIPTS]
LEGACY_ALLOW = ["Bash(ant export.database:*)", "Bash(ant update.database:*)"] + [  # v1 granted these two
    a.replace(".openbravo-kit", ".claude/openbravo") for a in ALLOW if "openbravo-kit" in a]
LOCAL_PATHS = [".openbravo-kit/", ".claude/skills/ob-*/", ".claude/agents/ob-*.md", ".claude/settings.local.json",
               "docs/ob/", "CLAUDE.local.md"]
ARCH_STUB = """# Architecture notes (local, yours)

<!-- ob:generated:start -->
(filled in by /ob-map)
<!-- ob:generated:end -->

## Project context
Filled in with /ob-start. Never put passwords, tokens or keys here.
### Version and stack
### Branches and tickets
### Environments and delivery
### Local data and test setup
### Terms
### Team conventions

## Notes
Write anything here: decisions, gotchas, who owns what. The scanner only rewrites the generated block above.
"""


def is_ob_root(p):
    return (p / "src-core").is_dir() and (p / "build.xml").is_file()


def has_modules(p):
    return any((c / "src-db/database/sourcedata/AD_MODULE.xml").is_file() for c in p.iterdir() if c.is_dir())


def merge_settings(path, extra_dirs):
    s = json.loads(path.read_text()) if path.is_file() else {}
    perms = s.setdefault("permissions", {})
    allow = perms.setdefault("allow", [])
    allow[:] = [a for a in allow if a not in LEGACY_ALLOW]
    allow += [a for a in ALLOW if a not in allow]
    dirs = perms.setdefault("additionalDirectories", [])
    dirs += [d for d in extra_dirs if d not in dirs]
    for event, matcher, cmd in HOOKS:
        entries = s.setdefault("hooks", {}).setdefault(event, [])
        if not any(h.get("command") == cmd for e in entries for h in e.get("hooks", [])):
            entries.append({"matcher": matcher, "hooks": [{"type": "command", "command": cmd}]})
    path.write_text(json.dumps(s, indent=2) + "\n")


def drop_legacy(path, shared=False):
    """Remove the hooks/permissions older kits wrote (v1: settings.json, v2: .claude/openbravo paths); returns True if changed.
    v1 also left them in the shared settings.json, where they would run every hook twice."""
    if not path.is_file():
        return False
    s = json.loads(path.read_text())
    before = json.dumps(s, sort_keys=True)
    old = set(LEGACY_COMMANDS)
    allow = s.get("permissions", {}).get("allow")
    drop = LEGACY_ALLOW + (ALLOW if shared else [])  # the shared settings.json never holds kit entries
    if allow is not None:
        allow[:] = [a for a in allow if a not in drop]
    for event, entries in list(s.get("hooks", {}).items()):
        for e in entries:
            e["hooks"] = [h for h in e.get("hooks", []) if h.get("command") not in old]
        s["hooks"][event] = [e for e in entries if e.get("hooks")]
        if not s["hooks"][event]:
            del s["hooks"][event]
    if json.dumps(s, sort_keys=True) == before:
        return False
    path.write_text(json.dumps(s, indent=2) + "\n")
    return True


def migrate_v2(ws):
    """Move a v2 install (.claude/openbravo) to .openbravo-kit. Safe to rerun at any point; True if anything changed."""
    old, new, changed = ws / ".claude/openbravo", ws / ".openbravo-kit", False
    if old.is_dir() and not new.exists():
        old.rename(new)
        changed = True
    elif old.is_dir():
        moved = False
        for f in sorted(p for p in old.rglob("*") if p.is_file()):
            t = new / f.relative_to(old)
            if not t.exists():
                t.parent.mkdir(parents=True, exist_ok=True)
                f.rename(t)
                changed = moved = True
        if moved:
            print(f"NOTE: {old} left in place (both kit folders existed); files missing from {new} were moved. Delete it once checked.")
    for name in ("settings.json", "settings.local.json"):
        changed |= drop_legacy(ws / ".claude" / name, shared=name == "settings.json")
    cl = ws / "CLAUDE.local.md"
    if cl.is_file() and OLD_IMPORT_LINE in cl.read_text():
        lines = [l for l in cl.read_text().splitlines() if l.strip() != OLD_IMPORT_LINE]
        if IMPORT_LINE not in lines:
            lines.append(IMPORT_LINE)
        cl.write_text("\n".join(lines) + "\n")
        changed = True
    return changed


def git_exclude(ws):
    """Add the kit's local paths to .git/info/exclude of the repo containing ws (if any). Returns the file or None."""
    def git(*args):
        r = subprocess.run(["git", "-C", str(ws), *args], capture_output=True, text=True)
        return r.stdout.strip() if r.returncode == 0 else None
    top = git("rev-parse", "--show-toplevel")
    excl = git("rev-parse", "--git-path", "info/exclude")
    if not top or not excl:
        return None
    excl = Path(excl) if Path(excl).is_absolute() else ws / excl
    prefix = "" if Path(top).resolve() == ws else str(ws.relative_to(Path(top).resolve())) + "/"
    lines = excl.read_text().splitlines() if excl.is_file() else []
    want = [f"/{prefix}{p}" for p in LOCAL_PATHS]
    new = [w for w in want if w not in lines]
    if new:
        excl.parent.mkdir(parents=True, exist_ok=True)
        if "# openbravo-claude-starter (local files)" not in lines:
            new.insert(0, "# openbravo-claude-starter (local files)")
        excl.write_text("\n".join(lines + new) + "\n")
    return excl


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("workspace", nargs="?", default=".")
    ap.add_argument("--custom", action="append", default=[])
    ap.add_argument("--openbravo")
    ap.add_argument("--custom-prefix", action="append", default=[])
    ap.add_argument("--catalina-home", help="Tomcat this instance deploys to (else $CATALINA_HOME)")
    ap.add_argument("--catalina-base")
    ap.add_argument("--java-home", help="JDK for ant/Tomcat (else $JAVA_HOME)")
    ap.add_argument("--server-mode", choices=["standalone", "eclipse"],
                    help="who runs Tomcat (asked when omitted in a terminal; default standalone)")
    a = ap.parse_args()
    ws = Path(a.workspace).resolve()
    if not ws.is_dir():
        sys.exit(f"Not a directory: {ws}")

    custom = [str(Path(c).resolve()) for c in a.custom]
    ob = str(Path(a.openbravo).resolve()) if a.openbravo else None
    if not custom and not ob:
        if is_ob_root(ws):
            ob = str(ws)
        elif has_modules(ws):
            custom = [str(ws)]
        else:
            sys.exit("Could not tell what this workspace is. Pass --custom <modules repo> and/or --openbravo <OB root>.")

    dest, kit = ws / ".claude", ws / ".openbravo-kit"
    if migrate_v2(ws):
        print("Migrated the v2 install: .claude/openbravo -> .openbravo-kit.")
    for srcdir, outdir in ((KIT_SRC, kit), (SKILLS_SRC, dest / "skills"), (AGENTS_SRC, dest / "agents")):
        for src in srcdir.rglob("*"):
            if src.is_file() and "__pycache__" not in src.parts:
                out = outdir / src.relative_to(srcdir)
                out.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, out)
    roles = kit / "module-roles.md"
    if not roles.exists():
        roles.write_text("# Custom module roles\n\nFilled in by /ob-map. Edit freely; the scanner never overwrites this file.\n")
    (ws / "docs/ob/changes").mkdir(parents=True, exist_ok=True)
    arch = ws / "docs/ob/architecture.md"
    if not arch.exists():
        arch.write_text(ARCH_STUB)

    local_settings = dest / "settings.local.json"
    outside = [p for p in custom + ([ob] if ob else []) if not Path(p).is_relative_to(ws)]
    merge_settings(local_settings, outside)

    claude_local = ws / "CLAUDE.local.md"
    shared = (ws / "CLAUDE.md").read_text() if (ws / "CLAUDE.md").is_file() else ""
    text = claude_local.read_text() if claude_local.is_file() else ""
    if IMPORT_LINE not in text and IMPORT_LINE not in shared:
        claude_local.write_text(text + ("\n" if text and not text.endswith("\n") else "") + IMPORT_LINE + "\n")
    if OLD_IMPORT_LINE in shared:
        print(f"NOTE: CLAUDE.md still has the old line {OLD_IMPORT_LINE} (v1 install); the path is dead now, remove it "
              "(left untouched because CLAUDE.md may be shared).")

    excl = git_exclude(ws)
    if excl:
        print(f"Kit files are excluded from git via {excl} (local only).")

    cmd = [sys.executable, str(kit / "bin/ob_scan.py")]
    for c in custom:
        cmd += ["--custom", c]
    if ob:
        cmd += ["--openbravo", ob]
    for p in a.custom_prefix:
        cmd += ["--custom-prefix", p]
    for flag in ("catalina_home", "catalina_base", "java_home"):
        if getattr(a, flag):
            cmd += ["--" + flag.replace("_", "-"), str(Path(getattr(a, flag)).resolve())]
    subprocess.run(cmd, check=True)
    # repos that modules/ links into live outside the workspace: let Claude read (and, if custom, edit) them
    cfg_file = kit / "config.json"
    cfg = json.loads(cfg_file.read_text())
    sys.path.insert(0, str(kit / "bin"))
    import ob_instance  # noqa: E402  (the copy just installed)
    mode = a.server_mode or cfg.get("server_mode")
    if not mode:
        if sys.stdin.isatty():
            mode = ob_instance.ask_server_mode("standalone")
        else:
            mode = "standalone"
            print("server_mode: standalone (no terminal to ask; change with `ob_deploy.py mode eclipse`).")
    if mode != cfg.get("server_mode"):
        cfg["server_mode"] = mode
        if cfg.get("instance"):
            cfg["tomcat"] = ob_instance.runtime(cfg, cfg["instance"])
    cfg.setdefault("agents", ["claude"])  # saved last: absent/incomplete means the install can be resumed
    cfg_file.write_text(json.dumps(cfg, indent=2))
    print(f"server_mode: {mode} ({ob_instance.SERVER_MODES[mode]})")
    repo_dirs = [p for p in (cfg.get("repos") or {}) if not Path(p).is_relative_to(ws)]
    if repo_dirs:
        merge_settings(local_settings, repo_dirs)
    print(f"\nInstalled into {kit} (skills and agents in {dest}).\nNext: cd {ws} && claude, then run /ob-start: it maps the modules, checks the"
          " environment, gets the first build running and records the project context, resuming where it left off.\nThe edit guard is active; OB_ALLOW_CORE_EDIT=1 before starting claude "
          "unblocks Edit/Write on core (shell writes and destructive commands still ask).")


if __name__ == "__main__":
    main()
