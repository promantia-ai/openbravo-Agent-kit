#!/usr/bin/env python3
"""Browser (Playwright MCP) decisions per instance: which Chromium the POS needs, npx lookup, MCP server entries.
Imports only stdlib and ob_deploy (ob_scan/ob_agents/ob_hook would be an import cycle)."""
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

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
    for npx in Path.home().glob(".nvm/versions/node/v*/bin/npx"):
        v = tuple(int(x) for x in re.findall(r"\d+", npx.parts[-3]))
        cands.append((v, npx))
    ok = [(v, p) for v, p in cands if _node_major(p.with_name("node")) >= NODE_MIN]
    return str(max(ok)[1]) if ok else None


def allowed_base(cfg):
    base = (cfg.get("tomcat") or {}).get("catalina_base", "")
    return f"http://localhost:{ob_deploy.http_port(base)}", "/" + (cfg.get("instance") or {}).get("context_name", "openbravo")


def server_entry(cfg, kind, npx):
    sub, exe = ("profile", "backoffice_executable") if kind == "backoffice" else ("pos-profile", "pos_executable")
    browser = ob_deploy.HERE / "browser"
    args = ["-y", f"@playwright/mcp@{MCP_VERSION}", "--user-data-dir", str(browser / sub),
            "--output-dir", str(browser / "out"), "--allowed-origins", allowed_base(cfg)[0]]
    path = (cfg.get("browser") or {}).get(exe)
    if path:
        args += ["--executable-path", path]
    return {"command": npx, "args": args, "env": {"PATH": f"{Path(npx).parent}:/usr/local/bin:/usr/bin:/bin"}}


def browser_install_cmd(kind, npx):
    return [npx, "-y", f"playwright@{OLD_PLAYWRIGHT if kind == 'pos' else MCP_PLAYWRIGHT}", "install", "chromium"]


def browser_dry_run_cmd(kind, npx):
    c = browser_install_cmd(kind, npx)
    return c[:-1] + ["--dry-run", "chromium"]
