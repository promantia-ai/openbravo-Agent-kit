"""Render loop: change classifier, deploy plan, web sync mapping, ant wrapper, Tomcat helpers."""
import io
import json
import os
import sys
import time
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_instance  # noqa: E402

sys.path.insert(0, str(test_instance.BIN))
import ob_deploy  # noqa: E402
import ob_sync  # noqa: E402


class DeployTest(unittest.TestCase):
    setUp = test_instance.InstanceTest.setUp
    scan = test_instance.InstanceTest.scan

    def ready(self, in_dev=("com.acme.pos",), owner_running=False):
        self.scan("--confirm-suggested")
        ob_deploy.HERE = self.out
        cfg = ob_deploy.load_cfg()
        self.live = self.t / "tomcat/webapps/myctx"
        (self.live / "web").mkdir(parents=True)
        (self.ob / "WebContent/web").mkdir(parents=True)
        cfg["tomcat"] = {"catalina_home": str(self.t / "tomcat"), "catalina_base": str(self.t / "tomcat"),
                         "java_home": "/opt/jdk-test"}
        cfg["in_development"] = list(in_dev)
        ob_deploy.save_cfg(cfg)
        return cfg

    def test_classify(self):
        cases = {"web/com.acme.pos/js/a.js": "web", "web/com.acme.pos/skins/x.css": "skin",
                 "src/com/acme/A.java": "build", "src-db/database/model/tables/X.xml": "db",
                 "src-db/database/sourcedata/AD_FIELD.xml": "db", "src-db/database/configScript.xml": "db",
                 "src-util/modulescript/S.java": "build", "README.md": "other", "web/a.js": "other"}
        for rel, want in cases.items():
            with self.subTest(rel=rel):
                self.assertEqual(ob_deploy.classify(rel), want)

    def plan_text(self, kinds, mods=("com.acme.pos",), dev=("com.acme.pos",), owner="standalone", mode="class"):
        cfg = {"in_development": list(dev), "instance": {"deploy_mode": mode}}
        changes = [{"kind": k, "module": m} for k in kinds for m in mods]
        return "\n".join(ob_deploy.plan(cfg, changes, {"owner": owner}))

    def test_plan(self):
        p = self.plan_text(["web"])
        self.assertIn("sync-web", p)
        self.assertIn("Reload the browser", p)
        self.assertNotIn("restart", p)
        p = self.plan_text(["web"], dev=())
        self.assertIn("tomcat restart", p)
        self.assertIn("not In Development", p)
        p = self.plan_text(["build", "web"])
        self.assertIn("ant smartbuild`", p)
        self.assertIn("tomcat restart", p)
        p = self.plan_text(["db", "build"])
        self.assertIn("ant smartbuild -Dlocal=no", p)
        p = self.plan_text(["build"], owner="eclipse")
        self.assertNotIn("tomcat restart", p)
        self.assertIn("Eclipse", p)
        p = self.plan_text(["web"], mode="war")
        self.assertIn("ant smartbuild", p)
        self.assertIn("Nothing to deploy", self.plan_text(["other"]))

    def test_sync_hook(self):
        cfg = self.ready()
        js = self.repo_a / "com.acme.pos/web/com.acme.pos/js/popup.js"
        js.write_text("// changed")
        msg = ob_sync.handle(str(self.ob / "modules/com.acme.pos/web/com.acme.pos/js/popup.js"), cfg)  # via the symlink
        self.assertIn("reload the browser", msg)
        self.assertEqual((self.ob / "WebContent/web/com.acme.pos/js/popup.js").read_text(), "// changed")
        self.assertEqual((self.live / "web/com.acme.pos/js/popup.js").read_text(), "// changed")
        # not In Development -> restart
        cfg["in_development"] = []
        self.assertIn("Tomcat restart needed", ob_sync.handle(str(js), cfg))
        # skins are not copied by ant's build.web.folder.base either
        skin = self.repo_a / "com.acme.pos/web/com.acme.pos/skins/a.css"
        skin.parent.mkdir(parents=True)
        skin.write_text("x")
        self.assertIn("skin change", ob_sync.handle(str(skin), cfg))
        self.assertFalse((self.ob / "WebContent/web/com.acme.pos/skins").exists())
        # Java -> hint only; vendor module -> nothing
        self.assertIn("/ob-deploy", ob_sync.handle(str(self.repo_a / "com.acme.pos/src/com/acme/pos/CleanWS.java"), cfg))
        self.assertIsNone(ob_sync.handle(str(self.repo_b / "web/org.openbravo.retail.posterminal/js/ui.js"), cfg))

    def test_changed_since_mark_and_sync_web(self):
        cfg = self.ready()
        with redirect_stdout(io.StringIO()):
            ob_deploy.cmd_mark(cfg, None)
        cfg = ob_deploy.load_cfg()
        time.sleep(0.05)
        f = self.repo_a / "com.acme.pos/web/com.acme.pos/js/popup.js"
        f.write_text("// new")
        os.utime(f, (time.time() + 2, time.time() + 2))
        ch = ob_deploy.changed_files(cfg, cfg["last_deploy"])
        self.assertEqual([(c["module"], c["kind"]) for c in ch], [("com.acme.pos", "web")])
        with redirect_stdout(io.StringIO()) as buf:
            ob_deploy.cmd_sync_web(cfg, None)
        self.assertIn("Copied 1 web file", buf.getvalue())
        self.assertTrue((self.live / "web/com.acme.pos/js/popup.js").is_file())

    def test_ant_wrapper_uses_instance_env_and_marks(self):
        cfg = self.ready()
        fake = self.t / "bin"
        fake.mkdir()
        (fake / "ant").write_text('#!/bin/sh\necho "JAVA_HOME=$JAVA_HOME CATALINA_BASE=$CATALINA_BASE args=$*"\n'
                                  'echo "    [javac] Foo.java:1: error: boom"\necho "BUILD SUCCESSFUL"\n')
        (fake / "ant").chmod(0o755)
        old = os.environ["PATH"]
        os.environ["PATH"] = f"{fake}{os.pathsep}{old}"
        os.environ["CATALINA_BASE"] = "/some/other/tomcat"
        try:
            with redirect_stdout(io.StringIO()) as buf:
                rc = ob_deploy.cmd_ant(cfg, Namespace(args=["smartbuild"]))
        finally:
            os.environ["PATH"] = old
            del os.environ["CATALINA_BASE"]
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        self.assertIn("BUILD SUCCESSFUL", out)
        self.assertIn("error: boom", out)
        log = sorted((self.out / "run").glob("ant-*.log"))[-1].read_text()
        self.assertIn(f"JAVA_HOME=/opt/jdk-test CATALINA_BASE={self.t / 'tomcat'}", log)
        self.assertIn("last_deploy", ob_deploy.load_cfg())

    def test_http_port(self):
        conf = self.t / "tc/conf"
        conf.mkdir(parents=True)
        (conf / "server.xml").write_text(
            '<Server><!-- <Connector port="9999" protocol="HTTP/1.1"/> -->\n'
            '<Connector port="8009" protocol="AJP/1.3"/>\n<Connector port="8181" protocol="HTTP/1.1" connectionTimeout="2"/></Server>')
        self.assertEqual(ob_deploy.http_port(self.t / "tc"), 8181)
        self.assertEqual(ob_deploy.http_port(self.t / "missing"), 8080)

    def test_tomcat_refuses_eclipse(self):
        cfg = self.ready()
        ob_deploy.live_runtime = lambda c: {"owner": "eclipse", "running": True, "pid": 1}
        try:
            with redirect_stdout(io.StringIO()) as buf:
                rc = ob_deploy.cmd_tomcat(cfg, Namespace(action="restart", timeout=1, tail=5))
        finally:
            ob_deploy.live_runtime = ORIG_LIVE
        self.assertEqual(rc, 3)
        self.assertIn("Eclipse", buf.getvalue())

    def test_catalina_runs_without_execute_bit(self):
        cfg = self.ready()
        ob_deploy.live_runtime = lambda c: None
        sh = self.t / "tomcat/bin/catalina.sh"
        sh.parent.mkdir(parents=True)
        sh.write_text('echo "args=$*"\n')
        sh.chmod(0o644)  # as unzipped from some archives
        try:
            r = ob_deploy.catalina(cfg, "version")
        finally:
            ob_deploy.live_runtime = ORIG_LIVE
        self.assertEqual(r.stdout.strip(), "args=version")

    def test_mode_switch(self):
        cfg = self.ready()
        rt = {"owner": "standalone", "kit_tomcat_running": False, "eclipse_server_running": True}
        ob_deploy.live_runtime = lambda c: dict(rt, owner=c.get("server_mode") or "standalone")
        self.addCleanup(setattr, ob_deploy, "live_runtime", ORIG_LIVE)
        cfg["server_mode"] = "eclipse"
        with redirect_stdout(io.StringIO()) as buf:  # Eclipse's server still up: refuse, nothing saved
            rc = ob_deploy.cmd_mode(cfg, Namespace(mode="standalone"))
        self.assertEqual(rc, 3)
        self.assertIn("stop it in Eclipse", buf.getvalue())
        self.assertNotEqual(ob_deploy.load_cfg().get("server_mode"), "standalone")
        rt["eclipse_server_running"] = False
        with redirect_stdout(io.StringIO()) as buf:
            rc = ob_deploy.cmd_mode(cfg, Namespace(mode="standalone"))
        self.assertEqual(rc, 0)
        self.assertEqual(ob_deploy.load_cfg()["server_mode"], "standalone")
        self.assertIn("Remote Java Application", buf.getvalue())
        with redirect_stdout(io.StringIO()) as buf:  # no mode given, no terminal: show, don't switch
            rc = ob_deploy.cmd_mode(ob_deploy.load_cfg(), Namespace(mode=None))
        self.assertIn("ask the user", buf.getvalue())
        self.assertEqual(ob_deploy.load_cfg()["server_mode"], "standalone")

    def test_tomcat_start_refused_in_eclipse_mode_even_when_stopped(self):
        cfg = self.ready()
        ob_deploy.live_runtime = lambda c: {"owner": "eclipse", "running": False, "kit_tomcat_running": False}
        self.addCleanup(setattr, ob_deploy, "live_runtime", ORIG_LIVE)
        with redirect_stdout(io.StringIO()) as buf:
            rc = ob_deploy.cmd_tomcat(cfg, Namespace(action="start", timeout=1, tail=5))
        self.assertEqual(rc, 3)
        self.assertIn("mode standalone", buf.getvalue())


ORIG_LIVE = ob_deploy.live_runtime

if __name__ == "__main__":
    unittest.main()
