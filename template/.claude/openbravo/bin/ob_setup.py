#!/usr/bin/env python3
"""Set up / check an Openbravo dev instance. Detects and reports; only non-destructive changes are made, and only with --apply.

  ob_setup.py check                         doctor: JDK/ant/Tomcat/DB/properties/links, with the fix for each problem
  ob_setup.py link <repo or folder>... [--list FILE] [--apply]
                                            symlink modules from repos into modules/ (by javapackage); dry run by default
  ob_setup.py export [--out FILE]           write the current modules/ links to a list file (reusable with link --list)
  ob_setup.py properties --set KEY=VALUE... [--apply]
                                            change Openbravo.properties keys (backup first); dry run by default
  ob_setup.py commands [--dump FILE]        print the DB create/restore and first-build commands, in order (never runs them)

Anything that replaces or deletes (repointing a link, dropping a DB, update.database) is printed as a command for
Claude to run through Bash, where the safety hook asks the user.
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
import ob_deploy  # noqa: E402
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
def cmd_check(cfg, a):
    ob = cfg.get("openbravo_root")
    probs, ok = [], []
    if not ob or not ob_instance.is_ob_root(ob):
        print("No Openbravo instance configured (need a folder with src-core/ and build.xml). Run install.py / ob_scan.py --openbravo <dir>.")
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
        probs.append(f"Tomcat: not found at {home}. Run: ob_scan.py --catalina-home <dir>")
    else:
        ok.append(f"Tomcat: {home} ({tomcat_version(home) or '?'}), base {base}, http port {ob_deploy.http_port(base)}")
        for var, val in (("CATALINA_HOME", os.environ.get("CATALINA_HOME")), ("CATALINA_BASE", os.environ.get("CATALINA_BASE"))):
            if val and os.path.realpath(val) not in (os.path.realpath(home), os.path.realpath(base or home)):
                probs.append(f"Shell {var}={val} is another Tomcat; plain `ant` would deploy there "
                             f"(build.xml uses $CATALINA_BASE, else $CATALINA_HOME). Use `ob_deploy.py ant ...`.")
        rt = ob_deploy.live_runtime(cfg)
        if not rt.get("live_webapp_exists"):
            probs.append(f"Webapp {rt.get('live_webapp')} is not deployed yet: a successful `ob_deploy.py ant smartbuild` creates it.")
        if rt.get("other_tomcats"):
            probs.append(f"Other Tomcat processes running: {rt['other_tomcats']} (port clash possible).")

    # properties / DB
    if not inst["properties_found"]:
        probs.append("config/Openbravo.properties missing: create it from config/Openbravo.properties.template "
                     "(`ob_setup.py properties --set ...`) or run `ant setup`.")
    elif not inst["source_path_ok"]:
        probs.append(f"source.path={inst['source_path']} is not this instance ({ob}); ant uses it. "
                     f"Fix: ob_setup.py properties --set source.path={ob} --apply")
    else:
        ok.append("Openbravo.properties: source.path matches")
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
        probs.append(f"{len(unconf)} repo(s) with unconfirmed role (read-only until confirmed via /ob-map)")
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

    print("OK")
    for x in ok:
        print("  - " + x)
    print("Problems" if probs else "No problems found.")
    for x in probs:
        print("  - " + x)
    return 1 if probs else 0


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


def link_plan(ob_root, sources, wanted=None):
    """Decisions per javapackage: (action, javapackage, detail). Actions: create, ok, conflict, blocked, duplicate, missing."""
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
        dst = mdir / pkg
        current = os.path.realpath(dst) if dst.is_symlink() else None
        if not options:
            decisions.append(("missing", pkg, "in the list but not found in the given repos"))
        elif dst.is_symlink() and not dst.exists():
            decisions.append(("conflict", pkg, f"broken link -> {os.readlink(dst)}; fix: rm '{dst}' && "
                                               f"ln -s '{os.path.relpath(options[0], mdir)}' '{dst}'"))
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


def cmd_link(cfg, a):
    ob = cfg.get("openbravo_root")
    if not a.sources and not a.list:
        print("Give repos or folders of repos to link from (and/or --list FILE).")
        return 2
    wanted = read_list(a.list) if a.list else None
    sources = a.sources  # list entries carry their own targets (relative to modules/)
    decisions = link_plan(ob, sources, wanted)
    mdir = Path(ob) / "modules"
    made = 0
    for action, pkg, detail in decisions:
        if action == "create" and a.apply:
            (mdir / pkg).symlink_to(os.path.relpath(detail, mdir))
            made += 1
        if action != "ok" or a.verbose:
            print(f"{action:9} {pkg}: {detail}")
    counts = defaultdict(int)
    for d in decisions:
        counts[d[0]] += 1
    print("Summary: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())) + (f"; created {made} link(s)." if a.apply
          else ("; dry run, add --apply to create the links." if counts["create"] else "")))
    if made:
        print("Next: rescan (`python3 .claude/openbravo/bin/ob_scan.py`) and confirm new repo roles (/ob-map). New modules exist "
              "in the DB only after `python3 .claude/openbravo/bin/ob_deploy.py ant smartbuild -Dlocal=no` (asks first).")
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
                print(f"{k}: {old!r} -> {sets[k]!r}")
            lines[i] = f"{k}={sets[k]}"
            seen.add(k)
    for k in sets.keys() - seen:
        print(f"{k}: (new) -> {sets[k]!r}")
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


# ------------------------------------------------------------------ commands to run (printed only)
def cmd_commands(cfg, a):
    inst = ob_instance.instance_settings(cfg["openbravo_root"])
    b = inst["bbdd"]
    m = re.match(r"jdbc:postgresql://([^:/]+)(?::(\d+))?", b.get("url", ""))
    host, port = (m.group(1), m.group(2) or "5432") if m else ("localhost", "5432")
    me = "python3 .claude/openbravo/bin/ob_deploy.py"
    conn = f"-h {host} -p {port} -U {b.get('user', 'postgres')}"
    steps = []
    if a.dump:
        steps += [f"createdb {conn} {b.get('sid', '<db>')}",
                  f"pg_restore {conn} -d {b.get('sid', '<db>')} --no-owner '{a.dump}'"
                  if not a.dump.endswith(".sql") else f"psql {conn} -d {b.get('sid', '<db>')} -f '{a.dump}'"]
    steps += [f"{me} ant smartbuild -Dlocal=no   # updates the DB to the code's model, builds, deploys (asks first)",
              f"{me} tomcat start"]
    print("Run these in order, one Bash call each (the safety hook asks for the DB-changing ones):")
    for i, s in enumerate(steps, 1):
        print(f"  {i}. {s}")
    print("Check first: `ob_setup.py check` has no JDK/Tomcat/source.path problems.")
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
    p = sub.add_parser("export")
    p.add_argument("--out")
    p = sub.add_parser("properties")
    p.add_argument("--set", action="append", default=[], metavar="KEY=VALUE")
    p.add_argument("--apply", action="store_true")
    p = sub.add_parser("commands")
    p.add_argument("--dump")
    a = ap.parse_args(argv)
    cfg = ob_deploy.load_cfg()
    if not cfg.get("openbravo_root"):
        print("No openbravo_root in .claude/openbravo/config.json; run install.py or ob_scan.py --openbravo <dir> first.")
        return 2
    return {"check": cmd_check, "link": cmd_link, "export": cmd_export, "properties": cmd_properties,
            "commands": cmd_commands}[a.cmd](cfg, a)


if __name__ == "__main__":
    sys.exit(main())
