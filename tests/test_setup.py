"""Instance setup: link planning/applying, export round trip, properties edits, JDK diagnosis, printed commands."""
import io
import json
import os
import shutil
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
import ob_agents  # noqa: E402
import ob_deploy  # noqa: E402
import ob_hook  # noqa: E402
import ob_setup  # noqa: E402
import ob_status  # noqa: E402


def quiet(fn, *args):
    with redirect_stdout(io.StringIO()) as buf:
        rc = fn(*args)
    return rc, buf.getvalue()


class SetupTest(unittest.TestCase):
    setUp_instance = test_instance.InstanceTest.setUp
    scan = test_instance.InstanceTest.scan

    def setUp(self):
        self.setUp_instance()
        self.out = self.ob / ".openbravo-kit"  # the kit inside the instance, as install.py lays it out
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
        self.assertIn("created 1, repaired 0 link(s)", out)

    def test_repair_links_of_an_instance_copied_from_another_machine(self):
        mdir = self.ob / "modules"
        core, custom = self.t / "home/me/git/Core", self.t / "home/me/git/Custom"
        module(core / "modules/org.x.shared", "org.x.shared", "Shared", "SH")  # in both repos: core copy was linked
        module(custom / "org.x.shared", "org.x.shared", "Shared old", "SH")
        module(core / "modules/org.x.camel", "org.x.camelCase", "Camel", "CC")  # folder name != javapackage (case)
        module(custom / "org.x.brandnew", "org.x.brandnew", "New", "BN")  # never linked before
        old = "/home/other/git"
        (mdir / "org.x.shared").symlink_to(f"{old}/Core/modules/org.x.shared")
        (mdir / "org.x.camel").symlink_to(f"{old}/Core/modules/org.x.camel")
        plan = {pkg: (act, d) for act, pkg, d in ob_setup.link_plan(self.ob, [core / "modules", custom])}
        self.assertEqual(plan["org.x.shared"], ("repair", str((core / "modules/org.x.shared").resolve())))
        self.assertEqual(plan["org.x.camelCase"][0], "repair")
        self.assertEqual(plan["org.x.brandnew"][0], "create")
        rc, out = quiet(ob_setup.cmd_link, self.cfg, Namespace(sources=[str(core / "modules"), str(custom)], list=None,
                                                                apply=True, verbose=False, repair_only=True))
        self.assertEqual((mdir / "org.x.shared").resolve(), (core / "modules/org.x.shared").resolve())
        self.assertFalse(os.path.isabs(os.readlink(mdir / "org.x.shared")))
        self.assertEqual((mdir / "org.x.camel").resolve(), (core / "modules/org.x.camel").resolve())  # team's name kept
        self.assertFalse(os.path.lexists(mdir / "org.x.camelCase"))
        self.assertFalse(os.path.lexists(mdir / "org.x.brandnew"))  # --repair-only adds nothing new
        self.assertIn("repaired 2", out)
        self.assertIn("[as modules/org.x.camel]", out)

    def test_skipping_a_module_that_linked_code_imports_warns(self):
        lib = self.t / "libs"
        module(lib / "org.z.storage", "org.z.storage", "Storage", "ZS")
        user = self.ob / "modules/com.acme.pos/src/com/acme"
        user.mkdir(parents=True, exist_ok=True)
        (user / "Uses.java").write_text("package com.acme;\nimport org.z.storage.Bucket;\nclass Uses {}\n")
        rc, out = quiet(ob_setup.cmd_link, self.cfg, Namespace(sources=[str(lib)], list=None, apply=True,
                                                                verbose=False, repair_only=True))
        self.assertIn("skipped   org.z.storage", out)
        self.assertIn("WARNING: com.acme.pos import(s) its classes", out)

    def test_broken_link_with_ambiguous_copies_is_not_guessed(self):
        mdir = self.ob / "modules"
        module(self.t / "r1/org.y", "org.y", "Y", "Y1")
        module(self.t / "r2/org.y", "org.y", "Y", "Y2")
        (mdir / "org.y").symlink_to("/elsewhere/unrelated/org.y")
        plan = {pkg: act for act, pkg, _ in ob_setup.link_plan(self.ob, [self.t / "r1", self.t / "r2"])}
        self.assertEqual(plan["org.y"], "duplicate")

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
        self.assertIn("createdb -w -h localhost -p 5432 -U u db", out)  # -w: never hang on a password prompt
        self.assertIn("pg_restore -w", out)
        self.assertIn("[you] sudo -u postgres createuser --login --createdb --createrole --pwprompt u", out)
        self.assertIn("pgpass --apply", out)
        self.assertNotIn("ant setup", out)  # properties exist already
        # never deployed here: a clean first build instead of trusting old build/ output
        self.assertIn("ant update.database ", out)
        self.assertIn("ant compile.complete.deploy", out)
        self.assertNotIn("smartbuild", out)
        orig = ob_setup.ob_deploy.live_runtime
        self.addCleanup(setattr, ob_setup.ob_deploy, "live_runtime", orig)
        ob_setup.ob_deploy.live_runtime = lambda cfg: {"live_webapp_exists": True}
        rc, out = quiet(ob_setup.cmd_commands, self.cfg, Namespace(dump=None))
        self.assertIn("ant smartbuild -Dlocal=no", out)
        self.assertNotIn("compile.complete.deploy", out)

    def test_commands_without_properties_start_with_setup(self):
        (self.ob / "config/Openbravo.properties").unlink()
        (self.ob / "build.xml").write_text('<project><configurationApp nonInteractive="${nonInteractive}"/></project>')
        rc, out = quiet(ob_setup.cmd_commands, self.cfg, Namespace(dump="/tmp/x.backup"))
        self.assertIn("ant setup -DnonInteractive=true -DacceptLicense=true", out)
        self.assertIn("[you] python3 .openbravo-kit/bin/ob_setup.py properties --set bbdd.url=", out)
        self.assertIn("run `ob_setup.py commands` again", out)
        self.assertNotIn("createdb", out)
        (self.ob / "build.xml").write_text("<project/>")  # release with an interactive-only setup
        rc, out = quiet(ob_setup.cmd_commands, self.cfg, Namespace(dump=None))
        self.assertIn("ob_setup.py templates --apply", out)
        self.assertNotIn("ant setup -D", out)

    def test_templates_never_overwrite(self):
        conf = self.ob / "config"
        (conf / "Format.xml.template").write_text("tmpl")
        (conf / "log4j2.xml.template").write_text("tmpl")
        (conf / "log4j2.xml").write_text("mine")
        rc, out = quiet(ob_setup.cmd_templates, self.cfg, Namespace(apply=False))
        self.assertIn("would create config/Format.xml", out)
        self.assertFalse((conf / "Format.xml").exists())
        quiet(ob_setup.cmd_templates, self.cfg, Namespace(apply=True))
        self.assertEqual((conf / "Format.xml").read_text(), "tmpl")
        self.assertEqual((conf / "log4j2.xml").read_text(), "mine")

    def test_pgpass(self):
        props = self.ob / "config/Openbravo.properties"
        props.write_text("bbdd.url=jdbc:postgresql://dbhost:5433\nbbdd.sid=db\nbbdd.user=atlas\nbbdd.password=p:w\\1\n")
        pgpass = self.t / "pgpass"
        pgpass.write_text("other:5432:*:x:y\ndbhost:5433:*:atlas:old\n")
        old = os.environ.get("PGPASSFILE")
        os.environ["PGPASSFILE"] = str(pgpass)
        self.addCleanup(lambda: os.environ.pop("PGPASSFILE") if old is None else os.environ.update(PGPASSFILE=old))
        rc, out = quiet(ob_setup.cmd_pgpass, self.cfg, Namespace(apply=False))
        self.assertIn("replace dbhost:5433:*:atlas:***", out)
        self.assertNotIn("p:w", out)  # password never printed
        self.assertIn(":old", pgpass.read_text())
        quiet(ob_setup.cmd_pgpass, self.cfg, Namespace(apply=True))
        self.assertEqual(pgpass.read_text(), "other:5432:*:x:y\ndbhost:5433:*:atlas:p\\:w\\\\1\n")
        self.assertEqual(pgpass.stat().st_mode & 0o777, 0o600)
        rc, out = quiet(ob_setup.cmd_pgpass, self.cfg, Namespace(apply=True))
        self.assertIn("already has", out)

    def test_doctor_finds_paths_from_another_machine(self):
        conf = self.ob / "config"
        (conf / "log4j2-web.xml").write_text('<Property name="logDir">/home/someone-else-xyz/tomcat/logs</Property>')
        (conf / "log4j2-web.xml.template").write_text('<Property name="logDir">${env:CATALINA_BASE}/logs</Property>')
        (conf / "Format.xml").write_text(f"<x>{Path.home()}/ok</x>")  # this machine's home: fine
        self.assertEqual(ob_setup.foreign_paths(self.ob), {"log4j2-web.xml": ["/home/someone-else-xyz/tomcat/logs"]})
        rc, out = quiet(ob_setup.cmd_check, self.cfg, Namespace())
        self.assertIn("config/log4j2-web.xml points into another machine's home", out)
        self.assertIn("Compare with log4j2-web.xml.template", out)

    def test_doctor_reports_server_mode_and_mismatch(self):
        orig = ob_setup.ob_deploy.live_runtime
        self.addCleanup(setattr, ob_setup.ob_deploy, "live_runtime", orig)
        self.cfg["tomcat"] = {"catalina_home": str(self.t), "catalina_base": str(self.t)}
        (self.t / "bin").mkdir(exist_ok=True)
        (self.t / "bin/catalina.sh").write_text("")
        ob_setup.ob_deploy.live_runtime = lambda c: {"server_mode": "standalone", "server_mode_set": False,
                                                     "eclipse_server_running": True, "live_webapp_exists": True}
        rc, out = quiet(ob_setup.cmd_check, self.cfg, Namespace())
        self.assertIn("server_mode: standalone (inferred)", out)
        self.assertIn("server_mode not set", out)
        self.assertIn("Eclipse's server is running this webapp", out)

    def doctor(self, *agents):
        self.cfg["agents"] = list(agents)
        return quiet(ob_setup.cmd_check, self.cfg, Namespace())[1]

    def install(self, *agents):
        for a in agents:
            ok, msgs = ob_agents.install_agent(a, self.ob, self.cfg)
            self.assertTrue(ok, msgs)

    def fire(self, agent, *events):
        """What ob_hook records when the agent's hooks run."""
        for ev in events:
            ob_hook.stamp(ob_hook.Event("session", "" if ev == "session" else "Bash", [], "", str(self.ob), self.ob),
                          agent, ev)

    def test_doctor_missing_hook_entry(self):
        self.install("claude", "codex")
        self.fire("claude", "pre", "session")
        self.fire("codex", "pre", "session")
        out = self.doctor("claude", "codex")
        self.assertNotIn("missing", out)
        f = self.ob / ".codex/hooks.json"
        hooks = json.loads(f.read_text())
        del hooks["hooks"]["PreToolUse"]
        f.write_text(json.dumps(hooks))
        out = self.doctor("claude", "codex")
        self.assertIn("codex: the kit's hook entries are missing from .codex/hooks.json (pre)", out)
        self.assertNotIn("claude: the kit's hook entries", out)
        (self.ob / ".claude/settings.local.json").unlink()
        self.assertIn("claude: the kit's hook entries are missing from .claude/settings.local.json (pre, post, session)",
                      self.doctor("claude"))

    def test_doctor_reports_hook_errors(self):
        self.assertNotIn("hook-errors.log", self.doctor("claude"))
        for i in range(1, 5):
            ob_hook.log(self.ob, f"codex pre Bash: problem {i}")
        out = self.doctor("codex")
        self.assertIn("hook-errors.log", out)
        self.assertNotIn("problem 1", out)
        for i in (2, 3, 4):
            self.assertIn(f"codex pre Bash: problem {i}", out)

    def test_doctor_stale_stamp_after_config_change(self):
        self.install("codex")
        stale = "hooks have not fired for codex since the hook config changed"
        self.assertIn(stale, self.doctor("codex"))  # never ran
        self.assertIn("/hooks", self.doctor("codex"))
        self.fire("codex", "session")
        self.assertIn(stale, self.doctor("codex"))  # session ran, no tool call seen yet
        self.fire("codex", "pre")
        self.assertNotIn(stale, self.doctor("codex"))
        f = self.ob / ".codex/hooks.json"
        hooks = json.loads(f.read_text())
        hooks["hooks"]["Stop"] = [{"hooks": [{"type": "command", "command": "echo mine"}]}]
        f.write_text(json.dumps(hooks))  # the developer's own hook: the kit's entries are unchanged
        self.assertNotIn(stale, self.doctor("codex"))
        hooks["hooks"]["PreToolUse"][0]["hooks"][0]["timeout"] = 9
        f.write_text(json.dumps(hooks))  # a kit entry changed after the last stamp: Codex wants a new /hooks approval
        self.assertIn(stale, self.doctor("codex"))
        self.fire("codex", "session")  # a session start alone does not show the tool hooks fire again
        self.assertIn(stale, self.doctor("codex"))
        self.fire("codex", "pre")
        self.assertNotIn(stale, self.doctor("codex"))

    def test_doctor_still_firing_after_refresh(self):
        """refresh rewrites Claude's additionalDirectories; the kit's hook entries (and so the stamp) are unchanged."""
        self.install("claude")
        self.fire("claude", "pre", "session")
        self.assertIn("claude: hooks in place and firing", self.doctor("claude"))
        extra = self.t / "elsewhere"
        extra.mkdir()
        self.cfg["custom_roots"] = [str(extra)]
        self.assertEqual(ob_agents.refresh(self.ob, self.cfg), [])
        self.assertIn(str(extra), (self.ob / ".claude/settings.local.json").read_text())
        self.assertIn("claude: hooks in place and firing", self.doctor("claude"))

    def browser_cfg(self, node="v22.1.0", **over):
        bin_ = self.t / "nodebin"
        bin_.mkdir(exist_ok=True)
        (bin_ / "node").write_text(f"#!/bin/sh\necho {node}\n")
        (bin_ / "node").chmod(0o755)
        (bin_ / "npx").write_text("#!/bin/sh\n")
        (bin_ / "npx").chmod(0o755)
        chrome = self.t / "chrome"
        chrome.write_text("#!/bin/sh\n")
        chrome.chmod(0o755)
        self.cfg["browser"] = {"enabled": True, "npx": str(bin_ / "npx"), "backoffice_executable": str(chrome),
                               "pos": {"storage": "WebSQL", "choice": "old", "reason": "WebSQL per terminal",
                                       "ob_version": "PR19Q3.4", "mismatch": ""}, **over}
        self.cfg["browser"]["pos_executable"] = self.cfg["browser"].get("pos_executable", str(chrome))

    def test_doctor_pos_line(self):
        self.browser_cfg()
        out = self.doctor("claude")
        self.assertIn("PR19Q3.4 · POS storage WebSQL → POS browser: old (WebSQL per terminal)", out)
        self.assertIn("node v22.1.0", out)

    def test_doctor_mismatch_problem(self):
        self.browser_cfg()
        self.cfg["browser"]["pos"]["mismatch"] = "the terminal needs WebSQL but the code is WASM only"
        out = self.doctor("claude")
        self.assertIn("the terminal needs WebSQL but the code is WASM only", out.split("Problems")[-1])

    def test_doctor_old_node_problem(self):
        self.browser_cfg(node="v18.19.0")
        self.assertIn("node v18.19.0", self.doctor("claude").split("Problems")[-1])

    def test_doctor_missing_chromium_problem(self):
        self.browser_cfg(pos_executable=str(self.t / "nope"))
        probs = self.doctor("claude").split("Problems")[-1]
        self.assertIn("ob_setup.py browser install", probs)
        self.assertIn("POS", probs)

    def test_doctor_missing_backoffice_is_a_note(self):  # install falls back to the system Chrome
        self.browser_cfg(backoffice_executable="")
        ok, probs = self.doctor("claude").split("Problems")[0], self.doctor("claude").split("Problems")[-1]
        self.assertIn("system Chrome", ok)
        self.assertNotIn("backoffice Chromium", probs)

    def test_doctor_antigravity_browser_line(self):
        self.browser_cfg()
        self.assertIn("antigravity: no browser (its MCP config is global only)", self.doctor("antigravity"))

    def test_browser_install_refreshes_agent_files(self):
        from unittest import mock
        self.browser_cfg()
        self.install("claude")
        with mock.patch.object(ob_setup.ob_browser, "install_browsers", return_value=[]), \
                mock.patch.object(ob_setup.ob_agents, "refresh", return_value=[]) as refresh:
            rc, out = quiet(ob_setup.cmd_browser, self.cfg, Namespace(action="install"))
        self.assertEqual(rc, 0)
        refresh.assert_called_once()
        self.assertEqual(Path(refresh.call_args.args[0]).resolve(), self.ob.resolve())
        self.assertNotIn("rerun install.py", out)

    def test_doctor_profile_lock_message(self):
        self.browser_cfg()
        prof = self.out / "browser/profile"
        prof.mkdir(parents=True)
        os.symlink(f"host-{os.getpid()}", prof / "SingletonLock")
        out = self.doctor("claude")
        self.assertIn("the agent's browser is in use by another session (profile lock)", out)
        (prof / "SingletonLock").unlink()
        os.symlink("host-999999999", prof / "SingletonLock")
        out = self.doctor("claude")
        self.assertNotIn("in use by another session", out)
        self.assertIn("stale lock", out)

    def test_doctor_browser_survives_bad_files(self):
        from unittest import mock
        self.browser_cfg()
        home = self.t / "home"
        pkg = home / ".npm/_npx/abc/node_modules/@playwright/mcp/package.json"
        pkg.parent.mkdir(parents=True)
        self.cfg["browser"]["npx"] = str(self.t / "no/npx")
        for text, mcp in (('{"vers', "[]"), ("[]", '{"mcpServers": 5}'), ("null", "[]"), ('"x"', "[]")):
            pkg.write_text(text)  # interrupted download, or JSON that is not an object
            (self.ob / ".mcp.json").write_text(mcp)
            with mock.patch.dict(os.environ, {"HOME": str(home), "PATH": "/nonexistent"}):
                out = self.doctor("claude")
            self.assertIn("first browser start downloads @playwright/mcp@", out, text)
            self.assertIn("node not found", out)

    def test_doctor_browser_off_line(self):
        self.assertIn("browser: off (install.py --browser to add)", self.doctor("claude"))
        self.browser_cfg()
        self.assertNotIn("browser: off", self.doctor("claude"))

    def test_doctor_no_git_core_detection_off(self):
        self.assertNotIn("core-change detection is off", self.doctor("claude"))
        shutil.rmtree(self.ob / ".git")
        self.assertIn("core-change detection is off", self.doctor("claude"))

    def test_doctor_antigravity_paths(self):
        self.cfg["tomcat"] = {"catalina_base": str(self.t / "tomcat")}
        self.install("antigravity")
        out = self.doctor("antigravity")
        self.assertIn(f"write_file({self.repo_a})", out)
        self.assertIn(f"write_file({self.t / 'tomcat'})", out)
        self.assertNotIn(f"write_file({self.repo_b})", out)  # vendor stays read-only
        self.assertIn("cannot read Antigravity's permission settings", out)
        self.assertIn("restart agy", out)

    def test_doctor_core_changes_since_session_start(self):
        ob_hook.save_baseline(self.ob, ob_hook.core_status(self.ob))
        self.assertNotIn("core files changed", self.doctor("claude"))
        (self.ob / "src-core/Hack.java").write_text("x")
        self.assertIn("src-core/Hack.java", self.doctor("claude"))

    def test_doctor_guard_drops_since_session_start(self):
        ob_hook.save_guard_baseline(self.ob, ob_hook.guard_paths(self.ob))
        self.assertNotIn("no longer protects", self.doctor("claude"))
        self.scan("--repo-role", f"{self.repo_b}=custom", tty=True)
        self.assertIn(f"no longer protects {self.repo_b}", self.doctor("claude"))

    def test_properties_never_print_passwords(self):
        rc, out = quiet(ob_setup.cmd_properties, self.cfg, Namespace(set=["bbdd.password=s3cret"], apply=False))
        self.assertNotIn("s3cret", out)
        self.assertIn("'***'", out)

    # ---------------------------------------------------------------- setup profile
    def export_profile(self):
        subprocess.run(["git", "-C", str(self.repo_a), "remote", "add", "origin", "https://example.com/Acme/custom-a.git"], check=True)
        subprocess.run(["git", "-C", str(self.repo_b), "remote", "add", "origin", "git@example.com:ob/posterminal.git"], check=True)
        (self.out / "module-roles.md").write_text("# Custom module roles\n\n- `com.acme.pos`: POS screens\n")
        arch = self.ob / "docs/ob/architecture.md"
        arch.parent.mkdir(parents=True)
        arch.write_text("# Architecture\n\n## Project context\n### Version and stack\n- 19Q3, Web POS\n### Terms\n- RR: return receipt\n")
        prof = self.t / "ob-profile.json"
        quiet(ob_setup.cmd_profile_export, self.cfg, Namespace(out=str(prof)))
        return prof

    def target(self):
        """A second instance on 'another machine': repo A cloned under another folder name with an ssh remote, repo B missing."""
        tgt = self.t / "other/openbravo"
        (tgt / "src-core").mkdir(parents=True)
        (tgt / "build.xml").write_text("<project/>")
        (tgt / "config").mkdir()
        (tgt / "config/Openbravo.properties").write_text("context.name=openbravo\nbbdd.sid=x\nbbdd.user=u\nbbdd.password=mine\n")
        (tgt / "modules").mkdir()
        (tgt / "docs/ob").mkdir(parents=True)
        (tgt / "docs/ob/architecture.md").write_text("# Architecture\n\n## Project context\n### Version and stack\n\n### Terms\n- mine\n\n## Other\n")
        clones = self.t / "other/git"
        shutil.copytree(self.repo_a, clones / "acme-custom")
        subprocess.run(["git", "-C", str(clones / "acme-custom"), "remote", "set-url", "origin", "git@example.com:acme/custom-a"], check=True)
        kit = tgt / ".openbravo-kit"
        kit.mkdir()
        (kit / "config.json").write_text(json.dumps({"openbravo_root": str(tgt)}))
        ob_deploy.HERE = kit
        return tgt, clones, ob_deploy.load_cfg()

    def test_profile_export_has_no_secrets_or_local_paths(self):
        p = json.loads(self.export_profile().read_text())
        self.assertNotIn(str(self.t), json.dumps(p))
        self.assertEqual(p["properties"], {"context.name": "myctx", "deploy.mode": "class", "bbdd.sid": "db", "bbdd.user": "u"})
        repos = {r["id"]: r for r in p["repos"]}
        self.assertEqual(set(repos), {"example.com/acme/custom-a", "example.com/ob/posterminal"})
        self.assertEqual(repos["example.com/acme/custom-a"]["role"], "custom")
        self.assertIn({"javapackage": "com.acme.pos", "repo": "example.com/acme/custom-a", "path": "com.acme.pos"}, p["links"])
        self.assertIn("com.acme.local", p["local_modules"])
        self.assertEqual(p["notes"]["project_context"]["Terms"], "- RR: return receipt")

    def test_profile_apply_reproduces_the_setup(self):
        prof = self.export_profile()
        tgt, clones, cfg = self.target()
        args = Namespace(file=str(prof), repos_dir=[str(clones)], dump=None, apply=False)
        rc, out = quiet(ob_setup.cmd_profile_apply, cfg, args)
        self.assertEqual(rc, 0)
        self.assertEqual(list((tgt / "modules").iterdir()), [])  # dry run changes nothing
        self.assertIn("context.name=openbravo", (tgt / "config/Openbravo.properties").read_text())
        args.apply = True
        rc, out = quiet(ob_setup.cmd_profile_apply, cfg, args)
        self.assertEqual((tgt / "modules/com.acme.pos").resolve(), (clones / "acme-custom/com.acme.pos").resolve())
        self.assertTrue((tgt / "modules/com.acme.util").is_symlink())
        props = (tgt / "config/Openbravo.properties").read_text()
        self.assertIn("context.name=myctx", props)
        self.assertIn("bbdd.password=mine", props)  # never carried
        self.assertRegex(out, r"\[you\] git clone -b \S+ git@example.com:ob/posterminal.git ")  # repo B is missing: printed, not run
        self.assertIn("1 module(s) wait for a missing repo", out)
        self.assertIn(f"[you] python3 .openbravo-kit/bin/ob_scan.py --custom-prefix com.acme --repo-role "
                      f"{os.path.realpath(clones / 'acme-custom')}=custom", out)
        self.assertIn("missing here, copy by hand", out)
        arch = (tgt / "docs/ob/architecture.md").read_text()
        self.assertIn("### Version and stack\n- 19Q3, Web POS\n", arch)
        self.assertIn("### Terms\n- mine", arch)  # written answers are never replaced
        self.assertNotIn("return receipt", arch)
        self.assertLess(arch.index("19Q3"), arch.index("## Other"))
        self.assertIn("`com.acme.pos`: POS screens", (tgt / ".openbravo-kit/module-roles.md").read_text())
        rc, again = quiet(ob_setup.cmd_profile_apply, cfg, args)  # rerun: nothing new to do
        self.assertNotIn("Project context:", again)
        self.assertEqual(arch, (tgt / "docs/ob/architecture.md").read_text())

    def test_profile_carries_versions_and_apply_keeps_mine(self):
        self.cfg["requirements"] = {"java": "11", "postgresql": "10"}
        p = json.loads(self.export_profile().read_text())
        self.assertEqual((p["requirements"]["java"], p["requirements"]["postgresql"]), ("11", "10"))  # stated wins
        p["requirements"].update({"ant": "1.10", "evil": "1", "node": "20\nrm -rf /"})  # from another machine: checked
        prof = self.t / "p2.json"
        prof.write_text(json.dumps(p))
        tgt, clones, cfg = self.target()
        cfg["requirements"] = {"java": "17"}
        ob_deploy.save_cfg(cfg)
        args = Namespace(file=str(prof), repos_dir=[str(clones)], dump=None, apply=False)
        _, out = quiet(ob_setup.cmd_profile_apply, ob_deploy.load_cfg(), args)
        self.assertIn("Prerequisites (the profile's versions", out)
        self.assertEqual(ob_deploy.load_cfg()["requirements"], {"java": "17"})  # dry run records nothing
        args.apply = True
        quiet(ob_setup.cmd_profile_apply, ob_deploy.load_cfg(), args)
        r = ob_deploy.load_cfg()["requirements"]
        self.assertEqual((r["java"], r["ant"], r["postgresql"]), ("17", "1.10", "10"))
        self.assertNotIn("evil", r)
        self.assertNotIn("node", r)

    def test_profile_export_prints_the_handover_and_is_not_pending_at_its_source(self):
        quiet(ob_setup.cmd_profile_export, self.cfg, Namespace(out=None))  # default: .openbravo-kit/ob-profile.json
        self.assertTrue((self.out / "ob-profile.json").is_file())
        self.assertFalse(any("setup profile" in t for t in ob_status.open_steps(self.out, self.ob / "docs/ob/architecture.md")))
        _, out = quiet(ob_setup.cmd_profile_export, self.cfg, Namespace(out=None))
        self.assertIn("same Openbravo setup as mine", out)
        self.assertIn("/ob-install --profile <path to>/ob-profile.json", out)
        self.assertIn("type /ob-start", out)

    def test_profile_waits_in_the_reminder_until_applied(self):
        prof = self.export_profile()
        tgt, clones, cfg = self.target()
        shutil.copy(prof, tgt / ".openbravo-kit/ob-profile.json")
        steps = lambda: ob_status.open_steps(tgt / ".openbravo-kit", tgt / "docs/ob/architecture.md")  # noqa: E731
        self.assertIn("apply the setup profile .openbravo-kit/ob-profile.json", steps())
        args = Namespace(file=None, repos_dir=[str(clones)], dump=None, apply=True)  # found without naming it
        _, out = quiet(ob_setup.cmd_profile_apply, cfg, args)
        self.assertIn("Profile not finished: 1 repo(s) missing", out)  # repo B not cloned yet
        self.assertIn("apply the setup profile .openbravo-kit/ob-profile.json", steps())
        shutil.copytree(self.repo_b, clones / "posterminal")
        _, out = quiet(ob_setup.cmd_profile_apply, ob_deploy.load_cfg(), args)
        self.assertIn("Profile applied", out)
        self.assertTrue((tgt / "modules/org.openbravo.retail.posterminal").is_symlink())
        self.assertFalse(any("setup profile" in t for t in steps()))

    def test_profile_apply_without_a_profile(self):
        self.export_profile()  # elsewhere (self.t), not in the target instance
        tgt, clones, cfg = self.target()
        rc, out = quiet(ob_setup.cmd_profile_apply, cfg, Namespace(file=None, repos_dir=[], dump=None, apply=False))
        self.assertEqual(rc, 2)
        self.assertIn("No setup profile given", out)

    def test_profile_apply_ignores_keys_it_does_not_own(self):
        prof = self.export_profile()
        p = json.loads(prof.read_text())
        p["properties"].update({"source.path": "/evil", "bbdd.user": "u\nbbdd.password=x"})
        prof.write_text(json.dumps(p))
        tgt, clones, cfg = self.target()
        rc, out = quiet(ob_setup.cmd_profile_apply, cfg, Namespace(file=str(prof), repos_dir=[str(clones)], dump=None, apply=True))
        props = (tgt / "config/Openbravo.properties").read_text()
        self.assertNotIn("/evil", props)
        self.assertIn("bbdd.password=mine\n", props)
        self.assertNotIn("bbdd.password=x", props)
        self.assertIn("ignored (not setup keys, or not plain values): bbdd.user, source.path", out)

    def browser_steps(self, **b):
        f = self.out / "config.json"
        c = json.loads(f.read_text())
        c["setup_done"] = True
        c["browser"] = b
        f.write_text(json.dumps(c))
        return [t for t in ob_status.open_steps(self.out, self.ob / "docs/ob/architecture.md") if "browser" in t]

    def test_status_browser_step_open(self):
        self.assertEqual(self.browser_steps(enabled=True, pos={"choice": "none"}), ["log in once in the agent's browser"])
        self.assertEqual(self.browser_steps(enabled=True, pos={"choice": "old"}),
                         ["log in once in the agent's browser and link a POS terminal"])
        self.assertEqual(self.browser_steps(enabled=True), ["log in once in the agent's browser"])

    def test_status_browser_step_after_the_login_check(self):
        f = self.out / "config.json"
        c = json.loads(f.read_text())
        c.update(setup_done=False, browser={"enabled": True})
        f.write_text(json.dumps(c))
        steps = ob_status.open_steps(self.out, self.ob / "docs/ob/architecture.md")
        self.assertLess(steps.index("environment check, first build and login"),
                        steps.index("log in once in the agent's browser"))

    def test_status_browser_step_closed_after_login_done(self):
        self.assertEqual(self.browser_steps(enabled=True, login_done=True, pos={"choice": "old"}), [])

    def test_status_browser_step_absent_when_disabled(self):
        self.assertEqual(self.browser_steps(enabled=False), [])
        self.assertEqual(self.browser_steps(), [])

    def test_pos_browser_line_keeps_the_empty_heading_count(self):
        arch = self.ob / "docs/ob/architecture.md"
        arch.parent.mkdir(parents=True, exist_ok=True)
        arch.write_text("## Project context\n### Terms\n\n### Local data and test setup\n- POS browser: 117\n")
        todo = lambda: [t for t in ob_status.open_steps(self.out, arch) if "context interview" in t]  # noqa: E731
        self.assertEqual(todo(), ["project context interview (1 heading(s) empty)"])

    def test_repo_key(self):
        for url in ("https://u@Example.com/acme/a.git", "git@example.com:acme/a", "ssh://git@example.com/acme/a/"):
            self.assertEqual(ob_setup.repo_key(url), "example.com/acme/a")


if __name__ == "__main__":
    unittest.main()
