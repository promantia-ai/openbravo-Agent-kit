"""Knowledge indexes learned from installed code, with core/vendor code as the reference for "how".

- per-file facts (java types and parents, JS kinds, plug-in points, shortcut hits), collected while ob_scan reads files
- java-index.md: parent type -> defining module, core/vendor usage + example, custom usage + clean example
- ui-index.md: Enyo/Backbone kinds, popups, hooks fired, array extension points, SmartClient classes
- ui-kinds.md: every core/vendor kind with parent and file (lookup table, split out to keep ui-index.md small)
- shortcut checks, each disabled automatically when its pattern is common in core/vendor code
- patch attribution: which module / core path each .diff changes
"""
import os
import re
from collections import defaultdict
from pathlib import Path

# ---------------------------------------------------------------- Java
RX_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.S)
RX_LINE_COMMENT = re.compile(r"^\s*//.*$", re.M)
RX_STRING = re.compile(r'"(?:[^"\\\n]|\\.)*"')
RX_IMPORT = re.compile(r"^\s*import\s+([\w.]+)\s*;", re.M)
RX_PKG = re.compile(r"^\s*package\s+([\w.]+)\s*;", re.M)
RX_TYPE = re.compile(r"\b(abstract\s+)?(?:(?:public|protected|private|static|final|sealed|strictfp)\s+)*"
                     r"(class|interface|enum|@interface)\s+(\w+)\s*([^{;]*)\{")


def strip_generics(s):
    prev = None
    while prev != s:
        prev, s = s, re.sub(r"<[^<>]*>", "", s)
    return s


def java_facts(txt):
    """Types declared in a Java file and the (qualified-if-possible) types they extend/implement."""
    code = RX_LINE_COMMENT.sub("", RX_BLOCK_COMMENT.sub("", txt))
    nostr = RX_STRING.sub('""', code)
    pkg = (RX_PKG.search(code) or [None, ""])[1]
    imports = {i.rsplit(".", 1)[-1]: i for i in RX_IMPORT.findall(code)}
    types, parents = [], []
    for m in RX_TYPE.finditer(nostr):
        kind = "abstract" if m.group(1) else m.group(2).lstrip("@")
        name = m.group(3)
        types.append((f"{pkg}.{name}" if pkg else name, kind))
        hdr = strip_generics(m.group(4))
        chunks = re.split(r"\b(extends|implements|permits)\b", hdr)
        for kw, part in zip(chunks[1::2], chunks[2::2]):
            if kw == "permits":
                continue
            for ref in [r.strip() for r in part.split(",") if r.strip()]:
                ref = ref.split()[0]
                if "." in ref:
                    parents.append(ref)
                elif ref in imports:
                    parents.append(imports[ref])
                else:
                    parents.append(f"{pkg}.{ref}" + "|" + ref)  # same package, or a java.lang / nested type
    return pkg, types, parents


# ---------------------------------------------------------------- JS
RX_ENYO_KIND = re.compile(r"\benyo\.kind\(\s*\{")
RX_ASSIGN_EXTEND = re.compile(r"(?:\b(?:var|let|const)\s+)?([\w.]+)\s*=\s*([A-Z][\w.]*|OB\.[\w.]+)\.extend\(\s*\{")
# Enyo `Kind.extend({...})` as a statement mixes props into the existing prototype (enyo Oop.js: enyo.mixin(this.prototype, props)):
# it changes that kind in place for everyone; it does not create a new kind.
RX_INPLACE = re.compile(r"^[ \t]*((?:OB|enyo)\.[\w.]+)\.extend\(\s*\{", re.M)
RX_ISC_DEFINE =re.compile(r"\bisc\.(?:ClassFactory\.)?defineClass\(\s*['\"]([\w.]+)['\"]\s*,\s*['\"]?(?:isc\.)?([\w.]+)")
RX_POPUP = re.compile(r"\bregisterPopup\(\s*['\"]([\w.]+)['\"]\s*,\s*\{")
RX_EXEC_HOOK = re.compile(r"HookManager\.executeHooks\(\s*['\"](\w+)['\"]")
RX_REG_HOOK = re.compile(r"HookManager\.registerHook\(\s*['\"](\w+)['\"]")
RX_PUSH = re.compile(r"\b((?:OB|enyo)\.[\w.]+?)\.push\(")
RX_PROP = re.compile(r"\b(name|kind)\s*:\s*['\"]([\w.]+)['\"]")


def top_level(txt, start, limit=20000):
    """Text at nesting depth 1 of the object literal starting at txt[start] == '{' (strings kept, nested bodies dropped)."""
    depth, out, i, q = 0, [], start, None
    end = min(len(txt), start + limit)
    while i < end:
        c = txt[i]
        if q:
            if c == "\\":
                if depth == 1:
                    out.append(txt[i:i + 2])
                i += 2
                continue
            if c == q:
                q = None
            if depth == 1:
                out.append(c)
        elif c in "'\"`":
            q = c
            if depth == 1:
                out.append(c)
        elif c in "{[(":
            depth += 1
        elif c in "}])":
            depth -= 1
            if depth == 0:
                break
        elif depth == 1:
            out.append(c)
        i += 1
    return "".join(out)


def js_facts(txt):
    kinds = []  # (name, parent, how)
    for m in RX_ENYO_KIND.finditer(txt):
        props = dict(RX_PROP.findall(top_level(txt, m.end() - 1))[::-1])  # first occurrence wins
        if props.get("name"):
            kinds.append((props["name"], props.get("kind", "enyo.Control"), "enyo.kind"))
    for m in RX_ASSIGN_EXTEND.finditer(txt):
        kinds.append((m.group(1), m.group(2), "extend"))
    for m in RX_ISC_DEFINE.finditer(txt):
        kinds.append(("isc." + m.group(1), "isc." + m.group(2), "isc"))
    popups = []
    for m in RX_POPUP.finditer(txt):
        props = dict(RX_PROP.findall(top_level(txt, m.end() - 1))[::-1])
        popups.append((m.group(1), props.get("kind", "?"), props.get("name", "?")))
    return {"kinds": kinds, "popups": popups, "inplace": set(RX_INPLACE.findall(txt)),
            "hooks_fired": set(RX_EXEC_HOOK.findall(txt)),
            "hooks_used": RX_REG_HOOK.findall(txt), "pushes": set(RX_PUSH.findall(txt))}


# ---------------------------------------------------------------- shortcut checks
def _admin_mode(t):
    return len(re.findall(r"\bsetAdminMode\s*\(", t)) > len(re.findall(r"finally\s*\{[^}]*restorePreviousMode", t))


def _hook_no_callback(t):
    return len(RX_REG_HOOK.findall(t)) > 0 and len(re.findall(r"callbackExecutor\s*\(", t)) < len(RX_REG_HOOK.findall(t))


RX_JS_NOISE = re.compile(r"/\*.*?\*/|//[^\n]*|'(?:[^'\\\n]|\\.)*'|\"(?:[^\"\\\n]|\\.)*\"|`(?:[^`\\]|\\.)*`", re.S)


def _global_var(t):
    """A var/let/const declared at brace depth 0 (indentation is not trusted)."""
    code = RX_JS_NOISE.sub("''", t)
    depth = 0
    for m in re.finditer(r"[{}]|\b(?:var|let|const)\s+\w+\s*=", code):
        s = m.group(0)
        if s == "{":
            depth += 1
        elif s == "}":
            depth -= 1
        elif depth == 0:
            return True
    return False


CHECKS = {
    # id: (language, description, predicate(text) -> bool). Foreign prototype / SmartClient patches are module-level (v1).
    "hardcoded-id": ("java", "hardcoded 32-hex record IDs", lambda t: bool(re.search(r'"[0-9A-Fa-f]{32}"', t))),
    "sql-concat": ("java", "SQL/HQL built by concatenating values into quotes (use named parameters)",
                   lambda t: bool(re.search(r"""=\s*'"\s*\+\s*[A-Za-z_]""", t))),
    "admin-mode-no-finally": ("java", "OBContext.setAdminMode without restorePreviousMode in finally", _admin_mode),
    "sysout-logging": ("java", "System.out / printStackTrace instead of a logger",
                       lambda t: bool(re.search(r"\bSystem\.(?:out|err)\.print|\.printStackTrace\(\s*\)", t))),
    "hardcoded-message-java": ("java", "user-facing text hardcoded in exceptions (use AD messages)",
                               lambda t: bool(re.search(r'new\s+OBException\(\s*"[A-Z][a-z]+\s+\w+', t))),
    "legacy-servlet": ("java", "new HttpSecureAppServlet screen (legacy UI)",
                       lambda t: bool(re.search(r"extends\s+HttpSecureAppServlet\b", t))),
    "hook-no-callback": ("js", "POS hook handler without callbackExecutor on every registration", _hook_no_callback),
    "global-var": ("js", "new global JS variable (not wrapped in a function scope)", _global_var),
    "hardcoded-text-js": ("js", "hardcoded UI text instead of OB.I18N labels",
                          lambda t: bool(re.search(r"\b(?:content|label|title|placeholder)\s*:\s*'[A-Z][a-z]+(?:\s+[a-z]+){1,}'", t))),
}
CORE_PREVALENCE_LIMIT = 0.05  # a check hitting >= 5% of core/vendor files of its language is "normal here" and disabled
MIN_CORE_SAMPLE = 20


def file_hits(lang, txt):
    return {cid for cid, (l, _, fn) in CHECKS.items() if l == lang and fn(txt)}


def evaluate_checks(mods):
    """Per check: core/vendor prevalence and whether it is active."""
    total = {"java": 0, "js": 0}
    hits = defaultdict(int)
    for m in mods:
        if m["status"] == "custom":
            continue
        for f in m["files"]:
            total[f["lang"]] += 1
            for c in f["hits"]:
                hits[c] += 1
    out = {}
    for cid, (lang, desc, _) in CHECKS.items():
        n = total[lang]
        share = hits[cid] / n if n else 0.0
        out[cid] = {"desc": desc, "lang": lang, "core_files": hits[cid], "core_total": n, "share": share,
                    "active": n < MIN_CORE_SAMPLE or share < CORE_PREVALENCE_LIMIT}
    return out


def module_debt(m, checks):
    """{check id: [files]} for active checks, plus v1 module-level findings as file lists."""
    debt = defaultdict(list)
    for f in m["files"]:
        for c in f["hits"]:
            if checks[c]["active"]:
                debt[c].append(f["path"])
    return debt


def flagged_files(mods, checks):
    s = set()
    for m in mods:
        if m["status"] == "custom":
            for f in m["files"]:
                if any(checks[c]["active"] for c in f["hits"]) or f.get("foreign"):
                    s.add(f["path"])
    return s


# ---------------------------------------------------------------- indexes
def _rel(path, ob_root):
    if ob_root and (path == ob_root or path.startswith(ob_root.rstrip(os.sep) + os.sep)):
        return os.path.relpath(path, ob_root)
    return path


RX_TESTISH = re.compile(r"(^|/)(src-test|test|tests)/|Test[^/]*$|/test[^/]*\.js$", re.I)


def _pick(paths, avoid=()):
    """Example file: not flagged, production code before tests, then the smallest (easiest to read)."""
    clean = [p for p in paths if p not in avoid]
    if not clean:
        return None
    return min(clean, key=lambda p: (bool(RX_TESTISH.search(p)), os.path.getsize(p) if os.path.exists(p) else 1 << 30, p))


def java_index(mods, ob_root, flagged):
    defined = {}  # fqcn -> (module, kind, file)
    by_simple = defaultdict(list)
    for m in mods:
        for f in m["files"]:
            for fq, kind in f.get("types", ()):
                defined.setdefault(fq, (m, kind, f["path"]))
                by_simple[fq.rsplit(".", 1)[-1]].append(fq)
    uses = defaultdict(lambda: {"ref": [], "custom": []})
    for m in mods:
        bucket = "custom" if m["status"] == "custom" else "ref"
        for f in m["files"]:
            for p in f.get("parents", ()):
                fq = p
                if "|" in p:  # same-package guess or bare name
                    guess, simple = p.split("|")
                    fq = guess if guess in defined else (by_simple[simple][0] if len(by_simple[simple]) == 1 else None)
                if fq and fq in defined:
                    uses[fq][bucket].append(f["path"])
    rows = []
    for fq, u in uses.items():
        mod, kind, src = defined[fq]
        if mod["status"] == "custom":
            continue  # the index is about extending core/vendor types
        ex_ref = _pick(u["ref"])
        ex_cus = _pick(u["custom"], flagged)
        rows.append((len(u["ref"]) + len(u["custom"]), fq, kind, mod["javapackage"], src, len(u["ref"]), ex_ref,
                     len(u["custom"]), ex_cus, len(u["custom"]) and not ex_cus))
    rows.sort(key=lambda r: (-r[0], r[1]))
    out = ["# Java extension index", "",
           "Generated by `ob_scan.py` from the installed code. One row per core/vendor type that some class extends or implements.",
           "**Copy the API shape from the core/vendor example**; the custom example is a clean one (no shortcut flags), shown only",
           "to see how this project wires things. `(only flagged custom uses)` means every custom use has shortcuts: don't copy those.",
           "Find a type: `grep -n '<SimpleName>' .claude/openbravo/java-index.md`.", "",
           "| Type | Kind | Defined in | Core/vendor uses | Core/vendor example | Custom uses | Clean custom example |",
           "|---|---|---|---|---|---|---|"]
    for _, fq, kind, pkg, src, nref, ex_ref, ncus, ex_cus, only_flagged in rows:
        out.append(f"| `{fq}` | {kind} | `{pkg}` | {nref or ''} | {_rel(ex_ref, ob_root) if ex_ref else ''} | {ncus or ''} | "
                   f"{_rel(ex_cus, ob_root) if ex_cus else ('(only flagged custom uses)' if only_flagged else '')} |")
    # abstract types / interfaces offered by core-vendor that nobody uses yet
    unused = sorted(fq for fq, (m, kind, _) in defined.items()
                    if m["status"] != "custom" and kind in ("interface", "abstract") and fq not in uses
                    and re.search(r"(Hook|Handler|Process|Observer|Provider|Extension|Callout|Service)$", fq))
    if unused:
        out += ["", "## Unused core/vendor extension types (interfaces / abstract classes nobody implements yet)", ""]
        out += [f"- `{fq}` ({defined[fq][1]}, `{defined[fq][0]['javapackage']}`): {_rel(defined[fq][2], ob_root)}" for fq in unused]
    return "\n".join(out) + "\n", len(rows)


def ui_index(mods, ob_root, flagged):
    kinds = {}  # name -> (module, parent, how, file)
    children = defaultdict(lambda: {"ref": [], "custom": []})
    popups = defaultdict(lambda: {"ref": [], "custom": []})
    hooks = defaultdict(list)
    pushes = defaultdict(lambda: {"ref": [], "custom": []})
    inplace = defaultdict(lambda: {"ref": [], "custom": []})
    for m in mods:
        bucket = "custom" if m["status"] == "custom" else "ref"
        for f in m["files"]:
            js = f.get("js")
            if not js:
                continue
            for name, parent, how in js["kinds"]:
                if bucket == "ref":
                    kinds.setdefault(name, (m, parent, how, f["path"]))
                children[parent][bucket].append((name, f["path"]))
            for win, kind, name in js["popups"]:
                popups[win][bucket].append((kind, f["path"]))
            for k in js["inplace"]:
                inplace[k][bucket].append(f["path"])
            if bucket == "ref":
                for h in js["hooks_fired"]:
                    hooks[h].append(f["path"])
            for p in js["pushes"]:
                pushes[re.sub(r"\.prototype$", "", p.rsplit(".", 1)[0]) + "." + p.rsplit(".", 1)[1]][bucket].append(f["path"])

    def ex(lst, avoid=()):
        p = _pick([x[1] if isinstance(x, tuple) else x for x in lst], avoid)
        return _rel(p, ob_root) if p else ""

    out = ["# UI extension index (Enyo / Backbone / SmartClient)", "",
           "Generated by `ob_scan.py`. Core/vendor definitions are the reference; custom examples exclude flagged files.",
           "Find a kind: `grep -n 'OB.UI.ModalAction' .claude/openbravo/ui-index.md`.", ""]
    ext = [(n, k) for n, k in kinds.items() if children.get(n)]
    ext.sort(key=lambda x: -(len(children[x[0]]["ref"]) + len(children[x[0]]["custom"])))
    out += ["## Kinds that get extended", "",
            "| Kind | Parent | Defined in | Core/vendor subkinds | Example | Custom subkinds | Clean custom example |", "|---|---|---|---|---|---|---|"]
    for n, (m, parent, how, src) in ext:
        c = children[n]
        out.append(f"| `{n}` | `{parent}` | {_rel(src, ob_root)} | {len(c['ref']) or ''} | {ex(c['ref'])} | "
                   f"{len(c['custom']) or ''} | {ex(c['custom'], flagged)} |")
    out += ["", "## Popups registered into windows (`OB.UI.WindowView.registerPopup`)", "",
            "| Window | Core/vendor popups | Example | Custom popups | Clean custom example |", "|---|---|---|---|---|"]
    for w, c in sorted(popups.items()):
        out.append(f"| `{w}` | {len(c['ref']) or ''} | {ex(c['ref'])} | {len(c['custom']) or ''} | {ex(c['custom'], flagged)} |")
    out += ["", "## Kinds changed in place (`Kind.extend({...})` as a statement)", "",
            "Enyo mixes these properties into the existing kind's prototype, so every instance changes (an override, not a subkind).",
            "Prefer a hook or a subkind; if you must, call `this.inherited(arguments)` in overridden methods.", "",
            "| Kind | Core/vendor files doing it | Example | Custom files doing it | Clean custom example |", "|---|---|---|---|---|"]
    for k, c in sorted(inplace.items(), key=lambda x: -(len(x[1]["ref"]) + len(x[1]["custom"]))):
        out.append(f"| `{k}` | {len(c['ref']) or ''} | {ex(c['ref'])} | {len(c['custom']) or ''} | {ex(c['custom'], flagged)} |")
    out += ["", "## Arrays extended with `.push` (menus, toolbars, models, filters)", "",
            "| Array | Core/vendor pushes | Example | Custom pushes | Clean custom example |", "|---|---|---|---|---|"]
    for a, c in sorted(pushes.items(), key=lambda x: -(len(x[1]["ref"]) + len(x[1]["custom"]))):
        if len(c["ref"]) + len(c["custom"]) < 2 and not c["custom"]:
            continue
        out.append(f"| `{a}` | {len(c['ref']) or ''} | {ex(c['ref'])} | {len(c['custom']) or ''} | {ex(c['custom'], flagged)} |")
    out += ["", "## JS hooks fired by core/vendor (`HookManager.executeHooks`)", "", "| Hook | Fired in |", "|---|---|"]
    out += [f"| `{h}` | {', '.join(sorted({_rel(p, ob_root) for p in ps})[:3])} |" for h, ps in sorted(hooks.items())]
    out += ["", f"Every core/vendor kind ({len(kinds)}), with parent and file: `.claude/openbravo/ui-kinds.md` (grep it)."]
    allk = ["# All core/vendor kinds", "", "Generated by `ob_scan.py`. Grep, don't read whole: "
            "`grep -n 'OB.UI.ModalAction' .claude/openbravo/ui-kinds.md`.", "",
            "| Kind | Parent | How | File |", "|---|---|---|---|"]
    allk += [f"| `{n}` | `{p}` | {how} | {_rel(src, ob_root)} |" for n, (m, p, how, src) in sorted(kinds.items())]
    return "\n".join(out) + "\n", "\n".join(allk) + "\n", len(kinds)


# ---------------------------------------------------------------- patches
RX_PLUS = re.compile(r"^\+\+\+\s+(\S+)", re.M)
CORE_TOP = {"src", "src-core", "src-db", "src-wad", "src-trl", "src-util", "src-test", "src-jmh", "web", "WebContent",
            "lib", "referencedata", "config", "build.xml"}


def attribute_patch(text):
    """Targets of a unified diff: list of (owner, path) where owner is a module javapackage, 'core' or '?'."""
    out = []
    for p in RX_PLUS.findall(text):
        if p == "/dev/null":
            continue
        parts = p.split("/")
        if parts[0] in ("a", "b") and len(parts) > 1:
            parts = parts[1:]
        if "modules" in parts and parts.index("modules") + 1 < len(parts):
            i = parts.index("modules")
            out.append((parts[i + 1], "/".join(parts[i + 2:])))
        elif parts[0] in CORE_TOP:
            out.append(("core", "/".join(parts)))
        else:
            out.append(("?", "/".join(parts)))
    return out
