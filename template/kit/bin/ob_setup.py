#!/usr/bin/env python3
"""Set up / check an Openbravo dev instance. Detects and reports; only non-destructive changes are made, and only with --apply.

  ob_setup.py check                         doctor: JDK/ant/Tomcat/DB/properties/links, with the fix for each problem
  ob_setup.py link <repo or folder>... [--list FILE] [--repair-only] [--apply]
                                            symlink modules from repos into modules/ (by javapackage); dry run by default.
                                            Broken links (instance copied from another machine) are repaired to the
                                            repo copy whose path ends like the old target; --repair-only adds nothing new
  ob_setup.py export [--out FILE]           write the current modules/ links to a list file (reusable with link --list)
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
import os
import re
import shutil
import subprocess
import sys
import time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import guard_bash  # noqa: E402
import ob_agents  # noqa: E402
import ob_deploy  # noqa: E402
import ob_hook  # noqa: E402
import ob_instance  # noqa: E402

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
    if run(["git", "-C", ob, "rev-parse", "--git-dir"])[0] != 0:
        probs.append(f"{ob} is not a git repository, so core-change detection is off: the kit cannot report core files "
                     "changed outside its guards (Codex relies on it). Put the Openbravo root under git to turn it on.")
    changes = ob_hook.core_changes(ws)  # since the last session start
    if changes:
        probs.append(ob_hook.core_note(changes))
    drops = ob_hook.guard_drops(ws)
    if drops:
        probs.append(ob_hook.guard_note(drops))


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
    if not a.sources and not a.list:
        print("Give repos or folders of repos to link from (and/or --list FILE).")
        return 2
    wanted = read_list(a.list) if a.list else None
    sources = a.sources  # list entries carry their own targets (relative to modules/)
    decisions = link_plan(ob, sources, wanted)
    mdir = Path(ob) / "modules"
    made = repaired = 0
    counts = defaultdict(int)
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
        if action != "ok" or a.verbose:
            print(f"{action:9} {pkg}: {detail}" + (f" [as modules/{dst.name}]" if dst is not None and dst.name != pkg else ""))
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
    p = sub.add_parser("properties")
    p.add_argument("--set", action="append", default=[], metavar="KEY=VALUE")
    p.add_argument("--apply", action="store_true")
    p = sub.add_parser("templates")
    p.add_argument("--apply", action="store_true")
    p = sub.add_parser("pgpass")
    p.add_argument("--apply", action="store_true")
    p = sub.add_parser("commands")
    p.add_argument("--dump")
    a = ap.parse_args(argv)
    cfg = ob_deploy.load_cfg()
    if not cfg.get("openbravo_root"):
        print("No openbravo_root in .openbravo-kit/config.json; run install.py or ob_scan.py --openbravo <dir> first (adding an Openbravo root, custom root or other folder needs the developer at a real terminal: show the line and let them run it).")
        return 2
    return {"check": cmd_check, "link": cmd_link, "export": cmd_export, "properties": cmd_properties,
            "templates": cmd_templates, "pgpass": cmd_pgpass, "commands": cmd_commands}[a.cmd](cfg, a)


if __name__ == "__main__":
    sys.exit(main())
