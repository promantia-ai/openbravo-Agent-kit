#!/usr/bin/env python3
"""Browser (Playwright MCP) decisions per instance: which Chromium the POS needs, npx lookup, MCP server entries,
and the guard ob_hook.py runs on every browser call (verdict) with the state it keeps per server (check/record).
Imports only stdlib and ob_deploy (ob_scan/ob_agents/ob_hook would be an import cycle)."""
import itertools
import json
import os
import posixpath
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ob_deploy  # noqa: E402

MCP_VERSION = POS_MCP_VERSION = "0.0.86"  # 0.0.86 drives Chromium 117 too (spike)
MCP_PLAYWRIGHT = "1.66.0-alpha-2026-11-18"
OLD_PLAYWRIGHT = "1.38.1"  # ships Chromium 117, which still has WebSQL
OLD_MAX = 118
SERVERS = ("ob-browser", "ob-pos-browser")
NODE_MIN = 20
MOBILE_CORE = "modules/org.openbravo.mobile.core/web"


def pos_storage(ob_root):
    ob = Path(ob_root)
    if not (ob / "modules/org.openbravo.retail.posterminal").is_dir():
        return "none"
    for f in (ob / MOBILE_CORE).rglob("*.js"):
        rel = f.relative_to(ob / MOBILE_CORE).parts
        if "source" not in rel or "vendor" in rel:
            continue
        try:
            if "window.openDatabase(" in f.read_text(errors="ignore"):
                return "websql"
        except OSError:  # broken symlink or unreadable file must not abort the scan
            continue
    return "indexeddb"


def context_pos_browser(arch_text):
    sec = re.search(r"^## Project context\s*$(.*?)(?=^## |\Z)", arch_text, re.M | re.S)
    m = sec and re.search(r"^\s*-?\s*POS browser:\s*(\d+)", sec.group(1), re.M)
    return int(m.group(1)) if m else None


def ob_version(ob_root):
    try:
        root = ET.parse(Path(ob_root, "src-db/database/sourcedata/AD_MODULE.xml")).getroot()
    except (OSError, ET.ParseError):
        return ""
    for row in root.iter("AD_MODULE"):
        if (row.findtext("JAVAPACKAGE") or "").strip() == "org.openbravo":
            return (row.findtext("VERSION_LABEL") or row.findtext("VERSION") or "").strip()
    return ""


def decide(ob_root, arch):
    storage = pos_storage(ob_root)
    try:
        major = context_pos_browser(Path(arch).read_text(errors="ignore"))
    except OSError:
        major = None
    d = {"storage": storage, "ob_version": ob_version(ob_root), "mismatch": None}
    if storage == "none":
        return {**d, "choice": "none", "reason": "no org.openbravo.retail.posterminal module"}
    if major is not None:
        d["choice"] = "old" if major <= OLD_MAX else "current"
        d["reason"] = f"project context says POS browser {major}"
        if d["choice"] == "current" and storage == "websql":
            d["mismatch"] = (f"project context says POS browser {major}, but this core still calls window.openDatabase "
                             f"(WebSQL terminals need Chromium <= {OLD_MAX})")
    elif storage == "websql":
        d["choice"] = "old"
        d["reason"] = ("mobile.core has a WebSQL path (window.openDatabase); WebSQL is chosen per terminal "
                       "(use_wasm_impl), WASM terminals also run in the current browser")
    else:
        d["choice"] = "current"
        d["reason"] = "mobile.core has no WebSQL call site"
    return d


def _node_major(node):
    try:
        out = subprocess.run([str(node), "--version"], capture_output=True, text=True, timeout=10).stdout
        return int(re.match(r"v(\d+)", out.strip()).group(1))
    except (OSError, subprocess.SubprocessError, AttributeError):
        return 0


def find_npx():
    cands = []  # (version tuple, npx path)
    for d in os.environ.get("PATH", "").split(os.pathsep):
        if d and (Path(d) / "npx").is_file():
            cands.append(((0,), Path(d) / "npx"))
    for npx in [*Path.home().glob(".nvm/versions/node/v*/bin/npx"), *Path.home().glob("tools/ob-runtimes/node-v*/bin/npx")]:
        v = tuple(int(x) for x in re.findall(r"\d+", npx.parts[-3])[:3])
        cands.append((v, npx))
    ok = [(v, p) for v, p in cands if _node_major(p.with_name("node")) >= NODE_MIN]
    return str(max(ok)[1]) if ok else None


def allowed_base(cfg):
    base = (cfg.get("tomcat") or {}).get("catalina_base") or ""
    return f"http://localhost:{ob_deploy.http_port(base)}", "/" + (cfg.get("instance") or {}).get("context_name", "openbravo")


def out_dir(kit, server):
    """Where server's MCP writes its page snapshots, under the instance's kit dir (<instance>/.openbravo-kit):
    the same function for the config written at install and for the guard reading it."""
    return Path(kit, "browser", f"out-{server}")


def server_entry(cfg, kind, npx, kit):
    sub, exe = ("profile", "backoffice_executable") if kind == "backoffice" else ("pos-profile", "pos_executable")
    args = ["-y", f"@playwright/mcp@{MCP_VERSION}", "--user-data-dir", str(Path(kit, "browser", sub)),
            "--output-dir", str(out_dir(kit, SERVERS[kind != "backoffice"])), "--allowed-origins", allowed_base(cfg)[0]]
    path = (cfg.get("browser") or {}).get(exe)
    if path:
        args += ["--executable-path", path]
    return {"command": npx, "args": args, "env": {"PATH": f"{Path(npx).parent}:/usr/local/bin:/usr/bin:/bin"}}


def npx_env(npx):
    """npx is `#!/usr/bin/env node`: put its own node first, or an older node earlier on PATH runs it."""
    return {**os.environ, "PATH": f"{Path(npx).parent}{os.pathsep}{os.environ.get('PATH', '')}"}


def browser_install_cmd(kind, npx):
    return [npx, "-y", f"playwright@{OLD_PLAYWRIGHT if kind == 'pos' else MCP_PLAYWRIGHT}", "install", "chromium"]


def browser_dry_run_cmd(kind, npx):
    c = browser_install_cmd(kind, npx)
    return c[:-1] + ["--dry-run", "chromium"]


def _chrome_path(kind, npx):
    """The Chromium executable `playwright install chromium` put in place, found from the dry-run's install locations."""
    try:
        out = subprocess.run(browser_dry_run_cmd(kind, npx), capture_output=True, text=True, timeout=120,
                             env=npx_env(npx)).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    for loc in re.findall(r"Install location:\s*(\S+)", out):
        if Path(loc).name.startswith("chromium-"):
            exes = sorted(Path(loc).glob("chrome-linux*/chrome"))
            if exes:
                return str(exes[0])
    return None


def install_browsers(cfg):
    """Download the browsers the enabled servers need and store their executables in cfg["browser"]; a failed
    download keeps a stored executable that still exists, else leaves it unset (backoffice: system Chrome; POS: no
    ob-pos-browser server)."""
    b, npx, msgs = cfg.setdefault("browser", {}), cfg["browser"].get("npx"), []
    if not npx:
        return ["Browser download skipped: no node 20+ (npx)."]
    for kind, key in (("backoffice", "backoffice_executable"), ("pos", "pos_executable")):
        if kind == "pos" and (b.get("pos") or {}).get("choice") != "old":
            continue
        try:
            ok = subprocess.run(browser_install_cmd(kind, npx), timeout=1800, env=npx_env(npx)).returncode == 0
        except (OSError, subprocess.SubprocessError):
            ok = False
        path = ok and _chrome_path(kind, npx)
        if path:
            b[key] = path
        elif b.get(key) and Path(b[key]).is_file():  # a rerun without network keeps the working browser
            msgs.append(f"The {kind} browser download failed; keeping {b[key]}.")
        else:
            b.pop(key, None)
            msgs.append(f"The {kind} browser download failed: " + ("the POS server is left out" if kind == "pos"
                        else "the backoffice browser uses the system Chrome") + "; rerun `ob_setup.py browser install`.")
    return msgs


# ------------------------------------------------------------------ guard (ob_hook.py, every browser call)
SAFE = {"browser_navigate", "browser_navigate_back", "browser_snapshot", "browser_take_screenshot",
        "browser_console_messages", "browser_network_requests", "browser_hover", "browser_type", "browser_fill_form",
        "browser_select_option", "browser_wait_for", "browser_tabs", "browser_resize", "browser_click",
        "browser_press_key", "browser_close", "browser_network_request"}
RISKY = re.compile(r"\b(complete|process|post|unpost|book|void|close|reactivate|reverse|cancel|confirm|submit|approve|"
                   r"delete|remove|generate|create|pay|sync|done|ok|total|yes|accept|aceptar|completar|procesar|"
                   r"contabilizar|eliminar|borrar|anular|reactivar|pagar)\b", re.I)
PASSWORD = re.compile(r"\bpass(word|wort)?\b|contrase|mot de passe", re.I)
POS_PATH = "/web/org.openbravo.retail.posterminal"
LOGIN_PAGES = ("/security/Login", POS_PATH + "#login")  # path part, and the fragment it needs
LOGIN_CALLS = ("/secureApp/LoginHandler.html", "/org.openbravo.mobile.core/LoginHandler")
REF = re.compile(r"(f\d+)?e\d+")
# a snapshot line's head: role, optional JSON-quoted name, [attributes]; the key may be YAML-quoted as a whole.
# Anything after it (": value", text) is page content and must never be read as a ref.
HEAD = re.compile(r"""^(\s*)- '?([a-z/]+)(?: ("(?:[^"\\]|\\.)*"))?((?: \[[^\]]*\])*)""")
TEXT_ROLES = ("textbox", "combobox", "searchbox", "spinbutton")
RISKY_KEYS = ("enter", "space", "delete", "backspace", "control", "alt", "meta")
LOG_IN = "ask the developer to log in in the browser window"
CONTROL = re.compile(r"[\x00-\x1f\x7f]")  # typed slowly, Tab/Enter/Esc are key presses
CLICKABLE = ("button", "link", "menuitem", "menuitemcheckbox", "option", "tab")
SERVLET_PATHS = ("/ad_actionbutton/", "/ad_process/")


def url_ok(url, cfg):
    """about:blank, or the instance's origin with a path at or under /<context> (after .. and %2e, \\ as /)."""
    if url == "about:blank":
        return True
    origin, ctx = allowed_base(cfg)
    try:
        u = urlsplit(url)
    except ValueError:
        return False
    if f"{u.scheme}://{u.netloc}" != origin:
        return False
    paths = (u.path, unquote(u.path))  # both spellings must stay inside the context
    if ";" in paths[1]:  # Tomcat drops ;params before normalising: /openbravo/..;/manager reaches /manager
        return False
    return all((p := posixpath.normpath(q.replace("\\", "/") or "/")) == ctx or p.startswith(ctx + "/") for q in paths)


def _element(target, snapshot):
    """The snapshot line of ref `target` (in its head) and its more-indented children, or None."""
    lines = snapshot.splitlines()
    if REF.fullmatch(target):
        for i, line in enumerate(lines):
            m = HEAD.match(line)
            if m and f"[ref={target}]" in m.group(4).split(" "):
                ind = len(m.group(1))
                return [line, *itertools.takewhile(lambda x: len(x) - len(x.lstrip()) > ind, lines[i + 1:])]
    return None


def _ancestors(target, snapshot):
    """Head lines of the clickable elements (CLICKABLE roles) that hold ref `target`: clicking inside one presses it."""
    lines = snapshot.splitlines()
    for i, line in enumerate(lines):
        m = HEAD.match(line)
        if REF.fullmatch(target) and m and f"[ref={target}]" in m.group(4).split(" "):
            out, ind = [], len(m.group(1))
            for up in reversed(lines[:i]):
                a = HEAD.match(up)
                if a and len(a.group(1)) < ind:
                    ind = len(a.group(1))
                    if a.group(2) in CLICKABLE:
                        out.append(up)
            return out
    return []


def _role(target, snapshot):
    lines = _element(target, snapshot)
    return HEAD.match(lines[0]).group(2) if lines else ""


def _named(lines):
    """Any visible text (a quoted name, or text after a colon) in the element's snapshot lines?"""
    return any(re.search(r'"[^"]*\w[^"]*"|:[ \t]*\S', l) for l in lines)


def label(args, snapshot):
    """(element text, target and the target's snapshot line with its more-indented children, ref found)."""
    target = str(args.get("target") or "")
    lines = _element(target, snapshot)
    text = " ".join(str(args.get(k) or "") for k in ("element", "name", "target"))
    return " ".join([text, *(lines or []), *_ancestors(target, snapshot)]), lines is not None


def servlet_command(url):
    """A GET that runs an old servlet action: Command= other than DEFAULT, or an action button / process servlet."""
    u = urlsplit(url)
    return (any(k.lower() == "command" and v.upper() != "DEFAULT" for k, v in parse_qsl(u.query, keep_blank_values=True))
            or any(p in unquote(u.path).lower() for p in SERVLET_PATHS))


def login_page(page_url, snapshot):
    u = urlsplit(page_url or "")
    for page in LOGIN_PAGES:
        path, _, frag = page.partition("#")
        if path in u.path and (not frag or frag in u.fragment.lower()):
            return True
    # the POS shows its login form without #login too: a password box on a POS page
    return POS_PATH in u.path and any("textbox" in l and PASSWORD.search(l) for l in snapshot.splitlines())


def verdict(tool, args, cfg, snapshot, page_url, requests=None):
    """(allow|ask|deny, reason) for one browser call. Raises on a config without the instance's Tomcat or context:
    the hook then fails closed."""
    if not (cfg["tomcat"]["catalina_base"] and cfg["instance"]["context_name"]):
        raise ValueError("config.json has no tomcat.catalina_base or instance.context_name")
    found = []

    def add(decision, reason):
        found.append((decision, reason))

    def walk(v, key=""):
        if isinstance(v, dict):
            for k, x in v.items():
                walk(x, str(k))
        elif isinstance(v, list):
            for x in v:
                walk(x, key)
        if key.lower() == "url" and not (isinstance(v, str) and url_ok(v, cfg)):
            add("deny", f"{str(v)[:200]} is not this instance ({''.join(allowed_base(cfg))})")
        elif key.lower() == "url" and servlet_command(v):
            add("ask", f"{v[:200]} runs an old servlet command or process (a GET can change data)")
        if key.lower() == "filename":  # the MCP server writes it anywhere in the workspace, past the edit guard
            add("deny", "browser tools may not write files: leave out filename (output goes to the kit's browser folder)")
    walk(args)
    if tool == "browser_navigate" and not isinstance(args.get("url"), str):
        add("deny", "browser_navigate without a url")
    if tool not in SAFE:
        add("ask", f"{tool} can change data or run code in the page")
    login = login_page(page_url, snapshot)
    if tool in ("browser_type", "browser_fill_form"):
        fields = [args] if tool == "browser_type" else args.get("fields")
        if not isinstance(fields, list) or not all(isinstance(f, dict) for f in fields):
            fields = [{}]
        for f in fields:
            if CONTROL.search(str(f.get("text" if tool == "browser_type" else "value") or "")):
                add("ask", "the text holds a control character (Enter, Tab, Esc: typed as a key press)")
            text, ok = label(f, snapshot)
            if login or PASSWORD.search(text):
                add("deny", f"no typing on the login page or into a password field: {LOG_IN}")
                continue
            if not ok:
                add("ask", f"{f.get('target')!r} is not an element of the last snapshot")
                continue
            if tool == "browser_type" and _role(f["target"], snapshot) not in TEXT_ROLES:  # slowly presses each key
                add("ask", f"{f['target']!r} is not a text field (typing keys can press it)")
            if RISKY.search(text):
                add("ask", f"the field {f.get('element') or f.get('name') or f['target']!r} may process a document")
            elif not _named(_element(f["target"], snapshot)):
                add("ask", f"{f['target']!r} has no visible label in the snapshot")
        if tool == "browser_type" and args.get("submit") and str(args["submit"]).lower() != "false":
            add("ask", "browser_type with submit presses Enter")
    if tool == "browser_click":
        text, ok = label(args, snapshot)
        if not ok:
            add("ask", f"{args.get('target')!r} is not an element of the last snapshot")
        if RISKY.search(text):
            add("ask", f"clicking {args.get('element') or args.get('target')!r} may process or change a document")
        # an icon-only button (toolbar delete, ...) cannot be judged by its text
        elif ok and not _named(_element(args["target"], snapshot)):
            add("ask", f"{args.get('target')!r} has no visible label in the snapshot")
    if tool == "browser_press_key":
        key = args.get("key")
        if not isinstance(key, str) or not key.strip() or any(k in key.lower() for k in RISKY_KEYS):
            add("ask", f"key {key!r} can submit, delete or run a shortcut")
    if tool == "browser_network_request":
        url = (requests or {}).get(str(args.get("index")))  # never a url arg: the server ignores it, the model could fake it
        if not isinstance(url, str):
            add("ask", f"request #{args.get('index')} is not in the last browser_network_requests list "
                       "(it may be the login request with the password)")
        elif any(c in urlsplit(url).path for c in LOGIN_CALLS):
            add("deny", "the login request carries the developer's password")
    if tool == "browser_snapshot" and login:
        add("ask", "the login page shows a typed password in the snapshot; take it after the developer has logged in")
    for d in ("deny", "ask"):
        reasons = [r for dec, r in found if dec == d]
        if reasons:
            return d, "Openbravo browser check: " + "; ".join(dict.fromkeys(reasons))
    return "allow", ""


def _state_file(kit, server):
    return Path(kit) / f"run/browser-{server}.json"


def _load(f):
    try:
        d = json.loads(Path(f).read_text())
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def redact(snapshot, login):
    """The snapshot without the value of any password box (named like one, or nameless on a login page)."""
    out, box = [], None  # box: indent of the password box whose children are being redacted
    for line in snapshot.splitlines(keepends=True):
        m = HEAD.match(line)
        ind = len(line) - len(line.lstrip())
        if box is not None and ind <= box:
            box = None
        if box is not None:
            line = re.sub(r"^(\s*- text:).*", r"\1 [redacted]", line)
        elif m and m.group(2) == "textbox" and (PASSWORD.search(m.group(3) or "") or (login and not m.group(3))):
            box = len(m.group(1))
            rest = line[m.end():]
            if rest.startswith(": ") or rest.startswith("': "):
                line = line[:m.end()] + rest[:rest.index(":")] + ": [redacted]" + ("\n" if line.endswith("\n") else "")
        out.append(line)
    return "".join(out)


def check(kit, server, tool, args):
    """verdict() with this server's state: the newest snapshot file in its output dir, the last page URL, request list."""
    cfg = json.loads((Path(kit) / "config.json").read_text())  # unreadable config raises: the hook fails closed
    files = sorted(out_dir(kit, server).glob("*.yml"), key=lambda p: (p.stat().st_mtime_ns, p.name))
    snapshot = files[-1].read_text(errors="replace") if files else ""
    st = _load(_state_file(kit, server))
    return verdict(tool, args, cfg, snapshot, str(st.get("page_url") or ""), st.get("requests") or {})


def record(kit, server, tool, args, response):
    """PostToolUse: keep the page URL, the request list and an inline snapshot for the next check."""
    items = response.get("content") if isinstance(response, dict) else response  # Codex {content: [...]}, Claude [...]
    text = "\n".join(str(c.get("text") or "") for c in items or [] if isinstance(c, dict))
    f = _state_file(kit, server)
    st = _load(f)
    url = re.search(r"^- Page URL: (\S+)", text, re.M)  # the first: the page-state section, before any page text
    if url:
        st["page_url"] = url.group(1)
    if tool == "browser_network_requests":
        st["requests"] = {**(st.get("requests") or {}), **dict(re.findall(r"^(\d+)\. \[\w+\] (\S+)", text, re.M))}
    elif tool != "browser_network_request":  # any other call may switch page or tab: indexes need a new list
        st["requests"] = {}
    m = re.search(r"```yaml\n(.*?)```", text, re.S)
    out = out_dir(kit, server)
    if tool == "browser_snapshot" and m and not set(args or {}) & {"target", "depth", "filename"}:  # whole page only
        out.mkdir(parents=True, exist_ok=True)
        (out / f"page-{time.strftime('%Y-%m-%dT%H-%M-%S')}-{time.time_ns() % 10**9:09d}-hook.yml").write_text(m.group(1))
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(st, indent=1))
    for page in out.glob("page-*.yml"):  # a typed password must not stay readable in the kit's files
        try:  # one unreadable file must not leave the others unredacted
            old = page.read_text(errors="replace")
            new = redact(old, login_page(str(st.get("page_url") or ""), old))
            if new != old:
                page.write_text(new)
        except OSError:
            continue
