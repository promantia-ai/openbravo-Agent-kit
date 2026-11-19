#!/usr/bin/env python3
"""PreToolUse hook on Bash: ask the user before destructive or core-writing shell commands.

Asks (never silently runs) for: recursive/forced rm, find -delete, history-rewriting git commands,
DB drops and unbounded DELETE/UPDATE, DB-changing ant targets, and shell writes into paths listed in
.claude/openbravo/guard.json (core, vendor modules, deployed copies).
Everything else is allowed. Unparseable commands are allowed (this hook must never block normal work).
config.json "bash_guard_mode": "ask" (default) or "deny" (for sessions where "ask" does not prompt).
There is no environment bypass.
"""
import json
import os
import re
import shlex
import sys
from pathlib import Path

SEPARATORS = {";", ";;", "&&", "||", "|", "|&", "&", "(", ")", "{", "}"}
REDIRECTS = {">", ">>", "&>", "&>>", ">|"}
PREFIXES = {"sudo", "env", "nice", "nohup", "time", "command", "exec", "stdbuf", "timeout", "builtin"}
PREFIX_ARG_OPTS = {"sudo": {"-u", "-g", "-C", "-h"}, "nice": {"-n"}, "timeout": {"-s", "-k"}}
ASSIGN = re.compile(r"^[A-Za-z_]\w*=")
ANT_DB_TARGETS = ("create.database", "update.database", "export.database", "install.source", "apply.modules")
FALSEY = {"no", "false", "off", "0", "n"}
SQL_DANGER = [
    (re.compile(r"\bDROP\s+(TABLE|DATABASE|SCHEMA|VIEW|INDEX|FUNCTION|SEQUENCE|ROLE|USER|TRIGGER|OWNED)\b", re.I), "DROP"),
    (re.compile(r"\bTRUNCATE\b", re.I), "TRUNCATE"),
    (re.compile(r"\bALTER\s+(TABLE|DATABASE|SCHEMA|ROLE|USER)\b", re.I), "ALTER"),
]
PG_RESTORE_BOOL = set("acCelOsvwWx1")


HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1")


def strip_heredocs(cmd):
    """Remove heredoc bodies (they are data, not commands); the opening `<<EOF` stays."""
    out, lines, i = [], cmd.split("\n"), 0
    while i < len(lines):
        out.append(lines[i])
        ends = [m.group(2) for m in HEREDOC.finditer(lines[i])]
        i += 1
        for end in ends:
            while i < len(lines) and lines[i].strip() != end:
                i += 1
            i += 1
    return "\n".join(out)


def unquoted_newlines_to_semicolons(cmd):
    out, q, esc = [], None, False
    for ch in cmd:
        if esc:
            esc = False
        elif ch == "\\" and q != "'":
            esc = True
        elif q:
            q = None if ch == q else q
        elif ch in "'\"":
            q = ch
        elif ch == "\n":
            ch = ";"
        out.append(ch)
    return "".join(out)


def tokenize(cmd):
    """Shell-ish tokens with operators as separate tokens."""
    cmd = unquoted_newlines_to_semicolons(strip_heredocs(cmd))
    try:
        lx = shlex.shlex(cmd, posix=True, punctuation_chars=True)
        lx.whitespace_split = True
        return list(lx)
    except ValueError:
        return cmd.replace(";", " ; ").split()


def segments(tokens):
    seg = []
    for t in tokens:
        if t in SEPARATORS:
            if seg:
                yield seg
            seg = []
        else:
            seg.append(t)
    if seg:
        yield seg


def strip_prefixes(seg):
    i = 0
    while i < len(seg):
        t = seg[i]
        if ASSIGN.match(t):
            i += 1
        elif os.path.basename(t) in PREFIXES:
            name = os.path.basename(t)
            i += 1
            while i < len(seg) and (seg[i].startswith("-") or ASSIGN.match(seg[i])
                                    or (name == "timeout" and re.match(r"^\d", seg[i]))):
                if seg[i] in PREFIX_ARG_OPTS.get(name, ()):
                    i += 1
                i += 1
        else:
            break
    return seg[i:]


def redirect_targets(seg):
    """Split a segment into (words, redirect targets)."""
    words, targets, i = [], [], 0
    while i < len(seg):
        t = seg[i]
        if t in REDIRECTS or (t.endswith(">") and t.rstrip(">").isdigit()):
            if i + 1 < len(seg):
                targets.append(seg[i + 1])
            i += 2
            continue
        if t in ("<", "<<", "<<<", "<&", ">&"):
            i += 2
            continue
        words.append(t)
        i += 1
    return words, targets


def opts_and_args(args):
    opts = [a for a in args if a.startswith("-") and a != "-"]
    pos = [a for a in args if not a.startswith("-") or a == "-"]
    return opts, pos


class Checker:
    def __init__(self, cwd, guarded, depth=0):
        self.cwd = cwd
        self.guarded = guarded  # list of {"path", "reason"}
        self.depth = depth
        self.reasons = []

    # ---- helpers
    def resolve(self, p):
        p = os.path.expanduser(p)
        return os.path.realpath(p if os.path.isabs(p) else os.path.join(self.cwd, p))

    def guard_hit(self, p):
        if not p or p.startswith("/dev/") or "$" in p:
            return None
        real = self.resolve(p)
        for e in self.guarded:
            base = e["path"].rstrip(os.sep)
            if real == base or real.startswith(base + os.sep):
                return e
        return None

    def writes_into(self, paths, verb):
        for p in paths:
            e = self.guard_hit(p)
            if e:
                self.reasons.append(f"{verb} into a protected path ({p}): {e['reason']}")
                return

    def cwd_touches_guard(self, d):
        real = self.resolve(d)
        for e in self.guarded:
            base = e["path"].rstrip(os.sep)
            if real == base or real.startswith(base + os.sep) or base.startswith(real.rstrip(os.sep) + os.sep):
                return True
        return False

    # ---- main
    def check(self, cmd):
        for seg in segments(tokenize(cmd)):
            self.check_segment(seg, cmd)
        return self.reasons

    def check_segment(self, seg, raw):
        words, redirects = redirect_targets(strip_prefixes(seg))
        self.writes_into(redirects, "Shell redirect writes")
        if not words:
            return
        name, args = os.path.basename(words[0]), words[1:]
        fn = getattr(self, "c_" + name.replace("-", "_").replace(".", "_"), None)
        if fn:
            fn(args, raw)

    def c_cd(self, args, raw):
        if args and args[0] != "-":
            self.cwd = self.resolve(args[0])

    def c_bash(self, args, raw):
        if "-c" in args and args.index("-c") + 1 < len(args) and self.depth < 3:
            sub = Checker(self.cwd, self.guarded, self.depth + 1)
            self.reasons += sub.check(args[args.index("-c") + 1])
    c_sh = c_zsh = c_bash

    def c_python3(self, args, raw):
        """The kit's ant wrapper (`ob_deploy.py ant <args>`) gets the same checks as plain ant."""
        for i, a in enumerate(args):
            if a.endswith("ob_deploy.py"):
                if i + 1 < len(args) and args[i + 1] == "ant":
                    self.c_ant(args[i + 2:], raw)
                return
    c_python = c_python3

    def c_eval(self, args, raw):
        if self.depth < 3:
            self.reasons += Checker(self.cwd, self.guarded, self.depth + 1).check(" ".join(args))

    def c_xargs(self, args, raw):
        i = 0
        while i < len(args) and args[i].startswith("-"):
            i += 2 if args[i] in ("-I", "-n", "-P", "-d", "-L", "-s", "-E", "-a") else 1
        if i < len(args):
            self.check_segment(args[i:], raw)

    def c_rm(self, args, raw):
        opts, pos = opts_and_args(args)
        if any(o in ("--recursive", "--force") or (not o.startswith("--") and set(o[1:]) & set("rRf")) for o in opts):
            self.reasons.append(f"Deletes files recursively/forcibly: rm {' '.join(args)}")
        else:
            self.writes_into(pos, "rm deletes")

    def c_find(self, args, raw):
        if "-delete" in args or any(a in ("-exec", "-execdir", "-ok") and i + 1 < len(args)
                                    and os.path.basename(args[i + 1]) in ("rm", "shred", "unlink")
                                    for i, a in enumerate(args)):
            self.reasons.append("find deletes the files it matches")

    def c_git(self, args, raw):
        i = 0
        while i < len(args) and args[i].startswith("-"):
            i += 2 if args[i] in ("-C", "-c", "--git-dir", "--work-tree") else 1
        if i >= len(args):
            return
        sub, rest = args[i], args[i + 1:]
        opts, pos = opts_and_args(rest)
        why = None
        if sub == "reset" and "--hard" in opts:
            why = "git reset --hard discards uncommitted work"
        elif sub == "clean" and any(o == "--force" or (not o.startswith("--") and "f" in o) for o in opts):
            why = "git clean -f deletes untracked files"
        elif sub == "push" and (any(o in ("-f", "--force", "--mirror", "--delete", "-d") or o.startswith("--force-with-lease")
                                    for o in opts) or any(p.startswith("+") or p.startswith(":") for p in pos)):
            why = "git push rewrites or deletes remote history"
        elif sub == "checkout" and ("--" in rest or "." in pos or "-f" in opts or "--force" in opts):
            why = "git checkout discards local changes"
        elif sub == "restore" and not ("--staged" in opts and "--worktree" not in opts and "-W" not in opts):
            why = "git restore discards local changes"
        elif sub == "branch" and ("-D" in opts or ("--delete" in opts and "--force" in opts)):
            why = "git branch -D deletes an unmerged branch"
        elif sub == "stash" and pos[:1] in (["drop"], ["clear"]):
            why = f"git stash {pos[0]} deletes stashed work"
        elif sub in ("rebase", "filter-branch", "filter-repo") or (sub == "commit" and "--amend" in opts):
            why = f"git {sub} rewrites history"
        elif sub == "apply" and not ("--check" in opts or "--stat" in opts):
            d = next((o.split("=", 1)[1] for o in opts if o.startswith("--directory=")), ".")
            if self.cwd_touches_guard(d):
                why = "git apply changes files in a protected path (core/vendor); keep core changes as a .diff instead"
        if why:
            self.reasons.append(why)

    def c_dropdb(self, args, raw):
        self.reasons.append("dropdb deletes a database")
    c_dropuser = c_dropdb

    def c_pg_restore(self, args, raw):
        if any(a in ("-c", "--clean") or (re.match(r"^-[^-]", a) and set(a[1:]) <= PG_RESTORE_BOOL and "c" in a)
               for a in args):
            self.reasons.append("pg_restore --clean drops existing objects")

    def c_psql(self, args, raw):
        texts = [raw]
        for i, a in enumerate(args):
            f = args[i + 1] if a in ("-f", "--file") and i + 1 < len(args) else (a[2:] if a.startswith("-f") and len(a) > 2 else None)
            if f:
                try:
                    texts.append(Path(self.resolve(f)).read_text(errors="ignore")[:200000])
                except OSError:
                    pass
        for t in texts:
            hit = sql_danger(t)
            if hit:
                self.reasons.append(f"psql runs {hit}")
                return

    def c_ant(self, args, raw):
        opts, targets = [], []
        i = 0
        while i < len(args):
            a = args[i]
            if a in ("-f", "-file", "-buildfile", "-logfile", "-l", "-lib", "-propertyfile", "-inputhandler", "-find", "-s"):
                i += 2
                continue
            (opts if a.startswith("-") else targets).append(a)
            i += 1
        props = dict(o[2:].split("=", 1) for o in opts if o.startswith("-D") and "=" in o)
        hits = [t for t in targets if t.startswith(ANT_DB_TARGETS)]
        if "smartbuild" in targets and props.get("local", "").lower() in FALSEY:
            hits.append("smartbuild -Dlocal=" + props["local"] + " (runs update.database)")
        if hits:
            force = " with -Dforce=true (overwrites DB changes not in the XML)" if props.get("force", "").lower() == "true" else ""
            self.reasons.append(f"ant {', '.join(hits)} changes the database or module XML{force}")

    def c_sed(self, args, raw):
        if not any(a == "--in-place" or a.startswith("--in-place=") or re.match(r"^-[^-]*i", a) for a in args):
            return
        opts, pos = opts_and_args(args)
        has_script_opt = any(o in ("-e", "-f", "--expression", "--file") or o.startswith(("--expression=", "--file="))
                             for o in opts)
        self.writes_into(pos if has_script_opt else pos[1:], "sed -i edits")

    def c_perl(self, args, raw):
        if any(re.match(r"^-[^-]*i", a) for a in args):
            opts, pos = opts_and_args(args)
            self.writes_into(pos[1:] if not any("e" in o for o in opts) else pos, "perl -i edits")

    def c_tee(self, args, raw):
        self.writes_into(opts_and_args(args)[1], "tee writes")

    def _dest(self, args, verb, all_pos=False):
        opts, pos = opts_and_args(args)
        tdir = [args[i + 1] for i, a in enumerate(args) if a in ("-t", "--target-directory") and i + 1 < len(args)]
        tdir += [o.split("=", 1)[1] for o in opts if o.startswith("--target-directory=")]
        self.writes_into(tdir or (pos if all_pos else pos[-1:]), verb)

    def c_cp(self, args, raw):
        self._dest(args, "cp copies")

    def c_install(self, args, raw):
        self._dest(args, "install copies")

    def c_rsync(self, args, raw):
        self._dest(args, "rsync copies")

    def c_ln(self, args, raw):
        self._dest(args, "ln links")

    def c_mv(self, args, raw):
        self._dest(args, "mv moves", all_pos=True)

    def c_truncate(self, args, raw):
        self.writes_into(opts_and_args(args)[1], "truncate empties")

    def c_patch(self, args, raw):
        if "--dry-run" in args:
            return
        d = next((args[i + 1] for i, a in enumerate(args) if a in ("-d", "--directory") and i + 1 < len(args)), None)
        d = d or next((a.split("=", 1)[1] for a in args if a.startswith("--directory=")), ".")
        files = [a for a in opts_and_args(args)[1]]
        if self.cwd_touches_guard(d) or any(self.guard_hit(f) for f in files[:1]):
            self.reasons.append("patch changes files in a protected path (core/vendor); keep core changes as a .diff instead")


def sql_danger(text):
    for stmt in re.split(r";", text):
        for rx, label in SQL_DANGER:
            if rx.search(stmt):
                return label
        if re.search(r"\bDELETE\s+FROM\b", stmt, re.I) and not re.search(r"\bWHERE\b", stmt, re.I):
            return "DELETE without WHERE"
        if re.search(r"\bUPDATE\s+[\w.\"]+\s+SET\b", stmt, re.I) and not re.search(r"\bWHERE\b", stmt, re.I):
            return "UPDATE without WHERE"
    return None


def load_json(p, default):
    try:
        return json.loads(Path(p).read_text())
    except (OSError, ValueError):
        return default


def decide(command, cwd, project):
    guard = load_json(Path(project) / ".claude/openbravo/guard.json", [])
    cfg = load_json(Path(project) / ".claude/openbravo/config.json", {})
    reasons = Checker(cwd, guard).check(command)
    if not reasons:
        return None
    mode = "deny" if cfg.get("bash_guard_mode") == "deny" else "ask"
    text = "Openbravo safety check: " + "; ".join(dict.fromkeys(reasons))
    if mode == "deny":
        text += ". If you really want this, run it yourself with `! <command>`."
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": mode,
                                   "permissionDecisionReason": text}}


def main():
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return 0
    cmd = (data.get("tool_input") or {}).get("command")
    if not cmd:
        return 0
    project = os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or "."
    try:
        out = decide(cmd, data.get("cwd") or project, project)
    except Exception:  # never break the session on a guard bug
        return 0
    if out:
        print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
