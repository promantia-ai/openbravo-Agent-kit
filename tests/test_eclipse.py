"""Eclipse helper: .classpath / component generation from Openbravo's templates, safety rails, wtpwebapps verify."""
import io
import sys
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_instance  # noqa: E402

sys.path.insert(0, str(test_instance.BIN))
import ob_deploy  # noqa: E402
import ob_eclipse  # noqa: E402

TEMPLATE = """<?xml version="1.0" encoding="UTF-8"?>
<classpath>
\t<classpathentry exported="true" kind="con" path="org.eclipse.jst.server.core.container/org.eclipse.jst.server.tomcat.runtimeTarget/Apache Tomcat v7.0"/>
\t<classpathentry kind="src" path="src"/>
\t<classpathentry kind="con" path="org.eclipse.jdt.launching.JRE_CONTAINER"/>
\t<classpathentry kind="output" path="build/classes"/>
</classpath>
"""
OLD = """<?xml version="1.0" encoding="UTF-8"?>
<classpath>
\t<classpathentry kind="src" path="src"/>
\t<classpathentry kind="lib" path="lib/build/servlet-api.jar"/>
\t<classpathentry kind="src" path="modules/com.acme.pos/web"/>
\t<classpathentry kind="src" path="modules/gone.module/src"/>
\t<classpathentry kind="con" path="org.eclipse.jdt.launching.JRE_CONTAINER"><attributes><attribute name="x" value="1"/></attributes></classpathentry>
\t<classpathentry kind="output" path="build/classes"/>
</classpath>
"""
COMPONENT = """<?xml version="1.0" encoding="UTF-8"?>
<project-modules id="moduleCoreId" project-version="1.5.0">
<wb-module deploy-name="openbravo">
<wb-resource deploy-path="/" source-path="/WebContent"/>
<dependent-module deploy-path="/WEB-INF/lib" handle="module:/resource/OpenbravoCore/OpenbravoCore">
<dependency-type>uses</dependency-type>
</dependent-module>
<property name="context-root" value="openbravo"/>
</wb-module>
</project-modules>
"""


def quiet(fn, *args):
    with redirect_stdout(io.StringIO()) as buf:
        rc = fn(*args)
    return rc, buf.getvalue()


class EclipseTest(unittest.TestCase):
    setUp_instance = test_instance.InstanceTest.setUp
    scan = test_instance.InstanceTest.scan

    def setUp(self):
        self.setUp_instance()
        self.scan("--confirm-suggested")
        ob_deploy.HERE = self.out
        self.cfg = ob_deploy.load_cfg()
        (self.ob / ".classpath.template").write_text(TEMPLATE)
        (self.ob / ".classpath").write_text(OLD)
        (self.ob / ".settings").mkdir()
        (self.ob / ".settings/org.eclipse.wst.common.component.template").write_text(COMPONENT)
        (self.ob / "modules/com.acme.local/src").mkdir()
        (self.ob / "lib/build").mkdir(parents=True, exist_ok=True)
        (self.ob / "lib/build/servlet-api.jar").write_text("")
        ob_eclipse.eclipse_running = lambda: False

    def test_classpath(self):
        cp, rep = ob_eclipse.build_classpath(str(self.ob))
        self.assertIn('path="modules/com.acme.pos/src"', cp)  # symlinked module
        self.assertIn('path="modules/com.acme.local/src"', cp)  # real folder
        self.assertNotIn("/web", cp)
        self.assertNotIn("gone.module", cp)
        self.assertIn("servlet-api.jar", cp)  # your extra entry kept
        self.assertIn('<attribute name="x" value="1"', cp)  # your JRE container attributes kept
        self.assertTrue(cp.rstrip().endswith('<classpathentry kind="output" path="build/classes" />\n</classpath>'.rstrip()))
        self.assertIn("Apache Tomcat v7.0", cp)
        self.assertEqual(rep["dropped_web"], ["modules/com.acme.pos/web"])
        cp, _ = ob_eclipse.build_classpath(str(self.ob), "Apache Tomcat v8.5")
        self.assertIn("runtimeTarget/Apache Tomcat v8.5", cp)

    def test_component(self):
        comp = ob_eclipse.build_component(str(self.ob), "myctx")
        self.assertIn('<property name="context-root" value="myctx"/>', comp)
        self.assertIn('source-path="/modules/com.acme.pos/src"', comp)
        self.assertLess(comp.index("modules/com.acme.pos/src"), comp.index("<dependent-module"))
        self.assertNotIn("/web\"", comp)

    def test_generate_dry_run_apply_and_backup(self):
        quiet(ob_eclipse.cmd_generate, self.cfg, Namespace(runtime_name=None, apply=False, force=False))
        self.assertEqual((self.ob / ".classpath").read_text(), OLD)
        quiet(ob_eclipse.cmd_generate, self.cfg, Namespace(runtime_name=None, apply=True, force=False))
        self.assertIn("modules/com.acme.pos/src", (self.ob / ".classpath").read_text())
        backups = list((self.out / "run").glob("eclipse-backup-*/.classpath"))
        self.assertEqual(backups[0].read_text(), OLD)

    def test_support_projects(self):
        def proj(rel, name, cp):
            (self.ob / rel).mkdir(exist_ok=True)
            (self.ob / rel / ".project").write_text(f"<projectDescription><name>{name}</name></projectDescription>")
            (self.ob / rel / ".classpath").write_text(f"<classpath>{cp}</classpath>")
        proj("src-core", "OpenbravoCore", "")
        proj("src-wad", "OpenbravoWAD", '<classpathentry kind="src" path="/OpenbravoCore"/>')
        proj("src-test", "OpenbravoTest", '<classpathentry kind="src" path="/openbravo"/>')
        (self.ob / ".classpath.template").write_text(TEMPLATE.replace(
            '<classpathentry kind="src" path="src"/>', '<classpathentry kind="src" path="/OpenbravoWAD"/>'))
        rc, out = quiet(ob_eclipse.cmd_check, self.cfg, Namespace())
        self.assertIn("project src-wad: OpenbravoWAD (uses OpenbravoCore)", out)
        self.assertIn("src-trl/.project missing", out)
        self.assertIn("lacks the project reference(s) OpenbravoWAD", out)
        self.assertNotIn("OpenbravoTest", out)  # ignored
        quiet(ob_eclipse.cmd_generate, self.cfg, Namespace(runtime_name=None, apply=True, force=False))
        self.assertIn('path="/OpenbravoWAD"', (self.ob / ".classpath").read_text())
        self.assertNotIn("OpenbravoTest", (self.ob / ".classpath").read_text())

    def test_compliance_follows_project_not_jdk(self):
        orig = ob_eclipse.jdk_level
        self.addCleanup(setattr, ob_eclipse, "jdk_level", orig)
        ob_eclipse.jdk_level = lambda cfg: "11"
        prefs = self.ob / ".settings/org.eclipse.jdt.core.prefs"
        prefs.write_text("org.eclipse.jdt.core.compiler.compliance=1.8\n")  # lower than the JDK: shipped on purpose
        _, out = quiet(ob_eclipse.cmd_check, self.cfg, Namespace())
        self.assertNotIn("above the instance JDK", out)
        self.assertIn("Eclipse compliance 1.8", out)
        prefs.write_text("org.eclipse.jdt.core.compiler.compliance=17\n")
        _, out = quiet(ob_eclipse.cmd_check, self.cfg, Namespace())
        self.assertIn("compliance 17 is above the instance JDK 11", out)
        prefs.write_text("org.eclipse.jdt.core.compiler.compliance=1.7\n")  # old project on a newer JDK
        _, out = quiet(ob_eclipse.cmd_steps, self.cfg, Namespace())
        self.assertIn("4.32", out)
        self.assertIn("compliance at 1.7", out)

    def test_vm_args_from_team_tomcat_settings(self):
        orig = ob_eclipse.jdk_level
        self.addCleanup(setattr, ob_eclipse, "jdk_level", orig)
        ob_eclipse.jdk_level = lambda cfg: "11"
        tc = self.t / "tc"
        (tc / "bin").mkdir(parents=True)
        (tc / "bin/setenv.sh").write_text('export CATALINA_OPTS="$CATALINA_OPTS -Dfile.encoding=UTF-8 -Xmx2048M"\n')
        self.cfg["tomcat"] = {"catalina_home": str(tc)}
        env = {"CATALINA_OPTS": "-Djava.awt.headless=true -Xms384M -Xmx2048M -XX:MaxPermSize=256M "
                                "-agentlib:jdwp=transport=dt_socket,address=8000,server=y,suspend=n",
               "JAVA_OPTS": "-Djava.awt.headless=true -Xms384M"}
        args, dropped = ob_eclipse.vm_args(self.cfg, env)
        self.assertEqual(args, ["-Djava.awt.headless=true", "-Xms384M", "-Xmx2048M", "-Dfile.encoding=UTF-8"])
        self.assertEqual(dropped, ["-XX:MaxPermSize=256M",
                                   "-agentlib:jdwp=transport=dt_socket,address=8000,server=y,suspend=n"])
        ob_eclipse.jdk_level = lambda cfg: "1.7"  # PermGen still exists on 7
        self.assertIn("-XX:MaxPermSize=256M", ob_eclipse.vm_args(self.cfg, env)[0])
        self.assertEqual(ob_eclipse.vm_args({"tomcat": {}}, {}), ([], []))

    def test_steps_import_refresh_and_vm_args(self):
        orig = ob_eclipse.vm_args
        self.addCleanup(setattr, ob_eclipse, "vm_args", orig)
        ob_eclipse.vm_args = lambda cfg: (["-Xmx2048M"], ["-XX:MaxPermSize=256M"])
        _, out = quiet(ob_eclipse.cmd_steps, self.cfg, Namespace())
        self.assertIn("VM arguments: append the team's Tomcat options", out)
        self.assertIn("-Xmx2048M", out)
        self.assertIn("Left out on purpose: -XX:MaxPermSize=256M", out)
        self.assertIn("leave src-test and anything under\n    modules/ unticked", out)
        self.assertIn("F5 on the openbravo project", out)
        ob_eclipse.vm_args = lambda cfg: ([], [])
        _, out = quiet(ob_eclipse.cmd_steps, self.cfg, Namespace())
        self.assertIn("add the heap size the team uses", out)
        self.assertIn("localhost, port 8000", out)
        _, out = quiet(ob_eclipse.cmd_steps, dict(self.cfg, tomcat=dict(self.cfg.get("tomcat") or {}, jpda_address="8001")), Namespace())
        self.assertIn("localhost, port 8001", out)  # the configured debug port, not a fixed 8000

    def test_drops_hand_added_entries_eclipse_can_only_show_as_errors(self):
        (self.ob / "modules/com.acme.pos/src/com/acme/pos").mkdir(parents=True, exist_ok=True)
        (self.ob / ".classpath").write_text(OLD.replace("<classpath>", """<classpath>
\t<classpathentry kind="lib" path="modules/com.acme.pos/lib/runtime/gone.jar"/>
\t<classpathentry kind="src" path="modules/com.acme.pos/src/com/acme/pos"/>
\t<classpathentry kind="src" path="/OpenbravoWAD"/>
\t<classpathentry kind="con" path="org.eclipse.jdt.launching.JRE_CONTAINER/org.eclipse.jdt.internal.debug.ui.launcher.StandardVMType/JavaSE-10"/>"""))
        cp, rep = ob_eclipse.build_classpath(str(self.ob))
        self.assertEqual(rep["dropped_extra"], ["modules/com.acme.pos/lib/runtime/gone.jar",
                                                "modules/com.acme.pos/src/com/acme/pos",
                                                "org.eclipse.jdt.launching.JRE_CONTAINER/org.eclipse.jdt.internal.debug"
                                                ".ui.launcher.StandardVMType/JavaSE-10"])
        self.assertEqual(cp.count("JRE_CONTAINER"), 1)  # only the template's default-JRE container
        self.assertNotIn("gone.jar", cp)
        self.assertIn('path="/OpenbravoWAD"', cp)  # workspace project refs are kept
        self.assertIn("servlet-api.jar", cp)  # existing hand-added jar kept
        _, out = quiet(ob_eclipse.cmd_check, self.cfg, Namespace())
        self.assertIn("3 hand-added entr(y/ies) Eclipse can only show as errors", out)

    def test_compliance_changed_locally_is_reported(self):
        import subprocess
        orig = ob_eclipse.jdk_level
        self.addCleanup(setattr, ob_eclipse, "jdk_level", orig)
        ob_eclipse.jdk_level = lambda cfg: "11"
        prefs = self.ob / ".settings/org.eclipse.jdt.core.prefs"
        prefs.write_text("org.eclipse.jdt.core.compiler.compliance=1.8\n")
        git = ["git", "-C", str(self.ob), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(["git", "init", "-q", str(self.ob)], check=True)
        subprocess.run(git + ["add", ".settings/org.eclipse.jdt.core.prefs"], check=True)
        subprocess.run(git + ["commit", "-qm", "prefs"], check=True)
        prefs.write_text("org.eclipse.jdt.core.compiler.compliance=10\n")  # what Eclipse writes after a UI change
        _, out = quiet(ob_eclipse.cmd_check, self.cfg, Namespace())
        self.assertIn("Eclipse compliance 10 differs from the 1.8 committed", out)
        self.assertIn("git checkout -- .settings/org.eclipse.jdt.core.prefs", out)
        _, out = quiet(ob_eclipse.cmd_steps, self.cfg, Namespace())
        self.assertIn("compliance at 1.8", out)

    def test_code_using_var_needs_compliance_10(self):
        import subprocess
        orig = ob_eclipse.jdk_level
        self.addCleanup(setattr, ob_eclipse, "jdk_level", orig)
        ob_eclipse.jdk_level = lambda cfg: "11"
        src = self.ob / "modules/com.acme.local/src/com/acme"
        src.mkdir(parents=True)
        (src / "A.java").write_text("package com.acme;\nclass A { void f() {\n    var x = new Object();\n} }\n")
        prefs = self.ob / ".settings/org.eclipse.jdt.core.prefs"
        prefs.write_text("org.eclipse.jdt.core.compiler.compliance=1.8\n")
        git = ["git", "-C", str(self.ob), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(["git", "init", "-q", str(self.ob)], check=True)
        subprocess.run(git + ["add", ".settings/org.eclipse.jdt.core.prefs"], check=True)
        subprocess.run(git + ["commit", "-qm", "prefs"], check=True)
        _, out = quiet(ob_eclipse.cmd_check, self.cfg, Namespace())
        self.assertIn("compliance 1.8 is too low for this code", out)
        self.assertNotIn("git checkout --", out)
        _, out = quiet(ob_eclipse.cmd_steps, self.cfg, Namespace())
        self.assertIn("compliance at 10", out)
        prefs.write_text("org.eclipse.jdt.core.compiler.compliance=10\n")  # raised locally: right for this code
        _, out = quiet(ob_eclipse.cmd_check, self.cfg, Namespace())
        self.assertNotIn("differs from the 1.8 committed", out)
        self.assertIn("the committed 1.8 is too low for this code", out)

    def test_refuses_while_eclipse_runs(self):
        ob_eclipse.eclipse_running = lambda: True
        rc, out = quiet(ob_eclipse.cmd_generate, self.cfg, Namespace(runtime_name=None, apply=True, force=False))
        self.assertEqual(rc, 3)
        self.assertEqual((self.ob / ".classpath").read_text(), OLD)

    def test_verify_copies_only_when_missing(self):
        ws = self.t / "ws"
        tmp0 = ws / ".metadata/.plugins/org.eclipse.wst.server.core/tmp0"
        (tmp0 / "wtpwebapps").mkdir(parents=True)
        (tmp0.parent / "tmp-data.xml").write_text("<x/>")  # Eclipse's own file next to tmp0: not a server
        built = self.t / "tomcat/webapps/myctx"
        (built / "web").mkdir(parents=True)
        (built / "index.jsp").write_text("x")
        self.cfg["tomcat"] = {"catalina_base": str(self.t / "tomcat")}
        rc, out = quiet(ob_eclipse.cmd_verify, self.cfg, Namespace(workspace=str(ws), apply=False))
        self.assertEqual(rc, 1)
        self.assertFalse((tmp0 / "wtpwebapps/myctx").exists())
        quiet(ob_eclipse.cmd_verify, self.cfg, Namespace(workspace=str(ws), apply=True))
        self.assertTrue((tmp0 / "wtpwebapps/myctx/index.jsp").is_file())
        (built / "index.jsp").write_text("new")
        quiet(ob_eclipse.cmd_verify, self.cfg, Namespace(workspace=str(ws), apply=True))
        self.assertEqual((tmp0 / "wtpwebapps/myctx/index.jsp").read_text(), "x")  # never overwritten
        rc, out = quiet(ob_eclipse.cmd_verify, self.cfg, Namespace(workspace=str(ws), apply=False))
        self.assertEqual(rc, 0)
        self.assertNotIn("tmp-data.xml", out)



class VersionAdviceTest(unittest.TestCase):
    def test_java7_needs_old_eclipse(self):
        self.assertIn("4.32", ob_eclipse.eclipse_version_advice("1.7"))
        self.assertNotIn("4.32", ob_eclipse.eclipse_version_advice("1.8"))
        self.assertNotIn("4.32", ob_eclipse.eclipse_version_advice("11"))
        self.assertNotIn("4.32", ob_eclipse.eclipse_version_advice(None))

    def test_level_num(self):
        self.assertEqual([ob_eclipse.level_num(x) for x in ("1.7", "1.8", "11", "17", None, "x")],
                         [7, 8, 11, 17, None, None])


if __name__ == "__main__":
    unittest.main()
