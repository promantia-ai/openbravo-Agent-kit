#!/usr/bin/env python3
"""Optional Eclipse helper. The agent never writes Eclipse workspace metadata (.metadata); it generates the two project
files Openbravo ships templates for, and prints the UI steps.

  ob_eclipse.py check                       generated sources, .classpath / component vs modules/, runtime and JDK levels
  ob_eclipse.py generate [--runtime-name "Apache Tomcat v8.5"] [--apply] [--force]
        .classpath  = .classpath.template + extra entries you added + every modules/*/src
        .settings/org.eclipse.wst.common.component = template + every modules/*/src -> /WEB-INF/classes, context from properties
        Module web/ folders are NOT added (ant / ob_sync copy them into WebContent/web, which is what gets served).
        Dry run by default; --apply backs the old files up first. Refuses while Eclipse runs unless --force.
  ob_eclipse.py verify [--workspace DIR] [--apply]
        finds <workspace>/.metadata/.plugins/org.eclipse.wst.server.core/tmp*/wtpwebapps/<context>; with --apply copies the
        built webapp there when a server folder exists but the context is missing (never overwrites)
  ob_eclipse.py steps                       the clicks to import the projects and define the Tomcat server
"""
import argparse
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ob_deploy  # noqa: E402
import ob_instance  # noqa: E402

RUNTIME_PREFIX = "org.eclipse.jst.server.core.container/org.eclipse.jst.server.tomcat.runtimeTarget/"
SUPPORT_PROJECTS = ("src-core", "src-wad", "src-trl")  # src-test (OpenbravoTest) is not needed for development; ignored


def eclipse_running(proc="/proc"):
    try:
        pids = [d for d in os.listdir(proc) if d.isdigit()]
    except OSError:
        return False
    for pid in pids:
        try:
            args = Path(proc, pid, "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if args and args[0] and os.path.basename(args[0].decode(errors="ignore")) == "eclipse":
            return True
        if any(b"org.eclipse.equinox.launcher" in a for a in args):
            return True
    return False


def module_srcs(ob):
    return sorted(f"modules/{e['name']}/src" for e in ob_instance.module_entries(ob)
                  if e.get("real") and Path(e["path"], "src").is_dir())


def read_entries(path):
    try:
        return list(ET.parse(path).getroot())
    except (ET.ParseError, OSError):
        return []


def is_module_entry(e):
    return e.get("kind") == "src" and re.match(r"^modules/[^/]+/(src|web)$", e.get("path", ""))


def runtime_name(entries):
    for e in entries:
        if e.get("path", "").startswith(RUNTIME_PREFIX):
            return e.get("path")[len(RUNTIME_PREFIX):]
    return None


def build_classpath(ob, runtime=None):
    """(xml text, report dict)."""
    tmpl = read_entries(Path(ob, ".classpath.template"))
    old = read_entries(Path(ob, ".classpath"))
    if not tmpl:
        raise SystemExit(".classpath.template not found or unreadable in the instance root.")
    runtime = runtime or runtime_name(old) or runtime_name(tmpl)
    old_by_key = {(e.get("kind"), e.get("path")): e for e in old}
    tmpl_keys = {(e.get("kind"), e.get("path")) for e in tmpl}
    out, output_entry = [], None
    for e in tmpl:
        e = old_by_key.get((e.get("kind"), e.get("path")), e)  # keep your attributes (e.g. JRE_CONTAINER settings)
        if e.get("kind") == "output":
            output_entry = e
            continue
        if e.get("path", "").startswith(RUNTIME_PREFIX):
            e = ET.Element("classpathentry", dict(e.attrib, path=RUNTIME_PREFIX + runtime))
        out.append(e)
    have = {e.get("path") for e in out}
    cands = [e for e in old if (e.get("kind"), e.get("path")) not in tmpl_keys and not is_module_entry(e)
             and e.get("kind") != "output" and not e.get("path", "").startswith(RUNTIME_PREFIX)]

    jre = "org.eclipse.jdt.launching.JRE_CONTAINER"
    tmpl_has_jre = any(e.get("path") == jre for e in tmpl)

    def broken_extra(e):
        """hand-added entries Eclipse can only report as errors: a jar/folder that is gone, a source folder nested
        inside a module's src (Eclipse refuses nested source folders), or a second JRE pinned to a JRE name from
        someone's workspace (unbound elsewhere; the template's plain JRE container already uses the default JRE)."""
        p = e.get("path", "")
        if e.get("kind") == "con" and p.startswith(jre + "/") and tmpl_has_jre:
            return True
        if e.get("kind") not in ("lib", "src") or p.startswith("/"):  # /Project/... = workspace project, not checkable
            return False
        return not Path(ob, p).exists() or (e.get("kind") == "src" and re.match(r"^modules/[^/]+/src/.", p))
    extras = [e for e in cands if not broken_extra(e)]
    dropped_extra = sorted(e.get("path") for e in cands if broken_extra(e))
    out += extras
    have |= {e.get("path") for e in extras}
    srcs = [s for s in module_srcs(ob) if s not in have]
    out += [ET.Element("classpathentry", {"kind": "src", "path": s}) for s in srcs]
    if output_entry is not None:
        out.append(output_entry)
    dropped_web = sorted(e.get("path") for e in old if is_module_entry(e) and e.get("path").endswith("/web"))
    stale = sorted(e.get("path") for e in old if is_module_entry(e) and e.get("path").endswith("/src")
                   and not Path(ob, e.get("path")).is_dir())
    lines = ['<?xml version="1.0" encoding="UTF-8"?>', "<classpath>"]
    for e in out:
        e.tail = None
        lines.append("\t" + ET.tostring(e, encoding="unicode").strip())
    lines.append("</classpath>")
    return "\n".join(lines) + "\n", {"runtime": runtime, "module_src": len([s for s in module_srcs(ob)]),
                                     "added_src": [s for s in srcs if (("src", s) not in old_by_key)],
                                     "kept_extras": [e.get("path") for e in extras], "dropped_web": dropped_web,
                                     "dropped_stale": stale, "dropped_extra": dropped_extra}


def project_name(ob, rel):
    f = Path(ob, rel, ".project")
    m = re.search(r"<name>([^<]+)", f.read_text()) if f.is_file() else None
    return m.group(1) if m else None


def support_report(ob):
    """How the support projects (src-core/-wad/-trl) are wired, read from their own .classpath files.
    Which of them openbravo references differs by release; .classpath.template is the source of truth."""
    names = {rel: project_name(ob, rel) for rel in SUPPORT_PROJECTS}
    refs = {rel: [e.get("path")[1:] for e in read_entries(Path(ob, rel, ".classpath"))
                  if e.get("kind") == "src" and e.get("path", "").startswith("/")] for rel in SUPPORT_PROJECTS}
    return names, refs


def build_component(ob, context):
    tmpl = Path(ob, ".settings/org.eclipse.wst.common.component.template")
    txt = tmpl.read_text()
    txt = re.sub(r'(<property name="context-root" value=")[^"]*(")', rf"\g<1>{context}\g<2>", txt)
    txt = re.sub(r'(<wb-module deploy-name=")[^"]*(")', rf"\g<1>{context}\g<2>", txt)
    res = "".join(f'<wb-resource deploy-path="/WEB-INF/classes" source-path="/{s}"/>\n' for s in module_srcs(ob))
    i = txt.find("<dependent-module")
    i = i if i >= 0 else txt.find("<property")
    return txt[:i] + res + txt[i:]


def jdk_level(cfg):
    import ob_setup
    v = ob_setup.java_version((cfg.get("tomcat") or {}).get("java_home"))
    if not v:
        return None
    p = v.split(".")
    return f"1.{p[1]}" if p[0] == "1" else p[0]


PREFS = ".settings/org.eclipse.jdt.core.prefs"
RX_COMPLIANCE = re.compile(r"compiler\.compliance=([\d.]+)")


def compliance(ob):
    """Java level the project compiles for, from the instance's own .settings (Openbravo ships it with each release)."""
    f = Path(ob, PREFS)
    m = RX_COMPLIANCE.search(f.read_text()) if f.is_file() else None
    return m.group(1) if m else None


def shipped_compliance(ob):
    """The committed value, when the instance tracks the prefs file in git: Eclipse rewrites the working copy when
    someone changes the level in its UI, and that local change is what breaks the build path."""
    try:
        r = subprocess.run(["git", "-C", str(ob), "show", f"HEAD:{PREFS}"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = RX_COMPLIANCE.search(r.stdout) if r.returncode == 0 else None
    return m.group(1) if m else None


RX_VAR = re.compile(r"^\s*(?:final\s+)?var\s+[A-Za-z_]\w*\s*=", re.M)


def required_level(ob):
    """(level, file): the lowest compliance the Java code compiles at, from the features it uses (local `var` = Java 10).
    ant usually compiles at the JDK's own level, so newer syntax builds fine there and only fails in Eclipse."""
    roots = [Path(ob, "src")] + [Path(e["path"], "src") for e in ob_instance.module_entries(ob) if e.get("real")]
    for r in roots:
        for f in r.rglob("*.java") if r.is_dir() else []:
            try:
                if RX_VAR.search(f.read_text(errors="ignore")):
                    return "10", f
            except OSError:
                continue
    return None, None


def target_compliance(ob, need=None):
    base = shipped_compliance(ob) or compliance(ob)
    if need and (not base or (level_num(base) or 0) < level_num(need)):
        return need
    return base


def level_num(lvl):
    """'1.8' -> 8, '11' -> 11, unknown -> None."""
    p = (lvl or "").split(".")
    if p[0] == "1" and len(p) > 1 and p[1].isdigit():
        return int(p[1])
    return int(p[0]) if p[0].isdigit() else None


def cmd_check(cfg, a):
    ob = cfg["openbravo_root"]
    probs, ok = [], []
    for d in ("src-gen", "srcAD", "build/javasqlc"):
        (ok if Path(ob, d).is_dir() else probs).append(f"generated sources {d}/" + ("" if Path(ob, d).is_dir()
                                                       else " missing: run `ob_deploy.py ant smartbuild` once before importing"))
    names, refs = support_report(ob)
    for rel, name in names.items():
        if name:
            ok.append(f"project {rel}: {name}" + (f" (uses {', '.join(refs[rel])})" if refs[rel] else ""))
        else:
            probs.append(f"{rel}/.project missing: this Openbravo checkout is incomplete (Eclipse needs project {rel})")
    main_refs = [e.get("path")[1:] for e in read_entries(Path(ob, ".classpath"))
                 if e.get("kind") == "src" and e.get("path", "").startswith("/")]
    tmpl_refs = [e.get("path")[1:] for e in read_entries(Path(ob, ".classpath.template"))
                 if e.get("kind") == "src" and e.get("path", "").startswith("/")]
    if Path(ob, ".classpath").is_file():
        missing = [r for r in tmpl_refs if r not in main_refs]
        if missing:
            probs.append(f".classpath lacks the project reference(s) {', '.join(missing)} from Openbravo's template: "
                         "run `ob_eclipse.py generate --apply`")
        elif main_refs:
            added = [r for r in main_refs if r not in tmpl_refs]
            ok.append(f"openbravo project references {', '.join(tmpl_refs) or 'none'} (from .classpath.template)"
                      + (f" plus {', '.join(added)} added by hand" if added else ""))
    if not Path(ob, ".classpath").is_file():
        probs.append(".classpath missing: run `ob_eclipse.py generate --apply`")
    else:
        _, rep = build_classpath(ob)
        if rep["added_src"]:
            probs.append(f".classpath lacks {len(rep['added_src'])} module src folder(s), e.g. {', '.join(rep['added_src'][:3])}")
        if rep["dropped_web"]:
            probs.append(f".classpath has {len(rep['dropped_web'])} module web/ source folder(s): they only copy JS into "
                         "build/classes and are not served; generate removes them")
        if rep["dropped_stale"]:
            probs.append(f".classpath points to missing folders: {', '.join(rep['dropped_stale'][:3])}")
        if rep["dropped_extra"]:
            probs.append(f".classpath has {len(rep['dropped_extra'])} hand-added entr(y/ies) Eclipse can only show as errors "
                         f"(missing file, or a source folder nested in a module src), e.g. {', '.join(rep['dropped_extra'][:2])}; "
                         "generate removes them")
        tv = ob_setup_tomcat_major(cfg)
        m = re.search(r"v(\d+)\.", rep["runtime"] or "")
        if tv and m and m.group(1) != tv:
            probs.append(f"Eclipse runtime '{rep['runtime']}' but the instance Tomcat is {tv}.x: define that server in Eclipse "
                         f"and run `ob_eclipse.py generate --runtime-name \"Apache Tomcat v{tv}.{ob_setup_tomcat_minor(cfg)}\" --apply`")
    # The project's own compliance is the target. Below the JDK is normal (at 9+, javax.* packages inside classpath jars
    # clash with JDK modules, so Openbravo often keeps it lower); only a level above the JDK cannot compile.
    comp, shipped, lvl = compliance(ob), shipped_compliance(ob), jdk_level(cfg)
    need, need_file = required_level(ob)
    if need and comp and level_num(comp) < level_num(need):
        probs.append(f"Eclipse compliance {comp} is too low for this code: {Path(need_file).relative_to(ob)} uses `var` "
                     f"(Java {need}), so Eclipse shows \"var cannot be resolved\" errors that ant (JDK level) doesn't. Set "
                     f"compliance to {need} or higher, up to the JDK: Project > Properties > Java Compiler")
        comp = None  # reported; skip the committed-value advice, which would push it lower again
    elif need and shipped and level_num(shipped) < level_num(need):
        ok.append(f"Eclipse compliance {comp} (the committed {shipped} is too low for this code, which uses `var`)")
        shipped = None
    if comp and shipped and comp != shipped:
        probs.append(f"Eclipse compliance {comp} differs from the {shipped} committed in {PREFS} (changed locally, usually "
                     "by Eclipse). At 9+ the JARs that carry javax.* packages give \"accessible from more than one module\" "
                     f"errors. With Eclipse closed, restore it: `git checkout -- {PREFS}`")
        comp = shipped
    if comp and lvl and level_num(comp) and level_num(lvl) and level_num(comp) > level_num(lvl):
        probs.append(f"Eclipse compiler compliance {comp} is above the instance JDK {lvl}: use a JDK >= {comp}, or restore "
                     "Openbravo's own .settings/org.eclipse.jdt.core.prefs if it was changed (git diff it)")
    elif comp:
        ok.append(f"Eclipse compliance {comp} (project setting; keep it even when the JDK is newer)"
                  + (f", JDK {lvl}" if lvl else ""))
    ok.append("Eclipse version: " + eclipse_version_advice(comp or lvl).replace("\n    ", " "))
    broken = [e["name"] for e in ob_instance.module_entries(ob) if e.get("broken")]
    if broken:
        probs.append(f"broken links in modules/ (Eclipse shows them as errors): {', '.join(broken)}")
    if eclipse_running():
        ok.append("Eclipse is running (close it before `generate --apply`)")
    print("OK")
    for x in ok:
        print("  - " + x)
    print("Problems" if probs else "No problems found.")
    for x in probs:
        print("  - " + x)
    return 1 if probs else 0


def ob_setup_tomcat_version(cfg):
    import ob_setup
    return ob_setup.tomcat_version((cfg.get("tomcat") or {}).get("catalina_home") or "")


def ob_setup_tomcat_major(cfg):
    v = ob_setup_tomcat_version(cfg)
    return v.split(".")[0] if v else None


def ob_setup_tomcat_minor(cfg):
    v = ob_setup_tomcat_version(cfg)
    return v.split(".")[1] if v and "." in v else "0"


def cmd_generate(cfg, a):
    ob = cfg["openbravo_root"]
    cp, rep = build_classpath(ob, a.runtime_name)
    ctx = (cfg.get("instance") or {}).get("context_name", "openbravo")
    comp = build_component(ob, ctx)
    print(f"Runtime container: {rep['runtime']} · module src folders: {rep['module_src']} "
          f"(new: {len(rep['added_src'])}) · kept {len(rep['kept_extras'])} extra entr(y/ies) you added"
          + (f" ({sum(p.endswith('.jar') for p in rep['kept_extras'])} jars; usually redundant: ant puts lib/runtime and "
             "modules/*/lib/runtime into WEB-INF/lib, which Eclipse already uses)" if rep["kept_extras"] else ""))
    if rep["dropped_extra"]:
        print(f"Dropping {len(rep['dropped_extra'])} hand-added entr(y/ies) Eclipse would show as errors: "
              + ", ".join(rep["dropped_extra"]))
    if rep["dropped_web"]:
        print(f"Dropping {len(rep['dropped_web'])} module web/ source folders (not served; ant/ob_sync copy web files to WebContent/web)")
    if rep["dropped_stale"]:
        print(f"Dropping entries for missing folders: {', '.join(rep['dropped_stale'])}")
    print(f"Component: context '{ctx}', {comp.count('modules/')} module src -> /WEB-INF/classes mappings")
    if not a.apply:
        print("Dry run; add --apply (with Eclipse closed) to write. Old files are backed up.")
        return 0
    if eclipse_running() and not a.force:
        print("Eclipse is running: close it first (it rewrites these files on exit), or pass --force.")
        return 3
    bak = ob_deploy.HERE / "run" / f"eclipse-backup-{time.strftime('%Y%m%d-%H%M%S')}"
    bak.mkdir(parents=True)
    for rel in (".classpath", ".settings/org.eclipse.wst.common.component"):
        if Path(ob, rel).is_file():
            shutil.copy2(Path(ob, rel), bak / Path(rel).name)
    Path(ob, ".classpath").write_text(cp)
    Path(ob, ".settings/org.eclipse.wst.common.component").write_text(comp)

    print(f"Wrote .classpath and .settings/org.eclipse.wst.common.component (backup: {bak}). In Eclipse: F5 on the project, then Project > Clean.")
    return 0


def find_workspaces(ob, given=None):
    if given:
        return [Path(given)]
    found = []
    p = Path(ob).resolve()
    for anc in [p, *list(p.parents)[:3]]:
        for c in [anc, *(x for x in anc.iterdir() if x.is_dir())] if anc.is_dir() else []:
            try:
                if (c / ".metadata").is_dir() and c not in found:
                    found.append(c)
            except OSError:
                pass
    return found


def cmd_verify(cfg, a):
    ob = cfg["openbravo_root"]
    ctx = (cfg.get("instance") or {}).get("context_name", "openbravo")
    built = Path((cfg.get("tomcat") or {}).get("catalina_base") or "", "webapps", ctx)
    rc = 0
    wss = find_workspaces(ob, a.workspace)
    if not wss:
        print("No Eclipse workspace found near the instance; pass --workspace <dir>.")
        return 1
    for ws in wss:
        server = ws / ".metadata/.plugins/org.eclipse.wst.server.core"
        # tmp0, tmp1...: one folder per server; tmp-data.xml and other files are not servers
        tmps = sorted(t for t in server.glob("tmp*") if t.is_dir() and t.name[3:].isdigit()) if server.is_dir() else []
        if not tmps:
            print(f"{ws}: no Tomcat server published yet (define one: `ob_eclipse.py steps`).")
            continue
        for t in tmps:
            target = t / "wtpwebapps" / ctx
            if target.is_dir():
                print(f"{ws}: live webapp {target}")
            elif a.apply and built.is_dir():
                shutil.copytree(built, target, symlinks=True)
                print(f"{ws}: copied {built} -> {target}")
            else:
                rc = 1
                print(f"{ws}: {target} missing" + (f"; `verify --apply` copies it from {built}" if built.is_dir()
                                                   else "; build first (ob_deploy.py ant smartbuild), then publish"))
    if cfg.get("server_mode") != "eclipse":
        print(f"server_mode is {cfg.get('server_mode') or 'not set'}: if Eclipse's server is the one you run, switch with "
              "`python3 .openbravo-kit/bin/ob_deploy.py mode eclipse` (the agent then never starts/stops Tomcat).")
    return rc


RX_OPTS = re.compile(r"^\s*(?:export\s+)?(?:CATALINA_OPTS|JAVA_OPTS)=(.*)$", re.M)
DEBUG_AGENT = re.compile(r"^-(?:agentlib:jdwp|Xrunjdwp|Xdebug)")
PERMGEN = re.compile(r"^-XX:(?:Max)?PermSize=")


def vm_args(cfg, env=None):
    """(args, dropped): the JVM options the team gives Tomcat outside Eclipse ($CATALINA_OPTS / $JAVA_OPTS, e.g. from
    .bashrc, and bin/setenv.sh). An Eclipse-run server ignores both, so they go into its VM arguments. Dropped: debug
    agents (Eclipse's Debug adds its own) and PermGen sizes when the JDK is 8+ (removed there)."""
    env = os.environ if env is None else env
    t = cfg.get("tomcat") or {}
    raw = [env.get("CATALINA_OPTS", ""), env.get("JAVA_OPTS", "")]
    for d in {t.get("catalina_base"), t.get("catalina_home")} - {None, ""}:
        f = Path(d, "bin/setenv.sh")
        raw += RX_OPTS.findall(f.read_text(errors="ignore")) if f.is_file() else []
    jdk = level_num(jdk_level(cfg))
    args, dropped = [], []
    for chunk in raw:
        try:
            toks = [w for word in shlex.split(chunk) for w in word.split()]  # "…" values hold several options
        except ValueError:
            continue
        for a in toks:
            if a.startswith("$") or a in args or a in dropped:
                continue
            (dropped if DEBUG_AGENT.match(a) or (PERMGEN.match(a) and (jdk or 8) >= 8) else args).append(a)
    return args, dropped


def vm_args_step(cfg):
    args, dropped = vm_args(cfg)
    if not args:
        return "Open launch configuration > Arguments > VM arguments: add the heap size the team uses (e.g. -Xmx2048m)."
    out = ("Open launch configuration > Arguments > VM arguments: append the team's Tomcat options (Eclipse ignores\n"
           f"    CATALINA_OPTS/JAVA_OPTS and setenv.sh): {' '.join(args)}")
    if dropped:
        out += f"\n    Left out on purpose: {' '.join(dropped)} (debug agent added by Eclipse / not supported by this JDK)."
    return out


STEPS = """Eclipse setup (the agent cannot click these; do them once). Full guide: .openbravo-kit/eclipse-guide.md
 0. Before you start: {version}
    Build once first (`python3 .openbravo-kit/bin/ob_deploy.py ant smartbuild`): the generated source folders
    (src-gen, srcAD, build/javasqlc) must exist, or Eclipse shows hundreds of errors. Then `ob_eclipse.py generate --apply`
    with Eclipse closed.
 1. File > Import > Existing Projects into Workspace > root = {ob}
    Select only: openbravo, {supports}. With "Search for nested projects" on, leave src-test and anything under
    modules/ unticked (module sources are already in openbravo's build path). Do not copy projects into the workspace.{epf}
 2. Window > Preferences > Java > Installed JREs: add {jdk} and make it the default. Keep the
    project's compiler compliance at {lvl} (its own .settings value), even when the JDK is newer.
 3. Window > Preferences > Server > Runtime Environments > Add > Apache Tomcat v{tmaj}: {tomcat}, JRE = the JDK above.
    If the name differs from the .classpath runtime, run `ob_eclipse.py generate --runtime-name "<name>" --apply`.
 4. Servers view > New > Tomcat v{tmaj} > add the openbravo project. Open the server: Timeouts start/stop = 240 s.
    Keep Eclipse publishing on: ant deploys to $CATALINA_BASE/webapps, Eclipse serves its own copy in wtpwebapps.
    {vmargs}
 5. Stop any Tomcat the agent started (`ob_deploy.py tomcat stop`) so the ports are free. Start the server in Debug.
    Then `python3 .openbravo-kit/bin/ob_eclipse.py verify` and `ob_deploy.py mode eclipse`
    so the agent knows Eclipse owns Tomcat (it will then never start/stop it).
    Prefer no Eclipse server? Keep `mode standalone` (the agent runs Tomcat) and attach Eclipse as a debugger instead:
    Run > Debug Configurations > Remote Java Application > localhost, port {jpda} (hot-swap of method bodies works too).
JS changes: ob_sync copies them into the live webapp; Java method-body changes hot-swap in Debug; anything else: restart in Eclipse.
After any ant build (/ob-deploy, Codex: $ob-deploy): F5 on the openbravo project so Eclipse sees the regenerated sources, then restart.
After linking or adding modules: ant build first (their jars reach WEB-INF/lib only then), then `generate --apply`, then F5."""


def eclipse_version_advice(lvl):
    """lvl = the project's compliance level (what Eclipse must compile for), not the JDK.
    Eclipse 4.33 (2024-09) removed compiler support for Java 7 and older (eclipse.dev/eclipse/news/4.33/jdt.php)."""
    n = level_num(lvl)
    if n and n < 8:
        return (f"this instance compiles for Java {lvl}: use Eclipse 2024-06 (4.32) or older, \"Eclipse IDE for Enterprise Java\n"
                "    and Web Developers\" package. 4.33 and newer cannot compile for Java 7 or older.")
    return "any current \"Eclipse IDE for Enterprise Java and Web Developers\" package (it includes the server tools)."


def cmd_steps(cfg, a):
    ob = cfg["openbravo_root"]
    sup = [re.search(r"<name>([^<]+)", Path(ob, p, ".project").read_text()).group(1)
           for p in SUPPORT_PROJECTS if Path(ob, p, ".project").is_file()]
    lvl = target_compliance(ob, required_level(ob)[0]) or jdk_level(cfg)
    epf =Path(ob, "config/eclipse/Openbravo-eclipse-prefs.epf")
    epf = (f"\n    Then File > Import > General > Preferences > {epf}: Openbravo's compiler, formatter and validation settings."
           if epf.is_file() else "")
    print(STEPS.format(ob=ob, supports=", ".join(sup) or "OpenbravoCore, OpenbravoWAD, OpenbravoTrl",
                       version=eclipse_version_advice(lvl), epf=epf,
                       jdk=(cfg.get("tomcat") or {}).get("java_home"), lvl=lvl or "?",
                       tmaj=ob_setup_tomcat_major(cfg) or "?", jpda=(cfg.get("tomcat") or {}).get("jpda_address", "8000"), vmargs=vm_args_step(cfg), tomcat=(cfg.get("tomcat") or {}).get("catalina_home")))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check")
    p = sub.add_parser("generate")
    p.add_argument("--runtime-name")
    p.add_argument("--apply", action="store_true")
    p.add_argument("--force", action="store_true")
    p = sub.add_parser("verify")
    p.add_argument("--workspace")
    p.add_argument("--apply", action="store_true")
    sub.add_parser("steps")
    a = ap.parse_args(argv)
    cfg = ob_deploy.load_cfg()
    if not cfg.get("openbravo_root"):
        print("No openbravo_root in config.json; run install.py first.")
        return 2
    return {"check": cmd_check, "generate": cmd_generate, "verify": cmd_verify, "steps": cmd_steps}[a.cmd](cfg, a)


if __name__ == "__main__":
    sys.exit(main())
