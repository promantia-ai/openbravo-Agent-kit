"""v2 install: local-only files, v1 settings move, git exclude, architecture notes preserved."""
import io
import json
import os
import re
import shutil
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_instance  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import install  # noqa: E402


ROOT = test_instance.ROOT
KIT_HOOK = 'python3 "$CLAUDE_PROJECT_DIR/.claude/openbravo/bin/guard_core.py"'


class InstallTest(unittest.TestCase):
    setUp = test_instance.InstanceTest.setUp

    def install(self, *extra, rc=0):
        env = dict(os.environ, HOME=str(self.t / "home"))  # the instance registry lives under HOME
        r = subprocess.run([sys.executable, str(ROOT / "install.py"), str(self.ob), "--custom-prefix", "com.acme",
                            *([] if "--browser" in extra else ["--no-browser"]), *extra],
                           capture_output=True, text=True, stdin=subprocess.DEVNULL, env=env)  # no terminal: never prompts
        self.assertEqual(r.returncode, rc, r.stdout + r.stderr)
        return r.stdout + r.stderr

    def cfg(self):
        return json.loads((self.ob / ".openbravo-kit/config.json").read_text())

    def status(self):
        return subprocess.run(["git", "-C", str(self.ob), "status", "--porcelain", "--untracked-files=all"],
                              capture_output=True, text=True).stdout

    def has(self, *rels):
        return [(self.ob / r).exists() for r in rels]

    CLAUDE = (".claude/skills/ob-start/SKILL.md", ".claude/settings.local.json", "CLAUDE.local.md")
    CODEX = (".codex/hooks.json", ".codex/config.toml", ".codex/rules/openbravo.rules")
    AGY = (".agents/hooks.json", ".agents/rules/openbravo.md")
    SHARED_SKILL = ".agents/skills/ob-start/SKILL.md"

    def test_global_adds_ob_install_per_agent_found(self):
        home = self.t / "home"
        (home / ".claude").mkdir(parents=True)
        (home / ".gemini").mkdir()
        r = subprocess.run([sys.executable, str(ROOT / "install.py"), "--global"], capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, env=dict(os.environ, HOME=str(home)))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for rel in (".claude/skills", ".gemini/config/skills"):
            text = (home / rel / "ob-install/SKILL.md").read_text()
            self.assertIn(f'python3 "{ROOT}/install.py"', text)
            self.assertNotIn("{{KIT}}", text)
        self.assertFalse((home / ".agents").exists())  # no ~/.codex: Codex not set up
        r = subprocess.run([sys.executable, str(ROOT / "install.py"), "--global", "--agent", "codex"],
                           capture_output=True, text=True, stdin=subprocess.DEVNULL, env=dict(os.environ, HOME=str(home)))
        self.assertTrue((home / ".agents/skills/ob-install/SKILL.md").is_file(), r.stdout + r.stderr)

    def test_instance_path_with_quote_refused_before_writing(self):
        for name in ("it's", 'say"hi', "cost$1", "back`tick", "back\\slash"):
            with self.subTest(name=name):
                ws = self.t / name / "openbravo"
                shutil.copytree(self.ob, ws, symlinks=True)
                before = sorted(p.relative_to(ws) for p in ws.rglob("*"))
                env = dict(os.environ, HOME=str(self.t / "home"))
                r = subprocess.run([sys.executable, str(ROOT / "install.py"), str(ws), "--agent", "claude", "--no-browser"],
                                   capture_output=True, text=True, stdin=subprocess.DEVNULL, env=env)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("cannot carry", r.stderr)
                self.assertNotIn("Traceback", r.stderr)
                self.assertEqual(sorted(p.relative_to(ws) for p in ws.rglob("*")), before)

    def run_main(self, *extra, tty=False, npx="/fake/npx", inst=None):
        argv = ["install.py", str(self.ob), "--agent", "claude", "--custom-prefix", "com.acme", "--server-mode", "standalone", *extra]
        inst = inst or mock.Mock(return_value=[])
        with mock.patch.object(sys, "argv", argv), mock.patch.dict(os.environ, {"HOME": str(self.t / "home")}), \
                mock.patch.object(install.ob_browser, "find_npx", return_value=npx), \
                mock.patch.object(install.ob_browser, "install_browsers", inst), \
                mock.patch.object(sys.stdin, "isatty", return_value=tty), mock.patch("builtins.input", return_value=""), \
                redirect_stdout(io.StringIO()) as out:
            install.main()
        return out.getvalue(), inst

    def test_install_no_browser_flag(self):
        self.run_main("--no-browser")
        self.assertFalse(self.cfg()["browser"]["enabled"])
        self.assertFalse((self.ob / ".mcp.json").exists())

    def test_install_no_tty_defaults_off(self):
        out, inst = self.run_main()
        self.assertFalse(self.cfg()["browser"]["enabled"])
        self.assertIn("rerun with --browser to add it", out)
        inst.assert_not_called()

    def test_install_tty_asks_and_defaults_yes(self):
        out, inst = self.run_main(tty=True)
        self.assertTrue(self.cfg()["browser"]["enabled"])
        self.assertEqual(self.cfg()["browser"]["npx"], "/fake/npx")
        inst.assert_called_once()

    def test_install_browser_without_node20_skips(self):
        bin = self.t / "bin"
        bin.mkdir()
        (bin / "node").write_text("#!/bin/sh\necho v18.19.0\n")
        (bin / "npx").write_text("#!/bin/sh\n")
        for f in bin.iterdir():
            f.chmod(0o755)
        env = {"PATH": f"{bin}:/usr/bin:/bin", "HOME": str(self.t / "home")}
        r = subprocess.run([sys.executable, str(ROOT / "install.py"), str(self.ob), "--agent", "claude", "--browser"],
                           capture_output=True, text=True, stdin=subprocess.DEVNULL, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Browser skipped: install node 20+ (npx) and rerun with --browser", r.stdout)
        self.assertFalse(self.cfg()["browser"]["enabled"])

    def test_install_keeps_choice_on_rerun(self):
        self.run_main("--browser")
        out, inst = self.run_main()
        self.assertTrue(self.cfg()["browser"]["enabled"])
        inst.assert_called_once()
        self.run_main("--no-browser")
        self.run_main()
        self.assertFalse(self.cfg()["browser"]["enabled"])

    def test_install_downloads_pos_when_old(self):
        js = self.ob / "modules/org.openbravo.mobile.core/web/org.openbravo.mobile.core/source/data/ob-dal.js"
        js.parent.mkdir(parents=True)
        js.write_text("window.openDatabase(")
        (self.ob / "modules/org.openbravo.retail.posterminal").mkdir(parents=True, exist_ok=True)
        seen = []
        self.run_main("--browser", inst=lambda cfg: seen.append(cfg["browser"]["pos"]["choice"]) or [])
        self.assertEqual(seen, ["old"])

    def test_allow_unguarded_sets_codex_unguarded(self):
        self.run_main("--browser", "--agent", "codex", "--allow-unguarded")
        self.assertTrue(self.cfg()["browser"]["codex_unguarded"])
        self.run_main("--browser", "--agent", "codex")  # a rerun without the flag turns it off
        self.assertFalse(self.cfg()["browser"]["codex_unguarded"])
        self.run_main("--browser", "--agent", "codex", "--allow-unguarded")
        self.run_main("--no-browser", "--agent", "codex")  # also with the browser off
        self.assertFalse(self.cfg()["browser"]["codex_unguarded"])

    def test_help_says_allow_unguarded_covers_codex_browser(self):
        r = subprocess.run([sys.executable, str(ROOT / "install.py"), "--help"], capture_output=True, text=True)
        self.assertIn("Codex's browser", " ".join(r.stdout.split()))

    def test_browser_paths_point_into_the_instance(self):
        src = self.t / "src/kit"  # a kit checkout whose template/kit holds a browser folder (cookies, snapshots)
        shutil.copytree(install.KIT_SRC, src, ignore=shutil.ignore_patterns("__pycache__"))
        (src / "browser/profile").mkdir(parents=True)
        (src / "browser/profile/Cookies").write_text("session=1")
        with mock.patch.object(install, "KIT_SRC", src):
            self.run_main("--browser", "--agent", "claude")
        kit = self.ob.resolve() / ".openbravo-kit"
        self.assertFalse((kit / "browser/profile/Cookies").exists())
        args = json.loads((self.ob / ".mcp.json").read_text())["mcpServers"]["ob-browser"]["args"]
        for flag in ("--user-data-dir", "--output-dir"):
            self.assertTrue(args[args.index(flag) + 1].startswith(str(kit / "browser") + "/"), args)
        self.assertFalse((ROOT / "template/kit/browser").exists())

    def test_failed_download_keeps_working_browser(self):  # a rerun without network must not remove it
        import ob_browser
        old = self.t / "chrome-old"
        old.write_text("")
        cfg = {"browser": {"npx": "/fake/npx", "pos": {"choice": "old"}, "pos_executable": str(old),
                           "backoffice_executable": str(old)}}
        with mock.patch.object(subprocess, "run", lambda cmd, *a, **kw: subprocess.CompletedProcess(cmd, 1, "")):
            msgs = ob_browser.install_browsers(cfg)
        self.assertEqual((cfg["browser"]["pos_executable"], cfg["browser"]["backoffice_executable"]), (str(old), str(old)))
        self.assertIn("keeping", " ".join(msgs))

    def test_download_runs_under_npx_node(self):  # npx is `#!/usr/bin/env node`: an older node first on PATH breaks it
        import ob_browser
        cfg = {"browser": {"npx": "/nvm/v24/bin/npx", "pos": {"choice": "old"}}}
        paths = []

        def run(cmd, *a, **kw):
            paths.append(kw.get("env", {}).get("PATH", ""))
            return subprocess.CompletedProcess(cmd, 1, "")
        with mock.patch.object(subprocess, "run", run), mock.patch.dict(os.environ, {"PATH": "/nvm/v18/bin:/usr/bin"}):
            ob_browser.install_browsers(cfg)
        self.assertTrue(paths and all(p.startswith("/nvm/v24/bin:") for p in paths), paths)

    def test_download_failure_leaves_pos_out(self):
        import ob_browser
        cfg = {"browser": {"npx": "/fake/npx", "pos": {"choice": "old"}, "pos_executable": "/stale"}}

        def run(cmd, *a, **kw):
            ok = "playwright@1.38.1" not in cmd
            return subprocess.CompletedProcess(cmd, 0 if ok else 1, "Install location: /x/chromium-1\n")
        with mock.patch.object(subprocess, "run", run), mock.patch.object(Path, "glob", lambda s, p: [Path("/x/chrome")]):
            msgs = ob_browser.install_browsers(cfg)
        self.assertEqual(cfg["browser"]["backoffice_executable"], "/x/chrome")
        self.assertNotIn("pos_executable", cfg["browser"])
        self.assertIn("POS server is left out", " ".join(msgs))

    def test_failed_scan_says_guards_are_off(self):
        argv = ["install.py", str(self.ob), "--agent", "claude", "--custom-prefix", "com.acme"]
        real = subprocess.run

        def run(cmd, *a, **kw):
            if "ob_scan.py" in str(cmd):
                raise subprocess.CalledProcessError(1, cmd)
            return real(cmd, *a, **kw)
        with mock.patch.object(sys, "argv", argv), mock.patch.object(subprocess, "run", run), \
                mock.patch.dict(os.environ, {"HOME": str(self.t / "home")}), self.assertRaises(SystemExit) as e, \
                redirect_stdout(io.StringIO()):
            install.main()
        msg = str(e.exception.code)
        self.assertIn("scan failed", msg)
        self.assertIn("rerun install.py", msg)
        self.assertIn("guards are off", msg)

    def test_switch_antigravity_to_claude(self):
        out = self.install("--agent", "antigravity", "--catalina-home", str(self.t / "tomcat"))
        self.assertIn(f"write_file({self.t / 'tomcat'})", out)  # the entry to add in Antigravity's settings
        self.assertTrue(out.rstrip().endswith("Restart any running agent session in this instance."))
        self.assertEqual(self.has(*self.AGY, self.SHARED_SKILL), [True] * 3)
        self.assertEqual(self.has(*self.CLAUDE), [False] * 3)
        self.assertEqual(self.cfg()["agents"], ["antigravity"])
        roots = json.loads((self.t / "home/.config/openbravo-kit/instances.json").read_text())
        self.assertEqual(roots, [str(self.ob.resolve())])
        out = self.install("--agent", "claude", "--yes")
        self.assertIn(".agents/hooks.json", out)  # told what goes
        self.assertEqual(self.has(*self.CLAUDE), [True] * 3)
        self.assertEqual(self.has(*self.AGY, self.SHARED_SKILL), [False] * 3)
        self.assertFalse((self.ob / ".agents").exists())
        self.assertEqual(self.cfg()["agents"], ["claude"])
        self.assertTrue((self.ob / "docs/ob/architecture.md").is_file())

    def test_rerun_with_new_settings_without_a_terminal(self):
        # install.py writes the developer's settings before scanning, so its scan never needs a terminal
        self.install("--agent", "codex")
        tomcat = self.t / "tomcat"
        self.install("--catalina-home", str(tomcat), "--custom-prefix", "org.other")
        cfg = self.cfg()
        self.assertEqual(cfg["tomcat"]["catalina_base"], str(tomcat))
        self.assertEqual(cfg["custom_prefixes"], ["com.acme", "org.other"])
        self.assertIn(json.dumps(str(tomcat)), (self.ob / ".codex/config.toml").read_text())
        guard = {g["path"] for g in json.loads((self.ob / ".openbravo-kit/guard.json").read_text())}
        self.assertNotIn(str((self.ob / "modules/org.other.vendor").resolve()), guard)

    def test_two_agents(self):
        out = self.install("--agent", "claude", "--agent", "codex")
        self.assertIn("/hooks", out)
        self.assertIn("trust this project", out)
        self.assertEqual(self.has(*self.CLAUDE, *self.CODEX, self.SHARED_SKILL), [True] * 7)
        self.assertEqual(self.cfg()["agents"], ["claude", "codex"])

    def test_remove_codex_keeps_shared_skills(self):
        self.install("--agent", "codex", "--agent", "antigravity")
        self.install("--agent", "antigravity", "--yes")
        self.assertEqual(self.has(*self.CODEX), [False] * 3)
        self.assertEqual(self.has(*self.AGY, self.SHARED_SKILL), [True] * 3)
        self.install("--agent", "claude", "--yes")
        self.assertEqual(self.has(*self.AGY, self.SHARED_SKILL), [False] * 3)

    def test_switch_without_yes_no_tty_aborts(self):
        self.install("--agent", "claude")
        files = sorted(p for p in self.ob.rglob("*") if p.is_file() and ".git/" not in str(p))
        before = {p: p.read_bytes() for p in files}
        out = self.install("--agent", "codex", rc=1)
        self.assertIn(".claude/skills/ob-start/", out)
        self.assertIn("--yes", out)
        self.assertEqual(sorted(p for p in self.ob.rglob("*") if p.is_file() and ".git/" not in str(p)), files)
        self.assertEqual({p: p.read_bytes() for p in files}, before)

    def test_rerun_keeps_recorded_agents(self):
        self.install("--agent", "codex")
        self.install()
        self.assertEqual(self.cfg()["agents"], ["codex"])
        self.assertEqual(self.has(*self.CODEX), [True] * 3)
        self.assertEqual(self.has(*self.CLAUDE), [False] * 3)

    def test_switch_interrupted_resumes(self):
        self.install("--agent", "claude")
        ok, _ = install.ob_agents.install_agent("codex", self.ob, self.cfg())  # stopped before claude went
        self.assertTrue(ok)
        self.assertEqual(self.cfg()["agents"], ["claude"])
        self.install("--agent", "codex", "--yes")
        self.assertEqual(self.has(*self.CLAUDE), [False] * 3)
        self.assertEqual(self.has(*self.CODEX), [True] * 3)
        self.assertEqual(self.cfg()["agents"], ["codex"])

    def test_failed_install_keeps_old_agent(self):
        self.install("--agent", "claude")
        cfgtoml = self.ob / ".codex/config.toml"
        cfgtoml.parent.mkdir()
        cfgtoml.write_text("[features]\nweb_search = true\n")
        out = self.install("--agent", "codex", "--yes", rc=1)
        self.assertIn("codex NOT installed", out)
        self.assertEqual(self.has(*self.CLAUDE), [True] * 3)  # never left without any agent
        self.assertEqual(self.cfg()["agents"], ["claude"])

    def test_failed_first_install_is_not_claude(self):
        cfgtoml = self.ob / ".codex/config.toml"
        cfgtoml.parent.mkdir()
        cfgtoml.write_text("[features]\nweb_search = true\n")
        self.assertIn("No agent installed", self.install("--agent", "codex", rc=1))
        out = self.install("--agent", "codex", rc=1)  # still conflicting: no claim that Claude was installed
        self.assertNotIn("Removing claude", out)
        cfgtoml.write_text("")
        out = self.install("--agent", "codex")
        self.assertNotIn("Removing claude", out)
        self.assertEqual(self.has(*self.CODEX), [True] * 3)
        self.assertEqual(self.has(*self.CLAUDE), [False] * 3)
        self.assertEqual(self.cfg()["agents"], ["codex"])

    def test_plain_rerun_after_failed_first_install(self):
        cfgtoml = self.ob / ".codex/config.toml"
        cfgtoml.parent.mkdir()
        cfgtoml.write_text("[features]\nweb_search = true\n")
        self.install("--agent", "codex", rc=1)
        out = self.install()  # nothing recorded: no terminal -> claude, nothing to remove
        self.assertNotIn("Removing", out)
        self.assertEqual(self.cfg()["agents"], ["claude"])

    def test_v2_switch_stops_when_claude_layer_unreadable(self):
        self.make_v2()
        (self.ob / ".claude/settings.local.json").write_text("{broken")
        out = self.install("--agent", "codex", "--yes", rc=1)
        self.assertIn(".claude/settings.local.json", out)
        self.assertFalse((self.ob / ".codex").exists())
        self.assertNotIn("agents", self.cfg())
        self.assertEqual((self.ob / ".claude/settings.local.json").read_text(), "{broken")
        self.assertIn("@.openbravo-kit/rules.md", (self.ob / "CLAUDE.local.md").read_text())

    def test_exclude_and_clean_status_per_agent(self):
        base = self.status()  # the fixture's own untracked files
        for name in install.ob_agents.AGENTS:
            self.install("--agent", name, "--yes")
            excl = (self.ob / ".git/info/exclude").read_text()
            for p in ["/.openbravo-kit/", "/docs/ob/"] + ["/" + p for p in install.ob_agents.local_paths(name)]:
                self.assertEqual(excl.count(p + "\n"), 1, p)
            self.assertEqual(self.status(), base, name)

    def test_v2_switch_removes_claude_layer(self):
        self.make_v2()
        self.install("--agent", "codex", "--yes")
        self.assertEqual(self.has(".claude/settings.local.json", "CLAUDE.local.md"), [True, True])  # user content kept
        raw = (self.ob / ".claude/settings.local.json").read_text()
        self.assertNotIn("openbravo-kit", raw)
        self.assertIn("echo hi", raw)
        self.assertNotIn("openbravo-kit", (self.ob / "CLAUDE.local.md").read_text())
        self.assertFalse((self.ob / ".claude/skills").exists())
        self.assertEqual(self.cfg()["agents"], ["codex"])

    def test_local_files_and_git_exclude(self):
        for _ in range(2):
            self.install("--catalina-home", str(self.t / "tomcat"), "--java-home", str(self.t / "jdk"))
        excl = (self.ob / ".git/info/exclude").read_text()
        for p in ("/.openbravo-kit/", "/.claude/skills/ob-*/", "/.claude/agents/ob-*.md", "/.claude/settings.local.json",
                  "/docs/ob/", "/CLAUDE.local.md"):
            self.assertEqual(excl.count(p + "\n"), 1, p)
        status = subprocess.run(["git", "-C", str(self.ob), "status", "--porcelain", "--untracked-files=all"],
                                capture_output=True, text=True).stdout
        self.assertNotIn(".claude/", status)
        self.assertNotIn(".openbravo-kit", status)
        self.assertNotIn("CLAUDE.local.md", status)
        self.assertNotIn("docs/ob", status)
        s = json.loads((self.ob / ".claude/settings.local.json").read_text())
        self.assertIn(str(self.repo_a), s["permissions"]["additionalDirectories"])  # linked repos readable
        cfg = json.loads((self.ob / ".openbravo-kit/config.json").read_text())
        self.assertEqual(cfg["tomcat"]["catalina_home"], str(self.t / "tomcat"))
        self.assertEqual(cfg["tomcat"]["java_home"], str(self.t / "jdk"))

    def test_server_mode(self):
        cfg = lambda: json.loads((self.ob / ".openbravo-kit/config.json").read_text())
        out = self.install()
        self.assertEqual(cfg()["server_mode"], "standalone")  # no terminal to ask: default
        self.assertIn("ob_deploy.py mode eclipse", out)
        self.install("--server-mode", "eclipse")
        self.assertEqual(cfg()["server_mode"], "eclipse")
        self.install()  # rerun without the flag keeps the choice
        self.assertEqual(cfg()["server_mode"], "eclipse")

    def run_hook(self, event, payload):
        """Run the installed Claude hook command exactly as Claude would (through its sh wrapper)."""
        s = json.loads((self.ob / ".claude/settings.local.json").read_text())
        name = {"pre": "PreToolUse", "post": "PostToolUse", "session": "SessionStart"}[event]
        cmd = next(h["command"] for e in s["hooks"][name] for h in e["hooks"] if "ob_hook.py" in h["command"])
        env = dict(os.environ, CLAUDE_PROJECT_DIR=str(self.ob), HOME=str(self.t / "home"))
        r = subprocess.run(["sh", "-c", cmd], input=json.dumps(payload), env=env, capture_output=True, text=True)
        return r.returncode, r.stdout, r.stderr

    def test_require_records_versions_and_checks_them(self):
        self.assertIn("use NAME=VERSION", self.install("--agent", "claude", "--require", "java", rc=1))
        self.assertFalse((self.ob / ".openbravo-kit").exists())  # refused before anything is written
        out = self.install("--agent", "claude", "--require", "jdk=11", "--require", "tomcat=9.0")
        self.assertEqual(self.cfg()["requirements"], {"java": "11", "tomcat": "9.0"})
        self.assertIn("Prerequisites", out)
        self.install("--agent", "claude", "--require", "postgresql=14")  # a rerun adds, keeps the others
        self.assertEqual(self.cfg()["requirements"], {"java": "11", "tomcat": "9.0", "postgresql": "14"})

    def test_profile_versions_become_requirements(self):
        prof = self.t / "ob-profile.json"
        prof.write_text(json.dumps({"kit_profile": 1, "platform": {"java": "11.0.25", "tomcat": "9.0.124"},
                                    "requirements": {"ant": "1.10", "postgresql": "10; rm -rf /"}}))
        self.install("--agent", "claude", "--profile", str(prof), "--require", "java=17")
        self.assertEqual(self.cfg()["requirements"], {"java": "17", "tomcat": "9.0", "ant": "1.10"})  # --require wins;
        # a value that is not a version is dropped

    def test_install_with_a_setup_profile(self):
        prof = self.t / "ob-profile.json"
        prof.write_text("not json")
        self.assertIn("Cannot read the setup profile", self.install("--profile", str(prof), rc=1))
        self.assertFalse((self.ob / ".openbravo-kit").exists())  # refused before anything was written
        prof.write_text(json.dumps({"kit_profile": 1, "custom_prefixes": ["com.acme"], "server_mode": "eclipse"}))
        out = self.install("--profile", str(prof))
        self.assertEqual(self.cfg()["server_mode"], "eclipse")
        self.assertEqual((self.ob / ".openbravo-kit/ob-profile.json").read_text(), prof.read_text())
        self.assertIn("it applies the setup profile", out)
        session = self.run_hook("session", {"cwd": str(self.ob), "hook_event_name": "SessionStart"})[1]
        self.assertIn("apply the setup profile .openbravo-kit/ob-profile.json", json.loads(session)["systemMessage"])

    def test_session_start_reminder(self):
        self.install()
        kit = self.ob / ".openbravo-kit"
        session = lambda: self.run_hook("session", {"cwd": str(self.ob), "hook_event_name": "SessionStart"})[1]
        msg = json.loads(session())["systemMessage"]
        for part in ("repo(s)", "custom module(s)", "first build", "6 heading(s) empty"):
            self.assertIn(part, msg)
        subprocess.run([sys.executable, str(kit / "bin/ob_scan.py"), "--confirm-suggested", "--no-runtime"],
                       capture_output=True, check=True)
        (kit / "module-roles.md").write_text("".join(f"- `{m}` — x.\n" for m in ("com.acme.pos", "com.acme.util", "com.acme.local")))
        arch = self.ob / "docs/ob/architecture.md"
        arch.write_text(re.sub(r"(### .+\n)", r"\1- n/a\n", arch.read_text()))
        self.assertRegex(json.loads(session())["hookSpecificOutput"]["additionalContext"],
                         r"finished: environment check, first build and login\. ")
        status = lambda *a, **kw: subprocess.run([sys.executable, str(kit / "bin/ob_status.py"), *a], capture_output=True,
                                                 text=True, check=True, env=dict(os.environ, CLAUDE_PROJECT_DIR=str(self.ob)),
                                                 **kw).stdout
        import pty
        master, slave = pty.openpty()  # run by hand in a terminal: the plain checklist
        out = status(stdin=slave)
        os.close(master), os.close(slave)
        self.assertIn("Openbravo setup: still open\n  - environment check", out)
        status("--done", stdin=subprocess.DEVNULL)
        self.assertEqual(session(), "")  # all done: silent
        (kit / "config.json").write_text("{broken")
        out = json.loads(session())  # errors never break session start, are logged, and the model is told
        self.assertNotIn("systemMessage", out)
        self.assertIn("hook-errors.log", out["hookSpecificOutput"]["additionalContext"])
        self.assertIn("setup reminder failed", (kit / "run/hook-errors.log").read_text())

    def test_hook_wrapper(self):
        self.install()
        rc, _, err = self.run_hook("pre", {"tool_name": "Edit", "cwd": str(self.ob),
                                           "tool_input": {"file_path": str(self.ob / "src-core/X.java")}})
        self.assertEqual(rc, 2)
        self.assertIn("src-core/X.java", err)
        shutil.rmtree(self.ob / ".openbravo-kit/bin")  # a moved/broken kit never blocks every tool call
        self.assertEqual(self.run_hook("pre", {"tool_name": "Edit", "tool_input": {"file_path": "x"}}), (0, "", ""))

    def test_interim_hooks_replaced(self):
        """Task 1 pointed the hooks at the old scripts inside .openbravo-kit; a rerun swaps them for ob_hook.py."""
        (self.ob / ".claude").mkdir()
        interim = [f'python3 "$CLAUDE_PROJECT_DIR/.openbravo-kit/bin/{sc}.py"' for _, _, sc in self.V2_CMDS]
        hooks = {}
        for (ev, m, _), cmd in zip(self.V2_CMDS, interim):
            hooks.setdefault(ev, []).append({"matcher": m, "hooks": [{"type": "command", "command": cmd}]})
        (self.ob / ".claude/settings.local.json").write_text(json.dumps({"hooks": hooks}))
        self.install()
        raw = (self.ob / ".claude/settings.local.json").read_text()
        for cmd in interim:
            self.assertNotIn(json.dumps(cmd)[1:-1], raw)
        s = json.loads(raw)
        self.assertEqual([[h["command"] for h in e["hooks"]] for e in s["hooks"]["PreToolUse"]],
                         [[install.hook_command("pre")]])
        self.assertEqual(install.hook_command("post"),
                         """sh -c '[ -f "$CLAUDE_PROJECT_DIR/.openbravo-kit/bin/ob_hook.py" ] && exec python3 """
                         """"$CLAUDE_PROJECT_DIR/.openbravo-kit/bin/ob_hook.py" claude post; exit 0'""")

    def test_v1_settings_entries_move_out(self):
        (self.ob / ".claude").mkdir()
        shared = {"permissions": {"allow": ["Bash(ant update.database:*)", "Bash(npm test)"]},
                  "hooks": {"PreToolUse": [{"matcher": "Edit|Write|MultiEdit|NotebookEdit",
                                            "hooks": [{"type": "command", "command": KIT_HOOK}]},
                                           {"matcher": "Bash", "hooks": [{"type": "command", "command": "my-own-hook"}]}]}}
        (self.ob / ".claude/settings.json").write_text(json.dumps(shared))
        (self.ob / "CLAUDE.md").write_text("team notes\n@.claude/openbravo/rules.md\n")
        out = self.install()
        s = json.loads((self.ob / ".claude/settings.json").read_text())
        self.assertEqual(s["permissions"]["allow"], ["Bash(npm test)"])
        self.assertEqual(s["hooks"]["PreToolUse"], [shared["hooks"]["PreToolUse"][1]])
        self.assertIn("old line", out)
        self.assertEqual((self.ob / "CLAUDE.md").read_text(), "team notes\n@.claude/openbravo/rules.md\n")
        self.assertEqual((self.ob / "CLAUDE.local.md").read_text().count("@.openbravo-kit/rules.md"), 1)

    def test_architecture_block_keeps_notes(self):
        self.install()
        arch = self.ob / "docs/ob/architecture.md"
        arch.write_text(arch.read_text().replace("Write anything here", "MY NOTE"))
        subprocess.run([sys.executable, str(self.ob / ".openbravo-kit/bin/ob_scan.py"), "--confirm-suggested",
                        "--no-runtime"], check=True, capture_output=True)
        txt = arch.read_text()
        self.assertIn("MY NOTE", txt)
        self.assertIn("### How this instance runs", txt)
        self.assertIn("`com.acme.pos`", txt)
        self.assertEqual(txt.count("<!-- ob:generated:start -->"), 1)

    V2_CMDS = [("PreToolUse", "Edit|Write|MultiEdit|NotebookEdit", "guard_core"), ("PreToolUse", "Bash", "guard_bash"),
               ("PostToolUse", "Edit|Write|MultiEdit", "ob_sync"), ("SessionStart", "startup|resume", "ob_status")]

    def make_v2(self, rename=False):
        """A v2 install: kit in .claude/openbravo, hooks in settings.local.json, import in CLAUDE.local.md."""
        old = self.ob / ".claude/openbravo"
        old.mkdir(parents=True)
        (old / "module-roles.md").write_text("MINE\n")
        (old / "config.json").write_text(json.dumps({"setup_done": True}))
        hooks = {}
        for ev, m, sc in self.V2_CMDS:
            hooks.setdefault(ev, []).append({"matcher": m, "hooks": [{"type": "command",
                                             "command": f'python3 "$CLAUDE_PROJECT_DIR/.claude/openbravo/bin/{sc}.py"'}]})
        hooks["PreToolUse"].append({"matcher": "Bash", "hooks": [{"type": "command", "command": "echo hi"}]})
        (self.ob / ".claude/settings.local.json").write_text(json.dumps(
            {"permissions": {"allow": ["Bash(python3 .claude/openbravo/bin/ob_scan.py:*)", "Bash(ls)"]}, "hooks": hooks}))
        (self.ob / "CLAUDE.local.md").write_text("mine first\n@.claude/openbravo/rules.md\nmine last\n")
        if rename:
            old.rename(self.ob / ".openbravo-kit")

    def check_migrated(self):
        kit = self.ob / ".openbravo-kit"
        self.assertEqual((kit / "module-roles.md").read_text(), "MINE\n")
        cfg = json.loads((kit / "config.json").read_text())
        self.assertTrue(cfg["setup_done"])
        self.assertEqual(cfg["agents"], ["claude"])
        self.assertFalse((self.ob / ".claude/openbravo").exists())
        raw = (self.ob / ".claude/settings.local.json").read_text()
        self.assertNotIn(".claude/openbravo", raw)
        self.assertIn(".openbravo-kit/bin/ob_hook.py", raw)
        self.assertIn("echo hi", raw)
        self.assertIn("Bash(ls)", raw)
        md = (self.ob / "CLAUDE.local.md").read_text()
        self.assertEqual(md.count("@.openbravo-kit/rules.md"), 1)
        self.assertNotIn(".claude/openbravo", md)
        self.assertIn("mine first", md)
        self.assertIn("mine last", md)

    def test_migrate_v2(self):
        self.make_v2()
        self.install()
        self.check_migrated()

    def test_migrate_idempotent(self):
        self.make_v2()
        self.install()
        files = [self.ob / ".claude/settings.local.json", self.ob / "CLAUDE.local.md", self.ob / ".git/info/exclude"]
        before = [f.read_bytes() for f in files]
        self.install()
        self.assertEqual(before, [f.read_bytes() for f in files])

    def test_migrate_resumes_after_partial(self):
        self.make_v2(rename=True)  # folder moved, settings and import still old
        self.install()
        self.check_migrated()

    def test_migrate_both_folders(self):
        self.make_v2()
        (self.ob / ".openbravo-kit").mkdir()
        self.assertTrue(install.migrate_v2(self.ob))
        self.assertEqual((self.ob / ".openbravo-kit/module-roles.md").read_text(), "MINE\n")

    def test_v1_settings_json_cleaned(self):
        (self.ob / ".claude").mkdir()
        v1 = [{"matcher": "Bash", "hooks": [{"type": "command", "command": KIT_HOOK}]}]
        (self.ob / ".claude/settings.json").write_text(json.dumps(
            {"hooks": {"PreToolUse": v1}, "permissions": {"allow": ["Bash(ant update.database:*)"]}}))
        self.assertTrue(install.drop_legacy(self.ob / ".claude/settings.json"))
        self.assertEqual(json.loads((self.ob / ".claude/settings.json").read_text()),
                         {"hooks": {}, "permissions": {"allow": []}})

    def test_shared_settings_loses_current_allow(self):
        (self.ob / ".claude").mkdir()
        (self.ob / ".claude/settings.json").write_text(json.dumps(
            {"permissions": {"allow": ["Bash(ant smartbuild:*)", "Bash(ant compile.web:*)", "Bash(ant compile.development:*)", "Bash(mine)"]}}))
        self.install()
        shared = json.loads((self.ob / ".claude/settings.json").read_text())
        self.assertEqual(shared["permissions"]["allow"], ["Bash(mine)"])
        local = json.loads((self.ob / ".claude/settings.local.json").read_text())
        self.assertIn("Bash(ant smartbuild:*)", local["permissions"]["allow"])

    def test_architecture_md_inside_instance(self):
        self.install()
        self.assertIn("com.acme.pos", (self.ob / "docs/ob/architecture.md").read_text())
        self.assertFalse((self.ob.parent / "docs").exists())


if __name__ == "__main__":
    unittest.main()
