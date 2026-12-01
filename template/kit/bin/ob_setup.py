#!/usr/bin/env python3
"""Set up / check an Openbravo dev instance. Detects and reports; only non-destructive changes are made, and only with --apply.

  ob_setup.py check                         doctor: JDK/ant/Tomcat/DB/properties/links, with the fix for each problem
  ob_setup.py link <repo or folder>... [--list FILE] [--repair-only] [--apply]
                                            symlink modules from repos into modules/ (by javapackage); dry run by default.
                                            Broken links (instance copied from another machine) are repaired to the
                                            repo copy whose path ends like the old target; --repair-only adds nothing new
  ob_setup.py export [--out FILE]           write the current modules/ links to a list file (reusable with link --list)
  ob_setup.py profile export [--out FILE]   write this setup (repos by remote URL + branch, module links, repo roles, setup
                                            properties, notes) to one JSON file; no passwords, hosts or local paths
  ob_setup.py profile apply [FILE] [--repos-dir DIR]... [--dump FILE] [--apply]
                                            reproduce that setup here: find the repos under DIR by remote URL, link the
                                            modules, set the properties, fill empty notes; prints clone/checkout, rescan,
                                            DB and build steps. Dry run by default; never overwrites
  ob_setup.py properties --set KEY=VALUE... [--apply]
                                            change Openbravo.properties keys (backup first); dry run by default
  ob_setup.py templates [--apply]           create missing config files from config/*.template (what `ant setup` does
                                            first; for releases whose ant setup is interactive only). Never overwrites
  ob_setup.py pgpass [--apply]              add bbdd.user/bbdd.password to ~/.pgpass ($PGPASSFILE) so createdb, pg_restore
                                            and psql run without a password prompt (the agent's shell cannot answer one)
  ob_setup.py commands [--dump FILE]        print the setup, DB create/restore and first-build commands, in order (never runs them)

Anything that replaces or deletes (repointing a link, dropping a DB, update.database) is printed as a command for
the agent to run through Bash, where the safety hook asks the user.
"""
import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from argparse import Namespace
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import guard_bash  # noqa: E402
import ob_agents  # noqa: E402
import ob_browser  # noqa: E402
import ob_deploy  # noqa: E402
import ob_hook  # noqa: E402
import ob_instance  # noqa: E402
import ob_scan  # noqa: E402
import ob_status  # noqa: E402

MARKER = Path("src-db/database/sourcedata/AD_MODULE.xml")
SKIP = {".git", "build", "node_modules", "target", "WebContent", "src", "src-db", "web", "lib"}
# Build-log signatures of a JDK that does not fit the instance. (pattern, diagnosis)
BUILD_SIGNATURES = [
    (r"package javax\.(xml\.ws|jws|xml\.bind|activation)\b[^\n]*does not exist",
     "code uses JAX-WS/JAXB, which the JDK stopped shipping in Java 11: build with JDK 8 (or older, as the instance requires)"),
    (r"Unsupported major\.minor version|class file has wrong version|invalid (target|source) release",
     "a class or option needs a newer JDK than the one that ran the build"),
    (r"UnsupportedClassVersionError", "something was compiled for a newer Java than the one running it"),
    (r"symbol:\s+class \w+",
     "code uses a class that is not there: the module that defines it (or the table behind a generated entity) is "
     "missing, not linked, or on another branch; compare the custom repo branches above and check "
     "\"does not declare as dependencies\" in module-map.md"),
]


# what makes an agent load (or re-approve) its hook config
HOOK_FIX = {"claude": "restart the agent session in this instance",
            "codex": "trust this project in Codex, then run /hooks and approve the kit's hooks",
            "antigravity": "restart agy, or reopen the folder in Antigravity"}


# ------------------------------------------------------------------ helpers
def run(cmd, env=None, timeout=20):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=timeout)
        return r.returncode, (r.stdout + r.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, e.__class__.__name__


def java_version(java_home):
    exe = Path(java_home, "bin/java") if java_home else None
    if not exe or not exe.is_file():
        return None
    rc, out = run([str(exe), "-version"])
    m = re.search(r'version "([^"]+)"', out or "")
    return m.group(1) if m else None


def jdk_candidates(cfg):
    homes = {(cfg.get("tomcat") or {}).get("java_home"), os.environ.get("JAVA_HOME")}
    for root in ("/usr/lib/jvm", "/opt", "/usr/local", str(Path.home() / ".sdkman/candidates/java"), str(Path.home() / ".jdks")):
        try:
            children = list(Path(root).glob("*")) if Path(root).is_dir() else []
        except OSError:
            continue
        for p in children:
            try:
                if (p / "bin/javac").is_file():
                    homes.add(str(p))
            except OSError:  # unreadable folder (e.g. a root-owned /opt/tomcat)
                pass
    return sorted(h for h in homes if h and (Path(h) / "bin/java").is_file())


def tomcat_version(home):
    if not home:
        return None
    try:
        m = re.search(r"Apache Tomcat Version ([\d.]+)", Path(home, "RELEASE-NOTES").read_text(errors="ignore"))
        return m.group(1) if m else None
    except OSError:
        return None


def build_log_diagnosis(ob_root):
    logs = sorted(Path(ob_root).glob("*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
    run_dir = ob_deploy.HERE / "run"
    logs = sorted(list(run_dir.glob("ant-*.log")) if run_dir.is_dir() else [], key=lambda p: p.stat().st_mtime,
                  reverse=True)[:1] + logs
    for log in logs[:3]:
        txt = log.read_text(errors="ignore")[-2_000_000:]
        for rx, why in BUILD_SIGNATURES:
            m = re.search(rx, txt)
            if m:
                return log, len(re.findall(rx, txt)), m.group(0)[:120], why
    return None


def repo_state(repo):
    """'branch · N uncommitted · M behind origin/<default>' from local refs only (no fetch)."""
    g = ["git", "-C", str(repo)]
    if run(g + ["rev-parse", "--git-dir"])[0] != 0:
        return None
    rc, branch = run(g + ["symbolic-ref", "--short", "-q", "HEAD"])
    if rc != 0:
        rc, sha = run(g + ["rev-parse", "--short", "HEAD"])
        branch = f"detached at {sha}" if rc == 0 else "no commits"
    _, st = run(g + ["status", "--porcelain"])
    rc, default = run(g + ["symbolic-ref", "--short", "refs/remotes/origin/HEAD"])
    if rc != 0:
        default = next((d for d in ("origin/main", "origin/master")
                        if run(g + ["rev-parse", "--verify", "-q", d])[0] == 0), "")
    parts = [branch, f"{len(st.splitlines())} uncommitted" if st else "clean"]
    if default:
        _, behind = run(g + ["rev-list", "--count", f"HEAD..{default}"])
        parts.append(f"{behind} behind {default}")
    return " · ".join(parts)


def find_link_scripts(ob_root, repos):
    out = []
    for d in [Path(ob_root), Path(ob_root).parent, *map(Path, repos)]:
        for p in d.glob("*.sh") if d.is_dir() else []:
            if re.search(r"link", p.name, re.I):
                out.append(str(p))
    return sorted(set(out))


# ------------------------------------------------------------------ check
def foreign_paths(ob_root):
    """{config file: [paths]} for absolute paths into home folders that don't exist on this machine: an instance
    copied from another developer keeps their paths in generated config files (setup never rewrites existing ones)."""
    out = {}
    conf = Path(ob_root, "config")
    files = [f for f in sorted(conf.glob("*")) if f.is_file() and not f.name.endswith((".template", ".bak"))
             and (f.suffix in (".xml", ".wsdd") or f.name == "Openbravo.properties")]
    for f in files:
        try:
            txt = f.read_text(errors="ignore")
        except OSError:
            continue
        hits = sorted({m.group(0) for m in re.finditer(r"/(?:home|Users)/[^/\s\"'<>]+[^\s\"'<>]*", txt)
                       if not Path(*Path(m.group(0)).parts[:3]).exists()})
        if hits:
            out[f.name] = hits
    return out


def cmd_check(cfg, a):
    ob = cfg.get("openbravo_root")
    probs, ok = [], []
    if not ob or not ob_instance.is_ob_root(ob):
        print("No Openbravo instance configured (need a folder with src-core/ and build.xml). Run install.py / ob_scan.py --openbravo <dir> (adding or changing an Openbravo root, custom root or other folder needs the developer at a real terminal: show the line and let them run it).")
        return 2
    t = cfg.get("tomcat") or {}
    inst = ob_instance.instance_settings(ob)

    # JDK
    jh = t.get("java_home")
    jv = java_version(jh)
    diag = build_log_diagnosis(ob)
    cands = [(h, java_version(h)) for h in jdk_candidates(cfg)]
    if not jv:
        probs.append(f"JDK: none configured (java_home={jh}). Pick one and run: ob_scan.py --java-home <dir>")
    else:
        ok.append(f"JDK for this instance: {jh} ({jv}, from {t.get('java_home_from')})")
    if diag:
        log, n, sample, why = diag
        probs.append(f"Last build log {log.name}: {n}x `{sample}` -> {why}.")
    env_jh = os.environ.get("JAVA_HOME")
    if env_jh and jh and os.path.realpath(env_jh) != os.path.realpath(jh):
        probs.append(f"Shell JAVA_HOME={env_jh} differs from the instance JDK; plain `ant` would use the shell one. "
                     "Use `ob_deploy.py ant ...` (sets it) or fix the shell.")
    print_list = "; ".join(f"{h} ({v})" for h, v in cands)
    ok.append(f"JDKs found: {print_list or 'none'}")

    # ant
    rc, out = run(["ant", "-version"], env=ob_deploy.ant_env(cfg))
    (ok if rc == 0 else probs).append(f"ant: {out.splitlines()[0] if out else 'not found'}")

    # Tomcat
    home, base = t.get("catalina_home"), t.get("catalina_base")
    if not home or not Path(home, "bin/catalina.sh").is_file():
        probs.append(f"Tomcat: not found at {home}. Run: ob_scan.py --catalina-home <dir> (changing the Tomcat home or base, or adding a new folder, needs the developer at a real terminal: show the line if the scanner refuses and let them run it)")
    else:
        ok.append(f"Tomcat: {home} ({tomcat_version(home) or '?'}), base {base}, http port {ob_deploy.http_port(base)}")
        for var, val in (("CATALINA_HOME", os.environ.get("CATALINA_HOME")), ("CATALINA_BASE", os.environ.get("CATALINA_BASE"))):
            if val and os.path.realpath(val) not in (os.path.realpath(home), os.path.realpath(base or home)):
                probs.append(f"Shell {var}={val} is another Tomcat; plain `ant` would deploy there "
                             f"(build.xml uses $CATALINA_BASE, else $CATALINA_HOME). Use `ob_deploy.py ant ...`.")
        rt = ob_deploy.live_runtime(cfg)
        mode = rt.get("server_mode")
        ok.append(f"server_mode: {mode}" + ("" if rt.get("server_mode_set") else " (inferred)"))
        if not rt.get("server_mode_set"):
            probs.append(f"server_mode not set (acting as {mode}): choose who runs Tomcat with "
                         "`ob_deploy.py mode standalone|eclipse` (ask the user)")
        if mode == "standalone" and rt.get("eclipse_server_running"):
            probs.append("server_mode is standalone but Eclipse's server is running this webapp: stop it in Eclipse, or "
                         "switch with `ob_deploy.py mode eclipse`")
        if mode == "eclipse" and rt.get("kit_tomcat_running"):
            probs.append("server_mode is eclipse but the Tomcat the agent started is still running (port clash with Eclipse's "
                         "server): `ob_deploy.py tomcat stop`")
        if mode == "eclipse" and not rt.get("live_webapp"):
            probs.append("server_mode is eclipse but Eclipse's webapp copy is unknown: start the server in Eclipse once, "
                         "then `ob_eclipse.py verify`")
        if rt.get("live_webapp_foreign"):
            probs.append(ob_deploy.foreign_webapp(rt))
        if not rt.get("live_webapp_exists") and mode == "standalone":
            probs.append(f"Webapp {rt.get('live_webapp')} is not deployed yet: a successful `ob_deploy.py ant smartbuild` creates it.")
        if rt.get("other_tomcats"):
            probs.append(f"Other Tomcat processes running: {rt['other_tomcats']} (port clash possible).")

    # properties / DB
    if not inst["properties_found"]:
        probs.append("config/Openbravo.properties missing: `ob_setup.py commands` prints the setup steps "
                     "(non-interactive `ant setup` where the release supports it, else `ob_setup.py templates`).")
    elif not inst["source_path_ok"]:
        probs.append(f"source.path={inst['source_path']} is not this instance ({ob}); ant uses it. "
                     f"Fix: ob_setup.py properties --set source.path={ob} --apply")
    else:
        ok.append("Openbravo.properties: source.path matches")
    for name, paths in foreign_paths(ob).items():
        tmpl = Path(ob, "config", name + ".template")
        probs.append(f"config/{name} points into another machine's home: {', '.join(paths[:2])}"
                     + (f". Compare with {tmpl.name} and use its value (then rebuild or copy it to WEB-INF)"
                        if tmpl.is_file() else ". Fix the path for this machine"))
    dev, why = ob_instance.in_development_modules(ob)
    if dev is None:
        probs.append(f"Database: {why}")
    else:
        ok.append(f"Database reachable ({inst['bbdd'].get('sid')}); In Development: {', '.join(dev) or 'none'}")

    # links / repos
    entries = ob_instance.module_entries(ob)
    broken = [e["name"] for e in entries if e.get("broken")]
    if broken:
        probs.append(f"Broken links in modules/: {', '.join(broken)}")
    unconf = [p for p, r in (cfg.get("repos") or {}).items() if not r.get("confirmed")]
    if unconf:
        probs.append(f"{len(unconf)} repo(s) with unconfirmed role (read-only until confirmed via /ob-map, Codex: $ob-map)")
    ok.append(f"modules/: {len(entries)} entries, {sum(e['is_link'] for e in entries)} links")
    states = []
    for p, r in sorted((cfg.get("repos") or {}).items()):
        if ob_instance.effective_role(r) == "custom":
            st = repo_state(p)
            if st:
                states.append(f"{Path(p).name}: {st}")
    if states:
        ok.append("Custom repos (branch · local changes · behind default, as of the last fetch):\n      "
                  + "\n      ".join(states))
    scripts = find_link_scripts(ob, cfg.get("repos") or {})
    if scripts:
        ok.append(f"Team link script(s) found: {', '.join(scripts)}")

    agent_checks(cfg, ok, probs)
    browser_checks(cfg, ok, probs)
    prerequisite_checks(cfg, ok, probs)

    print("OK")
    for x in ok:
        print("  - " + x)
    print("Problems" if probs else "No problems found.")
    for x in probs:
        print("  - " + x)
    return 1 if probs else 0


def agent_checks(cfg, ok, probs):
    """Per installed agent: the kit's hook entries are there and have fired since the hook config last changed."""
    kit = Path(ob_deploy.HERE)
    ws = kit.parent.resolve()
    for agent in cfg.get("agents") or []:
        rel = ob_hook.HOOK_FILES[agent]
        missing = ob_agents.missing_hooks(agent, ws)
        if missing:
            probs.append(f"{agent}: the kit's hook entries are missing from {rel} ({', '.join(missing)}), so its guards "
                         "are off. Rerun install.py from your terminal.")
        stamp = guard_bash.load_json(kit / f"run/hook-stamp-{agent}.json", {})
        if (stamp.get("config_hash") != ob_hook.hook_config_hash(ws, agent) or not any(k.startswith("pre:") for k in stamp)
                or not any(k.startswith("session:") for k in stamp)):
            probs.append(f"hooks have not fired for {agent} since the hook config changed (no session start and tool "
                         f"call seen): {HOOK_FIX[agent]}, then start a session and run one command.")
        elif not missing:
            ok.append(f"{agent}: hooks in place and firing")
        if agent == "antigravity":
            ok.append("antigravity: the doctor cannot read Antigravity's permission settings; check these entries are in "
                      "the app settings (plus localhost network access):\n    "
                      + "\n    ".join(ob_agents.antigravity_entries(ws, cfg)))
    lines = ob_hook.new_errors(ws)  # earlier ones were told at the last session start
    if lines:
        probs.append(f"{kit.name}/run/hook-errors.log has {len(lines)} new line(s) since the last session start; the last "
                     "ones:\n      " + "\n      ".join(lines[-3:]))
    ob = cfg.get("openbravo_root") or str(ws)
    if not shutil.which("git"):
        probs.append("git is not installed, so core-change detection is off and repo branches cannot be read: "
                     "sudo apt-get install -y git (run it yourself)")
    elif run(["git", "-C", ob, "rev-parse", "--git-dir"])[0] != 0:
        probs.append(f"{ob} is not a git repository, so core-change detection is off: the kit cannot report core files "
                     "changed outside its guards (Codex relies on it). Put the Openbravo root under git to turn it on.")
    changes = ob_hook.core_changes(ws)  # since the last session start
    if changes:
        probs.append(ob_hook.core_note(changes))
    drops = ob_hook.guard_drops(ws)
    if drops:
        probs.append(ob_hook.guard_note(drops))


def prerequisite_checks(cfg, ok, probs):
    """Python, OS, PostgreSQL client tools, and every version the developer recorded (install.py --require)."""
    import ob_runtimes  # lazy: it imports this module
    ok.append(f"python3 {sys.version.split()[0]} ({sys.executable})")
    if not sys.platform.startswith("linux"):
        probs.append(f"This is {sys.platform}: the kit is made for Linux (Tomcat process detection, paths)")
    miss = [t for t in ("psql", "pg_restore", "createdb") if not shutil.which(t)]
    if miss:
        pg = (cfg.get("requirements") or {}).get("postgresql")
        pkg = f"postgresql-client-{ob_runtimes.parts('postgresql', pg)[0]}" if pg else "postgresql-client"
        probs.append(f"PostgreSQL client tools not found: {', '.join(miss)} (DB checks and restores need them): "
                     f"sudo apt-get install -y {pkg} (run it yourself; `ob_runtimes.py postgresql <version>` adds "
                     "PostgreSQL's own apt repo when your OS lacks that version)")
    rok, rprobs = ob_runtimes.report(cfg, cfg.get("requirements") or {})
    ok.extend(rok)
    probs.extend(rprobs)
    if not cfg.get("requirements"):
        ok.append("project versions: none recorded; `/ob-install --require java=<v> --require tomcat=<v> ...` records "
                  "them and the doctor then checks them")


def browser_checks(cfg, ok, probs):
    """The agent's browser: node, Chromium builds, POS decision, agent entries, profile locks. Never reads profile contents."""
    b = cfg.get("browser") or {}
    if not b.get("enabled"):
        ok.append("browser: off (install.py --browser to add)")
        return
    kit = Path(ob_deploy.HERE).resolve()
    ws = kit.parent
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        probs.append("browser: no display (DISPLAY / WAYLAND_DISPLAY unset in this shell), so the browser window cannot "
                     "open; skills fall back to asking you to click")
    install = "python3 .openbravo-kit/bin/ob_setup.py browser install"
    npx = b.get("npx") or ob_browser.find_npx()
    node = str(Path(npx).with_name("node")) if npx else ""
    rc, v = run([node, "--version"]) if npx else (None, "")
    v = v if rc == 0 else "not found"
    if not npx or ob_browser._node_major(node) < ob_browser.NODE_MIN:
        probs.append(f"browser: node {v} (npx {npx}); the browser server needs node {ob_browser.NODE_MIN}+. "
                     f"Install it (nvm install {ob_browser.NODE_MIN}) and rerun install.py --browser.")
    else:
        ok.append(f"browser: npx {npx}, node {v}")
    pos = b.get("pos") or {}
    if pos.get("ob_version") or pos.get("choice"):
        ok.append(f"{pos.get('ob_version')} · POS storage {pos.get('storage')} → POS browser: {pos.get('choice')} "
                  f"({pos.get('reason')})")
    if pos.get("mismatch"):
        probs.append(f"POS browser: {pos['mismatch']}")
    need = [("backoffice", b.get("backoffice_executable"))]
    if pos.get("choice") == "old":
        need.append(("POS", b.get("pos_executable")))
    for kind, exe in need:
        if exe and os.access(exe, os.X_OK) and Path(exe).is_file():
            ok.append(f"{kind} Chromium build present: {exe}")
        elif kind == "backoffice":  # install falls back to the system Chrome channel (no --executable-path)
            ok.append(f"backoffice browser: the system Chrome (Chromium build {exe or 'not recorded'}; {install} adds it)")
        else:
            probs.append(f"{kind} Chromium build missing ({exe or 'not recorded'}): {install}")
    pkgs = [guard_bash.load_json(f, {}) for f in Path.home().glob(".npm/_npx/*/node_modules/@playwright/mcp/package.json")]
    cached = any(isinstance(d, dict) and d.get("version") == ob_browser.MCP_VERSION for d in pkgs)
    if not cached:
        ok.append(f"first browser start downloads @playwright/mcp@{ob_browser.MCP_VERSION}")
    want = ob_agents.browser_servers(ws, cfg)
    for agent in cfg.get("agents") or []:
        if agent == "antigravity":
            ok.append("antigravity: no browser (its MCP config is global only)")
            continue
        if agent == "claude":
            mcp = guard_bash.load_json(ws / ".mcp.json", {})
            have = mcp.get("mcpServers") if isinstance(mcp, dict) else None
            have = have if isinstance(have, dict) else {}
        elif agent == "codex" and b.get("codex_unguarded"):
            try:
                have = {n: 1 for n in want if f"[mcp_servers.{n}]" in (ws / ".codex/config.toml").read_text()}
            except OSError:
                have = {}
        else:
            continue
        gone = [n for n in want if n not in have]
        if gone:
            probs.append(f"{agent}: browser server entries missing ({', '.join(gone)}). Rerun install.py --browser.")
        else:
            ok.append(f"{agent}: browser entries in place")
    for sub in ("profile", "pos-profile") if pos.get("choice") == "old" else ("profile",):
        prof = kit / "browser" / sub
        if not prof.is_dir():
            ok.append(f"browser {sub} folder not there yet; the first browser start creates it")
            continue
        lock = prof / "SingletonLock"
        if not lock.is_symlink():
            continue
        try:  # Chromium's lock is a symlink <hostname>-<pid>
            pid = int(os.readlink(lock).rsplit("-", 1)[1])
            os.kill(pid, 0)
            probs.append(f"the agent's browser is in use by another session (profile lock). Close that browser "
                         f"window or session first ({sub}, pid {pid}).")
        except PermissionError:
            probs.append(f"the agent's browser is in use by another session (profile lock) ({sub}).")
        except (ValueError, IndexError, OSError):
            ok.append(f"browser {sub}: stale lock, removed on next start")


# ------------------------------------------------------------------ link
def modules_in(path, depth=2):
    p = Path(path)
    if (p / MARKER).is_file():
        return [p]
    if depth == 0 or not p.is_dir():
        return []
    out = []
    for c in sorted(p.iterdir()):
        if c.is_dir() and c.name not in SKIP and not c.name.startswith("."):
            out += modules_in(c, depth - 1)
    return out


def read_list(path):
    want = {}
    for line in Path(path).read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            parts = line.split(None, 1)
            want[parts[0]] = parts[1].strip() if len(parts) > 1 else None
    return want


def entry_for(mdir, pkg, folder):
    """modules/<javapackage>, unless only an entry named after the repo folder exists (the team's own naming, e.g. a
    case difference): then that one."""
    dst, alt = mdir / pkg, mdir / folder
    return alt if folder != pkg and not os.path.lexists(dst) and os.path.lexists(alt) else dst


def best_match(old_target, options):
    """For a broken link (instance copied from another machine): the copy whose path ends like the old target, since
    repo folders keep their names when only the home directory changes. None unless one copy wins clearly."""
    old = Path(old_target).parts

    def tail(o):
        n = 0
        while n < min(len(o.parts), len(old)) and o.parts[-1 - n] == old[-1 - n]:
            n += 1
        return n
    scored = sorted(((tail(o), str(o), o) for o in options), reverse=True)
    if scored and scored[0][0] >= 2 and (len(scored) == 1 or scored[1][0] < scored[0][0]):
        return scored[0][2]
    return None


def link_plan(ob_root, sources, wanted=None):
    """Decisions per javapackage: (action, javapackage, detail). Actions: create, repair, ok, conflict, blocked, duplicate,
    missing. create/repair carry the link target as detail."""
    mdir = Path(ob_root) / "modules"
    cands = defaultdict(list)
    for s in sources:
        for m in modules_in(Path(s).expanduser().resolve()):
            cands[ob_deploy.javapackage(m) or m.name].append(m)
    decisions = []
    for pkg in sorted(set(cands) | set(wanted or {})):
        if wanted is not None and pkg not in wanted:
            continue
        options = cands.get(pkg, [])
        if wanted and wanted.get(pkg):
            pref = Path(wanted[pkg]).expanduser()
            pref = pref if pref.is_absolute() else (mdir / pref)
            options = [Path(os.path.realpath(pref))] if pref.exists() else options
        dst = entry_for(mdir, pkg, options[0].name) if options else mdir / pkg
        current = os.path.realpath(dst) if dst.is_symlink() else None
        if not options:
            decisions.append(("missing", pkg, "in the list but not found in the given repos"))
        elif dst.is_symlink() and not dst.exists():
            # a dangling link holds nothing: replacing it loses no data, so --apply repairs it
            pick = options[0] if len(options) == 1 else best_match(os.readlink(dst), options)
            if pick:
                decisions.append(("repair", pkg, str(pick)))
            else:
                decisions.append(("duplicate", pkg, f"broken link -> {os.readlink(dst)}; found in several places, "
                                                    "pick one: " + ", ".join(map(str, options))))
        elif dst.exists() and not dst.is_symlink():
            decisions.append(("blocked", pkg, f"a real folder is in the way ({dst}); left untouched"
                              + (f" (repo copies: {', '.join(map(str, options))})" if options else "")))
        elif current and current in {str(o.resolve()) for o in options}:
            extra = [str(o) for o in options if str(o.resolve()) != current]
            decisions.append(("ok", pkg, "already linked" + (f" (other copies: {', '.join(extra)})" if extra else "")))
        elif len(options) > 1:
            decisions.append(("duplicate", pkg, "found in several places, pick one: " + ", ".join(map(str, options))))
        elif current:
            decisions.append(("conflict", pkg, f"linked to {current}; to repoint: rm '{dst}' && "
                                               f"ln -s '{os.path.relpath(options[0], mdir)}' '{dst}'"))
        else:
            decisions.append(("create", pkg, str(options[0])))
    return decisions


def importers(mdir, javapackage, limit=3):
    """Linked modules whose Java imports the given module's package: skipping it would break their compile."""
    rx = re.compile(r"^\s*import\s+(?:static\s+)?" + re.escape(javapackage) + r"\.", re.M)
    out = []
    for m in sorted(mdir.iterdir()):
        src = m / "src"
        if m.name == javapackage or not src.is_dir():
            continue
        for f in src.rglob("*.java"):
            try:
                if rx.search(f.read_text(errors="ignore")):
                    out.append(m.name)
                    break
            except OSError:
                continue
        if len(out) >= limit:
            break
    return out


def cmd_link(cfg, a):
    ob = cfg.get("openbravo_root")
    wanted = read_list(a.list) if a.list else getattr(a, "wanted", None)  # wanted: {javapackage: path} from profile apply
    if not a.sources and not wanted:
        print("Give repos or folders of repos to link from (and/or --list FILE).")
        return 2
    sources = a.sources  # list entries carry their own targets (relative to modules/)
    decisions = link_plan(ob, sources, wanted)
    mdir = Path(ob) / "modules"
    made = repaired = 0
    counts, blocked = defaultdict(int), []
    for action, pkg, detail in decisions:
        dst = entry_for(mdir, pkg, Path(detail).name) if action in ("create", "repair") else None
        if action == "create" and getattr(a, "repair_only", False):
            users = importers(mdir, pkg)
            action, detail = "skipped", f"{detail} (new module; --repair-only)" + (
                f" WARNING: {', '.join(users)} import(s) its classes; the build fails without it" if users else "")
        elif action == "create" and a.apply:
            dst.symlink_to(os.path.relpath(detail, mdir))
            made += 1
        elif action == "repair" and a.apply:
            old = os.readlink(dst)
            dst.unlink()  # dangling symlink only (checked by link_plan): no data behind it
            dst.symlink_to(os.path.relpath(detail, mdir))
            repaired += 1
            detail = f"{detail} (was -> {old})"
        counts[action] += 1
        if action == "blocked" and getattr(a, "brief", False):
            blocked.append(pkg)
        elif (action != "ok" or a.verbose) and not (action == "create" and getattr(a, "brief", False)):
            print(f"{action:9} {pkg}: {detail}" + (f" [as modules/{dst.name}]" if dst is not None and dst.name != pkg else ""))
    if blocked:
        print(f"blocked   {len(blocked)} module(s) are real folders here, left as they are (compare with the repo copy if unsure): "
              + ", ".join(blocked))
    print("Summary: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())) +
          (f"; created {made}, repaired {repaired} link(s)." if a.apply
           else ("; dry run, add --apply to create/repair the links." if counts["create"] or counts["repair"] else "")))
    if made or repaired:
        print("Next: rescan (`python3 .openbravo-kit/bin/ob_scan.py`) and confirm new repo roles (/ob-map, Codex: $ob-map). New modules exist "
              "in the DB only after `python3 .openbravo-kit/bin/ob_deploy.py ant smartbuild -Dlocal=no` (asks first).")
    return 0


def cmd_export(cfg, a):
    ob = cfg.get("openbravo_root")
    out = Path(a.out) if a.out else ob_deploy.HERE / "module-links.txt"
    lines = ["# javapackage  link target (relative to modules/). Recreate with: ob_setup.py link --list <this file> --apply",
             "# Real folders in modules/ are listed as comments (they are not links)."]
    for e in ob_instance.module_entries(ob):
        if e.get("broken"):
            continue
        pkg = ob_deploy.javapackage(e["real"]) or e["name"]
        lines.append(f"{pkg}  {os.readlink(e['path'])}" if e["is_link"] else f"# {pkg}  (real folder)")
    out.write_text("\n".join(lines) + "\n")
    print(f"Wrote {len(lines) - 2} entries to {out}")
    return 0


# ------------------------------------------------------------------ setup profile: this setup -> another instance
PROFILE_VERSION = 1
# Openbravo.properties keys that describe the setup, not the machine: never passwords, paths or hosts
PROFILE_PROPS = ("context.name", "deploy.mode", "bbdd.rdbms", "bbdd.driver", "bbdd.sid", "bbdd.user", "bbdd.sessionConfig")
CONTEXT = "## Project context"


def git_out(repo, *args):
    rc, out = run(["git", "-C", str(repo), *args])
    return out if rc == 0 and out else None


def repo_key(url):
    """One key per repo whatever the clone URL: https://u@host/a/b.git, git@host:a/b, ssh://git@host/a/b -> host/a/b."""
    u = re.sub(r"^[\w+.-]+://(?:[^@/]+@)?", "", url.strip())
    u = re.sub(r"^[^@/:]+@([^:/]+):", r"\1/", u)
    return u.rstrip("/").removesuffix(".git").lower()


def core_version(ob):
    return next((r.get("VERSION") for r in ob_scan.rows(Path(ob) / MARKER, "AD_MODULE")
                 if r.get("JAVAPACKAGE") == "org.openbravo"), None)


def major(v):
    """'1.8.0_292' -> '8', '11.0.2' -> '11', '8.5.100' -> '8'."""
    parts = (v or "").split(".")
    return parts[1] if parts[0] == "1" and len(parts) > 1 else parts[0]


def context_sections(text):
    """{heading: body} under '## Project context' in architecture.md."""
    out, cur = {}, None
    for line in ob_status.section(text, CONTEXT):
        if line.startswith("### "):
            cur = line[4:].strip()
            out[cur] = []
        elif cur:
            out[cur].append(line)
    return {k: "\n".join(v).strip() for k, v in out.items()}


def fill_context(text, ctx):
    """The profile's answers under the Project context headings that are empty here; written ones are never touched."""
    have = context_sections(text)
    pending = {h: b for h, b in ctx.items() if b and not have.get(h)}
    filled = list(pending)
    if not pending:
        return text, filled
    lines = text.splitlines()
    if CONTEXT not in (l.strip() for l in lines):
        lines += ["", CONTEXT]
    out, inside = [], False
    for line in lines + ["## end"]:
        if inside and line.startswith("## "):  # end of the section: headings missing here go last
            out += [x for h, b in pending.items() for x in (f"### {h}", b, "")]
            pending, inside = {}, False
        out.append(line)
        if line.strip() == CONTEXT:
            inside = True
        elif inside and line.startswith("### ") and line[4:].strip() in pending:
            out.append(pending.pop(line[4:].strip()))
    return "\n".join(out[:-1]) + "\n", filled


def cmd_profile_export(cfg, a):
    ob = cfg["openbravo_root"]
    t = cfg.get("tomcat") or {}
    repos, links, local = {}, [], []
    for e in ob_instance.module_entries(ob):
        if e.get("broken"):
            continue
        pkg = ob_deploy.javapackage(e["real"]) or e["name"]
        if not e["repo"]:
            if not git_out(ob, "ls-files", "--", f"modules/{e['name']}/"):  # tracked ones come with the instance's code
                local.append(pkg)
            continue
        if e["repo"] not in repos:
            url = git_out(e["repo"], "remote", "get-url", "origin")
            r = (cfg.get("repos") or {}).get(e["repo"]) or {}
            repos[e["repo"]] = {"id": repo_key(url) if url else Path(e["repo"]).name, "url": url,
                                "folder": Path(e["repo"]).name,
                                "branch": git_out(e["repo"], "symbolic-ref", "--short", "-q", "HEAD"),
                                "commit": git_out(e["repo"], "rev-parse", "HEAD"),
                                "role": r.get("role") if r.get("confirmed") else None}
        links.append({"javapackage": pkg, "repo": repos[e["repo"]]["id"],
                      "path": os.path.relpath(e["real"], e["repo"])})
    props = ob_instance.read_properties(Path(ob, "config/Openbravo.properties"))
    roles, arch = ob_deploy.HERE / "module-roles.md", ob_deploy.HERE.parent / "docs/ob/architecture.md"
    import ob_runtimes  # lazy: it imports this module
    # what this machine runs on, then what the developer stated (stated wins): the colleague's /ob-install uses them
    requirements = {**ob_runtimes.in_use(cfg), **(cfg.get("requirements") or {})}
    profile = {
        "kit_profile": PROFILE_VERSION,
        "platform": {"openbravo": core_version(ob), "java": java_version(t.get("java_home")),
                     "tomcat": tomcat_version(t.get("catalina_home"))},
        "requirements": requirements,
        "server_mode": cfg.get("server_mode"),
        "custom_prefixes": cfg.get("custom_prefixes") or [],
        "repos": list(repos.values()),
        "links": links,
        "local_modules": local,
        "properties": {k: props[k] for k in PROFILE_PROPS if props.get(k)},
        "notes": {"module_roles": roles.read_text() if roles.is_file() else "",
                  "project_context": context_sections(arch.read_text()) if arch.is_file() else {}},
    }
    out = Path(a.out) if a.out else ob_deploy.HERE / ob_status.PROFILE
    out.write_text(json.dumps(profile, indent=2) + "\n")
    mark_profile_applied(out)  # this instance is the profile's source: never remind it to apply its own setup
    print(f"Wrote {out}: {len(repos)} repo(s), {len(links)} linked module(s). No passwords, hosts or local paths.")
    for r in repos.values():
        if not r["url"]:
            print(f"  {r['folder']}: no 'origin' remote; the other machine can match it by folder name only")
    if local:
        print(f"  {len(local)} module(s) are untracked real folders in modules/ (in no repo and not in the instance's git): "
              "copy them to the colleague by hand; apply names the ones their instance lacks")
    access = [r["url"] for r in repos.values() if r["url"]]
    print("\nSend this to the colleague, with the profile file and the DB dump:\n")
    print("\n".join("    " + l for l in [
        "To get the same Openbravo setup as mine"
        + (f" (Openbravo {profile['platform']['openbravo']}):" if profile["platform"]["openbravo"] else ":"),
        "1. Get access to: " + (", ".join(access) if access else "the project's repos"),
        "2. Get the kit, once per machine:",
        "   git clone https://github.com/rajit-promantia/openbravo-Agent-kit.git ~/tools/openbravo-Agent-kit",
        "   python3 ~/tools/openbravo-Agent-kit/install.py --global",
        "3. Have the Openbravo instance folder of the same release. Open the agent in it and type",
        f"   /ob-install --profile <path to>/{out.name}   (Codex: $ob-install)",
        *(["   It uses my versions (" + ", ".join(f"{k} {v}" for k, v in requirements.items())
           + ") and offers to download the ones you lack."] if requirements else []),
        "4. Start a new agent session in the instance and type /ob-start (Codex: $ob-start). It applies the profile,",
        "   then walks you through the clones, DB restore, first build and login."]))
    return 0


def mark_profile_applied(path):
    cfg = ob_deploy.load_cfg()  # fresh: other steps may have saved config.json meanwhile
    cfg["profile_applied"] = ob_status.profile_hash(path)
    ob_deploy.save_cfg(cfg)


def find_repos(dirs, depth=3):
    """Git repos in or under `dirs`: ({repo_key(origin): path}, {folder name: [paths]})."""
    by_key, by_folder = {}, defaultdict(list)

    def walk(p, d):
        if (p / ".git").exists():
            real = os.path.realpath(p)
            if real in by_folder[p.name]:
                return
            by_folder[p.name].append(real)
            url = git_out(p, "remote", "get-url", "origin")
            if url:
                by_key.setdefault(repo_key(url), real)
            return
        try:
            kids = sorted(c for c in p.iterdir() if c.is_dir() and c.name not in SKIP and not c.name.startswith("."))
        except OSError:
            return
        for c in kids if d else ():
            walk(c, d - 1)
    for d in dirs:
        walk(Path(d).expanduser(), depth)
    return by_key, by_folder


def cmd_profile_apply(cfg, a):
    ob = cfg["openbravo_root"]
    found = ob_status.profiles(ob_deploy.HERE)
    if not a.file and not found:
        print(f"No setup profile given, and none in .openbravo-kit/ or the instance root ({ob_status.PROFILE}).")
        return 2
    a.file = a.file or str(ob_status.pending_profile(ob_deploy.HERE, cfg) or found[0])
    print(f"Setup profile: {a.file}")
    try:
        prof = json.loads(Path(a.file).read_text())
    except (OSError, ValueError) as e:
        print(f"Cannot read the profile {a.file}: {e}")
        return 2
    if not isinstance(prof, dict) or prof.get("kit_profile") != PROFILE_VERSION:
        print(f"{a.file} is not a setup profile this kit understands (made by `ob_setup.py profile export`).")
        return 2
    t = cfg.get("tomcat") or {}
    print("Platform (profile / here):")
    here = {"openbravo": core_version(ob), "java": java_version(t.get("java_home")), "tomcat": tomcat_version(t.get("catalina_home"))}
    for k, v in here.items():
        want = (prof.get("platform") or {}).get(k)
        differs = want and v and (want != v if k == "openbravo" else major(want) != major(v))
        print(f"  {k:10} {want or '?'} / {v or '?'}" + ("   <- differs" if differs else ""))
    import ob_runtimes  # lazy: it imports this module
    mine = cfg.get("requirements") or {}
    theirs = ob_runtimes.from_profile(prof)
    new = {k: v for k, v in theirs.items() if k not in mine}  # versions this developer stated are kept
    if theirs:
        print("Prerequisites (the profile's versions; ones you already set are kept):")
        rok, rprobs = ob_runtimes.report(cfg, {**theirs, **mine})
        for x in rok:
            print("  ok   " + x)
        for x in rprobs:
            print("  fix  " + x)
        if new and a.apply:
            c = ob_deploy.load_cfg()  # fresh, like mark_profile_applied
            c["requirements"] = {**(c.get("requirements") or {}), **new}
            ob_deploy.save_cfg(c)
            print("  recorded: " + ", ".join(f"{k} {v}" for k, v in new.items()))

    print("Repos:")
    by_key, by_folder = find_repos([*a.repos_dir, *(cfg.get("repos") or {})])
    local, steps, missing = {}, [], []
    for r in prof.get("repos") or []:
        hits = by_folder.get(r["folder"]) or []
        path = by_key.get(r["id"]) or (hits[0] if len(hits) == 1 else None)  # folder name: a repo with no remote
        if not path:
            dest = Path(a.repos_dir[0] if a.repos_dir else "<repos dir>") / r["folder"]
            steps.append(f"[you] git clone {'-b ' + shlex.quote(r['branch']) + ' ' if r.get('branch') else ''}"
                         f"{shlex.quote(r['url'])} {shlex.quote(str(dest))}" if r.get("url")
                         else f"[you] get a copy of the repo '{r['folder']}' (it has no remote on the source machine)")
            print(f"  missing  {r['id']}")
            missing.append(r["id"])
            continue
        local[r["id"]] = path
        branch = git_out(path, "symbolic-ref", "--short", "-q", "HEAD")
        print(f"  found    {r['id']} -> {path} ({branch or 'detached'})")
        if r.get("branch") and branch != r["branch"]:
            steps.append(f"[you] git -C {shlex.quote(path)} checkout {shlex.quote(r['branch'])}"
                         f"   # now on {branch or 'a detached HEAD'}; commit or stash local changes first")
        elif r.get("commit") and git_out(path, "rev-parse", "HEAD") != r["commit"]:
            print(f"           same branch, other commit than the profile ({r['commit'][:10]}): pull if you need the same code")

    print("Module links:")
    wanted = {l["javapackage"]: str(Path(local[l["repo"]], l["path"])) for l in prof.get("links") or [] if l["repo"] in local}
    waiting = [l["javapackage"] for l in prof.get("links") or [] if l["repo"] not in local]
    if wanted:
        cmd_link(cfg, Namespace(sources=[], list=None, wanted=wanted, apply=a.apply, verbose=False, brief=True))
    if waiting:
        print(f"  {len(waiting)} module(s) wait for a missing repo; run profile apply again after cloning it")
    hand = [m for m in prof.get("local_modules") or [] if not (Path(ob) / "modules" / m).exists()]
    if hand:
        print(f"  missing here, copy by hand (untracked real folders in the source instance's modules/): {', '.join(hand)}")

    print("Properties:")
    props = ob_instance.read_properties(Path(ob, "config/Openbravo.properties"))
    sets, refused = [], []
    for k, v in (prof.get("properties") or {}).items():
        if k not in PROFILE_PROPS or not isinstance(v, str) or "\n" in v or "\r" in v:
            refused.append(k)  # the profile comes from another machine: only plain values of the known keys
        elif props.get(k) != v:
            sets.append(f"{k}={v}")
    if refused:
        print(f"  ignored (not setup keys, or not plain values): {', '.join(refused)}")
    if sets:
        cmd_properties(cfg, Namespace(set=sets, apply=a.apply))
    else:
        print("  same as the profile")

    print("Notes:")
    kit = ob_deploy.HERE
    roles_txt, ctx = (prof.get("notes") or {}).get("module_roles"), (prof.get("notes") or {}).get("project_context") or {}
    roles_file, arch = kit / "module-roles.md", kit.parent / "docs/ob/architecture.md"
    cur = roles_file.read_text() if roles_file.is_file() else ""
    pkgs = [l["javapackage"] for l in prof.get("links") or []]
    if roles_txt and not any(f"`{p}`" in cur for p in pkgs):
        print(f"  {'added' if a.apply else 'would add'} the module roles from the profile to {roles_file}")
        if a.apply:
            roles_file.write_text(cur.rstrip() + "\n\n<!-- from the setup profile -->\n" + roles_txt)
    new, filled = fill_context(arch.read_text() if arch.is_file() else "", ctx)
    if filled:
        print(f"  {'filled' if a.apply else 'would fill'} Project context: {', '.join(filled)}")
        if a.apply:
            arch.parent.mkdir(parents=True, exist_ok=True)
            arch.write_text(new)
    if not a.apply:
        print("Dry run; add --apply to link the modules, set the properties and fill the notes (nothing is ever overwritten).")

    scan = [f"--custom-prefix {shlex.quote(p)}" for p in sorted(set(cfg.get("custom_prefixes") or []) | set(prof.get("custom_prefixes") or []))
            ] if set(prof.get("custom_prefixes") or []) - set(cfg.get("custom_prefixes") or []) else []
    have = cfg.get("repos") or {}
    roles = {path: r["role"] for r in prof.get("repos") or [] if (path := local.get(r["id"])) and r.get("role") in ob_instance.ROLES
             and not (have.get(path, {}).get("confirmed") and have[path].get("role") == r["role"])}
    scan += [f"--repo-role {shlex.quote(f'{p}={role}')}" for p, role in sorted(roles.items())]
    steps.append(("[you] " if "custom" in roles.values() else "") + "python3 .openbravo-kit/bin/ob_scan.py " + " ".join(scan)
                 + "   # rescan" + (" with the profile's repo roles (making a repo custom needs your terminal)" if roles else ""))
    if prof.get("server_mode") in ("standalone", "eclipse") and prof["server_mode"] != cfg.get("server_mode"):
        steps.append(f"python3 .openbravo-kit/bin/ob_deploy.py mode {prof['server_mode']}")
    if a.apply and not missing:
        mark_profile_applied(a.file)
        print("Profile applied: the session reminder no longer lists it.")
    elif a.apply:
        print(f"Profile not finished: {len(missing)} repo(s) missing. Clone them, then run profile apply again.")
    print()
    print_steps(steps)
    print("\nThen the database and first build:")
    return cmd_commands(cfg, Namespace(dump=a.dump))


# ------------------------------------------------------------------ properties
def shown(key, value):
    return "'***'" if "password" in key.lower() and value else repr(value)


def cmd_properties(cfg, a):
    ob = cfg.get("openbravo_root")
    path = Path(ob, "config/Openbravo.properties")
    tmpl = Path(ob, "config/Openbravo.properties.template")
    src = path if path.is_file() else tmpl
    if not src.is_file():
        print("Neither Openbravo.properties nor its .template exists.")
        return 2
    lines = src.read_text(errors="ignore").splitlines()
    sets = dict(s.split("=", 1) for s in a.set)
    seen = set()
    for i, line in enumerate(lines):
        k = line.split("=", 1)[0].strip()
        if "=" in line and not line.lstrip().startswith("#") and k in sets:
            old = line.split("=", 1)[1]
            if old != sets[k]:
                print(f"{k}: {shown(k, old)} -> {shown(k, sets[k])}")
            lines[i] = f"{k}={sets[k]}"
            seen.add(k)
    for k in sets.keys() - seen:
        print(f"{k}: (new) -> {shown(k, sets[k])}")
        lines.append(f"{k}={sets[k]}")
    if not a.apply:
        print("Dry run; add --apply to write (a backup is kept).")
        return 0
    if path.is_file():
        bak = ob_deploy.HERE / "run" / f"Openbravo.properties.{time.strftime('%Y%m%d-%H%M%S')}.bak"
        bak.parent.mkdir(exist_ok=True)
        shutil.copy2(path, bak)
        print(f"Backup: {bak}")
    path.write_text("\n".join(lines) + "\n")
    print(f"Wrote {path}" + (" (from the template)" if src == tmpl else ""))
    return 0


# ------------------------------------------------------------------ config templates
def cmd_templates(cfg, a):
    conf = Path(cfg["openbravo_root"], "config")
    todo = [t for t in sorted(conf.glob("*.template")) if not Path(str(t)[:-len(".template")]).exists()]
    if not todo:
        print("Every config/*.template already has its file.")
        return 0
    for t in todo:
        print(f"{'create' if a.apply else 'would create'} config/{t.stem} from {t.name}")
        if a.apply:
            shutil.copy2(t, conf / t.stem)
    if not a.apply:
        print("Dry run; add --apply to create them (existing files are never touched).")
    return 0


# ------------------------------------------------------------------ ~/.pgpass
def db_props(ob):
    p = ob_instance.read_properties(Path(ob, "config/Openbravo.properties"))
    m = re.match(r"jdbc:postgresql://([^:/]+)(?::(\d+))?", p.get("bbdd.url", ""))
    host, port = (m.group(1), m.group(2) or "5432") if m else ("localhost", "5432")
    return host, port, p.get("bbdd.sid"), p.get("bbdd.user"), p.get("bbdd.password")


def pgpass_esc(s):
    return s.replace("\\", "\\\\").replace(":", "\\:")


def cmd_pgpass(cfg, a):
    host, port, _, user, pw = db_props(cfg["openbravo_root"])
    if not user or not pw:
        print("bbdd.user / bbdd.password not set in config/Openbravo.properties: set them first (ob_setup.py properties).")
        return 2
    path = Path(os.environ.get("PGPASSFILE") or Path.home() / ".pgpass")
    key = ":".join(map(pgpass_esc, (host, port, "*", user))) + ":"
    entry = key + pgpass_esc(pw)
    lines = path.read_text().splitlines() if path.is_file() else []
    if entry in lines:
        print(f"{path} already has {key}***")
        return 0
    old = [l for l in lines if l.startswith(key)]
    print(f"{'replace' if old else 'add'} {key}*** in {path} (password from Openbravo.properties)")
    if not a.apply:
        print("Dry run; add --apply to write it (file mode 600).")
        return 0
    path.write_text("\n".join([l for l in lines if not l.startswith(key)] + [entry]) + "\n")
    path.chmod(0o600)
    return 0


# ------------------------------------------------------------------ commands to run (printed only)
def cmd_commands(cfg, a):
    ob = cfg["openbravo_root"]
    me = "python3 .openbravo-kit/bin/ob_deploy.py"
    setup = "python3 .openbravo-kit/bin/ob_setup.py"
    if not ob_instance.instance_settings(ob)["properties_found"]:
        noninteractive = "nonInteractive" in Path(ob, "build.xml").read_text(errors="ignore")
        steps = [f"{me} ant setup -DnonInteractive=true -DacceptLicense=true   # creates the config files from their templates"
                 if noninteractive else
                 f"{setup} templates --apply   # this release's `ant setup` is interactive only; same file copies",
                 f"[you] {setup} properties --set bbdd.url=jdbc:postgresql://<host>:<port> --set bbdd.sid=<db> "
                 f"--set bbdd.user=<user> --set bbdd.password=<password> --set source.path={ob} --apply"
                 "   # the USER runs this (keeps the password out of the chat)"]
        print_steps(steps)
        print("Then run `ob_setup.py commands` again: the database and build steps need these values.")
        return 0
    host, port, db, user, _ = db_props(ob)
    db, user = db or "<db>", user or "<user>"
    conn = f"-w -h {host} -p {port} -U {user}"  # -w: fail instead of waiting for a password nobody can type
    steps = []
    if a.dump:
        steps += [f"[you] sudo -u postgres createuser --login --createdb --createrole --pwprompt {user}"
                  "   # the USER runs this, only if the role does not exist yet; type bbdd.password at the prompt",
                  f"{setup} pgpass --apply   # lets the next commands use bbdd.password without a prompt",
                  f"createdb {conn} {db}",
                  f"pg_restore {conn} -d {db} --no-owner -j {min(4, os.cpu_count() or 1)} '{a.dump}'"
                  if not a.dump.endswith(".sql") else f"psql {conn} -d {db} -f '{a.dump}'"]
    if not (ob_deploy.live_runtime(cfg) or {}).get("live_webapp_exists"):
        # first build here: build/ may hold another machine's or another branch's output, which smartbuild trusts
        steps += [f"{me} ant update.database   # DB to the code's model, installs newly linked modules (asks first)",
                  f"{me} ant compile.complete.deploy   # first build: full compile from scratch, then deploy"]
    else:
        steps += [f"{me} ant smartbuild -Dlocal=no   # DB update + incremental build + deploy (asks first)"]
    steps += [f"{me} tomcat start"]
    print_steps(steps)
    print("Check first: `ob_setup.py check` has no JDK/Tomcat/source.path problems.")
    return 0


def print_steps(steps):
    print("Run these in order, one Bash call each (the safety hook asks for the DB-changing ones). "
          "Lines marked [you] are for the user: show them and let the user run them in their own terminal; the agent never runs them:")
    for i, s in enumerate(steps, 1):
        print(f"  {i}. {s}")


def cmd_browser(cfg, a):
    b = cfg.setdefault("browser", {})
    if a.action == "login-done":
        b["login_done"] = True
    else:
        if not b.get("enabled") or not b.get("npx"):
            print("The browser is off: the developer runs install.py with --browser.")
            return 1
        print("\n".join(ob_browser.install_browsers(cfg)) or "Browsers installed.")
    (ob_deploy.HERE / "config.json").write_text(json.dumps(cfg, indent=2))
    ws = Path(ob_deploy.HERE).parent
    if a.action != "login-done" and (ws / ob_agents.MANIFEST).is_file():  # the servers' --executable-path follows
        try:
            for msg in ob_agents.refresh(ws, cfg):
                print(msg)
        except PermissionError:
            print("rerun install.py from your terminal to update Codex's files")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check")
    p = sub.add_parser("link")
    p.add_argument("sources", nargs="*")
    p.add_argument("--list")
    p.add_argument("--apply", action="store_true")
    p.add_argument("--verbose", action="store_true")
    p.add_argument("--repair-only", action="store_true", help="only repair broken links; link no new modules")
    p = sub.add_parser("export")
    p.add_argument("--out")
    p = sub.add_parser("profile")
    p.add_argument("action", choices=("export", "apply"))
    p.add_argument("file", nargs="?", help="apply: the profile file (default: the one in .openbravo-kit/ or the instance root)")
    p.add_argument("--out", help="export: where to write (default .openbravo-kit/ob-profile.json)")
    p.add_argument("--repos-dir", action="append", default=[], help="apply: folder holding your clones (repeatable)")
    p.add_argument("--dump", help="apply: DB dump for the printed restore steps")
    p.add_argument("--apply", action="store_true")
    p = sub.add_parser("properties")
    p.add_argument("--set", action="append", default=[], metavar="KEY=VALUE")
    p.add_argument("--apply", action="store_true")
    p = sub.add_parser("templates")
    p.add_argument("--apply", action="store_true")
    p = sub.add_parser("pgpass")
    p.add_argument("--apply", action="store_true")
    p = sub.add_parser("browser")
    p.add_argument("action", choices=("install", "login-done"))
    p = sub.add_parser("commands")
    p.add_argument("--dump")
    a = ap.parse_args(argv)
    cfg = ob_deploy.load_cfg()
    if not cfg.get("openbravo_root"):
        print("No openbravo_root in .openbravo-kit/config.json; run install.py or ob_scan.py --openbravo <dir> first (adding an Openbravo root, custom root or other folder needs the developer at a real terminal: show the line and let them run it).")
        return 2
    if a.cmd == "browser":
        return cmd_browser(cfg, a)
    if a.cmd == "profile":
        return (cmd_profile_export if a.action == "export" else cmd_profile_apply)(cfg, a)
    return {"check": cmd_check, "link": cmd_link, "export": cmd_export, "properties": cmd_properties,
            "templates": cmd_templates, "pgpass": cmd_pgpass, "commands": cmd_commands}[a.cmd](cfg, a)


if __name__ == "__main__":
    sys.exit(main())
