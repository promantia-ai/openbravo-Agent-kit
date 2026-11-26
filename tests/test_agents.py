"""Per-agent layer: each agent's files written, merged, refused when tracked, and removed again."""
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

ROOT = test_instance.ROOT
sys.path.insert(0, str(ROOT / "template/kit/bin"))
import ob_agents  # noqa: E402
import ob_hook  # noqa: E402

FIXTURES = ROOT / "tests/fixtures/payloads"
MARK = "/.openbravo-kit/bin/ob_hook.py"
CONFLICTS = ["[features]\nweb_search = true\n", "[ features ]\nx = 1\n", '["features"]\nx = 1\n',
             "features.hooks = false\n", "features = { hooks = false }\n",
             "[sandbox_workspace_write]\nnetwork_access = false\n", "[profiles.fast.features]\nhooks = false\n",
             "[profiles.fast]\nsandbox_workspace_write.network_access = false\n"]


def hook_cmds(groups):
    return [h["command"] for g in groups for h in (g.get("hooks", [g]))]


class AgentsTest(unittest.TestCase):
    def setUp(self):
        test_instance.InstanceTest.setUp(self)
        self.ws = self.ob.resolve()
        shutil.copytree(ROOT / "template/kit", self.ws / ".openbravo-kit",
                        ignore=shutil.ignore_patterns("__pycache__"))
        self.home = self.t / "home"
        self.home.mkdir()
        old = os.environ.get("HOME")
        os.environ["HOME"] = str(self.home)
        self.addCleanup(lambda: os.environ.__setitem__("HOME", old) if old else os.environ.pop("HOME"))
        self.cfg = {"repos": {str(self.repo_a): {"role": "custom", "confirmed": True},
                              str(self.repo_b): {"role": "vendor", "confirmed": True}},
                    "tomcat": {"catalina_base": str(self.t / "tomcat")}, "openbravo_root": str(self.ws)}

    def install(self, name, **kw):
        ok, msgs = ob_agents.install_agent(name, self.ws, self.cfg, **kw)
        return ok, "\n".join(msgs)

    def read(self, rel):
        return (self.ws / rel).read_text()

    def js(self, rel):
        return json.loads(self.read(rel))

    def commit(self, rel, text):
        p = self.ws / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        subprocess.run(["git", "-C", str(self.ws), "add", "-f", rel], check=True)
        subprocess.run(["git", "-C", str(self.ws), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"],
                       check=True)

    def status(self):
        return subprocess.run(["git", "-C", str(self.ws), "status", "--porcelain", "--untracked-files=all"],
                              capture_output=True, text=True).stdout

    def test_install_each_agent_files(self):
        for name in ob_agents.AGENTS:
            ok, out = self.install(name)
            self.assertTrue(ok, out)
        kit = str(self.ws / ".openbravo-kit")
        # Claude
        self.assertTrue((self.ws / ".claude/skills/ob-start/SKILL.md").is_file())
        self.assertTrue((self.ws / ".claude/agents/ob-tracer.md").is_file())
        cl = self.read("CLAUDE.local.md").splitlines()
        self.assertIn("@.openbravo-kit/rules.md", cl)
        self.assertIn("@.openbravo-kit/agent-notes/claude.md", cl)
        self.assertTrue((self.ws / ".openbravo-kit/agent-notes/claude.md").is_file())
        # Codex
        hooks = self.js(".codex/hooks.json")["hooks"]
        for ev, arg in (("PreToolUse", "pre"), ("PostToolUse", "post"), ("SessionStart", "session")):
            self.assertEqual(hook_cmds(hooks[ev]), [ob_agents.hook_command("codex", arg, kit)])
            self.assertIn(f'"{kit}/bin/ob_hook.py" codex {arg}', hooks[ev][0]["hooks"][0]["command"])
        toml = self.read(".codex/config.toml")
        self.assertIn("# >>> openbravo-kit\n[features]\nhooks = true\n", toml)
        self.assertIn("network_access = true", toml)
        tracer = self.read(".codex/agents/ob-tracer.toml")
        self.assertRegex(tracer, r'(?m)^name = "ob-tracer"$')
        self.assertRegex(tracer, r'(?m)^description = ".+"$')
        self.assertRegex(tracer, r'(?m)^developer_instructions = "You trace Openbravo')
        self.assertNotIn("tools:", tracer)
        self.assertTrue((self.ws / ".agents/skills/ob-start/SKILL.md").is_file())
        # Antigravity
        ag = self.js(".agents/hooks.json")["openbravo-kit"]
        self.assertEqual(ag["SessionStart"], [{"type": "command", "command": ob_agents.hook_command(
            "antigravity", "session", kit), "timeout": 30}])  # flat list, or agy ignores the whole file
        for ev, arg in (("PreToolUse", "pre"), ("PostToolUse", "post")):
            self.assertEqual(ag[ev][0]["matcher"], "*")
            self.assertIn(f"antigravity {arg}", hook_cmds(ag[ev])[0])
        agent = self.read(".agents/agents/ob-reviewer.md")
        self.assertTrue(agent.startswith("---\nname: ob-reviewer\ndescription: "))
        self.assertIn("tools: [read_file, run_command]", agent)
        rules = self.read(".agents/rules/openbravo.md")
        self.assertTrue(rules.startswith("---\ntrigger: always_on\n---\n"))
        self.assertIn(self.read(".openbravo-kit/rules.md"), rules)
        self.assertIn((ROOT / "template/kit/agent-notes/antigravity.md").read_text(), rules)
        # everything local
        st = self.status()
        for p in (".claude", ".codex", ".agents", "CLAUDE.local.md"):
            self.assertNotIn(p, st)
        man = self.js(".openbravo-kit/run/installed.json")
        self.assertIn(".agents/skills/ob-start/SKILL.md", man["codex"]["files"])
        self.assertIn(".agents/skills/ob-start/SKILL.md", man["antigravity"]["files"])

    def test_matchers_cover_fixture_tools(self):
        for name in ob_agents.AGENTS:
            self.install(name)
        claude = self.js(".claude/settings.local.json")["hooks"]
        codex = self.js(".codex/hooks.json")["hooks"]
        ag = self.js(".agents/hooks.json")["openbravo-kit"]
        for agent in ob_agents.AGENTS:
            for f in (FIXTURES / agent).glob("*.json"):
                d = json.loads(f.read_text())
                tool = d.get("tool_name") or (d.get("toolCall") or {}).get("name")
                ev = {"pre": "PreToolUse", "post": "PostToolUse"}.get(f.name.split("-")[0])
                if not tool or not ev:
                    continue
                if agent == "claude":
                    if tool in ob_hook.CLAUDE_EDIT + ("Bash",):  # Claude asks for the rest itself
                        self.assertTrue(any(re.fullmatch(g["matcher"], tool) for g in claude[ev]), (f.name, tool))
                elif agent == "codex":
                    self.assertTrue(all("matcher" not in g for g in codex[ev]))  # no matcher = every tool
                else:
                    self.assertEqual([g["matcher"] for g in ag[ev]], ["*"])

    def test_codex_rules_file(self):
        self.install("codex")
        lines = self.read(".codex/rules/openbravo.rules").splitlines()
        self.assertIn('prefix_rule(pattern = ["ant", "smartbuild"], decision = "allow", justification = "openbravo-kit")',
                      lines)
        self.assertIn('prefix_rule(pattern = ["ant", "update.database"], decision = "prompt", '
                      'justification = "openbravo-kit")', lines)
        self.assertEqual(len(lines), len(ob_hook.ALLOW_CMDS) + len(ob_hook.PROMPT_CMDS))

    def test_claude_layer_matches_v2(self):
        (self.ws / ".claude").mkdir()
        (self.ws / ".claude/settings.local.json").write_text(json.dumps(
            {"permissions": {"allow": ["Bash(ls)"]}, "hooks": {"PreToolUse": [
                {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo hi"}]}]}}))
        (self.ws / "CLAUDE.local.md").write_text("mine\n")
        self.install("claude")
        s = self.js(".claude/settings.local.json")
        cmd = lambda e: ("sh -c '[ -f \"$CLAUDE_PROJECT_DIR/.openbravo-kit/bin/ob_hook.py\" ] && exec python3 "
                         f"\"$CLAUDE_PROJECT_DIR/.openbravo-kit/bin/ob_hook.py\" claude {e}; exit 0'")
        self.assertEqual(s["hooks"], {
            "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo hi"}]},
                           {"matcher": "Edit|Write|MultiEdit|NotebookEdit|Bash",
                            "hooks": [{"type": "command", "command": cmd("pre")}]}],
            "PostToolUse": [{"matcher": "Edit|Write|MultiEdit|Bash", "hooks": [{"type": "command", "command": cmd("post")}]}],
            "SessionStart": [{"matcher": "startup|resume", "hooks": [{"type": "command", "command": cmd("session")}]}]})
        self.assertEqual(s["permissions"]["allow"], ["Bash(ls)"] + [f"Bash({' '.join(c)}:*)" for c in ob_hook.ALLOW_CMDS])
        self.assertEqual(s["permissions"]["additionalDirectories"], [str(self.repo_a), str(self.repo_b)])
        self.assertEqual(self.read("CLAUDE.local.md"),
                         "mine\n@.openbravo-kit/rules.md\n@.openbravo-kit/agent-notes/claude.md\n")
        for src in (ROOT / "template/skills").rglob("*"):
            if src.is_file():
                rel = src.relative_to(ROOT / "template/skills")
                self.assertEqual((self.ws / ".claude/skills" / rel).read_bytes(), src.read_bytes())
        for src in (ROOT / "template/agents").glob("ob-*.md"):
            self.assertEqual((self.ws / ".claude/agents" / src.name).read_bytes(), src.read_bytes())

    def test_codex_config_conflicts_untouched(self):
        for text in CONFLICTS:
            with self.subTest(text=text):
                p = self.ws / ".codex/config.toml"
                p.parent.mkdir(exist_ok=True)
                p.write_text("# mine\n" + text)
                ok, out = self.install("codex")
                self.assertFalse(ok)
                self.assertEqual(p.read_text(), "# mine\n" + text)
                self.assertIn("hooks = true", out)
                self.assertIn("network_access = true", out)
                self.assertFalse((self.ws / ".codex/hooks.json").exists())
                self.assertFalse((self.ws / ".agents/skills").exists())
        p.write_text("# [features] in a comment is fine\nmodel = \"x\"\n[mcp_servers.a]\ncommand = \"y\"\n")
        ok, out = self.install("codex")
        self.assertTrue(ok, out)
        self.assertTrue(self.read(".codex/config.toml").startswith("# [features] in a comment is fine\nmodel"))

    def test_codex_writable_roots_follow_roles(self):
        roots = lambda: json.loads(re.search(r"writable_roots = (\[.*\])", self.read(".codex/config.toml")).group(1))
        self.install("codex")
        self.assertEqual(roots(), [str(self.t / "tomcat"), str(self.repo_a)])
        self.cfg["repos"][str(self.repo_b)]["role"] = "custom"
        self.cfg["repos"][str(self.repo_a)]["confirmed"] = False  # unconfirmed counts as vendor
        ob_agents.refresh(self.ws, self.cfg)
        self.assertEqual(roots(), [str(self.t / "tomcat"), str(self.repo_b)])
        self.assertEqual(self.read(".codex/config.toml").count("# >>> openbravo-kit"), 1)

    def test_claude_refresh_dirs(self):
        self.install("claude")
        self.cfg["repos"]["/elsewhere/new"] = {"role": "vendor", "confirmed": False}
        del self.cfg["repos"][str(self.repo_b)]
        s = self.js(".claude/settings.local.json")
        s["permissions"]["additionalDirectories"].append("/mine")
        (self.ws / ".claude/settings.local.json").write_text(json.dumps(s))
        ob_agents.refresh(self.ws, self.cfg)
        self.assertEqual(self.js(".claude/settings.local.json")["permissions"]["additionalDirectories"],
                         [str(self.repo_a), "/mine", "/elsewhere/new"])

    def test_tracked_file_refuses_agent(self):
        self.commit(".agents/hooks.json", '{"team": {}}\n')
        ok, out = self.install("antigravity")
        self.assertFalse(ok)
        self.assertIn(".agents/hooks.json", out)
        self.assertIn("openbravo-kit", out)  # the entry to add by hand
        self.assertEqual(self.read(".agents/hooks.json"), '{"team": {}}\n')
        self.assertFalse((self.ws / ".agents/skills").exists())
        self.assertFalse((self.ws / ".agents/rules").exists())
        self.assertNotIn("antigravity", self.js(".openbravo-kit/run/installed.json")
                         if (self.ws / ".openbravo-kit/run/installed.json").exists() else {})

    def test_tracked_in_nested_repo(self):
        nested = self.ws / ".codex"
        nested.mkdir()
        test_instance.git_init(nested)
        (nested / "hooks.json").write_text("{}\n")
        subprocess.run(["git", "-C", str(nested), "add", "hooks.json"], check=True)
        self.assertTrue(ob_agents.is_tracked(nested / "hooks.json"))
        self.assertFalse(ob_agents.is_tracked(self.ws / ".codex/config.toml"))
        self.assertFalse(ob_agents.is_tracked(self.ws / "no/such/dir/file"))
        ok, _ = self.install("codex")
        self.assertFalse(ok)
        self.assertEqual((nested / "hooks.json").read_text(), "{}\n")

    def test_allow_unguarded_installs_rest(self):
        self.commit(".agents/hooks.json", '{"team": {}}\n')
        ok, out = self.install("antigravity", allow_unguarded=True)
        self.assertTrue(ok)
        self.assertIn(".agents/hooks.json", out)
        self.assertEqual(self.read(".agents/hooks.json"), '{"team": {}}\n')
        self.assertTrue((self.ws / ".agents/skills/ob-start/SKILL.md").is_file())
        self.assertTrue((self.ws / ".agents/rules/openbravo.md").is_file())

    def test_antigravity_wrapper_without_kit(self):
        self.install("antigravity")
        ag = self.js(".agents/hooks.json")["openbravo-kit"]
        run = lambda cmd: subprocess.run(["sh", "-c", cmd], input="{}", capture_output=True, text=True,
                                         cwd=self.ws / ".agents")
        pre, post, sess = hook_cmds(ag["PreToolUse"])[0], hook_cmds(ag["PostToolUse"])[0], ag["SessionStart"][0]["command"]
        payload = json.loads((FIXTURES / "antigravity/pre-write_file.json").read_text())
        payload.update(cwd=str(self.ws), workspacePaths=[str(self.ws)])
        payload["toolCall"]["args"]["Path"] = str(self.ws / "src-core/X.java")
        r = subprocess.run(["sh", "-c", pre], input=json.dumps(payload), capture_output=True, text=True)
        self.assertEqual(json.loads(r.stdout)["decision"], "deny", r.stderr)  # kit present: the guard answers
        shutil.rmtree(self.ws / ".openbravo-kit/bin")
        self.assertEqual((run(pre).returncode, json.loads(run(pre).stdout)), (0, {"decision": "ask"}))
        self.assertEqual(json.loads(run(post).stdout), {})
        self.assertEqual(json.loads(run(sess).stdout), {})

    def test_remove_each_agent(self):
        (self.ws / ".claude").mkdir()
        (self.ws / ".claude/settings.local.json").write_text(json.dumps(
            {"permissions": {"allow": ["Bash(ls)"], "additionalDirectories": ["/mine"]}}))
        (self.ws / "CLAUDE.local.md").write_text("mine\n")
        (self.ws / ".codex").mkdir()
        (self.ws / ".codex/config.toml").write_text('model = "x"\n\n[mcp_servers.a]\ncommand = "y"\n')
        (self.ws / ".codex/hooks.json").write_text(json.dumps({"hooks": {"PreToolUse": [
            {"hooks": [{"type": "command", "command": "my-hook"}]}]}}))
        (self.ws / ".agents").mkdir()
        (self.ws / ".agents/hooks.json").write_text(json.dumps({"team": {"PreToolUse": []}}))
        before = {p: (self.ws / p).read_text() for p in (".claude/settings.local.json", "CLAUDE.local.md",
                                                          ".codex/config.toml", ".codex/hooks.json", ".agents/hooks.json")}
        for name in ob_agents.AGENTS:
            self.assertTrue(self.install(name)[0])
        ob_agents.remove_agent("codex", self.ws, self.cfg, {"claude", "antigravity"})
        self.assertEqual(self.read(".codex/config.toml"), before[".codex/config.toml"])
        self.assertEqual(self.js(".codex/hooks.json"), json.loads(before[".codex/hooks.json"]))
        self.assertFalse((self.ws / ".codex/rules").exists())
        self.assertFalse((self.ws / ".codex/agents").exists())
        self.assertTrue((self.ws / ".agents/skills/ob-start/SKILL.md").is_file())  # Antigravity still uses them
        ob_agents.remove_agent("antigravity", self.ws, self.cfg, {"claude"})
        self.assertEqual(self.js(".agents/hooks.json"), {"team": {"PreToolUse": []}})
        self.assertFalse((self.ws / ".agents/skills").exists())
        self.assertFalse((self.ws / ".agents/rules").exists())
        self.assertFalse((self.ws / ".agents/agents").exists())
        ob_agents.remove_agent("claude", self.ws, self.cfg, set())
        self.assertEqual(self.js(".claude/settings.local.json"), json.loads(before[".claude/settings.local.json"]))
        self.assertEqual(self.read("CLAUDE.local.md"), "mine\n")
        self.assertFalse((self.ws / ".claude/skills").exists())
        self.assertFalse((self.ws / ".claude/agents").exists())
        self.assertEqual(self.js(".openbravo-kit/run/installed.json"), {})

    def v2_claude(self):
        """settings.local.json + CLAUDE.local.md as v2 (or install.py's own merge) left them: every kit value present."""
        (self.ws / ".claude").mkdir()
        cmd = lambda e: ob_agents.hook_command("claude", e)
        hooks = {ev: [{"matcher": m, "hooks": [{"type": "command", "command": cmd(a)}]}] for ev, m, a in ob_agents.CLAUDE_HOOKS}
        (self.ws / ".claude/settings.local.json").write_text(json.dumps({"permissions": {
            "allow": ["Bash(npm test)", "Bash(python3 .openbravo-kit/bin/old.py:*)"] + ob_agents.ALLOW,  # + a stale kit line
            "additionalDirectories": ["/mine", str(self.repo_a), str(self.repo_b)]}, "hooks": hooks}))
        (self.ws / "CLAUDE.local.md").write_text("@my-notes.md\n" + "".join(l + "\n" for l in ob_agents.IMPORTS))

    def test_remove_claude_after_v2(self):
        self.v2_claude()
        self.assertTrue(self.install("claude")[0])
        ob_agents.remove_agent("claude", self.ws, self.cfg, set())
        self.assertEqual(self.js(".claude/settings.local.json"),
                         {"permissions": {"allow": ["Bash(npm test)"], "additionalDirectories": ["/mine"]}})
        self.assertEqual(self.read("CLAUDE.local.md"), "@my-notes.md\n")

    def test_refresh_drops_adopted_dir(self):
        self.v2_claude()
        self.install("claude")
        del self.cfg["repos"][str(self.repo_b)]
        ob_agents.refresh(self.ws, self.cfg)
        self.assertEqual(self.js(".claude/settings.local.json")["permissions"]["additionalDirectories"],
                         ["/mine", str(self.repo_a)])

    def test_malformed_shared_file_changes_nothing(self):
        for name in ob_agents.AGENTS:
            self.install(name)
        man = self.read(".openbravo-kit/run/installed.json")
        for name, rel, bad in (("claude", ".claude/settings.local.json", "{broken"),
                               ("codex", ".codex/hooks.json", '{"hooks": {"PreToolUse": {"x": 1}}}'),
                               ("antigravity", ".agents/hooks.json", "[1]")):
            with self.subTest(name=name):
                (self.ws / rel).write_text(bad)
                out = "\n".join(ob_agents.remove_agent(name, self.ws, self.cfg, set()))
                self.assertIn(f"fix {rel}", out)
                self.assertEqual(self.read(rel), bad)
                self.assertEqual(self.read(".openbravo-kit/run/installed.json"), man)
                skills = ".claude/skills" if name == "claude" else ".agents/skills"
                self.assertTrue((self.ws / skills / "ob-start/SKILL.md").is_file())
        (self.ws / ".claude/settings.local.json").write_text("{broken")
        ok, out = self.install("claude")
        self.assertFalse(ok)
        self.assertIn("fix .claude/settings.local.json (not valid JSON)", out)
        self.assertEqual(self.read(".claude/settings.local.json"), "{broken")

    def test_remove_deletes_files_it_created(self):
        for name in ob_agents.AGENTS:
            self.install(name)
        for name in ob_agents.AGENTS:
            ob_agents.remove_agent(name, self.ws, self.cfg, set())
        for p in (".claude", ".codex", ".agents", "CLAUDE.local.md"):
            self.assertFalse((self.ws / p).exists(), p)

    def test_remove_keeps_user_modified_file(self):
        self.install("codex")
        skill = self.ws / ".agents/skills/ob-start/SKILL.md"
        skill.write_text("my edits\n")
        out = "\n".join(ob_agents.remove_agent("codex", self.ws, self.cfg, set()))
        self.assertEqual(skill.read_text(), "my edits\n")
        self.assertIn(".agents/skills/ob-start/SKILL.md", out)
        self.assertFalse((self.ws / ".agents/skills/ob-map").exists())

    def test_remove_ignores_user_ob_named_skill(self):
        mine = self.ws / ".agents/skills/ob-mytool/SKILL.md"
        mine.parent.mkdir(parents=True)
        mine.write_text("mine\n")
        self.install("antigravity")
        ob_agents.remove_agent("antigravity", self.ws, self.cfg, set())
        self.assertEqual(mine.read_text(), "mine\n")
        self.assertFalse((self.ws / ".agents/skills/ob-start").exists())

    def test_install_agent_idempotent(self):
        def snapshot():
            return {str(p.relative_to(self.ws)): p.read_bytes() for p in self.ws.rglob("*")
                    if p.is_file() and ".git/objects" not in str(p) and "__pycache__" not in str(p)}
        for name in ob_agents.AGENTS:
            self.install(name)
        first = snapshot()
        for name in ob_agents.AGENTS:
            self.install(name)
        ob_agents.refresh(self.ws, self.cfg)
        self.assertEqual(snapshot(), first)

    def test_local_paths(self):
        self.assertIn(".codex/config.toml", ob_agents.local_paths("codex"))
        self.assertIn(".agents/skills/ob-*/", ob_agents.local_paths("antigravity"))
        self.assertIn("CLAUDE.local.md", ob_agents.local_paths("claude"))

    def test_registry(self):
        reg = self.home / ".config/openbravo-kit/instances.json"
        (self.ws / ".openbravo-kit/config.json").write_text(json.dumps(self.cfg))
        ob_agents.register_instance(self.ws)
        ob_agents.register_instance(self.ws)
        self.assertEqual(json.loads(reg.read_text()), [str(self.ws)])
        self.assertEqual(ob_hook.find_project(str(self.repo_a), []), self.ws)
        ob_agents.unregister_instance(self.ws)
        self.assertEqual(json.loads(reg.read_text()), [])


    # ---- browser servers
    def browser(self, **kw):
        self.cfg["browser"] = {"enabled": True, "npx": "/opt/node/bin/npx", "pos": {"choice": "old"},
                               "pos_executable": "/opt/pw/chrome-old", "backoffice_executable": "/opt/pw/chrome", **kw}

    def test_browser_off_writes_nothing(self):
        self.install("claude")
        self.assertFalse((self.ws / ".mcp.json").exists())
        s = self.js(".claude/settings.local.json")
        self.assertNotIn("enabledMcpjsonServers", s)
        self.assertFalse([a for a in s["permissions"]["allow"] if a.startswith("mcp__")])
        self.assertEqual({ev: len(g) for ev, g in s["hooks"].items()}, {"PreToolUse": 1, "PostToolUse": 1, "SessionStart": 1})
        self.assertNotIn("enabledMcpjsonServers", self.js(ob_agents.MANIFEST)["claude"]["entries"][".claude/settings.local.json"])
        self.assertNotIn(".mcp.json", self.js(ob_agents.MANIFEST)["claude"]["entries"])
        self.assertNotIn(".mcp.json", (self.ws / ".git/info/exclude").read_text())

    def test_mcp_json_excluded_only_while_kit_uses_it(self):
        self.browser()
        self.install("claude")
        excl = lambda: (self.ws / ".git/info/exclude").read_text()
        self.assertIn("/.mcp.json", excl())
        ob_agents.remove_agent("claude", self.ws, self.cfg, set())
        self.assertNotIn(".mcp.json", excl())

    def test_claude_mcp_written_and_removed(self):
        self.browser()
        (self.ws / ".mcp.json").write_text(json.dumps({"mcpServers": {"mine": {"command": "x"}}}))
        self.install("claude")
        m = self.js(".mcp.json")["mcpServers"]
        self.assertEqual(set(m), {"mine", "ob-browser", "ob-pos-browser"})
        self.assertEqual(m["ob-browser"]["command"], "/opt/node/bin/npx")
        s = self.js(".claude/settings.local.json")
        self.assertEqual(s["enabledMcpjsonServers"], ["ob-browser", "ob-pos-browser"])
        self.assertIn("mcp__ob-browser__browser_navigate", s["permissions"]["allow"])
        self.assertNotIn("mcp__ob-browser__browser_evaluate", s["permissions"]["allow"])
        for ev in ("PreToolUse", "PostToolUse"):
            self.assertIn(ob_agents.BROWSER_MATCHER, [g.get("matcher") for g in s["hooks"][ev]])
        first = {r: (self.ws / r).read_bytes() for r in (".mcp.json", ".claude/settings.local.json")}
        self.install("claude")
        self.assertEqual(first, {r: (self.ws / r).read_bytes() for r in first})
        ob_agents.remove_agent("claude", self.ws, self.cfg, set())
        self.assertEqual(self.js(".mcp.json"), {"mcpServers": {"mine": {"command": "x"}}})
        self.assertFalse((self.ws / ".claude/settings.local.json").exists())

    def test_claude_mcp_file_deleted_when_only_kit(self):
        self.browser()
        self.install("claude")
        ob_agents.remove_agent("claude", self.ws, self.cfg, set())
        self.assertFalse((self.ws / ".mcp.json").exists())

    def test_pos_server_only_when_old(self):
        self.browser(pos={"choice": "current"})
        self.assertEqual(list(ob_agents.browser_servers(self.ws, self.cfg)), ["ob-browser"])
        self.browser(pos={"choice": "none"})
        self.assertEqual(list(ob_agents.browser_servers(self.ws, self.cfg)), ["ob-browser"])
        self.browser(pos_executable="")
        self.assertEqual(list(ob_agents.browser_servers(self.ws, self.cfg)), ["ob-browser"])
        self.browser()
        self.assertEqual(list(ob_agents.browser_servers(self.ws, self.cfg)), ["ob-browser", "ob-pos-browser"])
        self.cfg["browser"]["enabled"] = False
        self.assertEqual(ob_agents.browser_servers(self.ws, self.cfg), {})

    def test_disable_removes_kit_entries_only(self):
        self.browser()
        (self.ws / ".mcp.json").write_text(json.dumps({"mcpServers": {"mine": {"command": "x"}}}))
        self.install("claude")
        self.cfg["browser"]["enabled"] = False
        ob_agents.refresh(self.ws, self.cfg)
        self.assertEqual(list(self.js(".mcp.json")["mcpServers"]), ["mine"])
        s = self.js(".claude/settings.local.json")
        self.assertNotIn("enabledMcpjsonServers", s)
        self.assertFalse([a for a in s["permissions"]["allow"] if a.startswith("mcp__")])
        self.assertEqual({ev: len(g) for ev, g in s["hooks"].items()}, {"PreToolUse": 1, "PostToolUse": 1, "SessionStart": 1})

    def test_user_server_with_kit_name_is_not_overwritten(self):
        self.browser()
        (self.ws / ".mcp.json").write_text(json.dumps({"mcpServers": {"ob-browser": {"command": "mine"}}}))
        ok, out = self.install("claude")
        self.assertTrue(ok)
        self.assertIn("already defines ob-browser", out)
        self.assertEqual(self.js(".mcp.json")["mcpServers"]["ob-browser"], {"command": "mine"})

    def test_tracked_mcp_json_refused(self):
        self.browser()
        self.commit(".mcp.json", '{"mcpServers": {}}\n')
        ok, out = self.install("claude")
        self.assertTrue(ok)  # the browser is optional: the rest of Claude's layer is installed
        self.assertIn(".mcp.json is tracked in git", out)
        self.assertIn("claude mcp add --scope local -e PATH=/opt/node/bin:/usr/local/bin:/usr/bin:/bin ob-browser -- /opt/node/bin/npx -y", out)
        self.assertEqual(self.js(".mcp.json"), {"mcpServers": {}})

    def test_user_playwright_untouched(self):
        claude_json = self.home / ".claude.json"
        claude_json.write_text('{"mcpServers": {"playwright": {"command": "npx"}}}\n')
        before = claude_json.read_bytes()
        self.browser()
        self.install("claude")
        ob_agents.remove_agent("claude", self.ws, self.cfg, set())
        self.assertEqual(claude_json.read_bytes(), before)

    def test_upgrade_old_matcher_gets_browser_group(self):
        self.install("claude")
        self.browser()
        s = self.js(".claude/settings.local.json")
        old = {"matcher": "Edit|Write|Bash", "hooks": s["hooks"]["PreToolUse"][0]["hooks"]}  # an older kit's matcher
        s["hooks"]["PreToolUse"] = [old]
        (self.ws / ".claude/settings.local.json").write_text(json.dumps(s))
        self.install("claude")
        pre = self.js(".claude/settings.local.json")["hooks"]["PreToolUse"]
        self.assertEqual([g["matcher"] for g in pre],
                         ["Edit|Write|MultiEdit|NotebookEdit|Bash", ob_agents.BROWSER_MATCHER])
        cmds = [(g["matcher"], h["command"]) for g in pre for h in g["hooks"]]
        self.assertEqual(len(cmds), len(set(cmds)))

    def test_upgrade_from_single_group_keeps_user_hooks(self):
        self.install("claude")
        self.browser()
        s = self.js(".claude/settings.local.json")
        s["hooks"]["PreToolUse"].insert(0, {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo hi"}]})
        (self.ws / ".claude/settings.local.json").write_text(json.dumps(s))
        self.install("claude")
        pre = self.js(".claude/settings.local.json")["hooks"]["PreToolUse"]
        self.assertEqual([g["matcher"] for g in pre],
                         ["Bash", "Edit|Write|MultiEdit|NotebookEdit|Bash", ob_agents.BROWSER_MATCHER])

    def test_refresh_follows_port(self):
        self.browser()
        self.install("claude")
        self.assertIn("http://localhost:8080", self.read(".mcp.json"))
        conf = self.t / "tomcat/conf"
        conf.mkdir(parents=True)
        (conf / "server.xml").write_text('<Server><Connector port="8090" protocol="HTTP/1.1"/></Server>')
        ob_agents.refresh(self.ws, self.cfg)
        args = self.js(".mcp.json")["mcpServers"]["ob-browser"]["args"]
        self.assertEqual(args[args.index("--allowed-origins") + 1], "http://localhost:8090")

    def test_mode_switch_refreshes(self):
        import ob_deploy
        from argparse import Namespace
        self.install("claude")
        calls = []
        old = (ob_deploy.HERE, ob_deploy.live_runtime, ob_agents.refresh)
        ob_deploy.HERE = self.ws / ".openbravo-kit"
        ob_deploy.live_runtime = lambda c: {"owner": "standalone", "kit_tomcat_running": False,
                                            "eclipse_server_running": False}
        ob_agents.refresh = lambda ws, cfg: calls.append((ws, cfg["server_mode"])) or []
        try:
            self.assertEqual(ob_deploy.cmd_mode(dict(self.cfg), Namespace(mode="eclipse")), 0)
        finally:
            ob_deploy.HERE, ob_deploy.live_runtime, ob_agents.refresh = old
        self.assertEqual(calls, [(self.ws, "eclipse")])

    def test_codex_user_ob_browser_table_conflicts(self):
        for text in ('[mcp_servers.ob-browser]\ncommand = "x"\n', '[mcp_servers."ob-pos-browser"]\ncommand = "x"\n',
                     'mcp_servers.ob-browser.command = "x"\n'):
            self.assertTrue(ob_agents.codex_conflicts(text), text)
        self.assertFalse(ob_agents.codex_conflicts('[mcp_servers.mine]\ncommand = "x"\n'))

    def test_users_own_mcp_exclude_line_survives(self):
        excl = self.ws / ".git/info/exclude"
        excl.write_text(excl.read_text() + "/.mcp.json\n")
        self.browser()
        self.install("claude")
        self.install("claude")
        ob_agents.remove_agent("claude", self.ws, self.cfg, set())
        self.assertIn("/.mcp.json", excl.read_text().splitlines())

    def test_codex_inline_mcp_servers_conflict(self):
        for text in ('mcp_servers = { "ob-browser" = { command = "x" } }\n', "mcp_servers = { ob-pos-browser = {} }\n"):
            self.assertEqual(len(ob_agents.codex_conflicts(text)), 1, text)
        self.assertEqual(ob_agents.codex_conflicts('mcp_servers = { mine = {} }\n'), [])

    def test_codex_nested_spellings_conflict(self):
        for text in ('[mcp_servers]\nob-browser = { command = "x" }\n', '[mcp_servers]\n"ob-browser".command = "x"\n',
                     "[mcp_servers]\n'ob-pos-browser' = {}\n"):
            self.assertEqual(len(ob_agents.codex_conflicts(text)), 1, text)
        self.assertEqual(ob_agents.codex_conflicts('[mcp_servers]\nmine = {}\n[other]\nob-browser = 1\n'), [])
        self.assertEqual(len(ob_agents.codex_conflicts('[mcp_servers.ob-browser]\ncommand = "x"\n')), 1)

    def test_browser_hook_asks_when_kit_missing(self):
        self.browser()
        self.install("claude")
        groups = self.js(".claude/settings.local.json")["hooks"]
        shutil.rmtree(self.ws / ".openbravo-kit/bin")
        run = lambda g: subprocess.run(["sh", "-c", g["hooks"][0]["command"].replace(
            "$CLAUDE_PROJECT_DIR", str(self.ws))], capture_output=True, text=True).stdout
        by = {g["matcher"]: g for g in groups["PreToolUse"]}
        out = json.loads(run(by[ob_agents.BROWSER_MATCHER]))["hookSpecificOutput"]
        self.assertEqual((out["hookEventName"], out["permissionDecision"]), ("PreToolUse", "ask"))
        self.assertEqual(run(by["Edit|Write|MultiEdit|NotebookEdit|Bash"]), "")
        post = [g for g in groups["PostToolUse"] if g["matcher"] == ob_agents.BROWSER_MATCHER][0]
        self.assertEqual(run(post), "")

    def test_codex_block_has_browser(self):
        self.browser(codex_unguarded=True)
        ok, out = self.install("codex")
        self.assertTrue(ok, out)
        t = self.read(".codex/config.toml")
        self.assertIn("[mcp_servers.ob-browser]", t)
        self.assertIn("[mcp_servers.ob-pos-browser]", t)
        self.assertIn('env_vars = ["DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY"]', t)
        self.assertIn('PATH = "/opt/node/bin:', t)
        self.assertIn(json.dumps(str(self.ws.resolve() / ".openbravo-kit/browser/out-ob-browser")), t)  # the instance's
        self.assertEqual(t.count("# >>> openbravo-kit"), 1)
        self.install("codex")  # a second install: the block is replaced, not repeated, and no conflict with itself
        self.assertEqual(self.read(".codex/config.toml"), t)
        ob_agents.remove_agent("codex", self.ws, self.cfg, set())
        self.assertFalse((self.ws / ".codex/config.toml").exists())

    def test_codex_no_browser_by_default(self):
        self.browser()
        self.install("codex")
        self.assertNotIn("mcp_servers", self.read(".codex/config.toml"))


if __name__ == "__main__":
    unittest.main()
