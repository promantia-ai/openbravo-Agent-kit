"""Instance model: modules/ entries -> repos -> roles, Openbravo.properties, Tomcat runtime, In-Development modules.

The one invariant: an instance root (src-core/ + build.xml) whose modules/ folder holds symlinks into any number of git
repos, plus possibly real folders. Nothing here assumes a path layout, a repo count or module names.
"""
import os
import re
import subprocess
import sys
from pathlib import Path

PLATFORM_PREFIX = "org.openbravo."  # the platform vendor's own namespace; only used to *suggest* a repo role
ROLES = ("custom", "vendor")


def is_ob_root(p):
    p = Path(p)
    return (p / "src-core").is_dir() and (p / "build.xml").is_file()


def nearest_repo(path, stop=None):
    """Closest ancestor (or self) holding .git; None if we reach `stop` or the filesystem root."""
    p = Path(path)
    stop = Path(stop) if stop else None
    while True:
        if (p / ".git").exists():
            return str(p)
        if p.parent == p or (stop and p == stop):
            return None
        p = p.parent


def module_entries(ob_root):
    """One dict per modules/* folder: instance path, whether it is a link, real path, owning repo (or None)."""
    root = Path(ob_root)
    out = []
    mdir = root / "modules"
    if not mdir.is_dir():
        return out
    for e in sorted(mdir.iterdir()):
        if e.name.startswith(".") or not e.is_dir():
            continue
        is_link = e.is_symlink()
        real = Path(os.path.realpath(e))
        # a real folder inside the instance only has a repo if it carries its own .git
        repo = nearest_repo(real) if is_link else (str(real) if (real / ".git").exists() else None)
        if repo and Path(repo).resolve() == root.resolve():
            repo = None
        out.append({"name": e.name, "path": str(e), "is_link": is_link, "real": str(real), "repo": repo})
    for e in sorted(mdir.iterdir()):
        if e.is_symlink() and not e.exists():
            out.append({"name": e.name, "path": str(e), "is_link": True, "real": None, "repo": None, "broken": True})
    return out


def suggest_role(javapackages):
    return "vendor" if javapackages and all(p.startswith(PLATFORM_PREFIX) for p in javapackages) else "custom"


def update_repos(cfg_repos, entries, pkg_of, set_roles=None, confirm_suggested=False):
    """Merge discovered repos into config. Existing confirmed roles are kept; new repos get a suggestion.
    Unconfirmed repos are treated as vendor (read-only) until the user confirms."""
    repos = dict(cfg_repos or {})
    found = {}
    for e in entries:
        if e.get("repo"):
            found.setdefault(e["repo"], []).append(pkg_of.get(e["path"], e["name"]))
    for repo, pkgs in found.items():
        r = repos.setdefault(repo, {"role": suggest_role(pkgs), "confirmed": False})
        r["modules"] = sorted(pkgs)
        r["suggested"] = suggest_role(pkgs)
    for repo in list(repos):
        repos[repo]["linked"] = repo in found
    refused = []
    for spec in set_roles or []:
        path, _, role = spec.rpartition("=")
        if role not in ROLES:
            raise SystemExit(f"--repo-role expects PATH=custom|vendor, got {spec}")
        key = str(Path(path).expanduser().resolve())
        if widens(repos.get(key), role) and not sys.stdin.isatty():
            refused.append(spec)
        repos.setdefault(key, {"modules": [], "suggested": role, "linked": False})
        repos[key].update(role=role, confirmed=True)
    if confirm_suggested:
        for r in repos.values():
            if not r.get("confirmed"):
                r.update(role=r.get("suggested", r.get("role")), confirmed=True)
    if refused:
        raise NeedsTerminal(refused)
    return repos


class NeedsTerminal(Exception):
    """--repo-role specs that only the developer may run, from a terminal."""


def widens(repo_cfg, role):
    """Making a repo custom lets the agent edit it (and adds it to Codex's sandbox): a decision for the developer, unless
    it only confirms what the scanner suggested. Unknown folders (the instance itself included) never qualify."""
    return role == "custom" and not (repo_cfg and (effective_role(repo_cfg) == "custom" or (
        not repo_cfg.get("confirmed") and repo_cfg.get("suggested") == "custom")))


def effective_role(repo_cfg):
    return repo_cfg["role"] if repo_cfg.get("confirmed") else "vendor"


def read_properties(path):
    props = {}
    try:
        lines = Path(path).read_text(errors="ignore").splitlines()
    except OSError:
        return props
    for line in lines:
        line = line.strip()
        if not line or line.startswith(("#", "!")) or "=" not in line:
            continue
        k, v = line.split("=", 1)
        props[k.strip()] = v.strip()
    return props


def instance_settings(ob_root):
    p = read_properties(Path(ob_root) / "config/Openbravo.properties")
    sp = p.get("source.path")
    return {
        "context_name": p.get("context.name", "openbravo"),
        "deploy_mode": p.get("deploy.mode", "class"),
        "bbdd": {k: p.get("bbdd." + k) for k in ("rdbms", "url", "sid", "user") if p.get("bbdd." + k)},
        "source_path": sp,
        "source_path_ok": bool(sp) and os.path.realpath(sp) == os.path.realpath(ob_root),
        "properties_found": bool(p),
    }


def tomcat_processes(proc="/proc"):
    """Running Tomcat JVMs: their -D flags. Linux /proc only; elsewhere returns []."""
    out = []
    try:
        pids = [d for d in os.listdir(proc) if d.isdigit()]
    except OSError:
        return out
    for pid in pids:
        try:
            args = Path(proc, pid, "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        args = [a.decode(errors="ignore") for a in args if a]
        if not any("org.apache.catalina.startup.Bootstrap" in a for a in args):
            continue
        d = {m.group(1): m.group(2) for a in args for m in [re.match(r"^-D([\w.]+)=(.*)$", a)] if m}
        out.append({"pid": int(pid), "catalina_base": d.get("catalina.base"), "catalina_home": d.get("catalina.home"),
                    "wtp_deploy": d.get("wtp.deploy"), "jpda": any("jdwp" in a for a in args)})
    return out


SERVER_MODES = {
    "standalone": "The agent runs Tomcat itself (ant build -> <tomcat>/webapps, start/stop/restart, debug port 8000 for any "
                  "IDE). No Eclipse needed; Eclipse can still edit and attach as a remote debugger.",
    "eclipse": "Eclipse's server runs Tomcat (it publishes to its own wtpwebapps copy). The agent builds with ant but never "
               "starts or stops Tomcat; it tells you when to restart the server in Eclipse.",
}


def ask_server_mode(default="standalone", stream_in=None, stream_out=None):
    """Interactive choice (install.py, `ob_deploy.py mode` in a terminal). Enter keeps the default."""
    stream_in, stream_out = stream_in or sys.stdin, stream_out or sys.stdout
    names = list(SERVER_MODES)
    stream_out.write("How should Tomcat run for this instance?\n")
    for i, n in enumerate(names, 1):
        stream_out.write(f"  {i}. {n}{' (default)' if n == default else ''}: {SERVER_MODES[n]}\n")
    while True:
        stream_out.write(f"Choose 1-{len(names)} [{names.index(default) + 1}]: ")
        stream_out.flush()
        ans = (stream_in.readline() or "").strip().lower()
        if not ans:
            return default
        if ans.isdigit() and 1 <= int(ans) <= len(names):
            return names[int(ans) - 1]
        if ans in names:
            return ans


def runtime(cfg, settings, cli=None, procs=None):
    """Tomcat/Java locations (CLI > existing config > env) and the live webapp. cfg["server_mode"] decides who owns
    Tomcat: "standalone" (the agent, <base>/webapps) or "eclipse" (Eclipse's server, its wtpwebapps copy). Without a mode
    (configs from before it existed) a running Eclipse server means eclipse, as the kit used to infer."""
    cli = cli or {}
    old = cfg.get("tomcat", {})
    t = {}
    for key, env in (("catalina_home", "CATALINA_HOME"), ("catalina_base", "CATALINA_BASE"), ("java_home", "JAVA_HOME")):
        t[key] = cli.get(key) or old.get(key) or os.environ.get(env)
        t[key + "_from"] = "cli" if cli.get(key) else "config" if old.get(key) else "env" if os.environ.get(env) else None
    if (t["catalina_home_from"] == "cli" and t["catalina_base_from"] == "config"
            and old.get("catalina_base") == old.get("catalina_home")):
        # switching Tomcat with --catalina-home: a base that was just the old home follows the new home
        t["catalina_base"] = t["catalina_home"]
    if t["catalina_base_from"] == "env" and t["catalina_home_from"] in ("cli", "config"):
        # a Tomcat chosen for this instance beats a CATALINA_BASE left in the shell for another Tomcat
        t["catalina_base"], t["catalina_base_from"] = t["catalina_home"], t["catalina_home_from"]
    t["catalina_base"] = t["catalina_base"] or t["catalina_home"]
    if old.get("jpda_address"):  # set by hand (e.g. port 8000 taken); a rescan must not drop it
        t["jpda_address"] = old["jpda_address"]
    ctx = settings["context_name"]
    procs = tomcat_processes() if procs is None else procs
    eclipse_p = next((p for p in procs if p["wtp_deploy"] and Path(p["wtp_deploy"], ctx).is_dir()), None)
    kit_p = next((p for p in procs if not p["wtp_deploy"] and p["catalina_base"] and t["catalina_base"]
                  and os.path.realpath(p["catalina_base"]) == os.path.realpath(t["catalina_base"])), None)
    mode = cfg.get("server_mode") or ("eclipse" if eclipse_p else "standalone")
    t["server_mode"], t["server_mode_set"] = mode, bool(cfg.get("server_mode"))
    t["eclipse_server_running"], t["kit_tomcat_running"] = bool(eclipse_p), bool(kit_p)
    if eclipse_p:  # remembered, so JS sync and verify know Eclipse's copy while its server is stopped
        t["eclipse_webapp"] = str(Path(eclipse_p["wtp_deploy"], ctx))
    else:
        t["eclipse_webapp"] = old.get("eclipse_webapp")
    mine = eclipse_p if mode == "eclipse" else kit_p
    t["running"] = bool(mine)
    t["pid"] = mine["pid"] if mine else None
    t["owner"] = mode
    if mode == "eclipse":
        t["live_webapp"] = t["eclipse_webapp"]
    else:
        t["live_webapp"] = str(Path(t["catalina_base"], "webapps", ctx)) if t["catalina_base"] else None
    t["live_webapp_exists"] = bool(t["live_webapp"]) and Path(t["live_webapp"]).is_dir()
    # two instances can share one Tomcat context: the deployed copy says which source tree it was built from
    owner = read_properties(Path(t["live_webapp"], "WEB-INF/Openbravo.properties")).get("source.path") if t["live_webapp_exists"] else None
    root = cfg.get("openbravo_root")
    t["live_webapp_foreign"] = owner if owner and root and os.path.realpath(owner) != os.path.realpath(root) else None
    t["other_tomcats"] = [p["catalina_base"] or p["wtp_deploy"] for p in procs if not mine or p["pid"] != mine["pid"]]
    if t["catalina_base"]:
        t["log_dir"] = str(Path(t["catalina_base"], "logs"))
    return t


def in_development_modules(ob_root, timeout=10):
    """javapackages with isindevelopment='Y', via psql. (None, reason) when it cannot be determined."""
    p = read_properties(Path(ob_root) / "config/Openbravo.properties")
    m = re.match(r"jdbc:postgresql://([^:/]+)(?::(\d+))?", p.get("bbdd.url", ""))
    if not m or not p.get("bbdd.sid"):
        return None, "no PostgreSQL bbdd.url/bbdd.sid in Openbravo.properties"
    env = dict(os.environ, PGPASSWORD=p.get("bbdd.password", ""), PGCONNECT_TIMEOUT=str(timeout))
    cmd = ["psql", "-h", m.group(1), "-p", m.group(2) or "5432", "-U", p.get("bbdd.user", ""), "-d", p["bbdd.sid"],
           "-At", "-w", "-c", "select javapackage from ad_module where isindevelopment='Y' order by 1"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=timeout + 5)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, f"psql not usable: {e.__class__.__name__}"
    if r.returncode:
        lines = r.stderr.strip().splitlines() or ["?"]  # the ERROR/FATAL line, not the trailing caret/LINE context
        return None, "psql failed: " + next((l for l in lines if "ERROR" in l or "FATAL" in l), lines[0])[:200]
    return [x for x in r.stdout.split() if x], None
