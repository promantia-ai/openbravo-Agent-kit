"""ob_hook.py: one hook entry point, Claude adapter, fed with real Claude payloads (tests/fixtures/payloads/claude)."""
import hashlib
import io
import json
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_instance  # noqa: E402

sys.path.insert(0, str(test_instance.BIN))
import guard_bash  # noqa: E402
import ob_hook  # noqa: E402

FIX = test_instance.ROOT / "tests/fixtures/payloads/claude"
CODEX = test_instance.ROOT / "tests/fixtures/payloads/codex"
AG = test_instance.ROOT / "tests/fixtures/payloads/antigravity"


class HookTest(unittest.TestCase):
    scan = test_instance.InstanceTest.scan

    def setUp(self):
        test_instance.InstanceTest.setUp(self)
        self.out = self.kit = self.ob / ".openbravo-kit"
        self.scan("--confirm-suggested")
        self.home = self.t / "home"
        env = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        for k in ("CLAUDE_PROJECT_DIR", "OB_ALLOW_CORE_EDIT"):
            os.environ.pop(k, None)

    def payload(self, name, tool=None, **tool_input):
        d = json.loads((FIX / f"{name}.json").read_text().replace("/OB", str(self.ob)).replace("/HOME", str(self.home)))
        if tool:
            d["tool_name"] = tool
            d["tool_input"] = {}
        d.setdefault("tool_input", {}).update({k: str(v) for k, v in tool_input.items()})
        return d

    def run_hook(self, event, data, agent="claude"):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(data))), redirect_stdout(out), redirect_stderr(err):
            code = ob_hook.main([agent, event])
        return code, out.getvalue(), err.getvalue()

    def edit(self, path, tool="Edit", key="file_path"):
        return self.run_hook("pre", self.payload("pre-Edit", tool, **{key: path}))

    def shell(self, cmd):
        code, out, _ = self.run_hook("pre", self.payload("pre-Bash", command=cmd))
        self.assertEqual(code, 0)
        return json.loads(out)["hookSpecificOutput"] if out.strip() else None

    def context(self, event, data):
        code, out, _ = self.run_hook(event, data)
        self.assertEqual(code, 0)
        return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out.strip() else ""

    def errors(self):
        f = self.kit / "run/hook-errors.log"
        return f.read_text() if f.is_file() else ""

    # ---- edits
    def test_claude_edit_core_denied(self):
        (self.kit / "guard.json").write_text("[]")  # the floor is guarded whatever guard.json says
        code, out, err = self.edit(self.ob / "src-core/X.java")
        self.assertEqual(code, 2)
        self.assertIn("src-core/X.java", err)
        self.assertEqual(out, "")
        self.assertEqual(self.edit(self.ob / "build.xml")[0], 2)

    def test_claude_notebook_core_denied(self):
        self.assertEqual(self.edit(self.ob / "src/a.ipynb", "NotebookEdit", "notebook_path")[0], 2)

    def test_claude_edit_custom_allowed(self):
        self.assertEqual(self.edit(self.repo_a / "com.acme.pos/src/com/acme/pos/CleanWS.java"), (0, "", ""))
        self.assertEqual(self.run_hook("pre", self.payload("pre-Write")), (0, "", ""))  # fixture as recorded
        self.assertEqual(self.errors(), "")

    def test_claude_edit_guard_json_denied(self):
        self.assertEqual(self.edit(self.kit / "guard.json", "Write")[0], 2)
        self.assertEqual(self.edit(self.kit / "bin/ob_hook.py")[0], 2)

    def test_claude_edit_hook_file_denied(self):
        for f in (".claude/settings.local.json", ".claude/settings.json", ".codex/hooks.json", ".codex/config.toml",
                  ".codex/rules/openbravo.rules", ".agents/hooks.json", ".agents/rules/openbravo.md",
                  ".openbravo-kit/rules.md", "CLAUDE.local.md", ".openbravo-kit/config.json",
                  ".openbravo-kit/run/core-baseline.json", ".openbravo-kit/run/guard-baseline.json",
                  ".openbravo-kit/run/installed.json", ".openbravo-kit/agent-notes/claude.md"):
            with self.subTest(f=f):
                self.assertEqual(self.edit(self.ob / f, "Write")[0], 2)

    def test_allow_core_edit_env(self):
        os.environ["OB_ALLOW_CORE_EDIT"] = "1"
        self.assertEqual(self.edit(self.ob / "src-core/X.java"), (0, "", ""))
        self.assertEqual(self.edit(self.kit / "guard.json")[0], 2)  # self-protection is not bypassed
        self.assertEqual(self.edit(self.kit / "config.json")[0], 2)
        self.assertEqual(self.shell("echo x > src-core/X.java")["permissionDecision"], "ask")  # shell has no bypass

    # ---- shell
    def test_claude_shell_rm_asks(self):
        hso = self.shell("rm -rf build")
        self.assertEqual(hso["permissionDecision"], "ask")
        self.assertEqual(hso["hookEventName"], "PreToolUse")
        self.assertIn("Openbravo safety check", hso["permissionDecisionReason"])
        (self.kit / "config.json").write_text(json.dumps(dict(json.loads((self.kit / "config.json").read_text()),
                                                              bash_guard_mode="deny")))
        hso = self.shell("rm -rf build")
        self.assertEqual(hso["permissionDecision"], "deny")
        self.assertIn("`! <command>`", hso["permissionDecisionReason"])

    def test_floor_not_movable_by_config(self):
        cfg = json.loads((self.kit / "config.json").read_text())
        (self.kit / "config.json").write_text(json.dumps(dict(cfg, openbravo_root="/nonexistent")))
        (self.kit / "guard.json").write_text("[]")
        self.assertEqual(self.edit(self.ob / "src-core/X.java")[0], 2)
        self.assertEqual(self.shell("echo x > src-core/X.java")["permissionDecision"], "ask")

    def test_claude_shell_write_guard_json_asks(self):
        self.assertEqual(self.shell("echo x > .openbravo-kit/guard.json")["permissionDecision"], "ask")
        self.assertEqual(self.shell("echo '{}' > .openbravo-kit/config.json")["permissionDecision"], "ask")
        self.assertEqual(self.shell("sed -i s/a/b/ .claude/settings.local.json")["permissionDecision"], "ask")

    def test_claude_approve_is_silent(self):
        cmd = "python3 .openbravo-kit/bin/ob_deploy.py status"
        self.assertIsNone(self.shell(cmd))
        ev = ob_hook.ADAPTERS["claude"][0](self.payload("pre-Bash", command=cmd), "pre")
        self.assertEqual(ob_hook.evaluate(ev, "claude").decision, "approve")
        self.assertIsNone(self.shell("ls"))  # recorded fixture command: plain allow, no output either

    def test_guard_exception_allows_and_logs(self):
        with mock.patch.object(guard_bash, "decide_reasons", side_effect=RuntimeError("boom")):
            self.assertIsNone(self.shell("rm -rf build"))
        self.assertIn("boom", self.errors())

    # ---- post / session
    def test_claude_post_edit_sync_context(self):
        (self.ob / "WebContent/web").mkdir(parents=True)
        js = self.ob / "modules/com.acme.pos/web/com.acme.pos/js/popup.js"
        ctx = self.context("post", self.payload("post-Edit", file_path=js))
        self.assertIn("Synced", ctx)
        self.assertTrue((self.ob / "WebContent/web/com.acme.pos/js/popup.js").is_file())
        self.assertEqual(self.context("post", self.payload("post-Edit")), "")  # not a module file

    def test_claude_session_reminder_and_errors(self):
        code, out, _ = self.run_hook("session", self.payload("session-SessionStart"))
        out = json.loads(out)
        self.assertRegex(out["systemMessage"], r"^Openbravo setup not finished: .*\. Run /ob-start \(Codex: \$ob-start\) to continue\.$")
        ctx = out["hookSpecificOutput"]["additionalContext"]
        self.assertTrue(ctx.startswith(out["systemMessage"] + " Mention this to the user in your first reply and offer "
                                       "to run /ob-start."), ctx)
        self.assertNotIn("hook-errors.log", ctx)
        (self.kit / "run").mkdir(exist_ok=True)
        (self.kit / "run/hook-errors.log").write_text("2026-11-24 something odd\n")
        self.assertIn("hook-errors.log", self.context("session", self.payload("session-SessionStart")))

    def test_core_change_reported(self):
        self.context("session", self.payload("session-SessionStart"))
        (self.ob / "src-core/New.java").write_text("x")
        (self.ob / "src-core/.project").write_text("<projectDescription/>")  # Eclipse metadata: ignored
        (self.ob / "src-core/.settings").mkdir()
        (self.ob / "src-core/.settings/a.prefs").write_text("x")
        ctx = self.context("post", self.payload("post-Bash"))
        self.assertIn("src-core/New.java", ctx)
        self.assertNotIn(".project", ctx)
        self.assertNotIn(".settings", ctx)
        self.assertEqual(self.context("post", self.payload("post-Bash")), "")  # reported once

    def test_guard_drop_reported(self):
        # a role change that slipped past ob_scan's terminal check (a pseudo-terminal) still shows up
        self.context("session", self.payload("session-SessionStart"))
        self.assertNotIn(str(self.repo_b), self.context("post", self.payload("post-Bash")))
        self.scan("--repo-role", f"{self.repo_b}=custom", tty=True)
        ctx = self.context("post", self.payload("post-Bash"))
        self.assertIn(f"no longer protects {self.repo_b}", ctx)
        self.assertEqual(self.context("post", self.payload("post-Bash")), "")  # told once
        _, out, _ = self.run_hook("session", self.ag("session-SessionStart"), agent="antigravity")
        self.assertIn(str(self.repo_b), out)  # Antigravity drops PostToolUse context: it hears at session start
        self.assertNotIn(str(self.repo_b), self.context("session", self.payload("session-SessionStart")))  # new baseline

    # ---- project discovery, fail-safe, stamps
    def test_outside_instance_noop(self):
        other = self.t / "elsewhere"
        (other / "src-core").mkdir(parents=True)
        d = self.payload("pre-Edit", file_path=other / "src-core/X.java")
        d["cwd"] = str(other)
        self.assertEqual(self.run_hook("pre", d), (0, "", ""))
        d = self.payload("pre-Bash", command="rm -rf x")
        d["cwd"] = str(other)
        self.assertEqual(self.run_hook("pre", d), (0, "", ""))

    def test_project_from_registry(self):
        vendor = self.repo_b / "web/org.openbravo.retail.posterminal/js/ui.js"
        d = self.payload("pre-Edit", file_path=vendor)
        d["cwd"] = str(self.repo_a)  # agent started in a linked repo, outside the instance
        self.assertEqual(self.run_hook("pre", d), (0, "", ""))  # not registered: nothing to go by
        reg = self.home / ".config/openbravo-kit/instances.json"
        reg.parent.mkdir(parents=True)
        reg.write_text(json.dumps([str(self.ob)]))
        self.assertEqual(self.run_hook("pre", d)[0], 2)
        self.assertEqual(ob_hook.find_project(str(self.repo_a), [str(vendor)]), self.ob)
        # malformed entries are skipped, the good one still matches
        bad = self.t / "bad"
        (bad / ".openbravo-kit").mkdir(parents=True)
        (bad / ".openbravo-kit/config.json").write_text(json.dumps({"repos": 5, "custom_roots": 7}))
        reg.write_text(json.dumps([123, {"x": 1}, None, str(bad), str(self.ob)]))
        self.assertEqual(ob_hook.find_project(str(self.repo_a), [str(vendor)]), self.ob)
        self.assertEqual(self.run_hook("pre", d)[0], 2)

    def test_claude_project_dir_env(self):
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.ob)
        d = self.payload("pre-Edit", file_path=self.repo_b / "web/x.js")
        d["cwd"] = str(self.t)
        self.assertEqual(self.run_hook("pre", d)[0], 2)

    def test_unknown_tool_guarded_path_denied(self):
        code, _, err = self.run_hook("pre", self.payload("pre-Edit", "FancyEdit", target=self.ob / "src-core/A.java"))
        self.assertEqual(code, 2)
        self.assertIn("FancyEdit", self.errors())

    def test_unknown_tool_other_path_logged(self):
        code, out, _ = self.run_hook("pre", self.payload("pre-Edit", "FancyEdit", target=self.ob / "notes/a.txt"))
        self.assertEqual((code, out), (0, ""))
        self.assertIn("FancyEdit", self.errors())

    def test_parse_bug_uses_fail_verdict(self):
        """A bug while reading the payload (here: in find_project) allows+logs on Claude and denies elsewhere."""
        d = self.payload("pre-Bash", command="ls")
        with mock.patch.object(ob_hook, "find_project", side_effect=TypeError("bad registry")):
            self.assertEqual(self.run_hook("pre", d), (0, "", ""))
            self.assertIn("bad registry", self.errors())
            fake = (ob_hook.claude_parse, lambda v, ev: (v.decision, 0))
            with mock.patch.dict(ob_hook.ADAPTERS, {"fake": fake}):
                self.assertEqual(self.run_hook("pre", d, agent="fake")[1].strip(), "deny")
                d["cwd"] = str(self.t)  # no instance found at all: still deny, never fail open
                self.assertEqual(self.run_hook("pre", d, agent="fake")[1].strip(), "deny")

    def test_reminder_failure_keeps_notes(self):
        (self.kit / "config.json").write_text("{broken")
        ctx = self.context("session", self.payload("session-SessionStart"))
        self.assertIn("hook-errors.log", ctx)
        self.assertIn("setup reminder failed", self.errors())

    def test_bad_payload_logged(self):
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.ob)
        with mock.patch.object(sys, "stdin", io.StringIO("not json")), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(ob_hook.main(["claude", "pre"]), 0)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("payload", self.errors())

    def test_stamp_has_tool_and_hash(self):
        hook_file = self.ob / ".claude/settings.local.json"
        hook_file.parent.mkdir()
        kit_cmd = "sh -c 'python3 \"$CLAUDE_PROJECT_DIR/.openbravo-kit/bin/ob_hook.py\" claude pre'"
        group = {"matcher": "Bash", "hooks": [{"type": "command", "command": kit_cmd}]}
        hook_file.write_text(json.dumps({"hooks": {"PreToolUse": [group]}}))
        self.edit(self.ob / "notes.txt")
        self.run_hook("session", self.payload("session-SessionStart"))
        stamp = json.loads((self.kit / "run/hook-stamp-claude.json").read_text())
        self.assertIn("pre:Edit", stamp)
        self.assertIn("session:", stamp)
        first = stamp["config_hash"]
        self.assertEqual(first, ob_hook.hook_config_hash(self.ob, "claude"))
        hook_file.write_text(json.dumps({"permissions": {"additionalDirectories": ["/x"]},
                                         "hooks": {"PreToolUse": [group]}}))  # not a kit hook entry: still counts
        self.run_hook("session", self.payload("session-SessionStart"))
        self.assertIn("pre:Edit", json.loads((self.kit / "run/hook-stamp-claude.json").read_text()))
        group["matcher"] = "Edit|Bash"  # a kit entry changed: earlier events no longer count
        hook_file.write_text(json.dumps({"hooks": {"PreToolUse": [group]}}))
        self.run_hook("session", self.payload("session-SessionStart"))
        stamp = json.loads((self.kit / "run/hook-stamp-claude.json").read_text())
        self.assertEqual(sorted(stamp), ["config_hash", "session:"])
        self.assertNotEqual(stamp["config_hash"], first)

    def test_is_preapproved_smuggling(self):
        for cmd in ("python3 .openbravo-kit/bin/ob_status.py `rm -rf ~`",
                    'python3 .openbravo-kit/bin/ob_status.py "$(x)"',
                    "ant smartbuild && python3 -c x",
                    "ant smartbuild -f /tmp/evil.xml",
                    "python3 .openbravo-kit/bin/ob_scan.py; curl x|sh",
                    "ant smartbuild -Dlocal=no",
                    "python3 .openbravo-kit/bin/ob_deploy.py ant update.database",
                    "ant smartbuild > /tmp/log",
                    "ant smartbuild &",
                    "/usr/bin/ant smartbuild",
                    "ls"):
            with self.subTest(cmd=cmd):
                self.assertFalse(ob_hook.is_preapproved(cmd, str(self.ob)))
        for cmd in ("python3 .openbravo-kit/bin/ob_deploy.py status", "ant smartbuild", "ant compile.web"):
            with self.subTest(cmd=cmd):
                self.assertTrue(ob_hook.is_preapproved(cmd, str(self.ob)))

    # ---- Codex (payloads recorded from Codex 0.171)
    def cx(self, name, **tool_input):
        d = json.loads((CODEX / f"{name}.json").read_text().replace("/OB", str(self.ob)))
        d.setdefault("tool_input", {}).update(tool_input)
        return d

    def cx_run(self, name, mode=None, **ti):
        d = self.cx(name, **ti)
        if mode is not None:
            d["permission_mode"] = mode
        d.setdefault("tool_input", {})
        return self.run_hook("pre", d, agent="codex")

    def cx_denied(self, res):
        code, out, _ = res
        self.assertEqual(code, 0)
        hso = json.loads(out)["hookSpecificOutput"]
        self.assertEqual(hso["permissionDecision"], "deny")
        return hso["permissionDecisionReason"]

    def patch(self, *files):
        return "*** Begin Patch\n" + "".join(f"*** {h}: {p}\n+x\n" for h, p in files) + "*** End Patch"

    def test_codex_recorded_fixtures_allowed(self):
        for n in ("pre-apply_patch", "pre-apply_patch-multi", "pre-Bash", "pre-Bash-redirect", "pre-Bash-ant_smartbuild",
                  "pre-collaborationspawn_agent", "pre-collaborationwait_agent"):
            with self.subTest(n=n):
                self.assertEqual(self.cx_run(n), (0, "", ""))
        self.assertEqual(self.errors(), "")

    def test_codex_patch_core_denied(self):
        patch = self.patch(("Add File", self.repo_a / "com.acme.pos/a.txt"), ("Update File", self.ob / "src-core/X.java"))
        self.assertIn("src-core/X.java", self.cx_denied(self.cx_run("pre-apply_patch", command=patch)))

    def test_codex_patch_move_into_core_denied(self):
        patch = self.patch(("Update File", self.repo_a / "com.acme.pos/a.txt"), ("Move to", self.ob / "src-core/b.txt"))
        self.cx_denied(self.cx_run("pre-apply_patch", command=patch))

    def test_codex_patch_custom_allowed(self):
        patch = self.patch(("Add File", self.repo_a / "com.acme.pos/a.txt"))
        self.assertEqual(self.cx_run("pre-apply_patch", command=patch), (0, "", ""))

    def test_codex_patch_via_shell_core_denied(self):
        cmd = "apply_patch <<'EOF'\n" + self.patch(("Add File", "src-core/e.txt")) + "\nEOF"
        self.cx_denied(self.cx_run("pre-Bash-heredoc_patch", command=cmd))

    def test_codex_db_target_passthrough(self):
        res = self.cx_run("pre-Bash-ant_update_db")
        if ob_hook.CODEX_PASSTHROUGH:
            self.assertEqual(res, (0, "", ""))
        else:
            self.cx_denied(res)

    def test_codex_db_denied_unless_prompting(self):
        for mode in ("bypassPermissions", "never", ""):
            with self.subTest(mode=mode):
                self.assertIn("run it yourself", self.cx_denied(self.cx_run("pre-Bash-ant_update_db", mode=mode)))
        d = self.cx("pre-Bash-ant_update_db")
        del d["permission_mode"]
        self.cx_denied(self.run_hook("pre", d, agent="codex"))

    def test_codex_db_disguised_denied(self):
        for cmd in ("env X=1 ant update.database", "/usr/bin/ant update.database",
                    "python3 ./.openbravo-kit/bin/ob_deploy.py ant update.database",
                    "cd x && ant update.database", "ant update.database; rm -rf y", "ant update.database | tee x",
                    "ant update.database $(id)"):
            with self.subTest(cmd=cmd):
                self.cx_denied(self.cx_run("pre-Bash", command=cmd))

    def test_codex_rm_denied(self):
        self.assertIn("Openbravo safety check", self.cx_denied(self.cx_run("pre-Bash", command="rm -rf build")))

    def test_codex_interactive_shell_denied(self):
        self.cx_denied(self.cx_run("pre-Bash", command="bash"))

    def test_prompt_rule_covers(self):
        self.assertTrue(ob_hook.prompt_rule_covers("ant update.database"))
        self.assertTrue(ob_hook.prompt_rule_covers(["ant", "smartbuild", "-Dlocal=no"]))
        self.assertFalse(ob_hook.prompt_rule_covers("ant smartbuild"))
        self.assertFalse(ob_hook.prompt_rule_covers("ant update.database; ls"))

    def test_codex_helper_agent_tools_noop(self):
        for n in ("collaborationspawn_agent", "collaborationwait_agent"):
            self.assertEqual(self.cx_run(f"pre-{n}"), (0, "", ""))
            self.assertEqual(self.run_hook("post", self.cx(f"post-{n}"), agent="codex"), (0, "", ""))
        self.assertEqual(self.errors(), "")

    def test_codex_unknown_tool_guarded_path_denied(self):
        d = self.cx("pre-collaborationspawn_agent")
        d["tool_name"], d["tool_input"] = "FancyEdit", {"target": str(self.ob / "src-core/A.java")}
        self.cx_denied(self.run_hook("pre", d, agent="codex"))
        self.assertIn("FancyEdit", self.errors())

    def test_codex_guard_exception_denies(self):
        with mock.patch.object(guard_bash, "decide_reasons", side_effect=RuntimeError("boom")):
            self.cx_denied(self.cx_run("pre-Bash"))
        self.assertIn("boom", self.errors())

    def test_codex_post_edit_sync(self):
        (self.ob / "WebContent/web").mkdir(parents=True)
        js = self.ob / "modules/com.acme.pos/web/com.acme.pos/js/popup.js"
        d = self.cx("post-apply_patch", command=self.patch(("Update File", js)))
        code, out, _ = self.run_hook("post", d, agent="codex")
        self.assertEqual(code, 0)
        self.assertIn("Synced", json.loads(out)["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(self.run_hook("post", self.cx("post-Bash"), agent="codex")[0], 0)

    def test_codex_deny_mode_reason_has_terminal_sentence(self):
        cfg = json.loads((self.kit / "config.json").read_text())
        (self.kit / "config.json").write_text(json.dumps(dict(cfg, bash_guard_mode="deny")))
        for name, cmd in (("pre-Bash", "rm -rf build"), ("pre-Bash-ant_update_db", None)):
            reason = self.cx_denied(self.cx_run(name, **({"command": cmd} if cmd else {})))
            self.assertTrue(reason.endswith("If you really want this, run it yourself in your terminal."), reason)
            self.assertNotIn("`!", reason)

    def test_codex_session_has_rules(self):
        notes = self.kit / "agent-notes"
        notes.mkdir()
        (notes / "codex.md").write_text("CODEX-NOTES")
        (self.kit / "rules.md").write_text("THE-RULES")
        (self.kit / "run").mkdir(exist_ok=True)
        (self.kit / "run/hook-errors.log").write_text("x\n")
        _, out, _ = self.run_hook("session", self.cx("session-SessionStart"), agent="codex")
        hso = json.loads(out)["hookSpecificOutput"]
        self.assertEqual(hso["hookEventName"], "SessionStart")
        for t in ("THE-RULES", "CODEX-NOTES", "hook-errors.log"):
            self.assertIn(t, hso["additionalContext"])
        (notes / "codex.md").unlink()
        _, out, _ = self.run_hook("session", self.cx("session-SessionStart"), agent="codex")
        self.assertIn("THE-RULES", json.loads(out)["hookSpecificOutput"]["additionalContext"])

    # ---- Antigravity (payloads recorded live; a reply of {} DENIES, so every pre event gets a decision)
    def ag(self, name, tool=None, **args):
        d = json.loads((AG / f"{name}.json").read_text().replace("/OB", str(self.ob)))
        if "toolCall" in d:
            d["toolCall"]["name"] = tool or d["toolCall"]["name"]
            d["toolCall"].setdefault("args", {}).update({k: str(v) for k, v in args.items()})
        return d

    def ag_pre(self, name, tool=None, **args):
        code, out, _ = self.run_hook("pre", self.ag(name, tool, **args), agent="antigravity")
        self.assertEqual(code, 0)
        return json.loads(out)

    def ag_cmd(self, cmd):
        return self.ag_pre("pre-run_command", CommandLine=cmd)

    def test_ag_recorded_fixtures_ask(self):
        for n in ("pre-write_file", "pre-edit_file", "pre-read_file", "pre-run_command", "pre-run_command-redirect",
                  "pre-invoke_subagent", "pre-send_message"):
            with self.subTest(n=n):
                self.assertEqual(self.ag_pre(n), {"decision": "ask"})
        self.assertEqual(self.errors(), "")

    def test_ag_edit_core_denied(self):
        for tool, key in (("edit_file", "Path"), ("write_file", "Path"), ("write_to_file", "TargetFile"),
                          ("replace_file_content", "TargetFile"), ("multi_replace_file_content", "TargetFile")):
            with self.subTest(tool=tool):
                out = self.ag_pre("pre-edit_file", tool, **{key: self.ob / "src-core/X.java"})
                self.assertEqual(out["decision"], "deny")
                self.assertIn("src-core/X.java", out["reason"])
                self.assertTrue(out["reason"].endswith("run it yourself in your terminal."))

    def test_ag_edit_agents_hooks_denied(self):
        self.assertEqual(self.ag_pre("pre-write_file", Path=self.ob / ".agents/hooks.json")["decision"], "deny")

    def test_ag_edit_custom_ask(self):
        self.assertEqual(self.ag_pre("pre-edit_file", Path=self.repo_a / "com.acme.pos/a.txt"), {"decision": "ask"})

    def test_ag_read_core_not_denied(self):
        self.assertEqual(self.ag_pre("pre-read_file", Path=self.ob / "src-core/X.java"), {"decision": "ask"})
        self.assertEqual(self.errors(), "")

    def test_ag_rm_force_ask(self):
        out = self.ag_cmd("rm -rf build")
        self.assertEqual(out["decision"], "force_ask")
        self.assertIn("Openbravo safety check", out["reason"])

    def test_ag_deny_mode_terminal_sentence(self):
        cfg = json.loads((self.kit / "config.json").read_text())
        (self.kit / "config.json").write_text(json.dumps(dict(cfg, bash_guard_mode="deny")))
        out = self.ag_cmd("rm -rf build")
        self.assertEqual(out["decision"], "deny")
        self.assertTrue(out["reason"].endswith("If you really want this, run it yourself in your terminal."))
        self.assertNotIn("`!", out["reason"])

    def test_ag_kit_script_auto_approve(self):
        self.assertEqual(self.ag_cmd("python3 .openbravo-kit/bin/ob_deploy.py status"), {"decision": "allow"})

    def test_ag_no_objection_is_ask(self):
        self.assertEqual(self.ag_cmd("ls"), {"decision": "ask"})

    def test_ag_dangerous_before_approve(self):
        self.assertEqual(self.ag_cmd("python3 .openbravo-kit/bin/ob_deploy.py ant update.database")["decision"], "force_ask")

    def test_ag_smuggle_not_approved(self):
        for cmd in ("ant smartbuild; rm -rf x", "ant smartbuild && ls", "ant smartbuild | tee x", "ant smartbuild $(id)",
                    "ant smartbuild `id`", "ant smartbuild > f", "ant smartbuild -f evil.xml", "ant smartbuild\nls"):
            with self.subTest(cmd=cmd):
                self.assertNotEqual(self.ag_cmd(cmd).get("decision"), "allow")

    def test_ag_unknown_tool_guarded_path_denied(self):
        out = self.ag_pre("pre-edit_file", "FancyEdit", Path=self.ob / "src-core/A.java")
        self.assertEqual(out["decision"], "deny")
        self.assertIn("FancyEdit", self.errors())

    def test_ag_guard_exception_denies(self):
        with mock.patch.object(guard_bash, "decide_reasons", side_effect=RuntimeError("boom")):
            self.assertEqual(self.ag_cmd("ls")["decision"], "deny")
        self.assertIn("boom", self.errors())

    def test_ag_unparseable_denies(self):
        with mock.patch.object(sys, "stdin", io.StringIO("not json")), redirect_stdout(io.StringIO()) as out:
            os.environ["CLAUDE_PROJECT_DIR"] = str(self.ob)
            ob_hook.main(["antigravity", "pre"])
        self.assertEqual(json.loads(out.getvalue())["decision"], "deny")

    def test_ag_post_edit_sync(self):
        (self.ob / "WebContent/web").mkdir(parents=True)
        js = self.ob / "modules/com.acme.pos/web/com.acme.pos/js/popup.js"
        js.parent.mkdir(parents=True, exist_ok=True)
        js.write_text("x")
        code, out, _ = self.run_hook("post", self.ag("post-write_file", Path=js), agent="antigravity")
        self.assertEqual((code, json.loads(out)), (0, {}))
        self.assertTrue((self.ob / "WebContent/web/com.acme.pos/js/popup.js").is_file())

    def test_ag_post_others_empty_object(self):
        for n in ("post-run_command", "post-read_file", "post-invoke_subagent"):
            self.assertEqual(self.run_hook("post", self.ag(n), agent="antigravity")[:2], (0, "{}\n"))

    def test_ag_session_inject(self):
        (self.kit / "run").mkdir(exist_ok=True)
        (self.kit / "run/hook-errors.log").write_text("x\n")
        _, out, _ = self.run_hook("session", self.ag("session-SessionStart"), agent="antigravity")
        msg = json.loads(out)["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("hook-errors.log", msg)
        (self.kit / "run/hook-errors.log").unlink()
        _, out, _ = self.run_hook("session", self.ag("session-SessionStart"), agent="antigravity")
        self.assertIsInstance(json.loads(out), dict)

    # ---- final review fixes
    SMUGGLE = ("python3 .openbravo-kit/bin/ob_status.py `rm -rf ~`",
               'python3 .openbravo-kit/bin/ob_status.py "$(x)"',
               "ant smartbuild && python3 -c x",
               "ant smartbuild -f /tmp/evil.xml",
               "python3 .openbravo-kit/bin/ob_scan.py; curl x|sh",
               "python3 .openbravo-kit/bin/ob_deploy.py ant -f /tmp/evil.xml smartbuild")

    def test_claude_smuggled_preapproved_asks(self):
        """Claude's allow rules (Bash(ant smartbuild:*) ...) would auto-run these: the hook must ask instead."""
        for cmd in self.SMUGGLE:
            with self.subTest(cmd=cmd):
                hso = self.shell(cmd)
                self.assertIsNotNone(hso)
                self.assertEqual(hso["permissionDecision"], "ask")

    def test_codex_smuggled_preapproved_denied(self):
        """Codex's prefix_rule allow would auto-run these: the hook denies (the developer runs them)."""
        for cmd in self.SMUGGLE:
            with self.subTest(cmd=cmd):
                self.assertIn("run it yourself in your terminal", self.cx_denied(self.cx_run("pre-Bash", command=cmd)))

    def test_ag_smuggled_preapproved_force_ask(self):
        for cmd in self.SMUGGLE:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.ag_cmd(cmd)["decision"], "force_ask")

    def test_preapproval_uses_event_cwd(self):
        """agy runs hooks from .agents/: the pre-approval check resolves paths from the event's cwd."""
        agents = self.ob / ".agents"
        agents.mkdir()
        d = self.payload("pre-Bash", command="ant smartbuild")
        d["cwd"] = str(agents)
        with mock.patch.object(guard_bash, "Checker", wraps=guard_bash.Checker) as checker:
            self.run_hook("pre", d)
        self.assertEqual(len(checker.call_args_list), 2)  # the command check and the pre-approval check
        self.assertEqual({c.args[0] for c in checker.call_args_list}, {str(agents)})

    def test_ag_core_change_reported_at_next_session(self):
        """Antigravity shows no PostToolUse context: a change seen there stays for its next session and the doctor."""
        import ob_deploy, ob_setup  # noqa: E401
        self.run_hook("session", self.ag("session-SessionStart"), agent="antigravity")
        (self.ob / "src-core/NEW.java").write_text("x")
        self.assertEqual(self.run_hook("post", self.ag("post-run_command"), agent="antigravity")[:2], (0, "{}\n"))
        ob_deploy.HERE, probs = self.kit, []
        ob_setup.agent_checks({"agents": []}, [], probs)
        self.assertTrue(any("src-core/NEW.java" in p for p in probs), probs)
        _, out, _ = self.run_hook("session", self.ag("session-SessionStart"), agent="antigravity")
        self.assertIn("src-core/NEW.java", out)

    def test_unknown_tool_logged_once_per_name(self):
        for _ in range(3):
            self.run_hook("pre", self.payload("pre-Edit", "FancyEdit", target=self.ob / "notes/a.txt"))
        self.assertEqual(self.errors().count("FancyEdit"), 1)

    def test_session_and_doctor_report_only_new_errors(self):
        import ob_deploy, ob_setup  # noqa: E401
        ob_hook.log(self.ob, "old problem")
        self.assertIn("logged 1 problem", self.context("session", self.payload("session-SessionStart")))
        self.assertNotIn("hook-errors.log", self.context("session", self.payload("session-SessionStart")))
        ob_deploy.HERE = self.kit
        probs = []
        ob_setup.agent_checks({"agents": []}, [], probs)
        self.assertFalse([p for p in probs if "hook-errors.log" in p], probs)
        ob_hook.log(self.ob, "new problem")
        probs = []
        ob_setup.agent_checks({"agents": []}, [], probs)
        text = "\n".join(probs)
        self.assertIn("new problem", text)
        self.assertNotIn("old problem", text)
        self.assertIn("logged 1 problem", self.context("session", self.payload("session-SessionStart")))
        (self.kit / "run/hook-errors.log").write_text("cleared then one\n")  # the developer emptied the log
        self.assertIn("logged 1 problem", self.context("session", self.payload("session-SessionStart")))

    def test_unknown_tool_command_checked(self):
        """An unknown tool carrying a command string goes through the shell check like a shell event."""
        code, out, _ = self.run_hook("pre", self.payload("pre-Edit", "FancyShell", command="rm -rf build"))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["hookSpecificOutput"]["permissionDecision"], "ask")
        d = self.cx("pre-collaborationspawn_agent")
        d["tool_name"], d["tool_input"] = "FancyShell", {"command": "rm -rf build"}
        self.cx_denied(self.run_hook("pre", d, agent="codex"))
        d["tool_input"], d["permission_mode"] = {"command": "ant update.database"}, "default"
        self.cx_denied(self.run_hook("pre", d, agent="codex"))  # Codex's prompt rule covers its shell tool only
        self.assertEqual(self.ag_pre("pre-edit_file", "fancy_shell", CommandLine="rm -rf build")["decision"], "force_ask")
        self.assertEqual(self.ag_pre("pre-edit_file", "fancy_shell", CommandLine="ls")["decision"], "ask")


class BrowserHookTest(unittest.TestCase):
    """Browser (Playwright MCP) calls through the hook, fed with the recorded ob-browser payloads."""
    scan, setUp, run_hook, payload, edit, errors = (HookTest.scan, HookTest.setUp, HookTest.run_hook, HookTest.payload,
                                                    HookTest.edit, HookTest.errors)

    def setUp(self):  # noqa: F811
        HookTest.setUp(self)
        tb = self.t / "tomcat"
        (tb / "conf").mkdir(parents=True)
        (tb / "conf/server.xml").write_text('<Server><Connector port="8791" protocol="HTTP/1.1"/></Server>')
        self.cfg = json.loads((self.kit / "config.json").read_text())
        self.cfg["tomcat"] = {"catalina_base": str(tb)}
        (self.kit / "config.json").write_text(json.dumps(self.cfg))

    def bp(self, name, agent="claude", **tool_input):
        d = json.loads(((CODEX if agent == "codex" else FIX) / f"{name}.json").read_text().replace("/WS", str(self.ob)))
        d["tool_input"].update(tool_input)
        return d

    def pre(self, name, agent="claude", **tool_input):
        return self.run_hook("pre", self.bp(name, agent, **tool_input), agent=agent)

    def decision(self, res):
        code, out, err = res
        if code == 2:
            return "deny", err
        if not out.strip():
            return "allow", ""
        hso = json.loads(out)["hookSpecificOutput"]
        return hso["permissionDecision"], hso["permissionDecisionReason"]

    def snapshot(self):
        self.assertEqual(self.run_hook("post", self.bp("post-mcp-browser_snapshot")), (0, "", ""))

    def test_click_complete_asks(self):
        self.snapshot()
        code, out, _ = self.pre("pre-mcp-browser_click")
        self.assertEqual(code, 0)
        hso = json.loads(out)["hookSpecificOutput"]
        self.assertEqual((hso["hookEventName"], hso["permissionDecision"]), ("PreToolUse", "ask"))
        self.assertIn("Complete", hso["permissionDecisionReason"])

    def test_snapshot_saved_and_used(self):
        self.snapshot()
        files = list((self.kit / "browser/out-ob-browser").glob("*.yml"))
        self.assertEqual(len(files), 1)
        self.assertIn('button "Search" [ref=e3]', files[0].read_text())
        self.assertEqual(self.decision(self.pre("pre-mcp-browser_click", target="e3", element="Search")), ("allow", ""))
        self.assertEqual(self.decision(self.pre("pre-mcp-browser_click-nested"))[0], "allow")  # Save draft
        self.assertEqual(self.decision(self.pre("pre-mcp-browser_type-password"))[0], "deny")
        self.assertEqual(self.decision(self.pre("pre-mcp-browser_fill_form"))[0], "deny")
        self.assertEqual(self.decision(self.pre("pre-mcp-browser_type"))[0], "allow")
        self.assertEqual(self.decision(self.pre("pre-mcp-browser_press_key"))[0], "allow")
        self.assertEqual(self.decision(self.pre("pre-mcp-browser_press_key", key="Enter"))[0], "ask")
        self.assertEqual(self.decision(self.pre("pre-mcp-browser_handle_dialog"))[0], "ask")
        self.assertEqual(self.errors(), "")

    def test_pos_snapshot_not_used_for_backoffice(self):
        d = self.bp("post-mcp-browser_snapshot")
        d["tool_name"] = "mcp__ob-pos-browser__browser_snapshot"
        self.run_hook("post", d)
        self.assertTrue(list((self.kit / "browser/out-ob-pos-browser").glob("*.yml")))
        self.assertEqual(self.decision(self.pre("pre-mcp-browser_click", target="e3", element="Search"))[0], "ask")

    def test_navigate(self):
        self.assertEqual(self.decision(self.pre("pre-mcp-browser_navigate"))[0], "deny")  # / is not the context
        self.assertEqual(self.decision(self.pre("pre-mcp-browser_navigate", url="http://localhost:8791/myctx/"))[0],
                         "allow")
        self.assertEqual(self.decision(self.pre("pre-mcp-browser_navigate", url="https://erp.example.com/myctx/"))[0],
                         "deny")

    def test_page_url_recorded(self):
        self.run_hook("post", self.bp("post-mcp-browser_click"))
        st = json.loads((self.kit / "run/browser-ob-browser.json").read_text())
        self.assertEqual(st["page_url"], "http://localhost:8791/")
        d = self.bp("post-mcp-browser_click", agent="codex")
        d["tool_response"]["content"][0]["text"] = d["tool_response"]["content"][0]["text"].replace(
            "http://localhost:8791/", "http://localhost:8791/myctx/security/Login")
        self.run_hook("post", d, agent="codex")
        st = json.loads((self.kit / "run/browser-ob-browser.json").read_text())
        self.assertEqual(st["page_url"], "http://localhost:8791/myctx/security/Login")
        self.snapshot()  # Claude snapshot payload reports Page URL http://localhost:8791/ again
        d = self.bp("post-mcp-browser_click")
        d["tool_response"][0]["text"] = d["tool_response"][0]["text"].replace(
            "http://localhost:8791/", "http://localhost:8791/myctx/security/Login")
        self.run_hook("post", d)
        self.assertEqual(self.decision(self.pre("pre-mcp-browser_type"))[0], "deny")  # login page

    def test_network_login_request_denied(self):
        d = self.bp("post-mcp-browser_click")
        d["tool_name"], d["tool_input"] = "mcp__ob-browser__browser_network_requests", {"static": True}
        d["tool_response"][0]["text"] = ("### Result\n1. [GET] http://localhost:8791/myctx/ => [200] OK\n"
                                         "2. [POST] http://localhost:8791/myctx/secureApp/LoginHandler.html => [200] OK")
        self.run_hook("post", d)
        self.assertEqual(self.decision(self.pre("pre-mcp-browser_network_request-body"))[0], "deny")
        self.assertEqual(self.decision(self.pre("pre-mcp-browser_network_request", index=1))[0], "allow")
        self.run_hook("post", self.bp("post-mcp-browser_click"))  # any other action: the list must be read again
        self.assertEqual(self.decision(self.pre("pre-mcp-browser_network_request", index=1))[0], "ask")

    def test_broken_config_fails_closed(self):
        self.snapshot()
        (self.kit / "config.json").write_text("{broken")
        self.assertEqual(self.decision(self.pre("pre-mcp-browser_click", target="e3", element="Search"))[0], "ask")
        self.assertEqual(self.decision(self.pre("pre-mcp-browser_navigate", url="http://localhost:8791/myctx/"))[0],
                         "deny")
        self.assertIn("browser_click", self.errors())

    def test_missing_tomcat_fails_closed(self):
        self.snapshot()
        del self.cfg["tomcat"]
        (self.kit / "config.json").write_text(json.dumps(self.cfg))
        self.assertEqual(self.decision(self.pre("pre-mcp-browser_click", target="e3", element="Search"))[0], "ask")

    def test_guard_bug_fails_closed(self):
        import ob_browser
        with mock.patch.object(ob_browser, "verdict", side_effect=RuntimeError("boom")):
            self.assertEqual(self.decision(self.pre("pre-mcp-browser_type"))[0], "ask")
            self.assertEqual(self.decision(self.pre("pre-mcp-browser_navigate"))[0], "deny")
            hso = json.loads(self.pre("pre-mcp-browser_click", agent="codex")[1])["hookSpecificOutput"]
            self.assertEqual(hso["permissionDecision"], "deny")
            self.assertIn("browser check failed", hso["permissionDecisionReason"])
            self.assertIn("ask the developer to click it in the browser", hso["permissionDecisionReason"])

    def test_post_failure_prints_no_pre_decision(self):  # Ruling 15: a PostToolUse never gets a PreToolUse deny
        import ob_browser
        with mock.patch.object(ob_browser, "record", side_effect=RuntimeError("boom")):
            self.assertEqual(self.run_hook("post", self.bp("post-mcp-browser_click", agent="codex"), agent="codex"),
                             (0, "", ""))
            self.assertEqual(self.run_hook("post", self.bp("post-mcp-browser_click")), (0, "", ""))
        self.assertIn("boom", self.errors())

    def test_password_redacted_in_page_files(self):  # Ruling 13
        out = self.kit / "browser/out-ob-browser"
        out.mkdir(parents=True)
        (out / "page-1.yml").write_text('- generic [ref=e1]:\n  - textbox "User" [ref=e7]: bob\n'
                                        '  - textbox "Password" [active] [ref=e8]: s3cretPW\n'
                                        '  - textbox "Contraseña" [ref=e9]:\n    - /placeholder: Contraseña\n'
                                        '    - text: otr0PW\n')
        self.run_hook("post", self.bp("post-mcp-browser_click"))
        text = (out / "page-1.yml").read_text()
        self.assertNotIn("s3cretPW", text)
        self.assertNotIn("otr0PW", text)
        self.assertIn('textbox "User" [ref=e7]: bob', text)
        self.assertIn('textbox "Password" [active] [ref=e8]', text)
        d = self.bp("post-mcp-browser_snapshot")
        d["tool_response"][0]["text"] = d["tool_response"][0]["text"].replace(
            'textbox "Password" [ref=e8]', 'textbox "Password" [ref=e8]: hunter2pw')
        self.run_hook("post", d)
        self.assertFalse([f for f in out.glob("*.yml") if "hunter2pw" in f.read_text()])
        # a nameless box on the login page is the password box too
        (out / "page-2.yml").write_text('- textbox [ref=e3]: pinPW1\n')
        d = self.bp("post-mcp-browser_click")
        d["tool_response"][0]["text"] = d["tool_response"][0]["text"].replace(
            "http://localhost:8791/", "http://localhost:8791/myctx/security/Login")
        self.run_hook("post", d)
        self.assertNotIn("pinPW1", (out / "page-2.yml").read_text())

    def test_codex_ask_becomes_deny(self):
        code, out, _ = self.pre("pre-mcp-browser_click", agent="codex")
        hso = json.loads(out)["hookSpecificOutput"]
        self.assertEqual(hso["permissionDecision"], "deny")
        self.assertIn("ask the developer to click it in the browser", hso["permissionDecisionReason"])
        self.assertNotIn("terminal", hso["permissionDecisionReason"])
        self.assertEqual(self.run_hook("post", self.bp("post-mcp-browser_click", agent="codex"), agent="codex"),
                         (0, "", ""))
        code, out, _ = self.pre("pre-mcp-browser_navigate", agent="codex", url="http://localhost:8791/myctx/")
        self.assertEqual((code, out), (0, ""))

    def test_browser_files_protected(self):
        for f in (".mcp.json", ".openbravo-kit/browser/out-ob-browser/page-x.yml",
                  ".openbravo-kit/run/browser-ob-browser.json", ".openbravo-kit/run/browser-ob-pos-browser.json"):
            with self.subTest(f=f):
                self.assertEqual(self.edit(self.ob / f, "Write")[0], 2)

    def test_wrapper_asks_when_the_hook_crashes(self):  # a crash exits 1: Claude would run the pre-approved call
        import shutil
        import subprocess
        import ob_agents
        shutil.copytree(test_instance.BIN, self.kit / "bin", ignore=shutil.ignore_patterns("__pycache__"))
        cmd = ob_agents.hook_command("claude", "pre", ask=True)
        env = dict(os.environ, CLAUDE_PROJECT_DIR=str(self.ob))
        run = lambda d: subprocess.run(["sh", "-c", cmd], input=json.dumps(d), capture_output=True, text=True, env=env)
        r = run(self.bp("pre-mcp-browser_navigate", url="https://erp.example.com/myctx/"))  # a working guard's deny
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")
        (self.kit / "bin/guard_bash.py").write_text("this is not python(\n")  # half-copied kit: import fails
        for name in ("pre-mcp-browser_type", "pre-mcp-browser_navigate"):
            with self.subTest(name=name):
                r = run(self.bp(name))
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(json.loads(r.stdout)["hookSpecificOutput"]["permissionDecision"], "ask")

    def test_browser_deny_is_json(self):  # exit 2 would trip the wrapper's crash fallback (ask)
        code, out, _ = self.pre("pre-mcp-browser_navigate", url="https://erp.example.com/myctx/")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_browser_call_outside_instance_asks(self):
        d = self.bp("pre-mcp-browser_type")
        d["cwd"] = str(self.t / "elsewhere")
        self.assertEqual(self.decision(self.run_hook("pre", d))[0], "ask")


if __name__ == "__main__":
    unittest.main()
