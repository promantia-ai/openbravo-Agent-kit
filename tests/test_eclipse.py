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

    def test_refuses_while_eclipse_runs(self):
        ob_eclipse.eclipse_running = lambda: True
        rc, out = quiet(ob_eclipse.cmd_generate, self.cfg, Namespace(runtime_name=None, apply=True, force=False))
        self.assertEqual(rc, 3)
        self.assertEqual((self.ob / ".classpath").read_text(), OLD)

    def test_verify_copies_only_when_missing(self):
        ws = self.t / "ws"
        tmp0 = ws / ".metadata/.plugins/org.eclipse.wst.server.core/tmp0"
        (tmp0 / "wtpwebapps").mkdir(parents=True)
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



class VersionAdviceTest(unittest.TestCase):
    def test_java7_needs_old_eclipse(self):
        self.assertIn("4.32", ob_eclipse.eclipse_version_advice("1.7"))
        self.assertNotIn("4.32", ob_eclipse.eclipse_version_advice("1.8"))
        self.assertNotIn("4.32", ob_eclipse.eclipse_version_advice("11"))
        self.assertNotIn("4.32", ob_eclipse.eclipse_version_advice(None))


if __name__ == "__main__":
    unittest.main()
