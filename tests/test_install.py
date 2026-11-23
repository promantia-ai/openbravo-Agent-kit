"""v2 install: local-only files, v1 settings move, git exclude, architecture notes preserved."""
import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_instance  # noqa: E402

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
        for p in ("/.claude/openbravo/", "/.claude/skills/ob-*/", "/.claude/agents/ob-*.md", "/.claude/settings.local.json",
                  "/docs/ob/", "/CLAUDE.local.md"):
            self.assertEqual(excl.count(p + "\n"), 1, p)
        status = subprocess.run(["git", "-C", str(self.ob), "status", "--porcelain", "--untracked-files=all"],
                                capture_output=True, text=True).stdout
        self.assertNotIn(".claude/", status)
        self.assertNotIn("CLAUDE.local.md", status)
        self.assertNotIn("docs/ob", status)
        s = json.loads((self.ob / ".claude/settings.local.json").read_text())
        self.assertIn(str(self.repo_a), s["permissions"]["additionalDirectories"])  # linked repos readable
        cfg = json.loads((self.ob / ".claude/openbravo/config.json").read_text())
        self.assertEqual(cfg["tomcat"]["catalina_home"], str(self.t / "tomcat"))
        self.assertEqual(cfg["tomcat"]["java_home"], str(self.t / "jdk"))

    def test_server_mode(self):
        cfg = lambda: json.loads((self.ob / ".claude/openbravo/config.json").read_text())
        out = self.install()
        self.assertEqual(cfg()["server_mode"], "standalone")  # no terminal to ask: default
        self.assertIn("ob_deploy.py mode eclipse", out)
        self.install("--server-mode", "eclipse")
        self.assertEqual(cfg()["server_mode"], "eclipse")
        self.install()  # rerun without the flag keeps the choice
        self.assertEqual(cfg()["server_mode"], "eclipse")

    def test_session_start_reminder(self):
        self.install()
        s = json.loads((self.ob / ".claude/settings.local.json").read_text())
        self.assertIn("ob_status.py", json.dumps(s["hooks"]["SessionStart"]))
        kit = self.ob / ".claude/openbravo"
        env = dict(os.environ, CLAUDE_PROJECT_DIR=str(self.ob))
        status = lambda *a: subprocess.run([sys.executable, str(kit / "bin/ob_status.py"), *a], env=env,
                                           capture_output=True, text=True, stdin=subprocess.DEVNULL, check=True).stdout
        msg = json.loads(status())["systemMessage"]
        for part in ("repo(s)", "custom module(s)", "first build", "6 heading(s) empty"):
            self.assertIn(part, msg)
        subprocess.run([sys.executable, str(kit / "bin/ob_scan.py"), "--confirm-suggested", "--no-runtime"],
                       capture_output=True, check=True)
        (kit / "module-roles.md").write_text("".join(f"- `{m}` — x.\n" for m in ("com.acme.pos", "com.acme.util", "com.acme.local")))
        arch = self.ob / "docs/ob/architecture.md"
        arch.write_text(re.sub(r"(### .+\n)", r"\1- n/a\n", arch.read_text()))
        self.assertRegex(json.loads(status())["systemMessage"], r"finished: environment check, first build and login\. ")
        import pty
        master, slave = pty.openpty()  # run by hand in a terminal: plain text, not hook JSON
        out = subprocess.run([sys.executable, str(kit / "bin/ob_status.py")], env=env, stdin=slave,
                             capture_output=True, text=True, check=True).stdout
        os.close(master), os.close(slave)
        self.assertIn("Openbravo setup: still open\n  - environment check", out)
        status("--done")
        self.assertEqual(status(), "")  # all done: silent
        (kit / "config.json").write_text("{broken")
        self.assertEqual(status(), "")  # errors never break session start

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
        self.assertIn("CLAUDE.md already imports", out)
        self.assertFalse((self.ob / "CLAUDE.local.md").exists())  # no double import

    def test_architecture_block_keeps_notes(self):
        self.install()
        arch = self.ob / "docs/ob/architecture.md"
        arch.write_text(arch.read_text().replace("Write anything here", "MY NOTE"))
        subprocess.run([sys.executable, str(self.ob / ".claude/openbravo/bin/ob_scan.py"), "--confirm-suggested",
                        "--no-runtime"], check=True, capture_output=True)
        txt = arch.read_text()
        self.assertIn("MY NOTE", txt)
        self.assertIn("### How this instance runs", txt)
        self.assertIn("`com.acme.pos`", txt)
        self.assertEqual(txt.count("<!-- ob:generated:start -->"), 1)


if __name__ == "__main__":
    unittest.main()
