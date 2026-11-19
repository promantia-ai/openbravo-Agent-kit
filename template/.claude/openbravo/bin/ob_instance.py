"""Instance model: modules/ entries -> repos -> roles, Openbravo.properties, Tomcat runtime, In-Development modules.

The one invariant: an instance root (src-core/ + build.xml) whose modules/ folder holds symlinks into any number of git
repos, plus possibly real folders. Nothing here assumes a path layout, a repo count or module names.
"""
import os
import re
import subprocess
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
    for spec in set_roles or []:
        path, _, role = spec.rpartition("=")
        if role not in ROLES:
            raise SystemExit(f"--repo-role expects PATH=custom|vendor, got {spec}")
        key = str(Path(path).expanduser().resolve())
        repos.setdefault(key, {"modules": [], "suggested": role, "linked": False})
        repos[key].update(role=role, confirmed=True)
    if confirm_suggested:
        for r in repos.values():
            if not r.get("confirmed"):
                r.update(role=r.get("suggested", r.get("role")), confirmed=True)
    return repos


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


def runtime(cfg, settings, cli=None, procs=None):
    """Tomcat/Java locations (CLI > existing config > env) and the live webapp (running process > config)."""
    cli = cli or {}
    old = cfg.get("tomcat", {})
    t = {}
    for key, env in (("catalina_home", "CATALINA_HOME"), ("catalina_base", "CATALINA_BASE"), ("java_home", "JAVA_HOME")):
        t[key] = cli.get(key) or old.get(key) or os.environ.get(env)
        t[key + "_from"] = "cli" if cli.get(key) else "config" if old.get(key) else "env" if os.environ.get(env) else None
    if t["catalina_base_from"] == "env" and t["catalina_home_from"] in ("cli", "config"):
        # a Tomcat chosen for this instance beats a CATALINA_BASE left in the shell for another Tomcat
        t["catalina_base"], t["catalina_base_from"] = t["catalina_home"], t["catalina_home_from"]
    t["catalina_base"] = t["catalina_base"] or t["catalina_home"]
    ctx = settings["context_name"]
    procs = tomcat_processes() if procs is None else procs
    mine = None
    for p in procs:
        if p["wtp_deploy"] and Path(p["wtp_deploy"], ctx).is_dir():
            mine = dict(p, owner="eclipse", live_webapp=str(Path(p["wtp_deploy"], ctx)))
        elif p["catalina_base"] and t["catalina_base"] and os.path.realpath(p["catalina_base"]) == os.path.realpath(t["catalina_base"]):
            mine = dict(p, owner="standalone", live_webapp=str(Path(p["catalina_base"], "webapps", ctx)))
        if mine:
            break
    t["running"] = bool(mine)
    t["pid"] = mine["pid"] if mine else None
    t["owner"] = mine["owner"] if mine else ("standalone" if t["catalina_base"] else None)
    t["live_webapp"] = mine["live_webapp"] if mine else (str(Path(t["catalina_base"], "webapps", ctx)) if t["catalina_base"] else None)
    t["live_webapp_exists"] = bool(t["live_webapp"]) and Path(t["live_webapp"]).is_dir()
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
        return None, "psql failed: " + (r.stderr.strip().splitlines() or ["?"])[-1][:200]
    return [x for x in r.stdout.split() if x], None
