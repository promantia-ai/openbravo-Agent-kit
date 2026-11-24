"""v2 install: local-only files, v1 settings move, git exclude, architecture notes preserved."""
import json
import os
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_instance  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import install  # noqa: E402

ROOT = test_instance.ROOT
KIT_HOOK = 'python3 "$CLAUDE_PROJECT_DIR/.claude/openbravo/bin/guard_core.py"'


class InstallTest(unittest.TestCase):
    setUp = test_instance.InstanceTest.setUp

    def install(self, *extra):
        r = subprocess.run([sys.executable, str(ROOT / "install.py"), str(self.ob), "--custom-prefix", "com.acme", *extra],
                           capture_output=True, text=True, stdin=subprocess.DEVNULL)  # no terminal: never prompts
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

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
