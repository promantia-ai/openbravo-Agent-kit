#!/usr/bin/env python3
"""Each agent's layer in an instance: write it, refresh its role-dependent entries, remove it.

Kit-owned files (skills, helper agents, rules, allow list) are listed with their hash in .openbravo-kit/run/installed.json;
removal deletes only those, and only while unchanged. Shared files (hook configs, settings, CLAUDE.local.md) are merged:
only the kit's entries are added or removed. A git-tracked target is never written; if that target holds the agent's
safety hooks (or Codex's config.toml already sets the kit's tables), the agent is not installed at all unless
allow_unguarded is set. Everything written is added to .git/info/exclude.
"""
from __future__ import annotations

import hashlib
import json
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ob_browser  # noqa: E402
import ob_instance  # noqa: E402
from ob_hook import ALLOW_CMDS, HOOK_FILES, KIT, PROMPT_CMDS  # noqa: E402

AGENTS = ("claude", "codex", "antigravity")
SRC = Path(__file__).resolve().parents[2]  # template/: install.py runs this from the source checkout
MANIFEST = f"{KIT}/run/installed.json"
MARK = f"/{KIT}/bin/ob_hook.py"  # every hook entry the kit writes contains this
BEGIN, END = "# >>> openbravo-kit", "# <<< openbravo-kit"
BLOCK = re.compile(rf"(?ms)^{re.escape(BEGIN)}\n.*?^{re.escape(END)}\n?")
CODEX_TABLES = ("features", "sandbox_workspace_write")
CLAUDE_HOOKS = [("PreToolUse", "Edit|Write|MultiEdit|NotebookEdit|Bash", "pre"),
                ("PostToolUse", "Edit|Write|MultiEdit|Bash", "post"),
                ("SessionStart", "startup|resume", "session")]  # reminds until /ob-start is finished
BROWSER_MATCHER = "mcp__ob-browser__.*|mcp__ob-pos-browser__.*"
BROWSER_HOOKS = [("PreToolUse", BROWSER_MATCHER, "pre"), ("PostToolUse", BROWSER_MATCHER, "post")]
BROWSER_ALLOW = [f"mcp__{s}__{t}" for s in ob_browser.SERVERS for t in sorted(ob_browser.SAFE)]
ALLOW = [f"Bash({' '.join(c)}:*)" for c in ALLOW_CMDS]
IMPORTS = [f"@{KIT}/rules.md", f"@{KIT}/agent-notes/claude.md"]
PATHS = {"claude": [".claude/skills/ob-*/", ".claude/agents/ob-*.md", ".claude/settings.local.json", "CLAUDE.local.md"],
         "codex": [".agents/skills/ob-*/", ".codex/hooks.json", ".codex/config.toml", ".codex/rules/openbravo.rules",
                   ".codex/agents/ob-*.toml"],
         "antigravity": [".agents/skills/ob-*/", ".agents/agents/ob-*.md", ".agents/rules/openbravo.md",
                         ".agents/hooks.json"]}
NEXT_STEPS = {
    "codex": "Codex: trust this project once, then run /hooks and approve the kit's hooks (again after a kit update "
             "changes them). Without that approval Codex runs without the kit's guards.",
    "antigravity": "Antigravity: its sandbox lives in the app settings, which the kit does not change. Add these "
                   "permission entries there and allow localhost network access, or builds and server steps will prompt "
                   "or fail:\n{entries}"}


class Conflict(Exception):
    """The target already sets what the kit would write."""


@dataclass
class Shared:
    rel: str
    guard: bool  # holds the agent's safety hooks: refusing it refuses the agent
    add: Callable[[str | None, dict], str]  # (current text, manifest record to update) -> new text
    remove: Callable[[str, dict], str | None]  # None = nothing of the user's left: delete the file
    hint: str  # what to add by hand when the file cannot be written
    idle: bool = False  # nothing to write now: only touched when an earlier install recorded entries in it


_ASK = ('echo "{\\"hookSpecificOutput\\": {\\"hookEventName\\": \\"PreToolUse\\", \\"permissionDecision\\": '
        '\\"ask\\", \\"permissionDecisionReason\\": \\"the kit WHY, so the browser guard cannot run: ask the developer\\"}}";')
ASK_KIT_MISSING, ASK_HOOK_CRASHED = _ASK.replace("WHY", "is missing"), _ASK.replace("WHY", "hook crashed")


def hook_command(agent, event, kit=f"$CLAUDE_PROJECT_DIR/{KIT}", ask=False):
    """Hook command wrapped in sh: a missing kit (moved or deleted instance) must never block every tool call."""
    if re.search(r"[\"'`\\]|\$(?!CLAUDE_PROJECT_DIR/)", kit):
        raise ValueError(f"unsupported character in the instance path: {kit}")
    hook = f"{kit}/bin/ob_hook.py"
    if ask and event == "pre":  # allow-listed browser calls must not pass unguarded: a missing kit or a crash asks
        return (f"sh -c 'if [ -f \"{hook}\" ]; then python3 \"{hook}\" {agent} {event} || {ASK_HOOK_CRASHED} "
                f"else {ASK_KIT_MISSING} fi; exit 0'")
    tail = ""
    if agent == "antigravity":  # an empty PreToolUse reply denies there: answer "ask" when the kit is gone
        tail = ' echo "{\\"decision\\": \\"ask\\"}";' if event == "pre" else ' echo "{}";'
    return f"sh -c '[ -f \"{hook}\" ] && exec python3 \"{hook}\" {agent} {event};{tail} exit 0'"


def local_paths(name):
    """The .git/info/exclude lines for one agent's files (relative to the instance root)."""
    return list(PATHS[name])


MCP_JSON = ".mcp.json"  # a team file: excluded only while the kit has entries in it


def is_tracked(path: Path) -> bool:
    """True when git tracks path; asked from the file's own folder, so a nested repo answers for its files."""
    path = Path(path).absolute()
    d = next((p for p in path.parents if p.is_dir()), Path("/"))
    r = subprocess.run(["git", "-C", str(d), "ls-files", "--error-unmatch", str(path.relative_to(d))],
                       capture_output=True, text=True)
    return r.returncode == 0


def _exclude(ws: Path):
    """(.git/info/exclude of the repo containing ws, ws's prefix inside that repo), or None."""
    def git(*args):
        r = subprocess.run(["git", "-C", str(ws), *args], capture_output=True, text=True)
        return r.stdout.strip() if r.returncode == 0 else None
    top = git("rev-parse", "--show-toplevel")
    excl = git("rev-parse", "--git-path", "info/exclude")
    if not top or not excl:
        return None
    excl = Path(excl) if Path(excl).is_absolute() else ws / excl
    return excl, "" if Path(top).resolve() == ws.resolve() else str(ws.resolve().relative_to(Path(top).resolve())) + "/"


def _excluded(ws: Path, path):
    found = _exclude(ws)
    return bool(found and found[0].is_file() and f"/{found[1]}{path}" in found[0].read_text().splitlines())


def git_unexclude(ws: Path, path):
    """Drop path's line from .git/info/exclude (what git_exclude added)."""
    found = _exclude(ws)
    if found and found[0].is_file():
        excl, prefix = found
        lines = excl.read_text().splitlines()
        if f"/{prefix}{path}" in lines:
            excl.write_text("\n".join(l for l in lines if l != f"/{prefix}{path}") + "\n")


def git_exclude(ws: Path, paths):
    """Add paths (relative to ws) to .git/info/exclude of the repo containing ws (if any). Returns the file or None."""
    found = _exclude(ws)
    if not found:
        return None
    excl, prefix = found
    lines = excl.read_text().splitlines() if excl.is_file() else []
    new = [w for w in (f"/{prefix}{p}" for p in paths) if w not in lines]
    if new:
        excl.parent.mkdir(parents=True, exist_ok=True)
        if "# openbravo-claude-starter (local files)" not in lines:
            new.insert(0, "# openbravo-claude-starter (local files)")
        excl.write_text("\n".join(lines + new) + "\n")
    return excl


# ------------------------------------------------------------------ registry of instances (ob_hook.find_project reads it)
def _registry():
    return Path.home() / ".config/openbravo-kit/instances.json"


def _roots():
    try:
        roots = json.loads(_registry().read_text())
    except (OSError, ValueError):
        return []
    return [r for r in roots if isinstance(r, str)] if isinstance(roots, list) else []


def _save_roots(roots):
    _registry().parent.mkdir(parents=True, exist_ok=True)
    _registry().write_text(json.dumps(roots, indent=2) + "\n")


def register_instance(ws):
    roots, ws = _roots(), str(Path(ws).resolve())
    if ws not in roots:
        _save_roots(roots + [ws])


def unregister_instance(ws):
    roots, ws = _roots(), str(Path(ws).resolve())
    if ws in roots:
        _save_roots([r for r in roots if r != ws])


# ------------------------------------------------------------------ role-dependent entries
def _outside(ws, paths):
    out = []
    for p in paths:
        if p and not Path(p).is_relative_to(ws) and p not in out:
            out.append(p)
    return out


def claude_dirs(ws, cfg):
    """Folders outside the instance Claude may read: v1 custom roots, the Openbravo root, every linked repo."""
    return _outside(ws, [*(cfg.get("custom_roots") or []), cfg.get("openbravo_root"), *(cfg.get("repos") or {})])


def writable_roots(ws, cfg):
    """Codex sandbox: the Tomcat base and every repo confirmed as custom outside the instance."""
    repos = [p for p, r in (cfg.get("repos") or {}).items() if ob_instance.effective_role(r) == "custom"]
    return _outside(ws, [(cfg.get("tomcat") or {}).get("catalina_base"), *repos])


# ------------------------------------------------------------------ shared-file merges
def _json(text):
    return json.loads(text) if text and text.strip() else {}


def _dump(d):
    return json.dumps(d, indent=2) + "\n"


def set_hooks(hooks: dict, want: dict):
    """Leave exactly the kit hook groups in want (event -> list of groups), matched by (matcher, command); user groups
    untouched, groups we emptied dropped."""
    for ev in list(hooks):
        keep = {(g.get("matcher"), g["hooks"][0]["command"]) for g in want.get(ev, [])}
        groups = []
        for g in hooks[ev]:
            old = g.get("hooks", [])
            hs = [h for h in old if MARK not in str(h.get("command", "")) or (g.get("matcher"), h.get("command")) in keep]
            if hs or not old:
                groups.append(g if hs == old else dict(g, hooks=hs))
        if groups or not hooks[ev]:
            hooks[ev] = groups
        else:
            del hooks[ev]
    for ev, groups in want.items():
        for group in groups:
            cmd = group["hooks"][0]["command"]
            if not any(h.get("command") == cmd for g in hooks.get(ev, []) if g.get("matcher") == group.get("matcher")
                       for h in g.get("hooks", [])):
                hooks.setdefault(ev, []).append(group)


def set_list(lst: list, want: list, rec: list, adopt=False):
    """Add want's missing values (recording them) and drop kit values no longer wanted: recorded ones and any naming
    the kit folder. adopt (first install over v2 or install.py's merge) also records wanted values already present."""
    lst[:] = [v for v in lst if v in want or (v not in rec and KIT not in str(v))]
    rec[:] = [v for v in rec if v in want]
    for v in want:
        if v not in lst:
            lst.append(v)
        elif not adopt:
            continue
        if v not in rec:
            rec.append(v)


def _prune(d: dict, *keys):
    """Drop d[key] chains the kit emptied: _prune(s, "permissions", "allow") removes an empty allow, then permissions."""
    if keys and isinstance(d.get(keys[0]), dict):
        _prune(d[keys[0]], *keys[1:])
    if keys and keys[0] in d and not d[keys[0]]:
        del d[keys[0]]


def browser_on(cfg):
    return bool((cfg.get("browser") or {}).get("enabled"))


def browser_servers(ws, cfg) -> dict:
    """name -> MCP server entry; {} unless the browser is on. The POS one only for the old Chromium. Profiles and
    snapshots live in the instance's kit dir (install.py runs this from the kit source)."""
    b, kit = cfg.get("browser") or {}, Path(ws) / KIT
    if not b.get("enabled") or not b.get("npx"):
        return {}
    out = {"ob-browser": ob_browser.server_entry(cfg, "backoffice", b["npx"], kit)}
    if (b.get("pos") or {}).get("choice") == "old" and b.get("pos_executable"):
        out["ob-pos-browser"] = ob_browser.server_entry(cfg, "pos", b["npx"], kit)
    return out


def claude_mcp(ws, cfg):
    """.mcp.json: the kit's browser servers (recorded by name) beside the developer's own."""
    want = browser_servers(ws, cfg)

    def edit(text, rec, want):
        s = _json(text)
        srv = s.setdefault("mcpServers", {})
        mine = rec.get("servers", [])
        clash = [n for n in want if n in srv and n not in mine]
        if clash:
            raise Conflict(f"it already defines {', '.join(clash)}. Rename or remove your server")
        for n in mine:
            srv.pop(n, None)
        srv.update(want)
        rec["servers"] = list(want)
        _prune(s, "mcpServers")
        return _dump(s) if s else None

    hint = "\n".join(f"claude mcp add --scope local -e PATH={shlex.quote(e['env']['PATH'])} {n} -- "
                     f"{shlex.join([e['command'], *e['args']])}"
                     for n, e in want.items())
    return Shared(".mcp.json", False, lambda text, rec: edit(text, rec, want), lambda text, rec: edit(text, rec, {}),
                  hint, idle=not want)


def claude_settings(ws, cfg):
    on = browser_on(cfg)
    want = {}
    for ev, m, arg in CLAUDE_HOOKS + (BROWSER_HOOKS if on else []):
        cmd = hook_command("claude", arg, ask=m == BROWSER_MATCHER)
        want.setdefault(ev, []).append({"matcher": m, "hooks": [{"type": "command", "command": cmd}]})
    allow = ALLOW + (BROWSER_ALLOW if on else [])

    def edit(text, rec, add=True):
        s, adopt = _json(text), add and not rec
        perms = s.setdefault("permissions", {})
        set_list(perms.setdefault("allow", []), allow if add else [], rec.setdefault("allow", []), adopt)
        set_list(perms.setdefault("additionalDirectories", []), claude_dirs(ws, cfg) if add else [],
                 rec.setdefault("additionalDirectories", []), adopt)
        if on or "enabledMcpjsonServers" in rec:  # untouched (and unrecorded) while the browser was never on
            set_list(s.setdefault("enabledMcpjsonServers", []), list(browser_servers(ws, cfg)) if add else [],
                     rec.setdefault("enabledMcpjsonServers", []), adopt)
        set_hooks(s.setdefault("hooks", {}), want if add else {})
        for keys in (("permissions", "allow"), ("permissions", "additionalDirectories"), ("hooks",),
                     ("enabledMcpjsonServers",)):
            _prune(s, *keys)
        return _dump(s) if s or add else None

    return Shared(".claude/settings.local.json", True, edit, lambda text, rec: edit(text, rec, add=False),
                  _dump({"permissions": {"allow": allow}, "hooks": want,
                                                         **({"enabledMcpjsonServers": list(browser_servers(ws, cfg))} if on else {})}))


def claude_imports(ws):
    shared = (ws / "CLAUDE.md").read_text() if (ws / "CLAUDE.md").is_file() else ""

    def add(text, rec):
        text, lines = text or "", rec.setdefault("lines", [])
        have = text.splitlines() + shared.splitlines()
        new = [l for l in IMPORTS if l not in have]
        lines += [l for l in new if l not in lines]
        return text + ("\n" if text and not text.endswith("\n") else "") + "".join(l + "\n" for l in new)

    def remove(text, rec):
        kept = [l for l in text.splitlines()  # an @-import of the kit folder is the kit's, recorded or not
                if l not in rec.get("lines", []) and not (l.startswith("@") and KIT in l)]
        return "\n".join(kept) + "\n" if any(l.strip() for l in kept) else None

    return Shared("CLAUDE.local.md", False, add, remove, "\n".join(IMPORTS))


def codex_hooks(kit):
    want = {ev: [{"hooks": [{"type": "command", "command": hook_command("codex", arg, kit)}]}]
            for ev, arg in (("PreToolUse", "pre"), ("PostToolUse", "post"), ("SessionStart", "session"))}

    def edit(text, want):
        s = _json(text)
        set_hooks(s.setdefault("hooks", {}), want)
        _prune(s, "hooks")
        return _dump(s) if s or want else None

    return Shared(".codex/hooks.json", True, lambda text, rec: edit(text, want), lambda text, rec: edit(text, {}),
                  _dump({"hooks": want}))


def codex_conflicts(text):
    """Lines (comments ignored) that already set [features], [sandbox_workspace_write] or the kit's browser servers,
    in any TOML spelling (also a key under a [mcp_servers] header)."""
    found, table, table_bad = [], [], False
    seg = lambda path: [x.strip().strip("\"'") for x in path.split(".")]
    for line in BLOCK.sub("", text).splitlines():
        code = re.sub(r"\s#.*$", "", line).strip()
        head = re.match(r"\[\[?([^\]]+)\]", code)
        m = head or re.match(r"([\w\"'.\s-]+?)\s*=", code)
        if not m:
            continue
        own = seg(m.group(1))
        full = own if head else table + own
        bad = any(x in CODEX_TABLES for x in own) or (
            not (not head and table_bad) and any(a == "mcp_servers" and b in ob_browser.SERVERS for a, b in zip(full, full[1:])))
        if not head and full[-1] == "mcp_servers":  # mcp_servers = { "ob-browser" = {...} }
            bad = bad or any(re.search(rf"(?<![\w-]){n}(?![\w-])", code[m.end():]) for n in ob_browser.SERVERS)
        if head:
            table, table_bad = own, bad
        if bad:
            found.append(line)
    return found


def codex_block(ws, cfg):
    roots = ", ".join(json.dumps(r) for r in writable_roots(ws, cfg))
    tables = ""
    if (cfg.get("browser") or {}).get("codex_unguarded"):  # unproven guard on Codex: only on --allow-unguarded
        for n, e in browser_servers(ws, cfg).items():
            tables += (f"\n[mcp_servers.{n}]\ncommand = {json.dumps(e['command'])}\nargs = {json.dumps(e['args'])}\n"
                       f"env = {{ PATH = {json.dumps(e['env']['PATH'])} }}\n"
                       'env_vars = ["DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY"]\n')
    return (f"{BEGIN}\n[features]\nhooks = true\n\n[sandbox_workspace_write]\nwritable_roots = [{roots}]\n"
            f"network_access = true\n{tables}{END}\n")


def codex_config(ws, cfg):
    def add(text, rec):
        text = text or ""
        bad = codex_conflicts(text)
        if bad:
            raise Conflict("it already sets " + "; ".join(b.strip() for b in bad) + ". Merge these into your tables")
        if BLOCK.search(text):
            return BLOCK.sub(lambda m: codex_block(ws, cfg), text, count=1)
        return text + ("\n" if text and not text.endswith("\n") else "") + codex_block(ws, cfg)

    def remove(text, rec):
        rest = BLOCK.sub("", text)
        return rest if rest.strip() else None

    return Shared(".codex/config.toml", True, add, remove, codex_block(ws, cfg))


def antigravity_hooks(kit):
    handler = lambda arg: {"type": "command", "command": hook_command("antigravity", arg, kit), "timeout": 30}
    entry = {"PreToolUse": [{"matcher": "*", "hooks": [handler("pre")]}],
             "PostToolUse": [{"matcher": "*", "hooks": [handler("post")]}],
             "SessionStart": [handler("session")]}  # a flat list: a grouped SessionStart makes agy drop the whole file

    def add(text, rec):
        s = _json(text)
        s["openbravo-kit"] = entry
        return _dump(s)

    def remove(text, rec):
        s = _json(text)
        s.pop("openbravo-kit", None)
        return _dump(s) if s else None

    return Shared(".agents/hooks.json", True, add, remove, _dump({"openbravo-kit": entry}))


# ------------------------------------------------------------------ kit-owned files
def _frontmatter(text):
    """(fields, body) of a template/agents/*.md file."""
    _, head, body = text.split("---\n", 2)
    fields = dict(l.split(": ", 1) for l in head.splitlines() if ": " in l)
    return fields, body.lstrip("\n")


def _tree(src: Path, dest: str):
    return {f"{dest}/{p.relative_to(src)}": p.read_bytes() for p in sorted(src.rglob("*"))
            if p.is_file() and "__pycache__" not in p.parts}


def shared_files(name, ws: Path, cfg) -> list[Shared]:
    """The files one agent shares with the developer (needs no template/: removal also runs from an installed kit)."""
    kit = str(ws / KIT)
    return {"claude": [claude_settings(ws, cfg), claude_imports(ws), claude_mcp(ws, cfg)],
            "codex": [codex_hooks(kit), codex_config(ws, cfg)],
            "antigravity": [antigravity_hooks(kit)]}[name]


def kit_files(name) -> dict[str, bytes]:
    """The files the kit owns for one agent: rel path -> content."""
    helpers = sorted((SRC / "agents").glob("ob-*.md"))
    if name == "claude":
        files = {**_tree(SRC / "skills", ".claude/skills"), **{f".claude/agents/{p.name}": p.read_bytes() for p in helpers}}
        return files
    files = _tree(SRC / "skills", ".agents/skills")
    if name == "codex":
        rules = [f"prefix_rule(pattern = {json.dumps(c)}, decision = \"{d}\", justification = \"openbravo-kit\")\n"
                 for cmds, d in ((ALLOW_CMDS, "allow"), (PROMPT_CMDS, "prompt")) for c in cmds]
        files[".codex/rules/openbravo.rules"] = "".join(rules).encode()
        for p in helpers:
            f, body = _frontmatter(p.read_text())
            files[f".codex/agents/{p.stem}.toml"] = (
                f"name = {json.dumps(f['name'])}\ndescription = {json.dumps(f['description'])}\n"
                f"developer_instructions = {json.dumps(body)}\n").encode()
        return files
    for p in helpers:
        f, body = _frontmatter(p.read_text())
        files[f".agents/agents/{p.name}"] = (f"---\nname: {f['name']}\ndescription: {f['description']}\n"
                                             f"tools: [read_file, run_command]\n---\n\n{body}").encode()
    notes = (SRC / "kit/rules.md").read_text() + "\n" + (SRC / "kit/agent-notes/antigravity.md").read_text()
    files[".agents/rules/openbravo.md"] = f"---\ntrigger: always_on\n---\n\n{notes}".encode()
    return files


# ------------------------------------------------------------------ install / refresh / remove
def _sha(data: bytes):
    return hashlib.sha256(data).hexdigest()


def _load(ws):
    try:
        return json.loads((ws / MANIFEST).read_text())
    except (OSError, ValueError):
        return {}


def _save(ws, man):
    (ws / MANIFEST).parent.mkdir(parents=True, exist_ok=True)
    (ws / MANIFEST).write_text(_dump(man))


def _read(p: Path):
    return p.read_text() if p.is_file() else None


def _write(ws, rel, text):
    """Write (or with None delete) ws/rel, only when it changes."""
    p = ws / rel
    if text is None:
        if p.is_file():
            p.unlink()
            _drop_empty_dirs(ws, p.parent)
    elif _read(p) != text:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)


def _drop_empty_dirs(ws, d: Path):
    while d != ws and d.is_relative_to(ws) and d.is_dir() and not any(d.iterdir()):
        d.rmdir()
        d = d.parent


def _delete_owned(ws, rels, owned: dict, kept_by: set):
    """Delete the listed kit files still unchanged and not used by another agent; returns the ones kept as changed."""
    changed = []
    for rel in rels:
        p = ws / rel
        if rel in kept_by or not p.is_file():
            continue
        if _sha(p.read_bytes()) != owned[rel] or is_tracked(p):
            changed.append(rel)
            continue
        p.unlink()
        _drop_empty_dirs(ws, p.parent)
    return changed


def _dry_run(sh, fn, text, rec):
    """Run a shared-file edit on a copy; returns the problem as a message ("" when it would work)."""
    try:
        fn(text, json.loads(json.dumps(rec)))
    except ValueError as e:
        return f"fix {sh.rel} (not valid JSON): {e}"
    except (TypeError, AttributeError, KeyError) as e:
        return f"fix {sh.rel} (unexpected layout: {e.__class__.__name__}: {e})"
    return ""


def install_agent(name, ws: Path, cfg: dict, allow_unguarded=False) -> tuple[bool, list[str]]:
    """Write one agent's layer. Returns (installed?, messages)."""
    ws = Path(ws).resolve()
    files, shared = kit_files(name), shared_files(name, ws, cfg)
    man = _load(ws)
    mine = man.get(name, {"files": {}, "entries": {}})
    shared = [sh for sh in shared if not sh.idle or sh.rel in mine["entries"]]
    msgs, blocked = [], set()
    for sh in shared:
        p, why = ws / sh.rel, ""
        if is_tracked(p):
            why = f"{sh.rel} is tracked in git and the kit never edits team files"
        else:
            try:
                why = _dry_run(sh, sh.add, _read(p), mine["entries"].get(sh.rel, {}))
            except Conflict as e:
                why = f"{sh.rel} {e}"
        if why:
            blocked.add(sh.rel)
            msgs.append(f"{why}. Add this by hand:\n{sh.hint}")
    if any(sh.guard and sh.rel in blocked for sh in shared) and not allow_unguarded:
        return False, msgs + [f"{name} NOT installed: its safety hooks cannot be written. Fix the above, or rerun with "
                              "--allow-unguarded to install its skills and rules without the guards."]
    owned = {}
    for rel, data in files.items():
        p = ws / rel
        if is_tracked(p):
            msgs.append(f"{rel} is tracked in git; left as it is (the kit's version was not written).")
            continue
        if not p.is_file() or p.read_bytes() != data:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        owned[rel] = _sha(data)
    others = {r for a, m in man.items() if a != name for r in m.get("files", {})}
    stale = [r for r in mine["files"] if r not in owned]
    for rel in _delete_owned(ws, stale, mine["files"], others):
        msgs.append(f"{rel}: no longer part of the kit, kept because you changed it.")
    entries = {}
    for sh in shared:
        if sh.rel not in blocked:
            rec = mine["entries"].get(sh.rel, {})
            _write(ws, sh.rel, sh.add(_read(ws / sh.rel), rec))
            entries[sh.rel] = rec
    if MCP_JSON in entries and "excluded" not in entries[MCP_JSON]:  # did the kit add the line, or was it the user's?
        entries[MCP_JSON]["excluded"] = not _excluded(ws, MCP_JSON)
    man[name] = {"files": owned, "entries": entries}
    _save(ws, man)
    git_exclude(ws, local_paths(name) + [MCP_JSON for rel in entries if rel == MCP_JSON])
    if name in NEXT_STEPS:
        msgs.append(NEXT_STEPS[name].format(entries="\n".join(antigravity_entries(ws, cfg))))
    return True, msgs


def antigravity_entries(ws, cfg):
    """The permission entries Antigravity's app settings need (the kit cannot write them)."""
    return [f"  write_file({r})" for r in writable_roots(ws, cfg)] or ["  (none yet: rerun after /ob-map)"]


def missing_hooks(name, ws: Path) -> list[str]:
    """The kit hook events (pre/post/session) whose entry is not in the agent's hook file."""
    ws = Path(ws).resolve()
    try:
        data = json.loads((ws / HOOK_FILES[name]).read_text())
    except (OSError, ValueError):
        data = {}
    found, todo = set(), [data]
    while todo:  # every "command" value, however the agent nests its groups
        d = todo.pop()
        if isinstance(d, dict):
            found.add(d.get("command"))
            todo += d.values()
        elif isinstance(d, list):
            todo += d
    kit = {"claude": f"$CLAUDE_PROJECT_DIR/{KIT}"}.get(name, str(ws / KIT))
    return [ev for ev in ("pre", "post", "session") if hook_command(name, ev, kit) not in found]


def refresh(ws: Path, cfg: dict) -> list[str]:
    """Rewrite the role-dependent entries of the installed agents: Claude's additionalDirectories, Codex's
    writable_roots. Run after the repo roles change."""
    ws = Path(ws).resolve()
    man, msgs = _load(ws), []
    try:
        for agent, sh in [("claude", claude_settings(ws, cfg)), ("claude", claude_mcp(ws, cfg)),
                          ("codex", codex_config(ws, cfg))]:
            p = ws / sh.rel
            if sh.rel not in man.get(agent, {}).get("entries", {}):
                continue
            if is_tracked(p):
                msgs.append(f"{sh.rel} is tracked in git; not updated. Its kit entries should now read:\n{sh.hint}")
                continue
            try:
                bad = _dry_run(sh, sh.add, _read(p), man[agent]["entries"][sh.rel])
                if bad:
                    msgs.append(bad + "; not updated.")
                else:
                    _write(ws, sh.rel, sh.add(_read(p), man[agent]["entries"][sh.rel]))
            except Conflict as e:
                msgs.append(f"{sh.rel} {e}; not updated.")
    finally:  # what was written stays recorded, even when a later file is read-only (Codex's sandbox)
        _save(ws, man)
    return msgs


def remove_agent(name, ws: Path, cfg: dict, remaining: set[str]) -> list[str]:
    """Remove one agent's layer: its unchanged kit files (unless an agent in remaining uses them too) and the kit's
    entries in its shared files. Returns messages naming what was kept."""
    ws = Path(ws).resolve()
    man = _load(ws)
    mine = man.get(name)
    if not mine:
        return []
    shared = [sh for sh in shared_files(name, ws, cfg) if sh.rel in mine.get("entries", {}) and (ws / sh.rel).is_file()]
    bad = [m for sh in shared for m in [_dry_run(sh, sh.remove, (ws / sh.rel).read_text(), mine["entries"][sh.rel])] if m]
    if bad:  # checked before deleting anything: a half-removed agent is worse than none
        return bad + [f"{name} not removed; nothing was changed."]
    msgs = []
    others = {r for a in remaining if a != name for r in man.get(a, {}).get("files", {})}
    for rel in _delete_owned(ws, list(mine["files"]), mine["files"], others):
        msgs.append(f"{rel}: kept because you changed it (or it is tracked in git); delete it yourself if unwanted.")
    for sh in shared:
        p = ws / sh.rel
        if is_tracked(p):
            msgs.append(f"{sh.rel} is tracked in git; remove the kit's entries by hand:\n{sh.hint}")
            continue
        _write(ws, sh.rel, sh.remove(p.read_text(), mine["entries"][sh.rel]))
    if mine.get("entries", {}).get(MCP_JSON, {}).get("excluded"):
        git_unexclude(ws, MCP_JSON)
    del man[name]
    _save(ws, man)
    return msgs
