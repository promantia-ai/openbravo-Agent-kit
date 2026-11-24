"""v2 instance model + indexes on a fake instance whose modules/ links into several repos."""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "template/kit/bin"
sys.path.insert(0, str(BIN))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ob_index  # noqa: E402
import ob_instance  # noqa: E402
import ob_scan  # noqa: E402
from test_pack import module  # noqa: E402

WS_IFACE = "package org.openbravo.service.web;\npublic interface WebService { void doGet(); }"
VENDOR_WS = ("package org.openbravo.retail.posterminal;\nimport org.openbravo.service.web.WebService;\n"
             "public class TerminalWS implements WebService { public void doGet() {} }")
CLEAN_WS = ("package com.acme.pos;\nimport org.openbravo.service.web.WebService;\n"
            "public class CleanWS implements WebService { public void doGet() {} }")
HACKY_WS = ("package com.acme.pos;\nimport org.openbravo.service.web.WebService;\n"
            "/** class Fake extends Nothing */\n"
            "public class HackyWS implements WebService { public void doGet() { System.out.println(\"x\"); } }")
VENDOR_JS = ("enyo.kind({\n  name: 'OB.UI.ModalAction',\n  kind: 'OB.UI.Modal',\n  components: [{kind: 'OB.UI.Button', name: 'inner'}]\n});\n"
             "enyo.kind({kind: 'OB.UI.ModalAction', name: 'OB.UI.ModalAbout'});\n"
             "OB.UTIL.HookManager.executeHooks('OBPOS_PreOrderSave', {});\n"
             "OB.OBPOSPointOfSale.UI.LeftToolbarImpl.prototype.menuEntries.push({kind: 'OB.UI.MenuX'});\n"
             "OB.UI.WindowView.registerPopup('OB.OBPOSPointOfSale.UI.PointOfSale', {kind: 'OB.UI.ModalAbout', name: 'about'});\n")
CUSTOM_JS = ("(function () {\nenyo.kind({name: 'ACME.UI.Popup', kind: 'OB.UI.ModalAction'});\n"
             "OB.UI.ModalAbout.extend({ show: function () { this.inherited(arguments); } });\n"
             "OB.OBPOSPointOfSale.UI.LeftToolbarImpl.prototype.menuEntries.push({kind: 'ACME.UI.Menu'});\n"
             "OB.UI.WindowView.registerPopup('OB.OBPOSPointOfSale.UI.PointOfSale', {kind: 'ACME.UI.Popup', name: 'acme'});\n"
             "OB.UTIL.HookManager.registerHook('OBPOS_PreOrderSave', function (a, c) { OB.UTIL.HookManager.callbackExecutor(a, c); });\n}());")


class Stdin(io.StringIO):
    """sys.stdin stand-in: a developer's terminal (tty=True) or an agent's shell."""
    def __init__(self, tty):
        super().__init__()
        self.tty = tty

    def isatty(self):
        return self.tty


def git_init(d):
    subprocess.run(["git", "init", "-q", str(d)], check=True)


class InstanceTest(unittest.TestCase):
    def setUp(self):
        t = Path(tempfile.mkdtemp())
        self.t = t
        ob = t / "inst/openbravo"
        (ob / "src-core").mkdir(parents=True)
        (ob / "build.xml").write_text("<project/>")
        (ob / "config").mkdir()
        (ob / "config/Openbravo.properties").write_text(
            f"context.name=myctx\ndeploy.mode=class\nsource.path={ob}\nbbdd.url=jdbc:postgresql://localhost:5432\n"
            "bbdd.sid=db\nbbdd.user=u\nbbdd.password=secret\n")
        git_init(ob)
        module(ob, "org.openbravo", "Core", "", files={"src/org/openbravo/service/web/WebService.java": WS_IFACE})
        # repo A: one repo holding two custom modules
        repo_a = t / "git/custom-a"
        module(repo_a / "com.acme.pos", "com.acme.pos", "Acme POS", "ACME", files={
            "src/com/acme/pos/CleanWS.java": CLEAN_WS, "src/com/acme/pos/HackyWS.java": HACKY_WS,
            "web/com.acme.pos/js/popup.js": CUSTOM_JS})
        module(repo_a / "com.acme.util", "com.acme.util", "Acme Util", "ACMEU")
        (repo_a / "patches").mkdir()
        (repo_a / "patches/pos.diff").write_text(
            "--- a/modules/org.openbravo.retail.posterminal/web/x.js\n+++ b/modules/org.openbravo.retail.posterminal/web/x.js\n"
            "--- a/src/org/openbravo/A.java\n+++ b/src/org/openbravo/A.java\n")
        git_init(repo_a)
        # repo B: a repo per module, holding a vendor module
        repo_b = t / "git/org.openbravo.retail.posterminal"
        module(repo_b, "org.openbravo.retail.posterminal", "Web POS", "OBPOS", files={
            "src/org/openbravo/retail/posterminal/TerminalWS.java": VENDOR_WS,
            "web/org.openbravo.retail.posterminal/js/ui.js": VENDOR_JS})
        git_init(repo_b)
        mods = ob / "modules"
        mods.mkdir()
        (mods / "com.acme.pos").symlink_to(os.path.relpath(repo_a / "com.acme.pos", mods))
        (mods / "com.acme.util").symlink_to(repo_a / "com.acme.util")
        (mods / "org.openbravo.retail.posterminal").symlink_to(repo_b)
        module(mods / "com.acme.local", "com.acme.local", "Local", "ACMEL")  # real folder, no repo
        module(mods / "org.other.vendor", "org.other.vendor", "Other", "OTH")  # real folder, vendor
        (mods / "broken.mod").symlink_to(t / "nowhere")
        self.ob, self.repo_a, self.repo_b = ob, repo_a, repo_b
        self.out = t / "out"

    def scan(self, *extra, tty=False, installer=True):
        """installer: run as install.py does (it may set the Openbravo root); tty: from the developer's terminal."""
        env = {ob_scan.INSTALLER_ENV: "1"} if installer else {}
        with redirect_stdout(io.StringIO()) as buf, mock.patch("sys.stdin", Stdin(tty)), \
                mock.patch.dict(os.environ, env):
            if not installer:
                os.environ.pop(ob_scan.INSTALLER_ENV, None)
            ob_scan.main(["--openbravo", str(self.ob), "--custom-prefix", "com.acme", "--out", str(self.out),
                          "--no-runtime", *extra])
        return buf.getvalue()

    def refused(self, *extra):
        """Run as an agent would (no terminal); expect a refusal that changes nothing. Returns the message."""
        files = lambda: {f.name: f.read_bytes() for f in self.out.glob("*") if f.is_file()}  # noqa: E731
        before = files()
        with redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as e:
            self.scan(*extra, installer=False)
        self.assertNotIn(e.exception.code, (0, None))
        self.assertEqual(files(), before)
        return str(e.exception.code) + err.getvalue()

    def role(self, repo):
        return json.loads((self.out / "config.json").read_text())["repos"][str(repo)]

    def guard_paths(self):
        return {g["path"] for g in json.loads((self.out / "guard.json").read_text())}

    def test_entries(self):
        e = {x["name"]: x for x in ob_instance.module_entries(self.ob)}
        self.assertEqual(e["com.acme.pos"]["repo"], str(self.repo_a))
        self.assertEqual(e["org.openbravo.retail.posterminal"]["repo"], str(self.repo_b))
        self.assertIsNone(e["com.acme.local"]["repo"])  # instance repo does not count
        self.assertTrue(e["broken.mod"]["broken"])

    def test_roles_unconfirmed_are_read_only(self):
        msg = self.scan()
        self.assertIn("unconfirmed role", msg)
        cfg = json.loads((self.out / "config.json").read_text())
        self.assertEqual(cfg["repos"][str(self.repo_a)]["suggested"], "custom")
        self.assertEqual(cfg["repos"][str(self.repo_b)]["suggested"], "vendor")
        self.assertIn(str(self.repo_a / "com.acme.pos"), self.guard_paths())
        self.assertEqual(cfg["instance"]["context_name"], "myctx")
        self.assertTrue(cfg["instance"]["source_path_ok"])
        self.assertNotIn("secret", json.dumps(cfg))

    def test_confirmed_roles(self):
        self.scan("--confirm-suggested")
        g = self.guard_paths()
        self.assertNotIn(str(self.repo_a / "com.acme.pos"), g)
        self.assertIn(str(self.repo_b), g)
        self.assertIn(str((self.ob / "modules/org.other.vendor").resolve()), g)
        self.assertNotIn(str((self.ob / "modules/com.acme.local").resolve()), g)
        # a later explicit role wins and survives rescans
        self.scan("--repo-role", f"{self.repo_b}=custom", tty=True)
        self.scan()
        self.assertNotIn(str(self.repo_b), self.guard_paths())
        mmap = (self.out / "module-map.md").read_text()
        self.assertIn("not in any git repo", mmap)
        self.assertIn("com.acme.local", mmap)
        self.assertIn("Broken links in modules/: broken.mod", mmap)

    def test_role_demotion_needs_tty(self):
        # vendor -> custom widens what the agent may edit: an agent's shell gets the command to show, nothing changes
        self.scan("--confirm-suggested")
        msg = self.refused("--repo-role", f"{self.repo_b}=custom")
        self.assertIn(f"--repo-role {self.repo_b}=custom", msg)
        self.assertIn("ob_scan.py", msg)
        self.assertEqual(self.role(self.repo_b)["role"], "vendor")
        self.scan("--repo-role", f"{self.repo_b}=custom", tty=True)
        self.assertEqual(self.role(self.repo_b)["role"], "custom")
        self.scan("--repo-role", f"{self.repo_b}=vendor")  # back to read-only: no terminal needed
        self.assertEqual(self.role(self.repo_b)["role"], "vendor")

    def test_confirm_custom_against_vendor_suggestion_needs_tty(self):
        self.scan()
        self.refused("--repo-role", f"{self.repo_b}=custom")
        self.assertFalse(self.role(self.repo_b)["confirmed"])
        self.refused("--repo-role", f"{self.t}=custom")  # a folder no module links into
        self.refused("--repo-role", f"{self.ob}=custom")  # the instance (core) itself

    def test_confirm_custom_as_suggested_ok(self):
        self.scan()
        self.scan("--repo-role", f"{self.repo_a}=custom", installer=False)
        self.assertEqual(self.role(self.repo_a), dict(self.role(self.repo_a), role="custom", confirmed=True))
        self.scan("--confirm-suggested", installer=False)  # accepts the suggestions, vendor stays vendor
        self.assertEqual(self.role(self.repo_b)["role"], "vendor")

    def test_changing_the_instance_root_needs_tty(self):
        self.refused()  # first scan, as an agent: it would set the Openbravo root
        self.assertFalse((self.out / "config.json").exists())
        self.scan()  # install.py
        self.scan(installer=False)  # same root as config.json: fine
        other = self.t / "other"
        (other / "src-core").mkdir(parents=True)
        (other / "build.xml").write_text("<project/>")
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as e, mock.patch("sys.stdin", Stdin(False)):
            ob_scan.main(["--openbravo", str(other), "--out", str(self.out), "--no-runtime"])
        self.assertIn(f"--openbravo {other}", str(e.exception.code))
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit), mock.patch("sys.stdin", Stdin(False)):
            ob_scan.main(["--custom", str(self.repo_a), "--out", str(self.out), "--no-runtime"])
        self.assertEqual(json.loads((self.out / "config.json").read_text())["openbravo_root"], str(self.ob))
        with redirect_stdout(io.StringIO()), mock.patch("sys.stdin", Stdin(True)):
            ob_scan.main(["--openbravo", str(other), "--out", str(self.out), "--no-runtime"])
        self.assertEqual(json.loads((self.out / "config.json").read_text())["openbravo_root"], str(other))
        import ob_hook  # an agent setting install.py's variable itself is not pre-approved: it gets asked
        self.assertTrue(ob_hook.is_preapproved(f"python3 .openbravo-kit/bin/ob_scan.py --openbravo {other}"))
        self.assertFalse(ob_hook.is_preapproved(
            f"{ob_scan.INSTALLER_ENV}=1 python3 .openbravo-kit/bin/ob_scan.py --openbravo {other}"))

    def test_role_change_refreshes_codex_roots(self):
        import ob_agents
        self.out = self.ob / ".openbravo-kit"
        self.scan("--confirm-suggested")
        cfg = json.loads((self.out / "config.json").read_text())
        ok, _ = ob_agents.install_agent("codex", self.ob, cfg)
        self.assertTrue(ok)
        toml = self.ob / ".codex/config.toml"
        self.assertIn(json.dumps(str(self.repo_a)), toml.read_text())
        self.assertNotIn(json.dumps(str(self.repo_b)), toml.read_text())
        self.scan("--repo-role", f"{self.repo_b}=custom", tty=True)
        self.assertIn(json.dumps(str(self.repo_b)), toml.read_text())
        toml.chmod(0o444)  # Codex's sandbox: .codex/ is read-only to the agent
        self.addCleanup(toml.chmod, 0o644)
        if os.access(toml, os.W_OK):
            self.skipTest("running as root: read-only files are writable")
        out = self.scan("--repo-role", f"{self.repo_b}=vendor")
        self.assertIn("rerun install.py from your terminal to update Codex's writable folders", out)
        self.assertEqual(self.role(self.repo_b)["role"], "vendor")

    def test_indexes(self):
        self.scan("--confirm-suggested")
        jx = (self.out / "java-index.md").read_text()
        row = next(l for l in jx.splitlines() if l.startswith("| `org.openbravo.service.web.WebService`"))
        self.assertIn("| interface | `org.openbravo` | 1 |", row)
        self.assertIn("TerminalWS.java", row)
        self.assertIn("| 2 |", row)
        self.assertIn("CleanWS.java", row)
        self.assertNotIn("HackyWS", row)
        self.assertNotIn("Nothing", jx)  # javadoc ignored
        ui = (self.out / "ui-index.md").read_text() + (self.out / "ui-kinds.md").read_text()
        self.assertRegex(ui, r"\| `OB.UI.ModalAction` \| `OB.UI.Modal` \| .*ui.js \| 1 \| .*ui.js \| 1 \| .*popup.js \|")
        self.assertIn("| `OB.UI.ModalAbout` | `OB.UI.ModalAction` | enyo.kind |", ui)
        self.assertNotIn("`inner`", ui)  # nested component is not a kind
        self.assertRegex(ui, r"\| `OB.UI.ModalAbout` \|  \|  \| 1 \| .*popup.js \|")  # in-place extend
        self.assertRegex(ui, r"\| `OB.OBPOSPointOfSale.UI.LeftToolbarImpl.menuEntries` \| 1 \|")
        self.assertRegex(ui, r"\| `OB.OBPOSPointOfSale.UI.PointOfSale` \| 1 \| .* \| 1 \|")
        self.assertIn("| `OBPOS_PreOrderSave` |", ui)
        mmap = (self.out / "module-map.md").read_text()
        self.assertIn("System.out / printStackTrace", mmap)
        self.assertIn("core (1 files), org.openbravo.retail.posterminal (1 files)", mmap)

    def test_undeclared_dependency(self):
        f = self.repo_a / "com.acme.pos/src/com/acme/pos/UsesUtil.java"
        f.write_text("package com.acme.pos;\nimport com.acme.util.Thing;\nimport org.openbravo.service.web.WebService;\n"
                     "public class UsesUtil {}")
        self.scan("--confirm-suggested")
        mmap = (self.out / "module-map.md").read_text()
        row = next(l for l in mmap.splitlines() if l.startswith("- `com.acme.pos`:"))
        self.assertIn("does not declare as dependencies: com.acme.util ", row)  # core import not flagged
        self.assertNotIn("- `com.acme.util`:", mmap)

    def test_check_disabled_when_common_in_core(self):
        core = {"status": "core", "files": [{"lang": "java", "hits": {"hardcoded-id"} if i < 10 else set()} for i in range(30)]}
        custom = {"status": "custom", "files": [{"lang": "java", "hits": {"hardcoded-id", "sysout-logging"}, "path": "x"}]}
        checks = ob_index.evaluate_checks([core, custom])
        self.assertFalse(checks["hardcoded-id"]["active"])
        self.assertTrue(checks["sysout-logging"]["active"])
        self.assertEqual(list(ob_index.module_debt(custom, checks)), ["sysout-logging"])

    def test_global_var_uses_brace_depth(self):
        f = ob_index.CHECKS["global-var"][2]
        cases = {"var x = 1;": True, "function a(){\nvar x = 1;\n}": False, "(function(){\nvar x=1;\n}());": False,
                 "enyo.kind({ handlers: { onX: 'y' } });\nvar g = 2;": True,
                 "x.f = function(){ var s='}'; var t=1; };": False}
        for src, want in cases.items():
            with self.subTest(src=src):
                self.assertEqual(f(src), want)

    def test_example_prefers_production_code(self):
        a, b = self.t / "TestHandler.java", self.t / "RealHandler.java"
        a.write_text("x")
        b.write_text("x" * 50)
        self.assertEqual(ob_index._pick([str(a), str(b)]), str(b))

    def test_java_facts(self):
        pkg, types, parents = ob_index.java_facts(
            "package a.b;\nimport x.y.Base;\n// class Old extends Gone {\n"
            "public abstract class K<T extends Map<String, List<X>>> extends Base<T> implements java.io.Serializable, Local {\n"
            "  static class In implements Runnable {}\n}")
        self.assertEqual(pkg, "a.b")
        self.assertIn(("a.b.K", "abstract"), types)
        self.assertIn(("a.b.In", "class"), types)
        self.assertIn("x.y.Base", parents)
        self.assertIn("java.io.Serializable", parents)
        self.assertIn("a.b.Local|Local", parents)
        self.assertNotIn("Gone", " ".join(parents))

    def test_runtime_detection(self):
        settings = ob_instance.instance_settings(self.ob)
        tb = self.t / "tomcat"
        (tb / "webapps/myctx").mkdir(parents=True)
        procs = [{"pid": 7, "catalina_base": str(tb), "catalina_home": str(tb), "wtp_deploy": None, "jpda": True}]
        r = ob_instance.runtime({}, settings, {"catalina_home": str(tb), "java_home": "/jdk"}, procs)
        self.assertEqual((r["owner"], r["running"], r["pid"]), ("standalone", True, 7))
        self.assertEqual(r["live_webapp"], str(tb / "webapps/myctx"))
        wtp = self.t / "ws/.metadata/tmp0/wtpwebapps"
        (wtp / "myctx").mkdir(parents=True)
        procs = [{"pid": 9, "catalina_base": str(self.t / "ws/.metadata/tmp0"), "catalina_home": str(tb),
                  "wtp_deploy": str(wtp), "jpda": False}]
        r = ob_instance.runtime({}, settings, {"catalina_home": str(tb)}, procs)
        self.assertEqual(r["owner"], "eclipse")
        self.assertEqual(r["live_webapp"], str(wtp / "myctx"))
        r = ob_instance.runtime({"tomcat": {"catalina_home": "/cfg"}}, settings, {}, [])
        self.assertEqual((r["catalina_home"], r["catalina_home_from"], r["running"]), ("/cfg", "config", False))
        r = ob_instance.runtime({"tomcat": {"catalina_home": "/cfg", "jpda_address": "8001"}}, settings, {}, [])
        self.assertEqual(r["jpda_address"], "8001")  # survives rescans and mode switches

    def test_server_mode_decides_owner_and_live_webapp(self):
        settings = ob_instance.instance_settings(self.ob)
        tb = self.t / "tomcat"
        wtp = self.t / "ws/.metadata/tmp0/wtpwebapps"
        (wtp / "myctx").mkdir(parents=True)
        kit = {"pid": 7, "catalina_base": str(tb), "catalina_home": str(tb), "wtp_deploy": None, "jpda": True}
        ecl = {"pid": 9, "catalina_base": str(wtp.parent), "catalina_home": str(tb), "wtp_deploy": str(wtp), "jpda": False}
        cfg = {"server_mode": "standalone", "tomcat": {"catalina_home": str(tb)}}
        r = ob_instance.runtime(cfg, settings, {}, [kit, ecl])
        self.assertEqual((r["owner"], r["pid"], r["live_webapp"]), ("standalone", 7, str(tb / "webapps/myctx")))
        self.assertTrue(r["eclipse_server_running"] and r["kit_tomcat_running"])
        r = ob_instance.runtime(dict(cfg, server_mode="eclipse"), settings, {}, [kit, ecl])
        self.assertEqual((r["owner"], r["pid"], r["live_webapp"]), ("eclipse", 9, str(wtp / "myctx")))
        # Eclipse's server stopped: still eclipse mode, its copy remembered, never falls back to Claude's Tomcat
        r = ob_instance.runtime(dict(cfg, server_mode="eclipse", tomcat=dict(r)), settings, {}, [kit])
        self.assertEqual((r["owner"], r["running"], r["live_webapp"]), ("eclipse", False, str(wtp / "myctx")))
        r = ob_instance.runtime({"tomcat": {"catalina_home": str(tb)}}, settings, {}, [ecl])  # no mode: inferred
        self.assertEqual((r["server_mode"], r["server_mode_set"]), ("eclipse", False))

    def test_ask_server_mode(self):
        import io
        out = io.StringIO()
        self.assertEqual(ob_instance.ask_server_mode("standalone", io.StringIO("\n"), out), "standalone")
        self.assertIn("1. standalone (default)", out.getvalue())
        self.assertEqual(ob_instance.ask_server_mode("standalone", io.StringIO("x\n2\n"), io.StringIO()), "eclipse")
        self.assertEqual(ob_instance.ask_server_mode("eclipse", io.StringIO("standalone\n"), io.StringIO()), "standalone")

    def test_switching_tomcat_home_moves_a_plain_base_along(self):
        settings = ob_instance.instance_settings(self.ob)
        old = {"tomcat": {"catalina_home": "/opt/tc8", "catalina_base": "/opt/tc8"}}
        r = ob_instance.runtime(old, settings, {"catalina_home": "/srv/tc9"}, [])
        self.assertEqual((r["catalina_home"], r["catalina_base"]), ("/srv/tc9", "/srv/tc9"))
        split = {"tomcat": {"catalina_home": "/opt/tc8", "catalina_base": "/srv/base"}}  # a separate base is kept
        r = ob_instance.runtime(split, settings, {"catalina_home": "/srv/tc9"}, [])
        self.assertEqual(r["catalina_base"], "/srv/base")


if __name__ == "__main__":
    unittest.main()
