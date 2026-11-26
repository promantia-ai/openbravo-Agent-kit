#!/usr/bin/env python3
"""Scan an Openbravo instance: classify modules (core / vendor / custom / deployed copy) from the repos that
modules/ links into, infer what each module does, and build the knowledge indexes. Python 3.9+ standard library only.

Writes into .openbravo-kit/:  module-map.md, extension-points.md, java-index.md, ui-index.md, guard.json, config.json
Settings come from .openbravo-kit/config.json (written by install.py) or CLI flags.
"""
import argparse
import json
import os
import re
import shlex
import sys
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ob_agents  # noqa: E402
import ob_browser  # noqa: E402
import ob_index  # noqa: E402
import ob_instance  # noqa: E402

MARKER = Path("src-db/database/sourcedata/AD_MODULE.xml")
# Openbravo root folders that belong to the platform itself (never edit; extend instead).
CORE_DIRS = ["src", "src-core", "src-db", "src-wad", "src-trl", "src-util", "src-test",
             "src-jmh", "web", "WebContent", "lib", "referencedata", "build.xml"]
SKIP = {".git", "node_modules", "build", "WebContent", "src-gen", "attachments", ".gradle",
        "target", "modules", "dist", "coverage", "isomorphic", "lib", "libs", "vendor", "enyo"}  # last ones: bundled 3rd-party JS

# Base types whose subclasses are well-known Openbravo extension points.
KNOWN_BASES = {
    "EntityPersistenceEventObserver": "DAL event handler (on save/update/delete)",
    "SimpleCallout": "callout (field change in a form)",
    "BaseActionHandler": "action handler (JS -> server call)",
    "BaseProcessActionHandler": "process definition handler (parameter window)",
    "DalBaseProcess": "background / scheduled process",
    "BaseComponentProvider": "component provider (registers JS/CSS/templates)",
    "ProcessHQLQuery": "POS master-data query",
    "ProcessHQLQueryValidated": "POS master-data query",
    "JSONProcessSimple": "mobile JSON service",
    "ImportEntryProcessor": "import entry processor (async sync)",
    "DataSynchronizationProcess": "POS data synchronization",
    "DefaultDataSourceService": "datasource",
    "ReadOnlyDataSourceService": "datasource",
    "HttpSecureAppServlet": "classic servlet / report (legacy UI)",
    "ModuleScript": "module script (runs on update.database)",
    "BuildValidation": "build validation",
    "BaseReportActionHandler": "report process",
    "WebService": "REST web service",
}

RX_CLASS = re.compile(r"\bclass\s+\w+(?:<[^>{]*>)?\s+((?:extends|implements)[^{]+)\{")
RX_INSTANCE = re.compile(r"Instance<\s*(\w+)\s*>")
RX_PACKAGE = re.compile(r"^\s*package\s+([\w.]+)\s*;", re.M)
RX_IMPORT = re.compile(r"^\s*import\s+(?:static\s+)?([a-z][\w.]*)\.[A-Z]\w*", re.M)
RX_REG_HOOK = re.compile(r"HookManager\.registerHook\(\s*['\"](\w+)")
RX_EXEC_HOOK = re.compile(r"HookManager\.executeHooks\(\s*['\"](\w+)")
RX_PROTO = re.compile(r"\b((?:OB|enyo|isc)\.[\w.]+?)\.prototype\.(\w+)\s*=")
RX_ISC_PATCH = re.compile(r"\b(isc\.\w+|OB\.\w+)\.(?:addProperties|addClassProperties|changeDefaults)\(")
RX_EXTEND = re.compile(r"\b(OB\.[\w.]+)\.extend\(")
RX_DEFINES = re.compile(r"(?:defineClass\(\s*|\bname:\s*)['\"]([\w.]+)['\"]")
RX_STATEAPI = re.compile(r"OB\.App\.StateAPI\.[\w.]+?\.(add\w+|register\w+)\(")


def rows(path, tag):
    """Rows of an Openbravo sourcedata XML file as dicts (tag -> text)."""
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError):
        return []
    return [{c.tag: (c.text or "").strip() for c in r} for r in root.iter(tag)]


def find_modules(root, depth=2):
    root = Path(root)
    found = []
    if (root / MARKER).is_file():
        found.append(root)
    if depth == 0:
        return found
    try:
        children = sorted(p for p in root.iterdir() if p.is_dir() and p.name not in SKIP - {"modules"}
                          and not p.name.startswith("."))
    except OSError:
        return found
    for child in children:
        found += find_modules(child, depth - 1)
    return found


def walk_files(mod_dir, exts, skip=SKIP):
    for dp, dns, fns in os.walk(mod_dir):
        dns[:] = [d for d in dns if d not in skip and not d.startswith(".")]
        for f in fns:
            if f.endswith(exts):
                yield Path(dp) / f


def read(p):
    try:
        return p.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def scan_module(mod_dir):
    sd = mod_dir / "src-db/database/sourcedata"
    meta = (rows(sd / "AD_MODULE.xml", "AD_MODULE") or [{}])[0]
    m = {
        "dir": str(mod_dir),
        "javapackage": meta.get("JAVAPACKAGE") or mod_dir.name,
        "name": meta.get("NAME", ""),
        "version": meta.get("VERSION", ""),
        "type": {"M": "module", "P": "pack", "T": "template"}.get(meta.get("TYPE", "M"), meta.get("TYPE", "")),
        "description": " ".join(meta.get("DESCRIPTION", "").split())[:160],
        "dbprefix": [r.get("NAME", "") for r in rows(sd / "AD_MODULE_DBPREFIX.xml", "AD_MODULE_DBPREFIX")],
        "depends": sorted({r.get("DEPENDANT_MODULE_NAME", "") for r in
                           rows(sd / "AD_MODULE_DEPENDENCY.xml", "AD_MODULE_DEPENDENCY")} - {""}),
        "bases": defaultdict(int), "implements": defaultdict(int), "offers_java": set(),
        "foreign_packages": set(), "imports": set(), "java_files": 0, "js_files": 0,
        "js_hooks_used": defaultdict(int), "js_hooks_offered": set(), "proto_overrides": set(),
        "isc_patches": set(), "extends_ui": set(), "stateapi": set(), "js_defines": set(),
        "own_tables": [], "extended_tables": {}, "config_script": defaultdict(int), "ad_counts": {},
        "files": [],  # per-file facts for the indexes and shortcut checks (see ob_index)
    }
    for f in walk_files(mod_dir, (".java",)):
        m["java_files"] += 1
        txt = read(f)
        pkg = RX_PACKAGE.search(txt)
        foreign = bool(pkg and not pkg.group(1).startswith(m["javapackage"]) and "src-util" not in f.parts)
        if foreign:
            m["foreign_packages"].add(pkg.group(1))
        _, types, parents = ob_index.java_facts(txt)
        m["files"].append({"path": str(f), "lang": "java", "types": types, "parents": parents,
                           "hits": ob_index.file_hits("java", txt), "foreign": foreign})
        for hdr in RX_CLASS.findall(txt):
            for name in re.findall(r"[A-Z]\w+", re.sub(r"<[^>]*>", "", hdr)):
                if name in KNOWN_BASES:
                    m["bases"][name] += 1
                elif name.endswith("Hook"):
                    m["implements"][name] += 1
        m["offers_java"].update(RX_INSTANCE.findall(txt))
        m["imports"].update(RX_IMPORT.findall(txt))
    for f in walk_files(mod_dir, (".js", ".jsx", ".ts", ".tsx")):
        if f.name.endswith(".min.js") or "/lib/" in str(f).replace("\\", "/"):
            continue  # vendored third-party libraries
        m["js_files"] += 1
        txt = read(f)
        for h in RX_REG_HOOK.findall(txt):
            m["js_hooks_used"][h] += 1
        m["js_hooks_offered"].update(RX_EXEC_HOOK.findall(txt))
        protos = {f"{a}.{b}" for a, b in RX_PROTO.findall(txt)}
        patches = set(RX_ISC_PATCH.findall(txt))
        m["proto_overrides"].update(protos)
        m["isc_patches"].update(patches)
        m["extends_ui"].update(RX_EXTEND.findall(txt))
        m["stateapi"].update(RX_STATEAPI.findall(txt))
        m["js_defines"].update(RX_DEFINES.findall(txt))
        m["files"].append({"path": str(f), "lang": "js", "js": ob_index.js_facts(txt),
                           "hits": ob_index.file_hits("js", txt), "_protos": protos, "_patches": patches})
    # patching a class the module defines itself is normal; only foreign classes are risks
    own = m["js_defines"] | {"isc." + d for d in m["js_defines"]}
    m["proto_overrides"] = {p for p in m["proto_overrides"] if p.rsplit(".", 1)[0] not in own}
    m["isc_patches"] = {c for c in m["isc_patches"] if c not in own}
    for fi in m["files"]:
        if fi["lang"] == "js":
            fi["foreign"] = bool({p for p in fi.pop("_protos") if p.rsplit(".", 1)[0] not in own}
                                 or {c for c in fi.pop("_patches") if c not in own})
    model = mod_dir / "src-db/database/model"
    m["own_tables"] = sorted(p.stem for p in (model / "tables").glob("*.xml"))
    for p in (model / "modifiedTables").glob("*.xml"):
        try:
            for t in ET.parse(p).getroot().iter("table"):
                m["extended_tables"][t.get("name")] = [c.get("name") for c in t.iter("column")]
        except ET.ParseError:
            pass
    cs = mod_dir / "src-db/database/configScript.xml"
    if cs.is_file():
        try:
            for ch in ET.parse(cs).getroot():
                if ch.get("tablename"):
                    m["config_script"][f"{ch.get('tablename')}.{ch.get('columnname')}"] += 1
        except ET.ParseError:
            pass
    for tag in ("AD_WINDOW", "AD_TAB", "AD_FIELD", "AD_PROCESS", "OBUIAPP_PROCESS", "AD_MESSAGE"):
        f = sd / f"{tag}.xml"
        if f.is_file():
            m["ad_counts"][tag] = read(f).count(f"<{tag}>")
    return m


def undeclared_deps(mods):
    """{custom javapackage: {other module javapackage, ...}} for Java imports of a non-core module (its classes or
    generated entities) that is not in the importing module's dependency tree. ant compiles everything together, so
    these build only while both modules are installed and on matching branches."""
    by_name = {m["name"]: m for m in mods if m["name"]}
    owners = sorted((m for m in mods if m["status"] != "core"), key=lambda m: -len(m["javapackage"]))

    def owner(pkg):
        return next((o for o in owners if pkg == o["javapackage"] or pkg.startswith(o["javapackage"] + ".")), None)

    res = {}
    for m in mods:
        if m["status"] != "custom" or not m.get("imports"):
            continue
        tree, todo = set(), list(m["depends"])
        while todo:
            n = todo.pop()
            if n not in tree:
                tree.add(n)
                todo += by_name.get(n, {}).get("depends", [])
        missing = {o["javapackage"] for o in map(owner, m["imports"])
                   if o and o is not m and o["name"] not in tree}
        if missing:
            res[m["javapackage"]] = missing
    return res


def role_signals(m):
    """Short, factual description of what a module contributes."""
    s = []
    if m["type"] != "module":
        s.append(m["type"])
    for base, n in sorted(m["bases"].items(), key=lambda x: -x[1]):
        s.append(f"{n}x {KNOWN_BASES[base].split(' (')[0]}")
    if m["implements"]:
        s.append("Java hooks: " + ", ".join(sorted(m["implements"])))
    if m["js_hooks_used"]:
        s.append(f"POS hooks: {len(m['js_hooks_used'])}")
    if m["js_files"]:
        s.append(f"{m['js_files']} JS files")
    if m["own_tables"]:
        s.append(f"{len(m['own_tables'])} own tables")
    if m["extended_tables"]:
        s.append("extends tables " + ", ".join(sorted(m["extended_tables"])[:6])
                 + ("…" if len(m["extended_tables"]) > 6 else ""))
    if m["config_script"]:
        s.append(f"config script: {sum(m['config_script'].values())} AD changes")
    ad = {k: v for k, v in m["ad_counts"].items() if v}
    if ad:
        s.append("AD " + " ".join(f"{k.replace('AD_', '').replace('OBUIAPP_', '').lower()}:{v}" for k, v in ad.items()))
    return "; ".join(s) or "metadata only"


def classify(custom_roots, ob_root, custom_prefixes, repos=None, entries=None):
    """Status per module. Order of evidence: v1 --custom roots, then the repo a modules/ entry links into
    (role from config; unconfirmed repos count as vendor), then --custom-prefix for real folders, else vendor."""
    mods = []
    custom_pkgs = {}
    repos = repos or {}
    by_path = {e["path"]: e for e in entries or []}
    for r in custom_roots:
        for d in find_modules(r):
            m = scan_module(d)
            m["status"] = "custom"
            custom_pkgs[m["javapackage"]] = m
            mods.append(m)
    if ob_root:
        for d in find_modules(ob_root):
            m = scan_module(d)
            pkg = m["javapackage"]
            entry = by_path.get(str(d)) or by_path.get(str(Path(d)))
            repo = entry.get("repo") if entry else None
            m["repo"] = repo
            m["is_link"] = bool(entry and entry["is_link"])
            if Path(d).resolve() == Path(ob_root).resolve():
                m["status"] = "core"
            elif pkg in custom_pkgs:
                src = custom_pkgs[pkg]
                src["deployed_at"] = str(d)
                src["deployed_is_link"] = Path(d).resolve() == Path(src["dir"]).resolve()
                continue  # same module, already scanned from its source repo
            elif repo and repo in repos:
                m["status"] = ob_instance.effective_role(repos[repo])
                m["unconfirmed"] = not repos[repo].get("confirmed")
            elif any(pkg.startswith(p) for p in custom_prefixes):
                m["status"] = "custom"
                m["no_repo"] = not repo
            else:
                m["status"] = "vendor"
            mods.append(m)
    return mods


def find_patches(roots):
    out = set()
    for r in roots:
        for f in walk_files(Path(r), (".diff", ".patch"), SKIP - {"modules"}):
            out.add(str(f))
    return sorted(out)


def build_guard(mods, ob_root):
    entries = []
    if ob_root:
        for d in CORE_DIRS:
            p = Path(ob_root) / d
            if p.exists():
                entries.append({"path": str(p.resolve()), "reason":
                                "Openbravo core platform. Extend it from a custom module (see .openbravo-kit/extension-guide.md); "
                                "if truly unavoidable, write a .diff patch into the custom repo instead of editing in place."})
    for m in mods:
        if m["status"] == "vendor" and m.get("unconfirmed"):
            entries.append({"path": str(Path(m["dir"]).resolve()), "reason":
                            f"Module {m['javapackage']} comes from repo {m['repo']} whose role (custom/vendor) is not confirmed yet. "
                            "Run /ob-map (Codex: $ob-map) and confirm the repo roles; until then it is read-only."})
        elif m["status"] == "vendor":
            entries.append({"path": str(Path(m["dir"]).resolve()), "reason":
                            f"Vendor module {m['javapackage']} (not yours). Extend it via its hooks/AD from a custom module."})
        if m.get("deployed_at") and not m.get("deployed_is_link"):
            entries.append({"path": str(Path(m["deployed_at"]).resolve()), "reason":
                            f"Deployed copy of custom module {m['javapackage']}; it is overwritten on deploy. Edit {m['dir']} instead."})
    return entries


def esc(s):
    return str(s).replace("|", "\\|")


def render_repos(cfg, entries):
    repos = cfg.get("repos") or {}
    out = []
    if repos:
        out += ["## Repos linked into modules/", "",
                "Role decides what the agent may edit. Unconfirmed repos are read-only until confirmed with /ob-map (Codex: $ob-map).", "",
                "| Repo | Role | Confirmed | Suggested | Modules |", "|---|---|---|---|---|"]
        for path, r in sorted(repos.items()):
            mods = r.get("modules", [])
            out.append(f"| `{path}` | {r.get('role')} | {'yes' if r.get('confirmed') else '**no**'} | {r.get('suggested', '')} | "
                       f"{len(mods)}: {esc(', '.join(mods[:4]))}{'…' if len(mods) > 4 else ''} |")
        out.append("")
    broken = [e["name"] for e in entries or [] if e.get("broken")]
    if broken:
        out += [f"Broken links in modules/: {', '.join(broken)}", ""]
    return out


def render_debt(custom, checks):
    out = ["## Shortcuts found in custom code (don't copy these)", "",
           "Checks run on every custom file. A check whose pattern is common in core/vendor code is switched off here, "
           "because it is normal for this codebase.", ""]
    off = [f"`{c}` ({v['core_files']}/{v['core_total']} core/vendor files)" for c, v in checks.items() if not v["active"]]
    if off:
        out += ["Switched off (common in core/vendor): " + ", ".join(off), ""]
    any_debt = False
    for m in sorted(custom, key=lambda x: x["javapackage"]):
        debt = ob_index.module_debt(m, checks)
        if not debt:
            continue
        any_debt = True
        out.append(f"- `{m['javapackage']}`")
        for c, files in sorted(debt.items(), key=lambda x: -len(x[1])):
            shown = ", ".join(os.path.relpath(f, m["dir"]) for f in files[:3])
            out.append(f"  - {checks[c]['desc']}: {len(files)} file(s), e.g. {shown}")
    if not any_debt:
        out.append("- none")
    return out + [""]


def render_patches(patches):
    if not patches:
        return []
    out = ["## Patch files (mapped, not applied)", "", "| Patch | Changes |", "|---|---|"]
    for p in patches:
        targets = ob_index.attribute_patch(read(Path(p)))
        owners = defaultdict(int)
        for owner, _ in targets:
            owners[owner] += 1
        out.append(f"| `{p}` | {esc(', '.join(f'{o} ({n} files)' for o, n in sorted(owners.items())) or 'no +++ lines')} |")
    return out + [""]


def render_map(mods, patches, cfg, checks=None, entries=None):
    custom = [m for m in mods if m["status"] == "custom"]
    vendor = [m for m in mods if m["status"] in ("vendor", "core")]
    used_by = defaultdict(list)
    for m in custom:
        for d in m["depends"]:
            used_by[d].append(m["javapackage"])
    out = ["# Openbravo module map", "",
           "Generated by `.openbravo-kit/bin/ob_scan.py`. Do not edit; rerun /ob-map (Codex: $ob-map) after module changes.", "",
           f"- Openbravo instance (core, read-only): {cfg.get('openbravo_root') or '—'}",
           f"- Extra custom roots (v1 layout): {', '.join(cfg['custom_roots']) or '—'}",
           f"- Custom modules: **{len(custom)}** · vendor/core modules: **{len(vendor)}** · patch files in custom code: **{len(patches)}**", ""]
    no_repo = sorted(m["javapackage"] for m in custom if m.get("no_repo"))
    if no_repo:
        out += [f"- Custom modules that are real folders in modules/ (not in any git repo; changes there are not versioned): "
                f"{', '.join(no_repo)}", ""]
    out += render_repos(cfg, entries)
    out += ["## Custom modules", "", "| Module | Name | Prefix | Depends on | What it contributes |", "|---|---|---|---|---|"]
    for m in sorted(custom, key=lambda x: x["javapackage"]):
        out.append(f"| `{m['javapackage']}` | {esc(m['name'])} | {','.join(m['dbprefix'])} | "
                   f"{esc(', '.join(m['depends']))} | {esc(role_signals(m))} |")
    out += ["", "## Vendor / core modules", "",
            "| Module | Name | Version | Prefix | Custom modules depending on it | Hook points offered |", "|---|---|---|---|---|---|"]
    for m in sorted(vendor, key=lambda x: (x["status"] != "core", x["javapackage"])):
        hp = len(m["offers_java"]) + len(m["js_hooks_offered"])
        out.append(f"| `{m['javapackage']}`{' (core)' if m['status'] == 'core' else ''} | {esc(m['name'])} | {m['version']} | "
                   f"{','.join(m['dbprefix'])} | {len(used_by.get(m['name'], []))} | {hp or ''} |")
    out += ["", "## Upgrade risks found", "",
            "These customizations bypass declared extension points and tend to break on Openbravo upgrades.", ""]
    risky = False
    undeclared = undeclared_deps(mods)
    for m in sorted(custom, key=lambda x: x["javapackage"]):
        items = []
        if undeclared.get(m["javapackage"]):
            items.append(f"uses Java classes/entities of modules it does not declare as dependencies: "
                         f"{', '.join(sorted(undeclared[m['javapackage']]))} (build breaks if those are missing or on another branch)")
        if m["proto_overrides"]:
            items.append(f"JS prototype overrides: {', '.join(sorted(m['proto_overrides'])[:8])}")
        if m["isc_patches"]:
            items.append(f"SmartClient class patches: {', '.join(sorted(m['isc_patches'])[:8])}")
        if m["foreign_packages"]:
            items.append(f"Java classes outside own package (possible core class shadowing): {', '.join(sorted(m['foreign_packages'])[:5])}")
        if m.get("deployed_at") and not m.get("deployed_is_link"):
            items.append(f"deployed as a copy at {m['deployed_at']}")
        if items:
            risky = True
            out.append(f"- `{m['javapackage']}`: " + "; ".join(items))
    if patches:
        risky = True
        out.append(f"- {len(patches)} patch files modify core/vendor code directly (see \"Patch files\" below)")
    if not risky:
        out.append("- none")
    out.append("")
    if checks:
        out += render_debt(custom, checks)
    out += render_patches(patches)
    return "\n".join(out) + "\n"


ARCH_START, ARCH_END = "<!-- ob:generated:start -->", "<!-- ob:generated:end -->"
FLOWS = [  # (heading, base classes / hook-name test)
    ("Integrations: web services", lambda b, h: b in ("WebService", "JSONProcessSimple")),
    ("Integrations: background / scheduled processes", lambda b, h: b == "DalBaseProcess"),
    ("POS -> backoffice: import / sync processing", lambda b, h: b in ("ImportEntryProcessor", "DataSynchronizationProcess")
     or (h and "Loader" in b)),
    ("Backoffice -> POS: master data", lambda b, h: b in ("ProcessHQLQuery", "ProcessHQLQueryValidated")),
    ("Business rules on save", lambda b, h: b == "EntityPersistenceEventObserver"),
]


def render_architecture(mods, cfg):
    custom = sorted((m for m in mods if m["status"] == "custom"), key=lambda m: m["javapackage"])
    t, inst = cfg.get("tomcat") or {}, cfg.get("instance") or {}
    out = [f"_Generated by ob_scan.py on {__import__('time').strftime('%Y-%m-%d')}; rerun /ob-map (Codex: $ob-map) to refresh._", "",
           "### How this instance runs", "",
           f"- Root: `{cfg.get('openbravo_root')}` · context `{inst.get('context_name', '?')}` · deploy mode "
           f"`{inst.get('deploy_mode', '?')}` · DB `{(inst.get('bbdd') or {}).get('sid', '?')}`",
           f"- Tomcat: `{t.get('catalina_home', '?')}` ({t.get('owner') or '?'}, {'running' if t.get('running') else 'not running'})"
           f" · JDK `{t.get('java_home', '?')}` · live webapp `{t.get('live_webapp', '?')}`",
           f"- In Development: {', '.join(cfg.get('in_development') or []) or 'none'}", "",
           "### Repos linked into modules/", ""]
    for path, r in sorted((cfg.get("repos") or {}).items()):
        out.append(f"- `{path}` ({r.get('role')}{'' if r.get('confirmed') else ', unconfirmed'}): {', '.join(r.get('modules', []))}")
    out += ["", f"### Custom modules ({len(custom)})", "",
            "Business roles: see `.openbravo-kit/module-roles.md`.", ""]
    for heading, test in FLOWS:
        rows = []
        for m in custom:
            hits = [f"{n}x {b}" for b, n in m["bases"].items() if test(b, False)]
            hits += [f"{n}x {h}" for h, n in m["implements"].items() if test(h, True)]
            if hits:
                rows.append(f"- `{m['javapackage']}`: {', '.join(hits)}")
        out += [f"### {heading}", ""] + (rows or ["- none"]) + [""]
    return "\n".join(out)


def write_architecture(path, text):
    """Replace only the generated block; everything the developer wrote stays."""
    if not path.is_file():
        return False
    cur = path.read_text()
    if ARCH_START in cur and ARCH_END in cur:
        new = cur[:cur.index(ARCH_START) + len(ARCH_START)] + "\n" + text + "\n" + cur[cur.index(ARCH_END):]
    else:
        new = cur.rstrip() + f"\n\n{ARCH_START}\n{text}\n{ARCH_END}\n"
    path.write_text(new)
    return True


def render_points(mods):
    by_pkg = {m["javapackage"]: m for m in mods}
    offered_java, impl_java = defaultdict(set), defaultdict(set)
    offered_js, used_js = defaultdict(set), defaultdict(set)
    tables, cfgscript, stateapi = defaultdict(list), defaultdict(set), defaultdict(set)
    for m in mods:
        for h in m["offers_java"]:
            offered_java[h].add(m["javapackage"])
        for h in m["implements"]:
            impl_java[h].add(m["javapackage"])
        for h in m["js_hooks_offered"]:
            offered_js[h].add(m["javapackage"])
        for h in m["js_hooks_used"]:
            used_js[h].add(m["javapackage"])
        for t, cols in m["extended_tables"].items():
            tables[t].append(f"{m['javapackage']} ({len(cols)})")
        for k in m["config_script"]:
            cfgscript[k].add(m["javapackage"])
        for a in m["stateapi"]:
            stateapi[a].add(m["javapackage"])

    def owner(pkgs):
        return ", ".join(f"`{p}`" + ("" if by_pkg[p]["status"] != "custom" else "*") for p in sorted(pkgs))

    out = ["# Extension points in this installation", "",
           "Generated by `ob_scan.py` from the code actually installed, so it matches your Openbravo version.",
           "`*` marks custom modules. Before adding a customization, look for a hook point here that fires at the right moment.", ""]
    out += ["## Java hook points (`@Inject @Any Instance<X>`)", "",
            "Implement the interface in a custom module class (CDI picks it up). Check the injection site for call order and arguments.", "",
            "| Hook interface | Invoked in | Implemented by |", "|---|---|---|"]
    for h in sorted(set(offered_java) | {k for k in impl_java if k.endswith("Hook")}):
        out.append(f"| `{h}` | {owner(offered_java.get(h, set())) or '?'} | {owner(impl_java.get(h, set()))} |")
    out += ["", "## POS (Enyo / mobile) JS hooks", "",
            "Register with `OB.UTIL.HookManager.registerHook('<name>', function (args, callbacks) { …; "
            "OB.UTIL.HookManager.callbackExecutor(args, callbacks); })`. Always call the executor, also on error paths.", "",
            "| Hook | Fired in | Used by |", "|---|---|---|"]
    for h in sorted(set(offered_js) | set(used_js)):
        out.append(f"| `{h}` | {owner(offered_js.get(h, set())) or '?'} | {owner(used_js.get(h, set()))} |")
    if stateapi:
        out += ["", "## POS state API (newer React-based POS)", "", "| Method | Used in |", "|---|---|"]
        out += [f"| `{a}` | {owner(p)} |" for a, p in sorted(stateapi.items())]
    out += ["", "## Tables extended with EM_ columns", "", "| Table | Extended by (column count) |", "|---|---|"]
    out += [f"| {t} | {', '.join(sorted(v))} |" for t, v in sorted(tables.items())]
    if cfgscript:
        out += ["", "## Template config-script changes (AD of other modules changed without code)", "",
                "| table.column | Changed by |", "|---|---|"]
        out += [f"| {k} | {owner(v)} |" for k, v in sorted(cfgscript.items())]
    return "\n".join(out) + "\n"


def widening(guard_file, guard, old_cfg, cfg, ws, entries):
    """What this scan would open up compared with config.json as stored: paths the stored settings guard and the new
    ones do not, new Codex writable roots, a new Openbravo root or custom root, and new extra folders for the agent. Repos confirmed as custom in line with the scanner's suggestion are
    expected (ob_instance.widens already stopped the others). A first scan (no guard.json yet) opens nothing."""
    if not guard_file.is_file():
        return []
    dropped = []
    if any(old_cfg.get(k) != cfg.get(k) for k in ("openbravo_root", "custom_roots", "custom_prefixes", "repos")):
        ob = old_cfg.get("openbravo_root")
        if ob != cfg.get("openbravo_root"):
            entries = ob_instance.module_entries(ob) if ob and Path(ob).is_dir() else []
        roots = [r for r in old_cfg.get("custom_roots") or [] if Path(r).is_dir()]
        old = build_guard(classify(roots, ob, old_cfg.get("custom_prefixes") or [], old_cfg.get("repos"), entries), ob)
        new_paths = {e["path"] for e in guard}
        dropped = [e["path"] for e in old if e["path"] not in new_paths]
    old_repos = old_cfg.get("repos") or {}
    became_custom = [os.path.realpath(p) for p, r in (cfg.get("repos") or {}).items()
                     if ob_instance.effective_role(r) == "custom"
                     and not (p in old_repos and ob_instance.effective_role(old_repos[p]) == "custom")]
    expected = lambda p: any(p == r or p.startswith(r + os.sep) for r in became_custom)  # noqa: E731
    roots = [r for r in ob_agents.writable_roots(ws, cfg) if r not in ob_agents.writable_roots(ws, old_cfg)]
    real = lambda ps: {os.path.realpath(p) for p in ps if p}  # noqa: E731
    moved = [p for p in [*(cfg.get("custom_roots") or []), cfg.get("openbravo_root")]
             if p and os.path.realpath(p) not in real([*(old_cfg.get("custom_roots") or []), old_cfg.get("openbravo_root")])]
    # Claude's extra folders: a repo linked from modules/ comes from the instance (and stays guarded until confirmed);
    # any other new folder (a --repo-role for a path nothing links into) comes from the command line
    linked = real(p for p, r in (cfg.get("repos") or {}).items() if r.get("linked"))
    dirs = [d for d in ob_agents.claude_dirs(ws, cfg) if d not in ob_agents.claude_dirs(ws, old_cfg)
            and os.path.realpath(d) not in linked]
    return [p for p in dict.fromkeys(dropped + roots + moved + dirs) if p in moved or not expected(os.path.realpath(p))]


def human_only(argv, why):
    """Stop before anything is written, with the exact command for the developer to run in their terminal."""
    cmd = shlex.join(["python3", str(Path(__file__).resolve()), *(sys.argv[1:] if argv is None else argv)])
    sys.exit(f"{why}, so it needs the developer at a terminal; nothing was changed. Ask the user to run this "
             f"themselves:\n  {cmd}")


def main(argv=None):
    here = Path(__file__).resolve().parent.parent  # .openbravo-kit
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--custom", action="append", help="custom modules root (repeatable)")
    ap.add_argument("--openbravo", help="Openbravo source tree (the one you build with ant)")
    ap.add_argument("--custom-prefix", action="append", help="javapackage prefix of your own modules inside the Openbravo tree")
    ap.add_argument("--repo-role", action="append", default=[], metavar="PATH=custom|vendor",
                    help="confirm the role of a repo that modules/ links into (repeatable)")
    ap.add_argument("--confirm-suggested", action="store_true", help="accept the suggested role of every unconfirmed repo")
    ap.add_argument("--catalina-home", help="Tomcat used by this instance (default: config, then $CATALINA_HOME)")
    ap.add_argument("--catalina-base", help="Tomcat base if different from home (default: config, then $CATALINA_BASE)")
    ap.add_argument("--java-home", help="JDK for ant/Tomcat (default: config, then $JAVA_HOME)")
    ap.add_argument("--no-runtime", action="store_true", help="skip Tomcat process and database detection")
    ap.add_argument("--docs", help="architecture.md whose generated block to refresh (default: <workspace>/docs/ob/architecture.md)")
    ap.add_argument("--out", default=str(here), help="output folder")
    a = ap.parse_args(argv)
    cfg_file = Path(a.out) / "config.json"
    cfg = json.loads(cfg_file.read_text()) if cfg_file.is_file() else {}
    old_cfg = json.loads(json.dumps(cfg))  # update_repos changes the repo entries in place
    cfg["custom_roots"] = a.custom or cfg.get("custom_roots", [])
    cfg["openbravo_root"] = a.openbravo or cfg.get("openbravo_root")
    cfg["custom_prefixes"] = a.custom_prefix or cfg.get("custom_prefixes", [])
    if not cfg["custom_roots"] and not cfg["openbravo_root"]:
        sys.exit("Nothing to scan: pass --custom and/or --openbravo (or run install.py).")
    for p in cfg["custom_roots"] + [cfg["openbravo_root"] or "."]:
        if not Path(p).is_dir():
            sys.exit(f"Not a directory: {p}")

    ob = cfg["openbravo_root"]
    entries = ob_instance.module_entries(ob) if ob else []
    if ob:
        pkg_of = {}
        for e in entries:
            if e.get("real"):
                meta = (rows(Path(e["real"]) / MARKER, "AD_MODULE") or [{}])[0]
                pkg_of[e["path"]] = meta.get("JAVAPACKAGE") or e["name"]
        try:
            cfg["repos"] = ob_instance.update_repos(cfg.get("repos"), entries, pkg_of, a.repo_role, a.confirm_suggested)
        except ob_instance.NeedsTerminal as e:
            human_only(argv, f"--repo-role {' '.join(e.args[0])} lets the agent edit code the scanner did not "
                             "suggest as custom")
        cfg["instance"] = ob_instance.instance_settings(ob)
        if not a.no_runtime:
            cli = {k: getattr(a, k) for k in ("catalina_home", "catalina_base", "java_home") if getattr(a, k)}
            cfg["tomcat"] = ob_instance.runtime(cfg, cfg["instance"], cli)
            dev, why = ob_instance.in_development_modules(ob)
            cfg["in_development"] = dev if dev is not None else []
            cfg["in_development_note"] = why

    mods = classify(cfg["custom_roots"], ob, cfg["custom_prefixes"], cfg.get("repos"), entries)
    out = Path(a.out)
    ws = out.parent if out.name == ".openbravo-kit" else None
    guard = build_guard(mods, ob)
    if not sys.stdin.isatty():
        widened = widening(out / "guard.json", guard, old_cfg, cfg, ws or out.resolve().parent, entries)
        if widened:
            human_only(argv, f"This would let the agent write to {', '.join(widened[:5])}"
                             + (f" and {len(widened) - 5} more" if len(widened) > 5 else ""))
    custom_repos = [p for p, r in (cfg.get("repos") or {}).items() if ob_instance.effective_role(r) == "custom"]
    patches = find_patches(cfg["custom_roots"] + custom_repos)
    checks = ob_index.evaluate_checks(mods)
    flagged = ob_index.flagged_files(mods, checks)
    out.mkdir(parents=True, exist_ok=True)
    (out / "module-map.md").write_text(render_map(mods, patches, cfg, checks, entries))
    (out / "extension-points.md").write_text(render_points(mods))
    jtxt, njava = ob_index.java_index(mods, ob, flagged)
    (out / "java-index.md").write_text(jtxt)
    utxt, ktxt, nkinds = ob_index.ui_index(mods, ob, flagged)
    (out / "ui-index.md").write_text(utxt)
    (out / "ui-kinds.md").write_text(ktxt)
    (out / "guard.json").write_text(json.dumps(guard, indent=2))
    arch = Path(a.docs) if a.docs else (ws / "docs/ob/architecture.md" if ws else None)
    if arch:
        write_architecture(arch, render_architecture(mods, cfg))
    if ob:
        cfg.setdefault("browser", {})["pos"] = ob_browser.decide(ob, arch or out / "architecture.md")
    cfg_file.write_text(json.dumps(cfg, indent=2))
    if ws and (ws / ob_agents.MANIFEST).is_file():  # the installed agents' role-dependent entries follow the new roles
        try:
            for msg in ob_agents.refresh(ws, cfg):
                print(msg)
        except PermissionError:  # Codex's sandbox keeps .codex/ read-only to the agent
            print("rerun install.py from your terminal to update Codex's writable folders")
    n = defaultdict(int)
    for m in mods:
        n[m["status"]] += 1
    print(f"Scanned {len(mods)} modules ({dict(n)}), {len(patches)} patch files, {njava} java types, {nkinds} UI kinds -> {out}")
    pending = [p for p, r in (cfg.get("repos") or {}).items() if not r.get("confirmed")]
    if pending:
        print(f"{len(pending)} repo(s) have an unconfirmed role and are read-only until confirmed (see module-map.md).")
    if not mods:
        print("WARNING: no modules found. A module folder contains src-db/database/sourcedata/AD_MODULE.xml.")


if __name__ == "__main__":
    main()
