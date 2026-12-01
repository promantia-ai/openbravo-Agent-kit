#!/usr/bin/env python3
"""Make a change visible in the running Openbravo with the cheapest sufficient step.

  ob_deploy.py status            what changed since the last deploy, and the exact steps to render it (read-only)
  ob_deploy.py sync-web          copy changed web/** files into WebContent and the live webapp (same mapping as ant)
  ob_deploy.py ant <args>        run ant in the instance with this instance's JAVA_HOME / CATALINA_HOME / CATALINA_BASE;
                                 full log to .openbravo-kit/run/, prints a short summary; marks the deploy on success
  ob_deploy.py mark              record "deployed now"
  ob_deploy.py tomcat start|stop|restart|status|wait|logs     standalone Tomcat only (never an Eclipse-owned one)
  ob_deploy.py mode [standalone|eclipse]    show or switch who runs Tomcat (asks in a terminal when no mode is given):
                                 standalone = the agent runs Tomcat; eclipse = Eclipse's server does, the agent never starts/stops it

DB-changing ant targets are asked for by the Bash guard, which also inspects `ob_deploy.py ant ...`.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ob_instance  # noqa: E402

HERE = Path(__file__).resolve().parent.parent  # .openbravo-kit
SKIP_DIRS = {".git", "build", "node_modules", "target", ".gradle"}
BUILD_TARGETS = ("smartbuild", "compile", "compile.development", "compile.complete", "compile.complete.deploy",
                 "compile.web", "compile.web.development")


# ------------------------------------------------------------------ config / env
def load_cfg(out=None):
    f = Path(out or HERE) / "config.json"
    return json.loads(f.read_text()) if f.is_file() else {}


def save_cfg(cfg, out=None):
    (Path(out or HERE) / "config.json").write_text(json.dumps(cfg, indent=2))


def ant_env(cfg):
    t = cfg.get("tomcat") or {}
    env = dict(os.environ)
    for key, var in (("java_home", "JAVA_HOME"), ("catalina_home", "CATALINA_HOME"), ("catalina_base", "CATALINA_BASE")):
        if t.get(key):
            env[var] = t[key]
    if t.get("java_home"):
        env["PATH"] = str(Path(t["java_home"], "bin")) + os.pathsep + env.get("PATH", "")
    ant_home = (cfg.get("runtimes") or {}).get("ant_home")  # an ant the kit downloaded (ob_runtimes.py install ant)
    if ant_home:
        env["ANT_HOME"] = ant_home
        env["PATH"] = str(Path(ant_home, "bin")) + os.pathsep + env["PATH"]
    return env


def foreign_webapp(rt):
    """Refusal text when this instance's Tomcat context holds another instance's deployed copy, else None."""
    other = rt.get("live_webapp_foreign")
    return other and (f"The webapp {rt.get('live_webapp')} was deployed from another instance ({other}), so building, "
                      "deploying or restarting from here would replace or stop it. Give this instance its own context.name "
                      "in config/Openbravo.properties or its own Tomcat; if you really want this, run it yourself in your terminal.")


def live_runtime(cfg):
    """Re-detect the running Tomcat (it may have started since the last scan); fall back to config."""
    if not cfg.get("instance"):
        return cfg.get("tomcat") or {}
    try:
        return ob_instance.runtime(cfg, cfg["instance"])
    except Exception:
        return cfg.get("tomcat") or {}


# ------------------------------------------------------------------ modules and classification
def custom_modules(cfg, out=None):
    out = out or HERE
    """(instance module dir, real dir, javapackage) for every module the agent may edit (= not in guard.json)."""
    ob = cfg.get("openbravo_root")
    if not ob:
        return []
    guard = json.loads((Path(out) / "guard.json").read_text()) if (Path(out) / "guard.json").is_file() else []
    guarded = [g["path"].rstrip(os.sep) for g in guard]
    res = []
    for e in ob_instance.module_entries(ob):
        real = e.get("real")
        if not real or any(real == g or real.startswith(g + os.sep) for g in guarded):
            continue
        res.append((e["path"], real, javapackage(real) or e["name"]))
    return res


def javapackage(mod_dir):
    try:
        txt = Path(mod_dir, "src-db/database/sourcedata/AD_MODULE.xml").read_text(errors="ignore")
    except OSError:
        return None
    m = re.search(r"<JAVAPACKAGE>(?:<!\[CDATA\[)?([\w.]+)", txt)
    return m.group(1) if m else None


def classify(rel):
    """Kind of change for a path relative to its module folder."""
    parts = Path(rel).parts
    if not parts:
        return "other"
    if parts[0] == "web" and len(parts) >= 3:
        return "skin" if parts[2] == "skins" else "web"
    if parts[0] == "src-db" and len(parts) >= 3 and parts[1] == "database" and (
            parts[2] in ("model", "sourcedata") or parts[2] == "configScript.xml"):
        return "db"
    if parts[0] in ("src", "src-util", "config", "lib", "src-gen"):
        return "build"
    return "other"


def web_targets(cfg, rel, runtime):
    """(root, destination) pairs where ant's build.web.folder.base puts modules/<m>/web/<x>/<rest>: WebContent/web,
    plus the same file in the live webapp. A pair only counts when its root folder already exists."""
    sub = Path(*Path(rel).parts[1:])  # <x>/<rest>
    roots = [Path(cfg["openbravo_root"], "WebContent/web")]
    if runtime.get("live_webapp") and not runtime.get("live_webapp_foreign"):
        roots.append(Path(runtime["live_webapp"], "web"))
    return [(r, r / sub) for r in roots]


def changed_files(cfg, since, out=None):
    res = []
    for inst_dir, real, pkg in custom_modules(cfg, out):
        for dp, dns, fns in os.walk(real):
            dns[:] = [d for d in dns if d not in SKIP_DIRS and not d.startswith(".")]
            for f in fns:
                p = Path(dp, f)
                try:
                    if p.stat().st_mtime > since:
                        rel = str(p.relative_to(real))
                        res.append({"module": pkg, "real": str(p), "rel": rel, "kind": classify(rel)})
                except OSError:
                    pass
    return res


def plan(cfg, changes, runtime):
    kinds = {c["kind"] for c in changes}
    dev = set(cfg.get("in_development") or [])
    war = (cfg.get("instance") or {}).get("deploy_mode") == "war"
    owner = runtime.get("owner")
    me = "python3 .openbravo-kit/bin/ob_deploy.py"
    steps = []
    if not kinds - {"other"}:
        return ["Nothing to deploy (no web, Java, config or DB-model changes since the last deploy)."]
    if "db" in kinds:
        steps.append(f"`{me} ant smartbuild -Dlocal=no`  (DB model/sourcedata changed: updates the DB, builds, deploys; you will be asked)")
    elif "build" in kinds or "skin" in kinds or war:
        steps.append(f"`{me} ant smartbuild`  (Java/config/skin changes: compiles and deploys to the webapp)")
    if kinds & {"db", "build", "skin"} or war:
        steps.append(_restart_step(owner, me))
    elif "web" in kinds:
        web_mods = {c["module"] for c in changes if c["kind"] == "web"}
        steps.append(f"`{me} sync-web`  (copies the changed web files; seconds)")
        if web_mods <= dev:
            steps.append("Reload the browser (modules are In Development, so JS is re-read each request). "
                         "For the POS, reload the POS page too; if old code still runs, clear the site data.")
        else:
            steps.append(_restart_step(owner, me) + f"  (not In Development: {', '.join(sorted(web_mods - dev))}; "
                         "Openbravo caches generated JS until restart)")
    if owner == "eclipse" and kinds & {"db", "build"}:
        steps.append("Eclipse owns Tomcat: ant deploys to $CATALINA_BASE/webapps, not to Eclipse's wtpwebapps. Let Eclipse "
                     "publish (or Clean + Publish the server) after the build.")
    steps.append(f"`{me} tomcat logs`  (new ERROR lines since the start)")
    return steps


def _restart_step(owner, me):
    if owner == "eclipse":
        return "Restart the server in Eclipse (Servers view). The agent does not stop an Eclipse-owned Tomcat."
    return f"`{me} tomcat restart`  (then it waits for the login page)"


# ------------------------------------------------------------------ commands
def cmd_status(cfg, a):
    since = cfg.get("last_deploy", 0)
    rt = live_runtime(cfg)
    changes = changed_files(cfg, since)
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(since)) if since else "never (all files count)"
    print(f"Last deploy: {when} · Tomcat: {rt.get('owner') or '?'}, {'running' if rt.get('running') else 'not running'}"
          f" · live webapp: {rt.get('live_webapp') or '?'}{'' if rt.get('live_webapp_exists') else ' (missing)'}")
    by = {}
    for c in changes:
        by.setdefault(c["kind"], []).append(c)
    for k in ("db", "build", "skin", "web", "other"):
        if by.get(k):
            print(f"- {k}: {len(by[k])} file(s), e.g. " + ", ".join(f"{c['module']}/{c['rel']}" for c in by[k][:4]))
    print("Steps:")
    for s in plan(cfg, changes, rt):
        print("  " + s)
    return 0


def sync_one(cfg, real_file, rel, runtime):
    copied = []
    for root, dst in web_targets(cfg, rel, runtime):
        if not root.is_dir():
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(real_file, dst)
        copied.append(str(dst))
    return copied


def cmd_sync_web(cfg, a):
    rt = live_runtime(cfg)
    n = 0
    for c in changed_files(cfg, cfg.get("last_deploy", 0)):
        if c["kind"] == "web":
            n += bool(sync_one(cfg, c["real"], c["rel"], rt))
    print(f"Copied {n} web file(s) into WebContent/web" + (" and the live webapp." if rt.get("live_webapp_exists") and not rt.get("live_webapp_foreign") else
          " (no live webapp found; run a build first)."))
    return 0


def cmd_mark(cfg, a):
    cfg["last_deploy"] = time.time()
    save_cfg(cfg)
    print("Marked as deployed.")
    return 0


KEEP_LOGS = 10
RX_ANT_ERR = re.compile(r"BUILD (FAILED|SUCCESSFUL)|\[javac\].*(error|ERROR)|^\s*\[\w+\]\s+(ERROR|SEVERE)|Exception", re.M)


def cmd_ant(cfg, a):
    ob = cfg.get("openbravo_root")
    if not ob:
        print("No openbravo_root in config.json; run /ob-map (Codex: $ob-map) first.")
        return 2
    run = HERE / "run"
    run.mkdir(exist_ok=True)
    log = run / f"ant-{time.strftime('%Y%m%d-%H%M%S')}.log"
    for stale in sorted(run.glob("ant-*.log"))[:-(KEEP_LOGS - 1)]:  # keep the newest KEEP_LOGS, this one included
        stale.unlink()
    stop = foreign_webapp(live_runtime(cfg))
    if stop:
        print(stop)
        return 3
    env = ant_env(cfg)
    print(f"ant {' '.join(a.args)}  (JAVA_HOME={env.get('JAVA_HOME')}, CATALINA_BASE={env.get('CATALINA_BASE') or env.get('CATALINA_HOME')})")
    with open(log, "w") as fh:
        r = subprocess.run(["ant", *a.args], cwd=ob, env=env, stdout=fh, stderr=subprocess.STDOUT)
    lines = log.read_text(errors="ignore").splitlines()
    hits = [l for l in lines if RX_ANT_ERR.search(l)]
    for l in hits[-25:]:
        print("  " + l.strip()[:300])
    print(f"Exit {r.returncode} · {len(lines)} lines · full log: {log}")
    targets = [x for x in a.args if not x.startswith("-")]
    if r.returncode == 0 and any(t in BUILD_TARGETS for t in targets):
        cmd_mark(cfg, a)
    return r.returncode


# ------------------------------------------------------------------ tomcat
def http_port(base):
    try:
        xml = re.sub(r"<!--.*?-->", "", Path(base, "conf/server.xml").read_text(errors="ignore"), flags=re.S)
    except OSError:
        return 8080
    for m in re.finditer(r"<Connector\b([^>]*)>", xml):
        attrs = m.group(1)
        if "AJP" in attrs or 'SSLEnabled="true"' in attrs:
            continue
        p = re.search(r'port="(\d+)"', attrs)
        if p:
            return int(p.group(1))
    return 8080


def tomcat_ctx(cfg):
    rt = live_runtime(cfg)
    t = cfg.get("tomcat") or {}
    home, base = t.get("catalina_home"), t.get("catalina_base") or t.get("catalina_home")
    return rt, home, base


def catalina(cfg, *args):
    _, home, base = tomcat_ctx(cfg)
    env = ant_env(cfg)
    env["CATALINA_PID"] = str(HERE / "run/tomcat.pid")
    env.setdefault("JPDA_ADDRESS", str((cfg.get("tomcat") or {}).get("jpda_address", "8000")))
    (HERE / "run").mkdir(exist_ok=True)
    # through sh: an unzipped Tomcat often lacks the execute bit on catalina.sh
    return subprocess.run(["sh", str(Path(home, "bin/catalina.sh")), *args], env=env, capture_output=True, text=True)


def remember_log_offsets(cfg):
    _, _, base = tomcat_ctx(cfg)
    offs = {}
    for f in log_files(base):
        offs[str(f)] = f.stat().st_size
    cfg.setdefault("run", {})["log_offsets"] = offs
    save_cfg(cfg)


def log_files(base):
    d = Path(base or "", "logs")
    fs = [d / "catalina.out", d / "openbravo.log"]
    return [f for f in fs if f.is_file()]


def wait_up(cfg, timeout):
    _, _, base = tomcat_ctx(cfg)
    ctx = (cfg.get("instance") or {}).get("context_name", "openbravo")
    url = f"http://localhost:{http_port(base)}/{ctx}/security/Login"
    end = time.time() + timeout
    while time.time() < end:
        try:
            with urllib.request.urlopen(url, timeout=5) as r:
                if r.status < 400:
                    print(f"Up: {url} ({r.status})")
                    return 0
        except urllib.error.HTTPError as e:
            if e.code < 500 and e.code != 404:
                print(f"Up: {url} ({e.code})")
                return 0
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(3)
    print(f"Not up after {timeout}s: {url}")
    return 1


def proc_alive(pid):
    return bool(pid) and Path(f"/proc/{pid}").exists()


def cmd_tomcat(cfg, a):
    rt, home, base = tomcat_ctx(cfg)
    if a.action != "logs" and not home:
        print("No Tomcat configured. Rerun the scan with --catalina-home <dir> (and --java-home <jdk>).")
        return 2
    if rt.get("owner") == "eclipse" and a.action in ("start", "stop", "restart"):
        if a.action == "stop" and rt.get("kit_tomcat_running"):  # the agent's own leftover Tomcat, never Eclipse's
            return cmd_tomcat(dict(cfg, server_mode="standalone"), a)
        print("server_mode is eclipse: start/stop/restart the server from Eclipse's Servers view; the agent does not touch it. "
              "To let the agent run Tomcat instead: `ob_deploy.py mode standalone`.")
        return 3
    if a.action in ("start", "stop", "restart") and foreign_webapp(rt):
        print(foreign_webapp(rt))
        return 3
    if a.action in ("start", "restart") and rt.get("eclipse_server_running"):
        print("Eclipse's server is running this webapp (same ports). Stop it in Eclipse first, or switch with "
              "`ob_deploy.py mode eclipse` to keep using it.")
        return 3
    if a.action == "status":
        print(json.dumps({k: rt.get(k) for k in ("owner", "running", "pid", "live_webapp", "live_webapp_exists")}
                         | {"http_port": http_port(base), "catalina_base": base}, indent=1))
        return 0
    if a.action in ("stop", "restart"):
        if rt.get("running"):
            r = catalina(cfg, "stop", "60", "-force") if (HERE / "run/tomcat.pid").is_file() else catalina(cfg, "stop")
            for _ in range(40):
                if not proc_alive(rt.get("pid")):
                    break
                time.sleep(1.5)
            if proc_alive(rt.get("pid")):
                print(f"Tomcat (pid {rt['pid']}) did not stop: {r.stderr.strip()[-300:]}")
                return 1
            print("Stopped.")
        elif a.action == "stop":
            print("Not running.")
            return 0
    if a.action in ("start", "restart"):
        if rt.get("running") and a.action == "start":
            print(f"Already running (pid {rt.get('pid')}).")
            return 0
        if rt.get("other_tomcats"):
            print(f"Note: other Tomcat processes are running ({rt['other_tomcats']}); a port clash is possible.")
        remember_log_offsets(cfg)
        r = catalina(cfg, "jpda", "start")
        if r.returncode:
            print(f"catalina.sh failed: {(r.stdout + r.stderr).strip()[-500:]}")
            return r.returncode
        print(f"Started (JPDA debug port {(cfg.get('tomcat') or {}).get('jpda_address', '8000')}: attach any IDE).")
        rc = wait_up(cfg, a.timeout)
        print_new_errors(cfg)
        return rc
    if a.action == "wait":
        return wait_up(cfg, a.timeout)
    if a.action == "logs":
        print_new_errors(cfg, a.tail)
        return 0
    return 0


RX_LOG_ERR = re.compile(r"\b(ERROR|SEVERE|FATAL)\b|Exception|Caused by:")


def print_new_errors(cfg, tail=40):
    _, _, base = tomcat_ctx(cfg)
    offs = (cfg.get("run") or {}).get("log_offsets", {})
    for f in log_files(base):
        start = offs.get(str(f), 0)
        if f.stat().st_size < start:
            start = 0  # rotated
        with open(f, "rb") as fh:
            fh.seek(start)
            lines = fh.read().decode(errors="ignore").splitlines()
        errs = [l for l in lines if RX_LOG_ERR.search(l)]
        print(f"{f}: {len(errs)} error line(s) since start" + (":" if errs else "."))
        for l in errs[-tail:]:
            print("  " + l[:300])


def cmd_mode(cfg, a):
    rt = live_runtime(cfg)
    cur = cfg.get("server_mode")
    want = a.mode
    if not want:
        print(f"server_mode: {cur or 'not set'} (acting as {rt.get('owner')}) · kit Tomcat "
              f"{'running' if rt.get('kit_tomcat_running') else 'stopped'} · Eclipse server "
              f"{'running' if rt.get('eclipse_server_running') else 'stopped'}")
        for n, d in ob_instance.SERVER_MODES.items():
            print(f"  {n}: {d}")
        if not sys.stdin.isatty():
            print("Switch with `ob_deploy.py mode standalone|eclipse` (ask the user which one first).")
            return 0
        want = ob_instance.ask_server_mode(cur or rt.get("owner") or "standalone")
    if want == cur:
        print(f"Already {want}.")
        return 0
    if want == "standalone" and rt.get("eclipse_server_running"):
        print("Eclipse's server is running this webapp: stop it in Eclipse's Servers view first, then run this again.")
        return 3
    if want == "eclipse" and rt.get("kit_tomcat_running"):
        print("Stopping the Tomcat the agent started, so Eclipse's server gets the ports...")
        rc = cmd_tomcat(dict(cfg, server_mode="standalone"), argparse.Namespace(action="stop", timeout=300, tail=40))
        if rc:
            return rc
    cfg["server_mode"] = want
    if cfg.get("instance"):
        cfg["tomcat"] = ob_instance.runtime(cfg, cfg["instance"])
    save_cfg(cfg)
    ws = HERE.parent
    if (ws / ".openbravo-kit/run/installed.json").is_file():  # the browser's allowed origin follows the port
        import ob_agents  # local: ob_agents imports ob_browser, which imports this module
        try:
            for msg in ob_agents.refresh(ws, cfg):
                print(msg)
        except PermissionError:
            print("rerun install.py from your terminal to update Codex's files")
    print(f"server_mode = {want}.")
    if want == "eclipse":
        print("Next: start the server in Eclipse (Debug), then `python3 .openbravo-kit/bin/ob_eclipse.py verify`. "
              "Builds still go through `ob_deploy.py ant ...`; after one, F5 the project and restart the server in Eclipse.")
    else:
        webapp = (cfg.get("tomcat") or {}).get("live_webapp")
        print(f"Next: `python3 .openbravo-kit/bin/ob_deploy.py tomcat start`"
              + ("" if webapp and Path(webapp).is_dir() else " after a build (`ob_deploy.py ant smartbuild`): "
                 f"{webapp} does not exist yet")
              + ". To debug from an IDE, attach to port "
              f"{(cfg.get('tomcat') or {}).get('jpda_address', '8000')} (Eclipse: Debug Configurations > Remote Java Application).")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("sync-web")
    sub.add_parser("mark")
    p = sub.add_parser("ant")
    p.add_argument("args", nargs=argparse.REMAINDER)
    p = sub.add_parser("tomcat")
    p.add_argument("action", choices=["start", "stop", "restart", "status", "wait", "logs"])
    p.add_argument("--timeout", type=int, default=300)
    p.add_argument("--tail", type=int, default=40)
    p = sub.add_parser("mode")
    p.add_argument("mode", nargs="?", choices=list(ob_instance.SERVER_MODES))
    a = ap.parse_args(argv)
    cfg = load_cfg()
    return {"status": cmd_status, "sync-web": cmd_sync_web, "mark": cmd_mark, "ant": cmd_ant,
            "tomcat": cmd_tomcat, "mode": cmd_mode}[a.cmd](cfg, a)


if __name__ == "__main__":
    sys.exit(main())
