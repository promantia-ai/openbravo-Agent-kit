#!/usr/bin/env python3
"""Optional Eclipse helper. Claude never writes Eclipse workspace metadata (.metadata); it generates the two project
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
import shutil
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
    extras = [e for e in old if (e.get("kind"), e.get("path")) not in tmpl_keys and not is_module_entry(e)
              and e.get("kind") != "output" and not e.get("path", "").startswith(RUNTIME_PREFIX)]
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
                                     "dropped_stale": stale}


def project_name(ob, rel):
    f = Path(ob, rel, ".project")
    m = re.search(r"<name>([^<]+)", f.read_text()) if f.is_file() else None
    return m.group(1) if m else None


def support_report(ob):
    """How the support projects (src-core/-wad/-trl) are wired, from their own .classpath files.
    Openbravo's design: openbravo -> OpenbravoWAD, OpenbravoTrl (project refs in .classpath.template);
    WAD/Trl -> OpenbravoCore; core classes also reach openbravo as openbravo-core.jar in WEB-INF/lib."""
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
            ok.append(f"openbravo project references {', '.join(main_refs)} (core classes come through them and "
                      "openbravo-core.jar in WEB-INF/lib)")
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
        tv = ob_setup_tomcat_major(cfg)
        m = re.search(r"v(\d+)\.", rep["runtime"] or "")
        if tv and m and m.group(1) != tv:
            probs.append(f"Eclipse runtime '{rep['runtime']}' but the instance Tomcat is {tv}.x: define that server in Eclipse "
                         f"and run `ob_eclipse.py generate --runtime-name \"Apache Tomcat v{tv}.{ob_setup_tomcat_minor(cfg)}\" --apply`")
    prefs = Path(ob, ".settings/org.eclipse.jdt.core.prefs")
    lvl = jdk_level(cfg)
    if prefs.is_file() and lvl:
        m = re.search(r"compiler\.compliance=([\d.]+)", prefs.read_text())
        if m and m.group(1) != lvl:
            probs.append(f"Eclipse compiler compliance {m.group(1)} but the instance JDK is {lvl}")
        elif m:
            ok.append(f"Eclipse compliance {m.group(1)} matches the JDK")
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
          f"(new: {len(rep['added_src'])}) · kept your extra entries: {', '.join(rep['kept_extras']) or 'none'}")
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
        tmps = sorted(server.glob("tmp*")) if server.is_dir() else []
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
    return rc


STEPS = """Eclipse setup (Claude cannot click these; do them once). Full guide: .claude/openbravo/eclipse-guide.md
 0. Before you start: {version}
    Build once first (`python3 .claude/openbravo/bin/ob_deploy.py ant smartbuild`): the generated source folders
    (src-gen, srcAD, build/javasqlc) must exist, or Eclipse shows hundreds of errors. Then `ob_eclipse.py generate --apply`
    with Eclipse closed.
 1. File > Import > Existing Projects into Workspace > root = {ob}
    Select: openbravo, {supports}. Do not copy projects into the workspace.{epf}
 2. Window > Preferences > Java > Installed JREs: add {jdk} and make it the default (compliance {lvl}).
 3. Window > Preferences > Server > Runtime Environments > Add > Apache Tomcat v{tmaj}: {tomcat}, JRE = the JDK above.
    If the name differs from the .classpath runtime, run `ob_eclipse.py generate --runtime-name "<name>" --apply`.
 4. Servers view > New > Tomcat v{tmaj} > add the openbravo project. Open the server: Timeouts start/stop = 240 s.
    Keep Eclipse publishing on: ant deploys to $CATALINA_BASE/webapps, Eclipse serves its own copy in wtpwebapps.
    Open launch configuration > Arguments > VM arguments: add the heap size the team uses (e.g. -Xmx2048m).
 5. Stop any Tomcat Claude started (`ob_deploy.py tomcat stop`) so the ports are free. Start the server in Debug.
    Then `python3 .claude/openbravo/bin/ob_eclipse.py verify` and rescan (`ob_scan.py`)
    so Claude knows Eclipse owns Tomcat (it will then never start/stop it).
JS changes: ob_sync copies them into the live webapp; Java method-body changes hot-swap in Debug; anything else: restart in Eclipse."""


def eclipse_version_advice(lvl):
    """Eclipse 4.33 (2024-09) removed compiler support for Java 7 and older (eclipse.dev/eclipse/news/4.33/jdt.php)."""
    if lvl and lvl.startswith("1.") and lvl != "1.8":
        return (f"this instance compiles for Java {lvl}: use Eclipse 2024-06 (4.32) or older, \"Eclipse IDE for Enterprise Java\n"
                "    and Web Developers\" package. 4.33 and newer cannot compile for Java 7 or older.")
    return "any current \"Eclipse IDE for Enterprise Java and Web Developers\" package (it includes the server tools)."


def cmd_steps(cfg, a):
    ob = cfg["openbravo_root"]
    sup = [re.search(r"<name>([^<]+)", Path(ob, p, ".project").read_text()).group(1)
           for p in SUPPORT_PROJECTS if Path(ob, p, ".project").is_file()]
    lvl = jdk_level(cfg)
    epf = Path(ob, "config/eclipse/Openbravo-eclipse-prefs.epf")
    epf = (f"\n    Then File > Import > General > Preferences > {epf}: Openbravo's compiler, formatter and validation settings."
           if epf.is_file() else "")
    print(STEPS.format(ob=ob, supports=", ".join(sup) or "OpenbravoCore, OpenbravoWAD, OpenbravoTrl",
                       version=eclipse_version_advice(lvl), epf=epf,
                       jdk=(cfg.get("tomcat") or {}).get("java_home"), lvl=lvl or "?",
                       tmaj=ob_setup_tomcat_major(cfg) or "?", tomcat=(cfg.get("tomcat") or {}).get("catalina_home")))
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
