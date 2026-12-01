#!/usr/bin/env python3
"""The one hook command every agent's config points at:  ob_hook.py <agent> pre|post|session  (payload on stdin).

The agent's adapter turns its payload into an Event; evaluate() decides (edit guard, shell check, web sync, session
reminder, core-change report); the adapter renders the Verdict in the agent's own format. Outside an Openbravo
instance it does nothing. Every anomaly (unknown tool, unreadable payload, guard bug) is appended to
.openbravo-kit/run/hook-errors.log, which the session reminder reports.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import traceback
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
import guard_bash  # noqa: E402
import guard_core  # noqa: E402
import ob_deploy  # noqa: E402
import ob_status  # noqa: E402
import ob_sync  # noqa: E402

KIT = ".openbravo-kit"
# commands every agent may run without asking (Claude: permissions.allow, Codex: rules, Antigravity: hook allow)
ALLOW_CMDS = [["python3", f"{KIT}/bin/ob_scan.py"], ["python3", f"{KIT}/bin/ob_deploy.py"],
              ["python3", f"{KIT}/bin/ob_setup.py", "check"], ["python3", f"{KIT}/bin/ob_setup.py", "export"],
              ["python3", f"{KIT}/bin/ob_setup.py", "profile", "export"],
              ["python3", f"{KIT}/bin/ob_runtimes.py", "check"],  # read-only; install (downloads) still asks
              ["python3", f"{KIT}/bin/ob_setup.py", "browser", "install"], ["python3", f"{KIT}/bin/ob_setup.py", "browser", "login-done"],
              ["python3", f"{KIT}/bin/ob_eclipse.py", "check"], ["python3", f"{KIT}/bin/ob_status.py"],
              ["ant", "smartbuild"], ["ant", "compile.development"], ["ant", "compile.web"]]
_DB_ANT = [["ant", "update.database"], ["ant", "export.database"], ["ant", "smartbuild", "-Dlocal=no"]]
# DB-changing commands an agent that can prompt (Codex rules) prompts for
PROMPT_CMDS = _DB_ANT + [["python3", f"{KIT}/bin/ob_deploy.py"] + c for c in _DB_ANT]
UNSAFE_CHARS = ("`", "$", "<(", ">(", "<", ">", "\n")
REGISTRY = "~/.config/openbravo-kit/instances.json"  # JSON list of instance roots (install.py registers them)
HOOK_FILES = {"claude": ".claude/settings.local.json", "codex": ".codex/hooks.json",
              "antigravity": ".agents/hooks.json"}  # hashed into the stamp: hooks not seen since a config change
# the kit's Playwright MCP servers as each agent names their tools (Claude keeps the hyphen, Codex makes it "_")
BROWSER_PREFIX = {"mcp__ob-browser__": "ob-browser", "mcp__ob-pos-browser__": "ob-pos-browser",
                  "mcp__ob_browser__": "ob-browser", "mcp__ob_pos_browser__": "ob-pos-browser"}
ECLIPSE_META = re.compile(r"(^|/)(\.project|\.classpath)$|(^|/)\.settings(/|$)")


@dataclass
class Event:
    kind: str  # edit | shell | post_edit | post_shell | browser | post_browser | session | noop | unknown
    tool: str
    paths: list[str]
    command: str
    cwd: str
    project: Path | None
    mode: str = ""  # Codex permission_mode ("default" when Codex itself prompts)
    args: dict = field(default_factory=dict)  # tool_input
    server: str = ""  # ob-browser | ob-pos-browser for browser calls
    response: object = None  # tool_response (PostToolUse)


@dataclass
class Verdict:
    decision: str  # allow | ask | deny | approve
    reason: str = ""
    context: str = ""
    message: str = ""  # shown to the user (session reminder)


def browser_tool(tool) -> tuple[str, str]:
    """(server, tool without the server prefix) for a call to one of the kit's browser servers, else ("", "")."""
    return next(((s, tool[len(p):]) for p, s in BROWSER_PREFIX.items() if str(tool).startswith(p)), ("", ""))


def now():
    return datetime.now().isoformat(timespec="seconds")


def log(project, msg):
    run = Path(project) / KIT / "run"
    run.mkdir(parents=True, exist_ok=True)
    with open(run / "hook-errors.log", "a") as f:
        f.write(f"{now()} {msg}\n")


def log_unknown_once(project, tool, msg):
    """Log a harmless unknown tool once per name (run/unknown-tools.json), not on every call."""
    f = Path(project) / KIT / "run/unknown-tools.json"
    seen = guard_bash.load_json(f, [])
    seen = seen if isinstance(seen, list) else []
    if tool in seen:
        return
    log(project, msg)
    f.write_text(json.dumps(seen + [tool]))


def new_errors(project, mark=False) -> list[str]:
    """hook-errors.log lines added since the last session start; mark=True (session start) records the current end."""
    run = Path(project) / KIT / "run"
    f = run / "hook-errors.log"
    lines = f.read_text(errors="replace").splitlines() if f.is_file() else []
    seen = guard_bash.load_json(run / "hook-errors-seen.json", 0)
    seen = seen if isinstance(seen, int) and 0 <= seen <= len(lines) else 0  # emptied or rotated: all are new
    if mark:
        run.mkdir(parents=True, exist_ok=True)
        (run / "hook-errors-seen.json").write_text(str(len(lines)))
    return lines[seen:]


# ------------------------------------------------------------------ project, pre-approval, core changes
def walk_up(p):
    real = Path(os.path.realpath(p))
    return next((d for d in (real, *real.parents) if (d / KIT).is_dir()), None)


def find_project(cwd: str, paths: list[str]) -> Path | None:
    """Instance root: walk up from cwd, then from each path, then the registered instances (an agent started in a
    repo that modules/ links into is still guarded). Malformed registry entries are skipped."""
    for p in [cwd, *paths]:
        found = walk_up(p) if p else None
        if found:
            return found
    roots = guard_bash.load_json(os.path.expanduser(REGISTRY), [])
    for root in roots if isinstance(roots, list) else []:
        try:
            kit = Path(root) / KIT
            if not kit.is_dir():
                continue
            cfg = guard_bash.load_json(kit / "config.json", {})
            areas = [root, *(cfg.get("repos") or {}), *(cfg.get("custom_roots") or []),
                     *(e["path"] for e in guard_bash.load_json(kit / "guard.json", []))]
            areas = [{"path": os.path.realpath(a), "reason": "registered"} for a in areas]
            if any(p and guard_core.match(p, areas) for p in [cwd, *paths]):
                return Path(root)
        except (TypeError, AttributeError, KeyError, ValueError):
            continue
    return None


def names_allowed(cmd: str) -> bool:
    """Some token run starts like an ALLOW_CMDS entry (an agent's own allow rule may match that part)."""
    tokens = guard_bash.tokenize(cmd)
    return any(tokens[i:i + len(a)] == a for a in ALLOW_CMDS for i in range(len(tokens)))


def is_preapproved(cmd: str, cwd: str) -> bool:
    """A single plain command starting with an ALLOW_CMDS entry: nothing that could smuggle a second command in.
    ant -f/-lib/... is caught by the check below (guard_bash.ANT_UNSAFE)."""
    if not cmd or any(c in cmd for c in UNSAFE_CHARS):
        return False
    tokens = guard_bash.tokenize(cmd)
    if any(set(t) <= set("();<>|&") for t in tokens) or not any(tokens[:len(a)] == a for a in ALLOW_CMDS):
        return False
    return not guard_bash.Checker(cwd, []).check(cmd)  # allowed heads only write via ant targets


def core_status(project):
    """`git status --porcelain` of the core floor, without Eclipse metadata (Java language servers rewrite it)."""
    try:
        r = subprocess.run(["git", "-C", guard_core.ob_root(project), "status", "--porcelain", "--untracked-files=all",
                            "--", *guard_core.FLOOR], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):  # no git, or a huge tree: no report rather than a slow session
        return []
    return [] if r.returncode else [l for l in r.stdout.splitlines() if l[3:] and not ECLIPSE_META.search(l[3:])]


def baseline_file(project):
    return Path(project) / KIT / "run/core-baseline.json"


def core_changes(project: Path) -> list[str]:
    """Core changes not in the list saved at session start (none before the first session)."""
    f = baseline_file(project)
    if not f.is_file():
        return []
    seen = set(guard_bash.load_json(f, []))
    return [l for l in core_status(project) if l not in seen]


def save_baseline(project, lines):
    baseline_file(project).parent.mkdir(parents=True, exist_ok=True)
    baseline_file(project).write_text(json.dumps(sorted(set(lines)), indent=1))


def guard_paths(project):
    return sorted({e["path"] for e in guard_bash.load_json(Path(project) / KIT / "guard.json", [])
                   if isinstance(e, dict) and isinstance(e.get("path"), str)})


def guard_baseline_file(project):
    return Path(project) / KIT / "run/guard-baseline.json"


def guard_baseline(project):
    """{"paths": guarded at session start, "reported": drops already told after a shell command}."""
    b = guard_bash.load_json(guard_baseline_file(project), {})
    return b if isinstance(b, dict) else {}


def guard_drops(project) -> list[str]:
    """Paths guard.json protected at session start and no longer does (none before the first session)."""
    now_ = set(guard_paths(project))
    return [p for p in guard_baseline(project).get("paths", []) if p not in now_]


def save_guard_baseline(project, paths, reported=()):
    guard_baseline_file(project).parent.mkdir(parents=True, exist_ok=True)
    guard_baseline_file(project).write_text(json.dumps({"paths": sorted(set(paths)), "reported": sorted(set(reported))},
                                                       indent=1))


def guard_note(drops):
    if not drops:
        return ""
    shown = ", ".join(drops[:10]) + (f" and {len(drops) - 10} more" if len(drops) > 10 else "")
    return (f"The kit's guard no longer protects {shown} (guard.json changed since the session started). Tell the user: "
            "only they may widen what the agent can edit, by running ob_scan.py in their own terminal.")


def core_note(changes):
    if not changes:
        return ""
    shown = ", ".join(c[3:] for c in changes[:10]) + (f" and {len(changes) - 10} more" if len(changes) > 10 else "")
    return (f"Openbravo core files changed outside the kit's guards: {shown}. Tell the user; core changes belong in a "
            ".diff kept in a custom repo, not in core.")


# ------------------------------------------------------------------ decision
def shell_verdict(ev: Event, kit: Path) -> Verdict:
    reasons = guard_bash.decide_reasons(ev.command, ev.cwd, ev.project)  # before any pre-approval
    approved = not reasons and is_preapproved(ev.command, ev.cwd)
    if not reasons and not approved and names_allowed(ev.command):
        # Claude's allow list and Codex's allow rules would run it silently: make them ask (Codex: deny)
        reasons = [f"pre-approved command with extra arguments or shell syntax ({ev.command[:200]})"]
    if reasons:
        text = "Openbravo safety check: " + "; ".join(reasons)
        if guard_bash.load_json(kit / "config.json", {}).get("bash_guard_mode") == "deny":
            return Verdict("deny", text + ". If you really want this, run it yourself with `! <command>`.")
        return Verdict("ask", text)
    return Verdict("approve" if approved else "allow")


def evaluate(ev: Event, agent: str) -> Verdict:
    kit = ev.project / KIT
    if ev.kind in ("browser", "post_browser"):
        import ob_browser  # only browser calls pay for it
        if ev.kind == "post_browser":
            ob_browser.record(kit, ev.server, browser_tool(ev.tool)[1], ev.args, ev.response)
            return Verdict("allow")
        return Verdict(*ob_browser.check(kit, ev.server, browser_tool(ev.tool)[1], ev.args))
    if ev.kind in ("edit", "unknown"):
        guard = guard_bash.load_json(kit / "guard.json", [])
        allow_core = os.environ.get("OB_ALLOW_CORE_EDIT") == "1"
        for p in ev.paths:
            why = guard_core.blocked_reason(p, guard, ev.project, allow_core)
            if why:
                if ev.kind == "unknown":
                    log(ev.project, f"{agent}: unknown tool {ev.tool} names a protected path, denied: {p}")
                return Verdict("deny", f"Blocked edit of {p}: {why}")
        if ev.kind == "edit" and not ev.paths:
            log(ev.project, f"{agent}: {ev.tool} without a file path")
        if ev.kind == "unknown" and (ev.paths or ev.command):
            log_unknown_once(ev.project, ev.tool,
                             f"{agent}: unknown tool {ev.tool} (paths {ev.paths}, command {ev.command[:200]!r})")
        if ev.kind == "unknown" and ev.command:  # a shell-like tool the kit does not know: the same command check
            v = shell_verdict(ev, kit)
            if v.decision in ("ask", "deny"):
                return v
        return Verdict("allow")
    if ev.kind == "shell":
        return shell_verdict(ev, kit)
    if ev.kind == "post_edit":
        ob_deploy.HERE = kit  # the instance found, which may not be the kit this script runs from
        cfg = ob_deploy.load_cfg()
        msgs = [ob_sync.handle(p, cfg) for p in ev.paths] if cfg.get("openbravo_root") else []
        return Verdict("allow", context=" ".join(m for m in msgs if m))
    if ev.kind == "post_shell":
        if agent == "antigravity":  # its PostToolUse shows no context: leave them for session start and the doctor
            return Verdict("allow")
        changes, b = core_changes(ev.project), guard_baseline(ev.project)
        if changes:  # report each change once
            save_baseline(ev.project, guard_bash.load_json(baseline_file(ev.project), []) + changes)
        drops = [p for p in guard_drops(ev.project) if p not in b.get("reported", [])]
        if drops:  # once per session here; session start and the doctor still list every drop
            save_guard_baseline(ev.project, b.get("paths", []), b.get("reported", []) + drops)
        return Verdict("allow", context=" ".join(n for n in (core_note(changes), guard_note(drops)) if n))
    if ev.kind == "session":
        changes, drops = core_changes(ev.project), guard_drops(ev.project)
        save_baseline(ev.project, core_status(ev.project))
        save_guard_baseline(ev.project, guard_paths(ev.project))
        try:
            reminder = ob_status.reminder(ev.project)
        except Exception as e:  # noqa: BLE001  the notes below must still reach the model
            reminder = ""
            log(ev.project, f"{agent} session: setup reminder failed: {e.__class__.__name__}: {e}")
        parts = [reminder + " Mention this to the user in your first reply and offer to run /ob-start." if reminder else ""]
        n = len(new_errors(ev.project, mark=True))  # each problem is told once, at the next session start
        if n:
            parts.append(f"The Openbravo kit's hook logged {n} problem(s) in {KIT}/run/hook-errors.log: tell the user "
                         "and show its last lines.")
        parts += [core_note(changes), guard_note(drops)]
        return Verdict("allow", context=" ".join(p for p in parts if p), message=reminder)
    return Verdict("allow")


# ------------------------------------------------------------------ adapters
def absolute(p, cwd):
    return os.path.join(cwd, os.path.expanduser(p))


def arg_paths(args, cwd):
    """Path-like string arguments of a tool this kit does not know, at any nesting."""
    out = []

    def walk(v, key=""):
        if isinstance(v, dict):
            for k, x in v.items():
                walk(x, str(k))
        elif isinstance(v, list):
            for x in v:
                walk(x, key)
        elif isinstance(v, str) and v and "\n" not in v and ("/" in v or re.search("path|file", key, re.I)):
            out.append(absolute(v, cwd))
    walk(args)
    return out


CLAUDE_EDIT = ("Edit", "Write", "MultiEdit", "NotebookEdit")


def claude_parse(data: dict, event: str) -> Event:
    tool, ti = data.get("tool_name") or "", data.get("tool_input") or {}
    cwd = data.get("cwd") or os.getcwd()
    post, paths, command = event == "post", [], ""
    if event == "session":
        kind = "session"
    elif tool in CLAUDE_EDIT:
        kind = "post_edit" if post else "edit"
        paths = [absolute(p, cwd) for p in (ti.get("file_path"), ti.get("notebook_path")) if p]
    elif tool == "Bash":
        kind, command = ("post_shell" if post else "shell"), ti.get("command") or ""
    elif browser_tool(tool)[0]:
        kind = "post_browser" if post else "browser"
    else:
        kind = "unknown"
        if not post:  # judged (and logged) once, before it runs
            paths, command = arg_paths(ti, cwd), str(ti.get("command") or "")
    env = os.environ.get("CLAUDE_PROJECT_DIR")
    project = Path(env) if env and (Path(env) / KIT).is_dir() else find_project(cwd, paths)
    return Event(kind, tool, paths, command, cwd, project, args=ti, server=browser_tool(tool)[0],
                 response=data.get("tool_response"))


def claude_render(v: Verdict, ev: Event) -> tuple[str, int]:
    """Never says allow: approve/allow print nothing, so Claude's own permission rules still apply."""
    if ev.kind in ("post_edit", "post_shell", "post_browser", "session"):
        name = "SessionStart" if ev.kind == "session" else "PostToolUse"
        out = {"hookSpecificOutput": {"hookEventName": name, "additionalContext": v.context}} if v.context else {}
        if ev.kind == "session" and v.message:
            out["systemMessage"] = v.message  # the user sees the reminder too, not only the model
        return (json.dumps(out) if out else ""), 0
    # browser: a deny must exit 0 too, the wrapper's `|| echo ask` takes any other exit for a crash
    if v.decision == "ask" or (ev.kind in ("shell", "browser") and v.decision == "deny"):
        return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": v.decision,
                                                  "permissionDecisionReason": v.reason}}), 0
    if v.decision == "deny":
        return v.reason, 2  # exit 2 blocks the tool call and shows stderr to Claude
    return "", 0


# Codex passes our "ask" through (empty output) only where its own prompt rule covers the command and it is prompting
CODEX_PASSTHROUGH = True


def prompt_rule_covers(cmd) -> bool:
    """Would a Codex prefix rule built from PROMPT_CMDS match this raw command (one segment, tokens unstripped)?"""
    try:
        if isinstance(cmd, str):
            if any(c in cmd for c in "`$\n"):
                return False
            lex = shlex.shlex(cmd, posix=True, punctuation_chars=True)
            lex.whitespace_split = True
            cmd = list(lex)
    except ValueError:
        return False
    if any(set(t) <= set("();<>|&") for t in cmd):
        return False
    return any(list(cmd[:len(a)]) == a for a in PROMPT_CMDS)


def codex_parse(data: dict, event: str) -> Event:
    tool, ti = data.get("tool_name") or "", data.get("tool_input") or {}
    cwd, post, paths, command = data.get("cwd") or os.getcwd(), event == "post", [], ""
    if event == "session":
        kind = "session"
    elif tool == "apply_patch":
        kind = "post_edit" if post else "edit"
        paths = [absolute(p, cwd) for p in guard_bash.patch_paths(ti.get("command") or "")]
    elif tool == "Bash":
        kind, command = ("post_shell" if post else "shell"), ti.get("command") or ""
    elif tool.startswith("collaboration"):  # helper-agent tools: they edit nothing themselves
        kind = "noop"
    elif browser_tool(tool)[0]:
        kind = "post_browser" if post else "browser"
    else:
        kind = "unknown"
        if not post:
            paths, command = arg_paths(ti, cwd), str(ti.get("command") or "")
    return Event(kind, tool, paths, command, cwd, find_project(cwd, paths), str(data.get("permission_mode") or ""),
                 args=ti, server=browser_tool(tool)[0], response=data.get("tool_response"))


def codex_render(v: Verdict, ev: Event) -> tuple[str, int]:
    if ev.kind in ("post_edit", "post_shell", "post_browser", "session"):
        ctx = v.context
        if ev.kind == "session":
            kit = ev.project / KIT
            docs = []
            for f in (kit / "rules.md", kit / "agent-notes/codex.md"):
                try:
                    docs.append(f.read_text())
                except OSError:
                    pass
            ctx = "\n\n".join(docs + ([ctx] if ctx else []))
        name = "SessionStart" if ev.kind == "session" else "PostToolUse"
        return (json.dumps({"hookSpecificOutput": {"hookEventName": name, "additionalContext": ctx}}) if ctx else ""), 0
    if ev.kind == "browser" and v.decision in ("ask", "deny"):  # no terminal hint: the developer acts in the window
        reason = v.reason if v.decision == "deny" else v.reason.rstrip(".") + "; ask the developer to click it in the browser."
        return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                  "permissionDecisionReason": reason}}), 0
    if v.decision == "ask":
        if CODEX_PASSTHROUGH and ev.kind == "shell" and ev.mode == "default" and prompt_rule_covers(ev.command):
            return "", 0  # Codex's own rule prompts the user
        v = Verdict("deny", v.reason + ". If you really want this, run it yourself in your terminal.")
    if v.decision == "deny":
        reason = v.reason.replace(" If you really want this, run it yourself with `! <command>`.", "")  # Codex has no `!`
        if "run it yourself in your terminal" not in reason:
            reason = reason.rstrip(".") + ". If you really want this, run it yourself in your terminal."
        return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                  "permissionDecisionReason": reason}}), 0
    return "", 0


AG_EDIT = ("write_file", "edit_file", "write_to_file", "replace_file_content", "multi_replace_file_content")
AG_NOOP = ("read_file", "invoke_subagent", "send_message", "manage_task")
AG_TERMINAL = " If you really want this, run it yourself in your terminal."


def antigravity_parse(data: dict, event: str) -> Event:
    call = data.get("toolCall") or {}
    tool, args = call.get("name") or "", call.get("args") or {}
    cwd, post, paths, command = data.get("cwd") or os.getcwd(), event == "post", [], ""
    if event == "session":
        kind = "session"
    elif tool in AG_EDIT:
        kind = "post_edit" if post else "edit"
        paths = [absolute(p, cwd) for p in (args.get("Path"), args.get("TargetFile")) if p]
    elif tool == "run_command":
        kind, command = ("post_shell" if post else "shell"), args.get("CommandLine") or ""
    elif post:
        kind = "post_noop"
    elif tool in AG_NOOP:
        kind = "noop"
    else:
        kind = "unknown"
        if not post:
            paths, command = arg_paths(args, cwd), str(args.get("CommandLine") or args.get("command") or "")
    project = find_project(cwd, paths)
    for w in data.get("workspacePaths") or []:
        project = project or find_project(w, paths)
    return Event(kind, tool, paths, command, cwd, project)


def antigravity_render(v: Verdict, ev: Event) -> tuple[str, int]:
    """A reply of {} to PreToolUse denies the call, so every pre event gets an explicit decision."""
    if ev.kind == "session":
        text = v.context
        return json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": text}}]} if text else {}), 0
    if ev.kind.startswith("post"):
        return "{}", 0  # PostToolUse takes no context, so the sync message is dropped
    if v.decision == "approve":
        return json.dumps({"decision": "allow"}), 0
    if v.decision in ("deny", "ask"):
        reason = v.reason.replace(" If you really want this, run it yourself with `! <command>`.", "")
        if v.decision == "deny":
            if "run it yourself in your terminal" not in reason:
                reason = reason.rstrip(".") + "." + AG_TERMINAL
            return json.dumps({"decision": "deny", "reason": reason}), 0
        return json.dumps({"decision": "force_ask", "reason": reason}), 0
    return json.dumps({"decision": "ask"}), 0


ADAPTERS: dict[str, tuple[Callable[[dict, str], Event], Callable[[Verdict, Event], tuple[str, int]]]] = {
    "claude": (claude_parse, claude_render),
    "codex": (codex_parse, codex_render),
    "antigravity": (antigravity_parse, antigravity_render),
}


# ------------------------------------------------------------------ entry point
def hook_config_hash(project, agent) -> str:
    """Hash of the kit's own entries in the agent's hook file (with their group's matcher): the developer's entries
    and the kit's other keys (Claude's additionalDirectories, rewritten by refresh) do not count."""
    hook = Path(project) / HOOK_FILES.get(agent, "-")
    try:
        data = json.loads(hook.read_text())
    except OSError:
        return ""
    except ValueError:
        return hashlib.sha256(hook.read_bytes()).hexdigest()
    found = []

    def walk(v, matcher=None):
        if isinstance(v, dict):
            if f"/{KIT}/bin/ob_hook.py" in str(v.get("command", "")):
                found.append([matcher, v])
                return
            for x in v.values():
                walk(x, v.get("matcher", matcher))
        elif isinstance(v, list):
            for x in v:
                walk(x, matcher)
    walk(data)
    return hashlib.sha256(json.dumps(found, sort_keys=True).encode()).hexdigest()


def stamp(ev, agent, event):
    f = ev.project / KIT / f"run/hook-stamp-{agent}.json"
    cur = hook_config_hash(ev.project, agent)
    data = guard_bash.load_json(f, {})
    if not isinstance(data, dict) or data.get("config_hash") != cur:  # only events seen under this hook config count
        data = {}
    data[f"{event}:{ev.tool}"] = now()
    data["config_hash"] = cur
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(data, indent=2))


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] not in ADAPTERS or argv[1] not in ("pre", "post", "session"):
        print(f"usage: ob_hook.py {'|'.join(ADAPTERS)} pre|post|session", file=sys.stderr)
        return 0  # a miswired hook must not block every tool call
    agent, event = argv
    parse, render = ADAPTERS[agent]
    fail = Verdict("allow" if agent == "claude" else "deny",  # Claude still asks per command; the others may not
                   f"The Openbravo kit's safety hook failed (see {KIT}/run/hook-errors.log); not running this unchecked.")
    problem, data = None, {}
    try:
        data = json.load(sys.stdin)
        ev = parse(data, event)
    except Exception as e:  # noqa: BLE001  unreadable payload or a bug while reading it: the fail verdict decides
        problem = f"payload not understood ({e.__class__.__name__}: {e})"
        cwd = data.get("cwd") if isinstance(data, dict) and isinstance(data.get("cwd"), str) else None
        hints = (cwd, os.environ.get("CLAUDE_PROJECT_DIR"), os.getcwd())
        project = next((d for d in (walk_up(p) for p in hints if p) if d), None)
        ev = Event("session" if event == "session" else "unknown", "", [], "", cwd or os.getcwd(), project)
    tool = data.get("tool_name") if isinstance(data, dict) else ""
    if event == "pre" and browser_tool(tool)[0]:  # browser calls fail closed for every agent (Claude may allow them)
        ev.kind, ev.tool = "browser", tool
        fail = Verdict("deny" if browser_tool(tool)[1] == "browser_navigate" else "ask",
                       f"The Openbravo kit's browser check failed (see {KIT}/run/hook-errors.log); not running "
                       f"{browser_tool(tool)[1]} unchecked.")
        if ev.project is None:
            problem = problem or "browser call outside an Openbravo instance"
    if ev.project is None and not problem:
        return 0
    try:
        v = fail if problem else evaluate(ev, agent)
    except Exception as e:  # noqa: BLE001
        tb = traceback.extract_tb(e.__traceback__)[-1]
        v, problem = fail, f"{e.__class__.__name__}: {e} ({Path(tb.filename).name}:{tb.lineno})"
    try:
        if problem and ev.project:
            log(ev.project, f"{agent} {event} {ev.tool}: {problem}")
        elif problem:
            print(f"Openbravo kit hook: {problem}", file=sys.stderr)
        if ev.project:
            stamp(ev, agent, event)
    except OSError:
        pass  # a read-only kit folder must not change the verdict
    out, code = render(v, ev)
    if out:
        print(out, file=sys.stderr if code == 2 else sys.stdout)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
