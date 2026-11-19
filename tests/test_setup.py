"""Instance setup: link planning/applying, export round trip, properties edits, JDK diagnosis, printed commands."""
import io
import os
import subprocess
import sys
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_instance  # noqa: E402
from test_pack import module  # noqa: E402

sys.path.insert(0, str(test_instance.BIN))
import ob_deploy  # noqa: E402
import ob_setup  # noqa: E402


def quiet(fn, *args):
    with redirect_stdout(io.StringIO()) as buf:
        rc = fn(*args)
    return rc, buf.getvalue()


class SetupTest(unittest.TestCase):
    setUp_instance = test_instance.InstanceTest.setUp
    scan = test_instance.InstanceTest.scan

    def setUp(self):
        self.setUp_instance()
        self.scan("--confirm-suggested")
        ob_deploy.HERE = self.out
        self.cfg = ob_deploy.load_cfg()
        git = self.t / "git"
        module(git / "new.mod", "com.acme.new", "New", "NEW")
        module(git / "copy-of-pos", "com.acme.pos", "Acme POS", "ACME")
        module(git / "dup1", "com.acme.dup", "Dup", "DUP")
        module(git / "dup2", "com.acme.dup", "Dup", "DUP")
        module(git / "vendor-copy", "org.other.vendor", "Other", "OTH")
        module(git / "vendor-copy2", "org.other.vendor", "Other", "OTH")  # duplicate AND a real folder in modules/
        module(git / "multi/x_rr18q3", "com.acme.renamed", "Renamed", "REN")  # folder name != javapackage, one level down
        self.git = git

    def plan(self):
        return {pkg: (act, detail) for act, pkg, detail in ob_setup.link_plan(self.ob, [self.git])}

    def test_link_plan(self):
        p = self.plan()
        self.assertEqual(p["com.acme.new"][0], "create")
        self.assertEqual(p["com.acme.renamed"][0], "create")
        self.assertEqual(p["com.acme.pos"][0], "ok")
        self.assertIn("other copies", p["com.acme.pos"][1])
        self.assertEqual(p["com.acme.dup"][0], "duplicate")
        self.assertEqual(p["org.other.vendor"][0], "blocked")
        self.assertEqual(p["org.openbravo.retail.posterminal"][0], "ok")

    def test_link_apply_is_relative_and_idempotent(self):
        quiet(ob_setup.cmd_link, self.cfg, Namespace(sources=[str(self.git)], list=None, apply=True, verbose=False))
        link = self.ob / "modules/com.acme.renamed"
        self.assertTrue(link.is_symlink())
        self.assertFalse(os.path.isabs(os.readlink(link)))
        self.assertEqual(link.resolve(), (self.git / "multi/x_rr18q3").resolve())
        self.assertEqual(self.plan()["com.acme.renamed"][0], "ok")
        self.assertFalse((self.ob / "modules/com.acme.dup").exists())  # duplicates are never guessed

    def test_repoint_is_only_printed(self):
        os.remove(self.ob / "modules/com.acme.util")
        (self.ob / "modules/com.acme.util").symlink_to(self.git / "new.mod")  # wrong target
        module(self.git / "util-repo", "com.acme.util", "Acme Util", "ACMEU")
        before = os.readlink(self.ob / "modules/com.acme.util")
        p = self.plan()
        # two real copies of com.acme.util exist (repo_a and util-repo) and the link points to neither
        self.assertIn(p["com.acme.util"][0], ("duplicate", "conflict"))
        quiet(ob_setup.cmd_link, self.cfg, Namespace(sources=[str(self.git)], list=None, apply=True, verbose=False))
        self.assertEqual(os.readlink(self.ob / "modules/com.acme.util"), before)

    def test_export_then_relink_from_list(self):
        quiet(ob_setup.cmd_export, self.cfg, Namespace(out=None))
        lst = self.out / "module-links.txt"
        txt = lst.read_text()
        self.assertIn("com.acme.pos  ", txt)
        self.assertIn("# com.acme.local  (real folder)", txt)
        os.remove(self.ob / "modules/com.acme.pos")
        rc, out = quiet(ob_setup.cmd_link, self.cfg, Namespace(sources=[], list=str(lst), apply=True, verbose=False))
        self.assertEqual((self.ob / "modules/com.acme.pos").resolve(), (self.repo_a / "com.acme.pos").resolve())
        self.assertIn("created 1 link", out)

    def test_properties(self):
        props = self.ob / "config/Openbravo.properties"
        props.write_text("# comment source.path=x\nsource.path=/elsewhere\ncontext.name=myctx\n")
        rc, out = quiet(ob_setup.cmd_properties, self.cfg,
                        Namespace(set=[f"source.path={self.ob}", "deploy.mode=class"], apply=False))
        self.assertIn("/elsewhere", props.read_text())
        quiet(ob_setup.cmd_properties, self.cfg, Namespace(set=[f"source.path={self.ob}", "deploy.mode=class"], apply=True))
        txt = props.read_text()
        self.assertIn(f"source.path={self.ob}\n", txt)
        self.assertIn("deploy.mode=class", txt)
        self.assertIn("# comment source.path=x", txt)
        self.assertEqual(len(list((self.out / "run").glob("Openbravo.properties.*.bak"))), 1)

    def test_jdk_diagnosis_from_build_log(self):
        (self.ob / "build.log").write_text("    [javac] A.java:16: error: package javax.xml.ws does not exist\n" * 3)
        log, n, sample, why = ob_setup.build_log_diagnosis(self.ob)
        self.assertEqual((log.name, n), ("build.log", 3))
        self.assertIn("Java 11", why)
        (self.ob / "build.log").write_text("BUILD SUCCESSFUL")
        self.assertIsNone(ob_setup.build_log_diagnosis(self.ob))

    def test_missing_class_diagnosis(self):
        (self.ob / "build.log").write_text("    [javac] A.java:5: error: cannot find symbol\n    [javac]   symbol:   class FooEntity\n")
        log, n, sample, why = ob_setup.build_log_diagnosis(self.ob)
        self.assertIn("another branch", why)

    def test_repo_state(self):
        r = self.t / "staterepo"
        r.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "feature", str(r)], check=True)
        (r / "a.txt").write_text("x")
        self.assertEqual(ob_setup.repo_state(r), "feature · 1 uncommitted")
        self.assertIsNone(ob_setup.repo_state(self.t / "not-a-repo"))

    def test_check_runs_and_reports(self):
        rc, out = quiet(ob_setup.cmd_check, self.cfg, Namespace())
        self.assertIn("Problems", out)
        self.assertIn("Broken links in modules/: broken.mod", out)

    def test_commands_are_printed_not_run(self):
        rc, out = quiet(ob_setup.cmd_commands, self.cfg, Namespace(dump="/tmp/x.backup"))
        self.assertIn("createdb -h localhost -p 5432 -U u db", out)
        self.assertIn("pg_restore", out)
        self.assertIn("ant smartbuild -Dlocal=no", out)


if __name__ == "__main__":
    unittest.main()
