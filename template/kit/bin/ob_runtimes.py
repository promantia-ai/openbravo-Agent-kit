#!/usr/bin/env python3
"""Prerequisite versions: what the developer asked for, what is installed, and downloads of the missing ones.

  ob_runtimes.py check [--require NAME=VERSION ...] [--openbravo DIR]
        each prerequisite: the version wanted (config.json "requirements", or --require), the one found, the minimum
        the instance's build.xml enforces, and the fix
  ob_runtimes.py install java|ant|tomcat|node VERSION [--apply]
        without --apply: the exact release, download URL, size and folder (dry run). With --apply: download into
        ~/tools/ob-runtimes, verify the published checksum, unpack. Ant is then used for this instance's builds.
  ob_runtimes.py postgresql VERSION
        the apt lines to install that PostgreSQL (sudo: the developer runs them)

The versions come from the developer (install.py --require, /ob-install); the kit has no release table of its own.
VERSION may be partial: java 11, ant 1.10, tomcat 9.0, node 20 pick the newest release in that line.
"""
import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

RUNTIMES = Path.home() / "tools/ob-runtimes"
NAMES = ("java", "ant", "tomcat", "postgresql", "node")
ALIASES = {"jdk": "java", "pg": "postgresql", "postgres": "postgresql", "nodejs": "node"}
DOWNLOADABLE = ("java", "ant", "tomcat", "node")
HERE = Path(__file__).resolve().parent


# ------------------------------------------------------------------ versions
def canon(name):
    n = name.strip().lower()
    n = ALIASES.get(n, n)
    if n not in NAMES:
        raise ValueError(f"unknown prerequisite {name!r} (one of {', '.join(NAMES)})")
    return n


def parse_requires(items):
    """['java=11', 'tomcat=9.0'] -> {'java': '11', 'tomcat': '9.0'}."""
    out = {}
    for it in items or []:
        name, sep, ver = it.partition("=")
        if not sep or not re.fullmatch(r"v?\d+(\.\d+)*", ver.strip()):
            raise ValueError(f"--require {it!r}: use NAME=VERSION, e.g. java=11 or tomcat=9.0")
        out[canon(name)] = ver.strip().lstrip("v")
    return out


def parts(name, v):
    """Comparable numbers: java 1.8.0_392 -> [8, 0, 392]; 11.0.22+7 -> [11, 0, 22, 7]; v20.11.1 -> [20, 11, 1]."""
    v = (v or "").strip().lstrip("v")
    if name == "java":
        v = re.sub(r"^1\.(?=\d)", "", v)
    return [int(x) for x in re.findall(r"\d+", v)]


def matches(name, want, have):
    """have is in the line want names: 11 ~ 11.0.22, 9.0 ~ 9.0.98, 1.8 ~ 1.8.0_392."""
    w, h = parts(name, want), parts(name, have)
    return bool(w) and h[:len(w)] == w


def at_least(name, have, minimum):
    return parts(name, have) >= parts(name, minimum)


def build_minimums(ob):
    """What the instance's build.xml init target refuses below: {'java': '8', 'ant': '1.9.2'} (either may be absent)."""
    try:
        text = Path(ob, "build.xml").read_text(errors="ignore")
    except (OSError, TypeError):
        return {}
    out = {}
    m = re.search(r"Unsupported Java version[^\"]*Minimum required is (\d+)", text)
    if m:
        out["java"] = m.group(1)
    m = re.search(r'<antversion\s+property="min\.ant\.version"\s+atleast="([\d.]+)"', text)
    if m:
        out["ant"] = m.group(1)
    return out


def in_use(cfg):
    """The release line of each prerequisite this instance runs on: java 11, ant 1.10, tomcat 9.0, postgresql 10, node 20."""
    keep = {"java": 1, "ant": 2, "tomcat": 2, "postgresql": 1, "node": 1}
    out = {}
    for name in NAMES:
        row = next((r for r in found(name, cfg) if r[2]), None)
        if row and parts(name, row[0]):
            out[name] = ".".join(map(str, parts(name, row[0])[:keep[name]]))
    return out


def from_profile(prof):
    """Versions a setup profile asks for: its "requirements" (checked: it comes from another machine), else the JDK and
    Tomcat lines of its "platform" (profiles made before requirements existed)."""
    out = {}
    plat = prof.get("platform") if isinstance(prof.get("platform"), dict) else {}
    for name, keep in (("java", 1), ("tomcat", 2)):
        v = plat.get(name)
        if isinstance(v, str) and parts(name, v):
            out[name] = ".".join(map(str, parts(name, v)[:keep]))
    req = prof.get("requirements")
    for k, v in (req.items() if isinstance(req, dict) else []):
        try:
            if isinstance(k, str) and isinstance(v, str):
                out.update(parse_requires([f"{k}={v}"]))
        except ValueError:
            pass  # unknown name or not a version: ignored, like unknown property keys
    return out


# ------------------------------------------------------------------ what is installed
def _run(cmd, env=None):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=20, env=env)
        return (r.stdout + r.stderr).strip() if r.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def ant_version(ant):
    m = re.search(r"version ([\d.]+)", _run([str(ant), "-version"]))
    return m.group(1) if m else None


def node_version(node):
    out = _run([str(node), "--version"])
    return out.lstrip("v") if re.fullmatch(r"v?[\d.]+", out) else None


def pg_versions():
    """Installed PostgreSQL server versions (Debian clusters), else the psql client's."""
    out = _run(["pg_lsclusters", "--no-header"])
    vs = [l.split()[0] for l in out.splitlines() if l.split()]
    if vs:
        return [(v, "server cluster") for v in vs]
    m = re.search(r"(\d+(?:\.\d+)*)", _run(["psql", "--version"]))
    return [(m.group(1), "psql client")] if m else []


def found(name, cfg):
    """[(version, path, in_use)] for one prerequisite: the one the instance uses first, then the others on this machine."""
    import ob_setup  # lazy: ob_setup imports this module
    t = cfg.get("tomcat") or {}
    rows = []
    if name == "java":
        cur = t.get("java_home")
        for h in [cur] + [c for c in ob_setup.jdk_candidates(cfg) if c != cur] + sorted(map(str, RUNTIMES.glob("jdk*"))):
            v = ob_setup.java_version(h) if h else None
            if v and h not in [r[1] for r in rows]:
                rows.append((v, h, h == cur))
    elif name == "ant":
        cur = ant_home(cfg)
        ants = [Path(cur, "bin/ant")] if cur else []
        on_path = shutil.which("ant")
        if on_path:
            ants.append(Path(on_path))
        ants += sorted(RUNTIMES.glob("apache-ant-*/bin/ant"))
        for i, a in enumerate(dict.fromkeys(ants)):
            v = ant_version(a)
            if v:
                rows.append((v, str(a.parent.parent), i == 0))
    elif name == "tomcat":
        cur = t.get("catalina_home")
        for h in [cur] + sorted(map(str, RUNTIMES.glob("apache-tomcat-*"))):
            v = ob_setup.tomcat_version(h) if h else None
            if v and h not in [r[1] for r in rows]:
                rows.append((v, h, h == cur))
    elif name == "node":
        nodes = [Path(p).with_name("node") for p in [(cfg.get("browser") or {}).get("npx"), shutil.which("npx")] if p]
        nodes += sorted(Path.home().glob(".nvm/versions/node/v*/bin/node")) + sorted(RUNTIMES.glob("node-v*/bin/node"))
        for i, n in enumerate(dict.fromkeys(nodes)):
            v = node_version(n)
            if v:
                rows.append((v, str(n.parent.parent), i == 0))
    elif name == "postgresql":
        rows = [(v, where, True) for v, where in pg_versions()]
    return rows


def ant_home(cfg):
    return (cfg.get("runtimes") or {}).get("ant_home")


# ------------------------------------------------------------------ downloads
def _get(url, timeout=60):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "ob-runtimes"}), timeout=timeout)


def _text(url):
    with _get(url) as r:
        return r.read().decode("utf-8", "replace")


def _size(url):
    try:
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "ob-runtimes"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return int(r.headers.get("Content-Length") or 0)
    except (OSError, ValueError):
        return 0


def _newest(name, want, versions):
    ok = [v for v in versions if matches(name, want, v)]
    if not ok:
        raise LookupError(f"no {name} release matches {want} (found: {', '.join(sorted(set(versions), key=lambda v: parts(name, v))[-5:]) or 'none'})")
    return max(ok, key=lambda v: parts(name, v))


def _arch(kind):
    m = platform.machine().lower()
    if m in ("x86_64", "amd64"):
        return "x64"
    if m in ("aarch64", "arm64"):
        return "aarch64" if kind == "java" else "arm64"
    raise LookupError(f"no download for this CPU ({m}); install it with your package manager")


def resolve(name, want):
    """{'version', 'url', 'algo', 'digest', 'size', 'folder'} of the newest release in the line `want`."""
    if name == "java":
        major = parts("java", want)[0]
        api = (f"https://api.adoptium.net/v3/assets/latest/{major}/hotspot?architecture={_arch('java')}"
               "&image_type=jdk&os=linux&vendor=eclipse")
        assets = json.loads(_text(api))
        if not assets:
            raise LookupError(f"Adoptium (Eclipse Temurin) has no JDK {major} for Linux {_arch('java')}")
        a = assets[0]
        ver, pkg = a["version"]["openjdk_version"], a["binary"]["package"]
        if not matches("java", want, ver):
            raise LookupError(f"the newest Temurin JDK {major} is {ver}, not {want}; ask for the major version only (java={major})")
        return {"version": ver, "url": pkg["link"], "algo": "sha256", "digest": pkg["checksum"],
                "size": pkg.get("size") or 0, "folder": a["release_name"]}
    if name == "ant":
        base = "https://archive.apache.org/dist/ant/binaries/"
        ver = _newest("ant", want, re.findall(r"apache-ant-(\d+\.\d+\.\d+)-bin\.tar\.gz\"", _text(base)))
        url = f"{base}apache-ant-{ver}-bin.tar.gz"
        return {"version": ver, "url": url, "algo": "sha512", "digest": _text(url + ".sha512").split()[0],
                "size": _size(url), "folder": f"apache-ant-{ver}"}
    if name == "tomcat":
        major = parts("tomcat", want)[0]
        base = f"https://archive.apache.org/dist/tomcat/tomcat-{major}/"
        ver = _newest("tomcat", want, re.findall(r'href="v(\d+\.\d+\.\d+)/"', _text(base)))
        url = f"{base}v{ver}/bin/apache-tomcat-{ver}.tar.gz"
        return {"version": ver, "url": url, "algo": "sha512", "digest": _text(url + ".sha512").split()[0],
                "size": _size(url), "folder": f"apache-tomcat-{ver}"}
    if name == "node":
        w = parts("node", want)
        base = f"https://nodejs.org/dist/latest-v{w[0]}.x/" if len(w) < 3 else f"https://nodejs.org/dist/v{want.lstrip('v')}/"
        sums = re.findall(rf"^([0-9a-f]{{64}})\s+(node-v([\d.]+)-linux-{_arch('node')}\.tar\.xz)$", _text(base + "SHASUMS256.txt"), re.M)
        if not sums or not matches("node", want, sums[0][2]):
            raise LookupError(f"nodejs.org has no Linux {_arch('node')} build for node {want}")
        digest, fname, ver = sums[0]
        url = base + fname
        return {"version": ver, "url": url, "algo": "sha256", "digest": digest, "size": _size(url),
                "folder": fname[:-len(".tar.xz")]}
    raise LookupError(f"{name} is not downloaded by the kit")


def _safe_extract(tar, dest):
    # Own check, not filter="data": 3.10.12's data filter resolves a relative symlink against the archive root, so it
    # refuses node's bin/npm -> ../lib/... ; "tar" still strips setuid bits and absolute names where it exists.
    root = os.path.realpath(dest)
    for m in tar.getmembers():
        target = os.path.realpath(os.path.join(dest, m.name))
        link = os.path.realpath(os.path.join(dest, os.path.dirname(m.name), m.linkname)) if m.issym() or m.islnk() else root
        if m.isdev() or not target.startswith(root + os.sep) or not (link == root or link.startswith(root + os.sep)):
            raise ValueError(f"unsafe path in the archive: {m.name}")
    tar.extractall(dest, **({"filter": "tar"} if hasattr(tarfile, "tar_filter") else {}))


def download(rel, runtimes=RUNTIMES):
    """Download, verify, unpack into runtimes/<folder>. Returns the folder. Nothing is left behind on a failure."""
    dest = runtimes / rel["folder"]
    if dest.is_dir():
        return dest
    runtimes.mkdir(parents=True, exist_ok=True)
    part = runtimes / f".part-{rel['folder']}"
    tmp = runtimes / f".tmp-{rel['folder']}"
    try:
        h = hashlib.new(rel["algo"])
        with _get(rel["url"], timeout=120) as r, open(part, "wb") as fh:
            for chunk in iter(lambda: r.read(1 << 20), b""):
                h.update(chunk)
                fh.write(chunk)
        if h.hexdigest().lower() != rel["digest"].lower():
            raise ValueError(f"checksum mismatch for {rel['url']} ({rel['algo']}): download refused")
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir()
        with tarfile.open(part) as tar:
            _safe_extract(tar, tmp)
        tops = list(tmp.iterdir())
        src = tops[0] if len(tops) == 1 and tops[0].is_dir() else tmp
        src.rename(dest)
        return dest
    finally:
        part.unlink(missing_ok=True)
        shutil.rmtree(tmp, ignore_errors=True)


# ------------------------------------------------------------------ PostgreSQL (sudo: the developer runs it)
def postgresql_lines(ver):
    major = str(parts("postgresql", ver)[0])
    if not shutil.which("apt-get"):
        return [f"# no apt on this machine: install PostgreSQL {major} with your package manager"]
    return ["sudo apt-get install -y postgresql-common",
            "sudo /usr/share/postgresql-common/pgdg/apt.postgresql.org.sh -y   # PostgreSQL's own apt repo (all versions)",
            f"sudo apt-get install -y postgresql-{major} postgresql-client-{major}"]


# ------------------------------------------------------------------ report
def fix_for(name, want, kit_bin):
    me = f"python3 {kit_bin}/ob_runtimes.py"
    if name == "postgresql":
        return "run yourself: " + " && ".join(l.split("   #")[0] for l in postgresql_lines(want) if not l.startswith("#"))
    return f"{me} install {name} {want}  (dry run; --apply downloads into {RUNTIMES})"


def report(cfg, wants, ob=None, kit_bin=HERE):
    """(ok, problems) lines for the wanted versions, plus the build.xml minimums whatever was asked."""
    ok, probs = [], []
    installed = bool(cfg.get("tomcat") or cfg.get("agents"))  # else: before install, the fix is an install.py flag
    mins = build_minimums(ob or cfg.get("openbravo_root"))
    for name in NAMES:
        want, minimum = wants.get(name), mins.get(name)
        if not want and not minimum:
            continue
        rows = found(name, cfg)
        used = next((r for r in rows if r[2]), None)
        if minimum and want and not at_least(name, want, minimum):
            probs.append(f"{name}: {want} was asked for, but this instance's build.xml needs {minimum} or newer")
        if not want:
            if used and not at_least(name, used[0], minimum):
                probs.append(f"{name}: {used[0]} in use ({used[1]}), build.xml needs {minimum}+; say which version to use "
                             f"(install.py --require {name}=<version>)")
            continue
        if used and matches(name, want, used[0]):
            ok.append(f"{name} {want}: {used[0]} in use ({used[1]})")
            continue
        other = next((r for r in rows if matches(name, want, r[0])), None)
        if other:
            scan = f"python3 {kit_bin}/ob_scan.py" if installed else "install.py"
            how = {"java": f"{scan} --java-home {other[1]}",
                   "tomcat": f"{scan} --catalina-home {other[1]}",
                   "ant": f"python3 {kit_bin}/ob_runtimes.py install ant {other[0]} --apply" if installed
                   else f"install.py --ant-home {other[1]}",
                   "node": f"install.py --browser (node {other[0]} at {other[1]} is found when it is the newest)",
                   "postgresql": "point Openbravo.properties bbdd.url at that cluster's port"}[name]
            probs.append(f"{name} {want}: {other[0]} is installed at {other[1]} but not used"
                         + (f" (in use: {used[0]})" if used else "") + f" -> {how}")
            continue
        have = f"{used[0]} in use ({used[1]})" if used else "not found"
        probs.append(f"{name} {want}: {have} -> {fix_for(name, want, kit_bin)}")
    return ok, probs


# ------------------------------------------------------------------ commands
def load_cfg():
    f = HERE.parent / "config.json"
    try:
        return json.loads(f.read_text()) if HERE.parent.name == ".openbravo-kit" and f.is_file() else {}
    except (OSError, ValueError):
        return {}


def save_ant_home(path):
    f = HERE.parent / "config.json"
    if HERE.parent.name != ".openbravo-kit" or not f.is_file():
        return False
    cfg = json.loads(f.read_text())
    cfg.setdefault("runtimes", {})["ant_home"] = str(path)
    f.write_text(json.dumps(cfg, indent=2))
    return True


def cmd_check(a):
    cfg = load_cfg()
    if a.openbravo:
        ob = Path(a.openbravo).resolve()
        try:  # the kit may already be installed there (an update): use that instance's settings
            cfg = json.loads((ob / ".openbravo-kit/config.json").read_text())
        except (OSError, ValueError):
            cfg = {}
        cfg["openbravo_root"] = str(ob)
    wants = {**(cfg.get("requirements") or {}), **parse_requires(a.require)}
    ok, probs = report(cfg, wants)
    mins = build_minimums(cfg.get("openbravo_root"))
    if mins:
        print("build.xml minimums: " + ", ".join(f"{k} {v}" for k, v in mins.items()))
    for name in NAMES:
        rows = found(name, cfg)
        print(f"{name}: " + ("; ".join(f"{v} {p}" + (" (in use)" if u else "") for v, p, u in rows) or "none found"))
    if not wants:
        print("No versions asked for yet: install.py --require NAME=VERSION (or /ob-install) records them.")
    for x in ok:
        print("  ok  " + x)
    for x in probs:
        print("  fix " + x)
    return 1 if probs else 0


def cmd_install(a):
    name = canon(a.name)
    if name == "postgresql":
        print("\n".join(postgresql_lines(a.version)))
        return 0
    try:
        rel = resolve(name, a.version)
    except (LookupError, OSError, ValueError, KeyError) as e:
        print(f"Cannot find {name} {a.version}: {e}")
        return 2
    dest = RUNTIMES / rel["folder"]
    size = f"{rel['size'] / 1e6:.0f} MB" if rel["size"] else "size unknown"
    if dest.is_dir():
        print(f"{name} {rel['version']} is already in {dest}.")
    elif not a.apply:
        print(f"Would download {name} {rel['version']} ({size})\n  from {rel['url']}\n  into {dest}\n"
              f"  verified against its published {rel['algo']} checksum. Rerun with --apply to do it.")
        return 0
    else:
        print(f"Downloading {name} {rel['version']} ({size}) from {rel['url']} ...", flush=True)
        try:
            dest = download(rel)
        except (OSError, ValueError, tarfile.TarError) as e:
            print(f"Not installed: {e}")
            return 2
        print(f"Installed into {dest} (checksum verified).")
    if not a.apply:
        return 0
    if name == "ant":
        print("This instance's builds now use it." if save_ant_home(dest) else f"Pass --ant-home {dest} to install.py.")
    elif name == "java":
        print(f"Use it: python3 {HERE}/ob_scan.py --java-home {dest}   (before install: install.py --java-home {dest})")
    elif name == "tomcat":
        print(f"Use it: python3 {HERE}/ob_scan.py --catalina-home {dest}   (before install: install.py --catalina-home {dest})")
    elif name == "node":
        print("Rerun install.py --browser: it picks the newest node 20+ it finds, including this one.")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("check")
    p.add_argument("--require", action="append", default=[], metavar="NAME=VERSION")
    p.add_argument("--openbravo", help="instance root, when the kit is not installed in it yet")
    p = sub.add_parser("install")
    p.add_argument("name", help="java, ant, tomcat or node (postgresql prints the apt lines)")
    p.add_argument("version")
    p.add_argument("--apply", action="store_true")
    p = sub.add_parser("postgresql")
    p.add_argument("version")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "postgresql":
            print("\n".join(postgresql_lines(a.version)))
            return 0
        return cmd_check(a) if a.cmd == "check" else cmd_install(a)
    except ValueError as e:
        print(e)
        return 2


if __name__ == "__main__":
    sys.exit(main())
