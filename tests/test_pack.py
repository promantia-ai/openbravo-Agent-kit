"""Self-check on a tiny fake Openbravo tree: python3 -m unittest discover -s tests"""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "template/kit/bin"
sys.path.insert(0, str(BIN))
import ob_scan  # noqa: E402


def module(d, pkg, name, prefix, deps=(), files=None):
    sd = d / "src-db/database/sourcedata"
    sd.mkdir(parents=True)
    (sd / "AD_MODULE.xml").write_text(
        f"<data><!--X--><AD_MODULE><JAVAPACKAGE><![CDATA[{pkg}]]></JAVAPACKAGE><NAME>{name}</NAME>"
        f"<VERSION>1.0</VERSION><TYPE>M</TYPE></AD_MODULE></data>")
    (sd / "AD_MODULE_DBPREFIX.xml").write_text(f"<data><AD_MODULE_DBPREFIX><NAME>{prefix}</NAME></AD_MODULE_DBPREFIX></data>")
    (sd / "AD_MODULE_DEPENDENCY.xml").write_text("<data>" + "".join(
        f"<AD_MODULE_DEPENDENCY><DEPENDANT_MODULE_NAME>{x}</DEPENDANT_MODULE_NAME></AD_MODULE_DEPENDENCY>" for x in deps) + "</data>")
    for rel, txt in (files or {}).items():
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_text(txt)


class PackTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        ob = self.tmp / "openbravo"
        (ob / "src-core").mkdir(parents=True)
        (ob / "build.xml").write_text("<project/>")
        module(ob, "org.openbravo", "Core", "")
        module(ob / "modules/org.openbravo.retail.posterminal", "org.openbravo.retail.posterminal", "Web POS", "OBPOS", files={
            "src/org/openbravo/retail/posterminal/OrderLoader.java":
                "package org.openbravo.retail.posterminal;\nclass OrderLoader { @Inject @Any private Instance<OrderLoaderHook> hooks; }",
            "web/org.openbravo.retail.posterminal/js/order.js": "OB.UTIL.HookManager.executeHooks('OBPOS_PreOrderSave', {});"})
        custom_files = {
            "src/com/acme/pos/Hook.java": "package com.acme.pos;\npublic class Hook implements OrderLoaderHook {}",
            "src/org/openbravo/erpCommon/Shadow.java": "package org.openbravo.erpCommon;\nclass Shadow {}",
            "src/com/acme/pos/EH.java": "package com.acme.pos;\nclass EH extends EntityPersistenceEventObserver {}",
            "web/com.acme.pos/js/hooks.js": "OB.UTIL.HookManager.registerHook('OBPOS_PreOrderSave', f);\n"
                                            "OB.UI.Foo.prototype.bar = function(){};\n"
                                            "isc.defineClass('AcmeGrid', isc.ListGrid); isc.AcmeGrid.addProperties({});\n"
                                            "isc.ListGrid.addProperties({});",
            "src-db/database/model/modifiedTables/C_ORDER.xml":
                '<database><table name="C_ORDER"><column name="EM_ACME_X"/></table></database>'}
        self.custom = self.tmp / "custom"
        module(self.custom / "com.acme.pos", "com.acme.pos", "Acme POS", "ACME", deps=["Web POS"], files=custom_files)
        module(ob / "modules/com.acme.pos", "com.acme.pos", "Acme POS", "ACME", files=custom_files)  # deployed copy
        (self.custom / "patches/modules").mkdir(parents=True)
        (self.custom / "patches/core.diff").write_text("--- a\n+++ b\n")
        (self.custom / "patches/modules/pos.diff").write_text("--- a\n+++ b\n")
        self.ob = ob

    def test_scan(self):
        out = self.tmp / "out"
        with redirect_stdout(io.StringIO()):
            ob_scan.main(["--custom", str(self.custom), "--openbravo", str(self.ob), "--out", str(out), "--no-runtime"])
        mmap = (out / "module-map.md").read_text()
        points = (out / "extension-points.md").read_text()
        guard = json.loads((out / "guard.json").read_text())
        self.assertIn("Custom modules: **1** · vendor/core modules: **2** · patch files in custom code: **2**", mmap)
        self.assertIn("SmartClient class patches: isc.ListGrid", mmap)
        self.assertNotIn("isc.AcmeGrid", mmap)
        self.assertIn("`org.openbravo` (core)", mmap)
        self.assertIn("1x DAL event handler", mmap)
        self.assertIn("extends tables C_ORDER", mmap)
        self.assertIn("OB.UI.Foo.bar", mmap)
        self.assertIn("org.openbravo.erpCommon", mmap)
        self.assertIn("| `OrderLoaderHook` | `org.openbravo.retail.posterminal` | `com.acme.pos`* |", points)
        self.assertIn("| `OBPOS_PreOrderSave` | `org.openbravo.retail.posterminal` | `com.acme.pos`* |", points)
        paths = {g["path"] for g in guard}
        self.assertIn(str((self.ob / "src-core").resolve()), paths)
        self.assertIn(str((self.ob / "modules/org.openbravo.retail.posterminal").resolve()), paths)
        self.assertIn(str((self.ob / "modules/com.acme.pos").resolve()), paths)  # deployed copy
        self.assertNotIn(str((self.custom / "com.acme.pos").resolve()), paths)

        # the guard hook blocks core and allows custom
        def guard_rc(p):
            env = dict(os.environ, CLAUDE_PROJECT_DIR=str(self.tmp / "ws"))
            (self.tmp / "ws/.openbravo-kit").mkdir(parents=True, exist_ok=True)
            (self.tmp / "ws/.openbravo-kit/guard.json").write_text(json.dumps(guard))
            r = subprocess.run([sys.executable, str(BIN / "ob_hook.py"), "claude", "pre"], input=json.dumps(
                {"tool_name": "Edit", "tool_input": {"file_path": str(p)}}), capture_output=True, text=True, env=env)
            return r.returncode
        self.assertEqual(guard_rc(self.ob / "src-core/X.java"), 2)
        self.assertEqual(guard_rc(self.ob / "modules/org.openbravo.retail.posterminal/web/a.js"), 2)
        self.assertEqual(guard_rc(self.custom / "com.acme.pos/src/A.java"), 0)

    def test_symlinked_deploy_not_guarded(self):
        link = self.ob / "modules/com.acme.pos"
        import shutil
        shutil.rmtree(link)
        link.symlink_to(self.custom / "com.acme.pos")
        out = self.tmp / "out2"
        with redirect_stdout(io.StringIO()):
            ob_scan.main(["--custom", str(self.custom), "--openbravo", str(self.ob), "--out", str(out), "--no-runtime"])
        paths = {g["path"] for g in json.loads((out / "guard.json").read_text())}
        self.assertNotIn(str((self.custom / "com.acme.pos").resolve()), paths)

    def test_install_is_idempotent(self):
        for _ in range(2):
            subprocess.run([sys.executable, str(ROOT / "install.py"), str(self.custom), "--openbravo", str(self.ob), "--no-browser"],
                           check=True, capture_output=True, env=dict(os.environ, HOME=str(self.tmp / "home")))
        s = json.loads((self.custom / ".claude/settings.local.json").read_text())
        self.assertFalse((self.custom / ".claude/settings.json").exists())
        self.assertEqual([e["matcher"] for e in s["hooks"]["PreToolUse"]], ["Edit|Write|MultiEdit|NotebookEdit|Bash"])
        self.assertNotIn("Bash(ant update.database:*)", s["permissions"]["allow"])
        self.assertEqual([e["matcher"] for e in s["hooks"]["PostToolUse"]], ["Edit|Write|MultiEdit|Bash"])
        self.assertEqual((self.custom / "CLAUDE.local.md").read_text().count("@.openbravo-kit/rules.md"), 1)
        self.assertFalse((self.custom / "CLAUDE.md").exists())
        self.assertIn(str(self.ob), s["permissions"]["additionalDirectories"])
        for f in ("skills/ob-customize/SKILL.md", "skills/ob-deploy/SKILL.md", "skills/ob-setup/SKILL.md",
                  "skills/ob-eclipse/SKILL.md", "skills/ob-start/SKILL.md", "skills/ob-debug/SKILL.md", "agents/ob-tracer.md", "agents/ob-reviewer.md"):
            self.assertTrue((self.custom / ".claude" / f).is_file(), f)
        self.assertIn("### Branches and tickets", (self.custom / "docs/ob/architecture.md").read_text())


class TextNeutral(unittest.TestCase):
    """Skills, helper agents and kit docs are installed for every agent: no Claude-only wording outside the allow-list."""
    BAD = ("Claude", "CLAUDE_PROJECT_DIR", "`!", ".claude/")
    # file -> reason it may name Claude (agent-specific code, not shared text)
    ALLOW = {"agent-notes/claude.md": "the Claude notes",
             "bin/ob_agents.py": "install code for the Claude agent",
             "bin/ob_hook.py": "Claude adapter: env var and the `! <command>` deny reason",
             "bin/guard_core.py": "protects Claude's own settings files",
             "bin/ob_status.py": "reads CLAUDE_PROJECT_DIR as a fallback",
             "global/ob-install/SKILL.md": "maps the agent running it (Claude Code, Codex, Antigravity) to --agent"}

    def test_text_is_agent_neutral(self):
        import tokenize
        t = ROOT / "template"
        bad = []
        for f in sorted(t.rglob("*")):
            rel = f.relative_to(t / "kit").as_posix() if f.is_relative_to(t / "kit") else f.relative_to(t).as_posix()
            if rel in self.ALLOW or f.suffix not in (".md", ".py"):
                continue
            if f.suffix == ".md":
                texts = [f.read_text()]
            else:
                with open(f, "rb") as fh:
                    texts = [tok.string for tok in tokenize.tokenize(fh.readline) if tok.type == tokenize.STRING]
            bad += [f"{rel}: {w}" for w in self.BAD if any(w in x for x in texts)]
        self.assertEqual(bad, [])

    def test_skills_mention_browser(self):
        sk = ROOT / "template/skills"
        for name in ("ob-start", "ob-debug", "ob-deploy", "ob-customize"):
            t = (sk / name / "SKILL.md").read_text()
            self.assertIn("ob-browser", t, name)
            self.assertNotRegex(t, r"(?<![-\w])playwright(?![-\w])", name)
        start = (sk / "ob-start/SKILL.md").read_text()
        for w in ("ob-pos-browser", "browser login-done", "POS browser:", "org.openbravo.retail.posterminal"):
            self.assertIn(w, start)
        rules = (ROOT / "template/kit/rules.md").read_text()
        for w in ("password", "ob-browser", "ob-pos-browser"):
            self.assertIn(w, rules)
        for n in ("codex", "antigravity"):
            self.assertIn("browser", (ROOT / f"template/kit/agent-notes/{n}.md").read_text().lower(), n)
        readme = (ROOT / "README.md").read_text()
        for w in ("--browser", "node 20", "profile lock", "login-done", "--allow-unguarded", "WebSQL"):
            self.assertIn(w, readme)

    def test_skills_have_frontmatter(self):
        for f in (ROOT / "template/skills").glob("ob-*/SKILL.md"):
            head = f.read_text().split("---")[1]
            self.assertRegex(head, r"(?m)^name: ob-")
            self.assertRegex(head, r"(?m)^description: \S")


if __name__ == "__main__":
    unittest.main()
