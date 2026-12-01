#!/usr/bin/env python3
"""Install the Openbravo Agent Kit into an instance and run the first scan.

  python3 install.py --global [--agent claude|codex|antigravity ...]
  python3 install.py <instance root> [--agent claude|codex|antigravity ...] [--yes] [--allow-unguarded]
                     [--browser | --no-browser]
                     [--custom-prefix PREFIX ...] [--catalina-home DIR] [--java-home DIR]
                     [--server-mode standalone|eclipse] [--profile FILE] [--custom PATH ...] [--openbravo PATH]
                     [--require NAME=VERSION ...] [--ant-home DIR]

--require: the versions this project needs, as the developer knows them (java=11, ant=1.10, tomcat=9.0,
postgresql=10, node=20; partial versions name a release line). Recorded in config.json; the doctor compares what is
installed and gives the fix, and `ob_runtimes.py install` downloads JDK, ant, Tomcat or node into ~/tools/ob-runtimes.
A setup profile's JDK and Tomcat versions are used when none are given. --ant-home: the ant to build with.

--global: once per machine, no instance needed. Adds the /ob-install command ($ob-install in Codex) to each agent's
user-level skills, pointing at this kit folder: the agents given with --agent, else every agent whose folder is in your
home (~/.claude, ~/.codex, ~/.gemini). /ob-install takes the flags below and runs this script for the current instance.
Rerun it after moving the kit folder.

--agent: the agents this instance is set up for (repeat for several). Agents newly listed are added; recorded agents not
listed are removed after a confirmation listing what goes (--yes skips it). No --agent keeps the recorded set; a first
install asks in a terminal (claude without one). --allow-unguarded installs an agent whose hook file cannot be written
(tracked in git, or a conflicting Codex table) without its guards, and also runs Codex's browser without the kit's
guard (on every rerun without the flag, Codex's browser is removed again).

--server-mode: who runs Tomcat. standalone = the agent builds, starts and restarts it (no Eclipse needed); eclipse =
Eclipse's server runs it and the agent never starts/stops it. Asked interactively when not given; change later with
`ob_deploy.py mode`.

--profile: a setup profile from a colleague's instance (`ob_setup.py profile export`). Copied to .openbravo-kit/ob-profile.json;
its custom prefixes and server mode are used unless given here. /ob-start then applies the rest (repos, links, properties, notes).

One install = one instance: install into the Openbravo root (folder with src-core/ and build.xml) and start the agent
there. Repos that modules/ links into are found automatically. --custom/--openbravo keep the v1 layout working.

Everything written is local to you: each agent's files are merged (never replaced, never a git-tracked file) and the
kit's paths are added to .git/info/exclude (never to a tracked .gitignore). Safe to rerun: pack files are refreshed;
your settings, module-roles.md and docs/ob/ notes are merged, never replaced. An interrupted run finishes on rerun.
"""
import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

if sys.version_info < (3, 9):  # before the kit's modules load: they need 3.9
    sys.exit(f"The kit needs Python 3.9 or newer; this is {sys.version.split()[0]} ({sys.executable}). Install a newer "
             "python3 (Ubuntu/Debian: sudo apt install python3) and rerun with it.")

ROOT_SRC = Path(__file__).resolve().parent / "template"
KIT_SRC = ROOT_SRC / "kit"
IMPORT_LINE = "@.openbravo-kit/rules.md"
OLD_IMPORT_LINE = "@.claude/openbravo/rules.md"
_SCRIPTS = ("guard_core", "guard_bash", "ob_sync", "ob_status")
sys.path.insert(0, str(KIT_SRC / "bin"))
import ob_agents  # noqa: E402  (each agent's layer; the Claude entries below come from it)
import ob_browser  # noqa: E402
import ob_runtimes  # noqa: E402
from ob_agents import AGENTS  # noqa: E402


def hook_command(event):
    return ob_agents.hook_command("claude", event)


ALLOW = ob_agents.ALLOW  # DB-changing ant targets are absent: the shell guard asks for them every time
# every hook command / allow entry an older kit wrote; later layouts extend these
LEGACY_COMMANDS = [f'python3 "$CLAUDE_PROJECT_DIR/{d}/bin/{s}.py"' for d in (".claude/openbravo", ".openbravo-kit")
                   for s in _SCRIPTS]  # v2, then the interim commands of the first .openbravo-kit layout
LEGACY_ALLOW = ["Bash(ant export.database:*)", "Bash(ant update.database:*)"] + [  # v1 granted these two
    a.replace(".openbravo-kit", ".claude/openbravo") for a in ALLOW if "openbravo-kit" in a]
SHARED_PATHS = [".openbravo-kit/", "docs/ob/"]  # every agent's own paths come from ob_agents.local_paths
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


def drop_legacy(path, shared=False):
    """Remove the hooks/permissions older kits wrote (v1: settings.json, v2: .claude/openbravo paths); returns True if changed.
    v1 also left them in the shared settings.json, where they would run every hook twice."""
    if not path.is_file():
        return False
    try:
        s = json.loads(path.read_text())
    except ValueError:  # left as it is: installing or removing that agent names the file to fix
        return False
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


def manifest(ws):
    f = ws / ob_agents.MANIFEST
    return json.loads(f.read_text()) if f.is_file() else None


def has_claude_layer(ws):
    """A Claude layer a v2 (or interrupted) install left: its kit folder, skills, or kit entries in its local files."""
    return ((ws / ".claude/openbravo").is_dir() or (ws / ".claude/skills/ob-start").is_dir()
            or any(re.search(r"\.openbravo-kit|\.claude/openbravo", f.read_text())
                   for f in (ws / ".claude/settings.local.json", ws / "CLAUDE.local.md") if f.is_file()))


def recorded_agents(ws):
    """The agents config.json lists. Without the list: v2 (Claude only) if a Claude layer is there, else nothing
    (a first install that failed or was interrupted)."""
    for d in (".openbravo-kit", ".claude/openbravo"):
        if (ws / d / "config.json").is_file():
            agents = json.loads((ws / d / "config.json").read_text()).get("agents")
            if agents is not None:
                return agents
    return ["claude"] if has_claude_layer(ws) else []


def ask_agents():
    while True:
        ans = input(f"Which agent(s) will you use in this instance? {', '.join(AGENTS)} [claude]: ").replace(",", " ")
        if not ans.split():
            return ["claude"]
        if all(a in AGENTS for a in ans.split()):
            return list(dict.fromkeys(ans.split()))
        print(f"Choose from: {', '.join(AGENTS)}.")


def confirm_removal(ws, desired, removed, yes):
    """List exactly what removing the agents deletes; exit with nothing changed unless confirmed."""
    man = manifest(ws) or {}
    keep = {r for n in desired for r in ob_agents.kit_files(n)}
    for n in removed:  # a v2 install has no manifest: its files are the kit's Claude files
        files = (man.get(n) or {}).get("files") or ob_agents.kit_files(n)
        entries = (man.get(n) or {}).get("entries") or [sh.rel for sh in ob_agents.shared_files(n, ws, {})]
        print(f"Removing {n} deletes:")
        for rel in sorted({re.sub(r"(/skills/[^/]+/).*", r"\1", r) for r in files if r not in keep}):
            print(f"  {rel}")
        print("and the kit's entries in: " + ", ".join(entries))
    print("Files you changed are kept and named; .openbravo-kit/ and docs/ob/ stay.")
    if yes:
        return
    if not sys.stdin.isatty():
        sys.exit("No terminal to confirm: rerun with --yes to remove them. Nothing was changed.")
    if input("Remove? [y/N]: ").strip().lower() not in ("y", "yes"):
        sys.exit("Nothing was changed.")


def switch_agents(ws, cfg, desired, removed, allow_unguarded):
    """Install the desired agents, then remove the others; returns the agents now installed ([] = none)."""
    if "claude" in removed and manifest(ws) is None:  # v2: record its Claude layer so removal knows what is the kit's
        ok, msgs = ob_agents.install_agent("claude", ws, cfg)
        if not ok:
            print("\n".join(msgs))
            sys.exit("Stopped: the v2 Claude layer cannot be read, so nothing was removed or added. Fix the above and rerun.")
    failed = []
    for n in desired:
        ok, msgs = ob_agents.install_agent(n, ws, cfg, allow_unguarded)
        if msgs:
            print("\n".join(msgs))
        if not ok:
            failed.append(n)
    if failed and removed:  # never leave the developer without the agent they had
        print(f"Nothing removed: {', '.join(removed)} stays installed because {', '.join(failed)} was not.")
        return [n for n in desired if n not in failed] + removed, failed
    for n in removed:
        msgs = ob_agents.remove_agent(n, ws, cfg, set(desired))
        if msgs:
            print("\n".join(msgs))
        if msgs and msgs[-1].endswith("nothing was changed."):
            sys.exit(f"Stopped before recording the agents; fix the above and rerun to finish removing {n}.")
    return [n for n in desired if n not in failed], failed


def setup_browser(cfg, a, desired):
    """Decide cfg["browser"]["enabled"] (flag, kept choice, or a question in a terminal), find npx, download the browsers."""
    b = cfg.setdefault("browser", {})
    if a.no_browser:
        want = False
    elif a.browser:
        want = True
    elif "enabled" in b:
        want = b["enabled"]
    elif sys.stdin.isatty():
        want = input("Set up a browser for the agent? [Y/n]: ").strip().lower() not in ("n", "no")
    else:
        want = False
        print("Browser: off (no terminal to ask); rerun with --browser to add it.")
    npx = ob_browser.find_npx() if want else None
    if want and not npx:
        want = False
        print("Browser skipped: install node 20+ (npx) and rerun with --browser.")
    b["enabled"] = want
    b["npx"] = npx
    b["codex_unguarded"] = bool(a.allow_unguarded and "codex" in desired)  # only while the flag is given
    if not want:
        return
    if b["codex_unguarded"]:
        print("Codex's browser runs without the kit's guard (--allow-unguarded).")
    print("\n".join(ob_browser.install_browsers(cfg)))


GLOBAL_SKILLS = {"claude": "~/.claude/skills", "codex": "~/.agents/skills", "antigravity": "~/.gemini/config/skills"}
AGENT_HOMES = {"claude": "~/.claude", "codex": "~/.codex", "antigravity": "~/.gemini"}


def install_global(agents):
    """--global: the /ob-install skill in each agent's user-level skills, pointing at this kit folder."""
    agents = agents or [n for n in AGENTS if Path(AGENT_HOMES[n]).expanduser().is_dir()] or ["claude"]
    text = (ROOT_SRC / "global/ob-install/SKILL.md").read_text().replace("{{KIT}}", str(ROOT_SRC.parent))
    for n in dict.fromkeys(agents):
        dest = Path(GLOBAL_SKILLS[n]).expanduser() / "ob-install/SKILL.md"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text)
        print(f"{n}: /ob-install added ({dest})")
    print("\nNext, in each Openbravo instance: start the agent there and type /ob-install ($ob-install in Codex), "
          "with install.py's flags if you want (`/ob-install --help` lists them).")


def preflight(cfg):
    """After install: the prerequisites against the versions asked for, and tools not found at all. Warnings only:
    they do not have to work yet (/ob-start and the doctor help)."""
    missing = [t for t in ("git", "psql", "pg_restore") if not shutil.which(t)]
    if not ob_runtimes.found("ant", cfg):
        missing.append("ant")
    if not ob_runtimes.found("java", cfg):
        missing.append("a JDK")
    if not sys.platform.startswith("linux"):
        print(f"\nNOTE: the kit is made for Linux; on {sys.platform} Tomcat detection and some checks do not work.")
    ok, probs = ob_runtimes.report(cfg, cfg.get("requirements") or {}, kit_bin=".openbravo-kit/bin")
    if missing or probs:
        print("\nPrerequisites to sort out (/ob-start helps; `python3 .openbravo-kit/bin/ob_runtimes.py check` lists them):")
        for m in missing:
            print(f"  - {m}: not found")
        for x in probs:
            print("  - " + x)
    elif ok:
        print("\nPrerequisites: " + "; ".join(ok))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("workspace", nargs="?", default=".")
    ap.add_argument("--global", dest="global_", action="store_true",
                    help="once per machine: add the /ob-install command to the agents' user-level skills")
    ap.add_argument("--custom", action="append", default=[])
    ap.add_argument("--openbravo")
    ap.add_argument("--custom-prefix", action="append", default=[])
    ap.add_argument("--catalina-home", help="Tomcat this instance deploys to (else $CATALINA_HOME)")
    ap.add_argument("--catalina-base")
    ap.add_argument("--java-home", help="JDK for ant/Tomcat (else $JAVA_HOME)")
    ap.add_argument("--ant-home", help="ant to build with (else the one on PATH)")
    ap.add_argument("--require", action="append", default=[], metavar="NAME=VERSION",
                    help="a version the project needs: java=11, ant=1.10, tomcat=9.0, postgresql=10, node=20 (repeatable)")
    ap.add_argument("--server-mode", choices=["standalone", "eclipse"],
                    help="who runs Tomcat (asked when omitted in a terminal; default standalone)")
    ap.add_argument("--profile", help="setup profile from a colleague's instance; /ob-start applies it")
    ap.add_argument("--agent", action="append", choices=AGENTS, help="agent to set up (repeatable; see above)")
    ap.add_argument("--yes", action="store_true", help="remove unlisted agents without asking")
    ap.add_argument("--browser", action="store_true", help="set up a Playwright browser for the agent")
    ap.add_argument("--no-browser", action="store_true", help="no browser for the agent")
    ap.add_argument("--allow-unguarded", action="store_true",
                    help="install an agent even when its safety hooks cannot be written; also runs Codex's browser "
                         "without the kit's guard")
    a = ap.parse_args()
    if a.global_:
        return install_global(a.agent)
    ws = Path(a.workspace).resolve()
    if not ws.is_dir():
        sys.exit(f"Not a directory: {ws}")
    try:
        requires = ob_runtimes.parse_requires(a.require)
    except ValueError as e:
        sys.exit(f"{e}; nothing was changed.")
    if a.ant_home and not Path(a.ant_home, "bin/ant").is_file():
        sys.exit(f"--ant-home {a.ant_home}: no bin/ant there; nothing was changed.")
    profile = None
    if a.profile:  # checked before anything is written
        try:
            profile = json.loads(Path(a.profile).read_text())
        except (OSError, ValueError) as e:
            sys.exit(f"Cannot read the setup profile {a.profile}: {e}")
        if not isinstance(profile, dict) or profile.get("kit_profile") != 1:
            sys.exit(f"{a.profile} is not a setup profile (made by `ob_setup.py profile export`); nothing was changed.")
        a.custom_prefix = a.custom_prefix or [p for p in profile.get("custom_prefixes") or [] if isinstance(p, str)]
        if not a.server_mode and profile.get("server_mode") in ("standalone", "eclipse"):
            a.server_mode = profile["server_mode"]
        for name, v in ob_runtimes.from_profile(profile).items():  # the colleague's versions; --require wins
            requires.setdefault(name, v)
    if re.search(r"[\"'`\\$]", str(ws)):  # the agents' hook commands are shell strings (ob_agents.hook_command)
        sys.exit(f"The instance path {ws} has a character the agents' hook commands cannot carry (' \" ` \\ $). "
                 "Rename or move the folder and rerun; nothing was changed.")
    recorded = recorded_agents(ws)
    desired = list(dict.fromkeys(a.agent or recorded)) or (ask_agents() if sys.stdin.isatty() else ["claude"])
    removed = [n for n in AGENTS if n in set(recorded) | set(manifest(ws) or {}) and n not in desired]
    if removed:  # asked before anything is written
        confirm_removal(ws, desired, removed, a.yes)

    custom = [str(Path(c).resolve()) for c in a.custom]
    ob = str(Path(a.openbravo).resolve()) if a.openbravo else None
    if not custom and not ob:
        if is_ob_root(ws):
            ob = str(ws)
        elif has_modules(ws):
            custom = [str(ws)]
        else:
            sys.exit("Could not tell what this workspace is. Pass --custom <modules repo> and/or --openbravo <OB root>.")

    kit = ws / ".openbravo-kit"
    if migrate_v2(ws):
        print("Migrated the v2 install: .claude/openbravo -> .openbravo-kit.")
    for base, dest in ((KIT_SRC, kit), (ROOT_SRC / "agents", kit / "agents")):  # agents/: helper prompts any agent can follow itself
        for src in base.rglob("*"):
            # browser/: profiles and snapshots of a browser run from the source checkout, never copied into an instance
            if src.is_file() and "__pycache__" not in src.parts and src.relative_to(base).parts[0] != "browser":
                out = dest / src.relative_to(base)
                out.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, out)
    if profile and Path(a.profile).resolve() != (kit / "ob-profile.json").resolve():
        shutil.copyfile(a.profile, kit / "ob-profile.json")
    roles = kit / "module-roles.md"
    if not roles.exists():
        roles.write_text("# Custom module roles\n\nFilled in by /ob-map. Edit freely; the scanner never overwrites this file.\n")
    (ws / "docs/ob/changes").mkdir(parents=True, exist_ok=True)
    arch = ws / "docs/ob/architecture.md"
    if not arch.exists():
        arch.write_text(ARCH_STUB)

    shared = (ws / "CLAUDE.md").read_text() if (ws / "CLAUDE.md").is_file() else ""
    if OLD_IMPORT_LINE in shared:
        print(f"NOTE: CLAUDE.md still has the old line {OLD_IMPORT_LINE} (v1 install); the path is dead now, remove it "
              "(left untouched because CLAUDE.md may be shared).")

    excl = ob_agents.git_exclude(ws, SHARED_PATHS)
    if excl:
        print(f"Kit files are excluded from git via {excl} (local only).")

    # The developer's settings go into config.json first: the scan then only applies them, so it never asks for the
    # terminal ob_scan.py wants before it widens the guard (install.py may run without one).
    import ob_instance  # noqa: E402
    cfg_file = kit / "config.json"
    cfg = json.loads(cfg_file.read_text()) if cfg_file.is_file() else {}
    if custom:
        cfg["custom_roots"] = custom
    if ob:
        cfg["openbravo_root"] = ob
    if a.custom_prefix:
        cfg["custom_prefixes"] = a.custom_prefix
    if requires:
        cfg["requirements"] = {**(cfg.get("requirements") or {}), **requires}
    if a.ant_home:
        cfg.setdefault("runtimes", {})["ant_home"] = str(Path(a.ant_home).resolve())
    cli = {f: str(Path(getattr(a, f)).resolve())
           for f in ("catalina_home", "catalina_base", "java_home") if getattr(a, f)}
    if cli and cfg.get("openbravo_root"):
        cfg["tomcat"] = ob_instance.runtime(cfg, ob_instance.instance_settings(cfg["openbravo_root"]), cli)
    cfg_file.write_text(json.dumps(cfg, indent=2))
    try:
        subprocess.run([sys.executable, str(kit / "bin/ob_scan.py")], check=True)
    except subprocess.CalledProcessError:
        sys.exit("The scan failed (see above): fix that and rerun install.py. Until it finishes, the agent's guards are "
                 "off (an upgrade removes the old hooks before the new ones are written).")
    cfg = json.loads(cfg_file.read_text())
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
    cfg_file.write_text(json.dumps(cfg, indent=2))
    print(f"server_mode: {mode} ({ob_instance.SERVER_MODES[mode]})")
    setup_browser(cfg, a, desired)
    cfg_file.write_text(json.dumps(cfg, indent=2))
    agents, failed = switch_agents(ws, cfg, desired, removed, a.allow_unguarded)
    if not agents:
        sys.exit("No agent installed; fix the above and rerun.")
    cfg["agents"] = agents  # saved last: until then a rerun finishes the switch
    cfg_file.write_text(json.dumps(cfg, indent=2))
    ob_agents.register_instance(ws)
    print(f"\nInstalled into {kit} for {', '.join(agents)}.\nNext: start the agent in {ws} and run /ob-start ($ob-start in"
          " Codex): " + ("it applies the setup profile (repos, module links, properties, notes), then" if profile else "it maps the modules,")
          + " checks the environment, gets the first build running and records the project context, resuming where it left off.\nThe edit guard is active; OB_ALLOW_CORE_EDIT=1 before starting the agent"
          " unblocks edits on core (shell writes and destructive commands still stop).")
    print("Restart any running agent session in this instance.")
    preflight(cfg)
    if failed:
        sys.exit(f"Not installed: {', '.join(failed)} (see above).")


if __name__ == "__main__":
    main()
