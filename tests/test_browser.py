"""ob_browser decisions: POS storage marker, browser choice, npx lookup, MCP server entries."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BIN = Path(__file__).resolve().parent.parent / "template/kit/bin"
sys.path.insert(0, str(BIN))
import ob_browser  # noqa: E402
import ob_scan  # noqa: E402

CTX = "## Project context\n### Local data and test setup\n- POS browser: {}\n"
MODULE_XML = ('<?xml version="1.0"?><data><AD_MODULE><AD_MODULE_ID>0</AD_MODULE_ID><JAVAPACKAGE>org.openbravo</JAVAPACKAGE>'
              '<VERSION>3.0.36257</VERSION><VERSION_LABEL>PR19Q3.4</VERSION_LABEL></AD_MODULE></data>')


def write(p, text=""):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


def fake_ob(root, js=None, pos=True):
    ob = Path(root) / "ob"
    write(ob / "src-db/database/sourcedata/AD_MODULE.xml", MODULE_XML)
    if pos:
        (ob / "modules/org.openbravo.retail.posterminal").mkdir(parents=True)
    if js is not None:
        write(ob / "modules/org.openbravo.mobile.core/web/org.openbravo.mobile.core/source/data/ob-dal.js", js)
    return ob


class BrowserTest(unittest.TestCase):
    def setUp(self):
        self.t = Path(tempfile.mkdtemp())

    def test_storage_websql(self):
        self.assertEqual(ob_browser.pos_storage(fake_ob(self.t, "x = window.openDatabase('a');")), "websql")

    def test_storage_indexeddb(self):
        ob = fake_ob(self.t, "indexedDB.open('a');")
        write(ob / "modules/org.openbravo.mobile.core/web/org.openbravo.mobile.core/lib/vendor/sqlite3.js", "openDatabase(")
        self.assertEqual(ob_browser.pos_storage(ob), "indexeddb")

    def test_storage_none(self):
        self.assertEqual(ob_browser.pos_storage(fake_ob(self.t, pos=False)), "none")

    def test_context_override(self):
        self.assertEqual(ob_browser.context_pos_browser(CTX.format(109)), 109)
        self.assertIsNone(ob_browser.context_pos_browser("## Other\n- POS browser: 109\n"))

    def test_decide_websql(self):
        ob = fake_ob(self.t, "window.openDatabase(")
        d = ob_browser.decide(ob, write(self.t / "a.md", "# x\n"))
        self.assertEqual((d["storage"], d["choice"], d["ob_version"], d["mismatch"]), ("websql", "old", "PR19Q3.4", None))
        self.assertIn("use_wasm_impl", d["reason"])

    def test_decide_project_130_on_websql(self):
        d = ob_browser.decide(fake_ob(self.t, "window.openDatabase("), write(self.t / "a.md", CTX.format(130)))
        self.assertEqual(d["choice"], "current")
        self.assertTrue(d["mismatch"])

    def test_decide_project_109_on_indexeddb(self):
        d = ob_browser.decide(fake_ob(self.t, "indexedDB"), write(self.t / "a.md", CTX.format(109)))
        self.assertEqual(d["choice"], "old")
        self.assertIsNone(d["mismatch"])

    def test_decide_none(self):
        d = ob_browser.decide(fake_ob(self.t, pos=False), self.t / "missing.md")
        self.assertEqual(d["choice"], "none")

    def _nvm(self, home, *vers):
        for v in vers:
            write(home / f".nvm/versions/node/v{v}/bin/node", f"#!/bin/sh\necho v{v}\n").chmod(0o755)
            write(home / f".nvm/versions/node/v{v}/bin/npx", "#!/bin/sh\n").chmod(0o755)

    def test_find_npx_skips_old_node(self):
        home = self.t / "h1"
        self._nvm(home, "18.20.7", "20.19.0", "24.15.0")
        with mock.patch.dict(os.environ, {"HOME": str(home), "PATH": "/nonexistent"}):
            self.assertEqual(ob_browser.find_npx(), str(home / ".nvm/versions/node/v24.15.0/bin/npx"))
        home = self.t / "h2"
        self._nvm(home, "18.20.7")
        with mock.patch.dict(os.environ, {"HOME": str(home), "PATH": "/nonexistent"}):
            self.assertIsNone(ob_browser.find_npx())

    def cfg(self, **browser):
        base = self.t / "tc"
        write(base / "conf/server.xml", '<Server><Connector port="8090" protocol="HTTP/1.1"/></Server>')
        return {"tomcat": {"catalina_base": str(base)}, "instance": {"context_name": "openbravo"}, "browser": browser}

    def test_server_entry_backoffice(self):
        e = ob_browser.server_entry(self.cfg(backoffice_executable="/y/chrome"), "backoffice", "/n/bin/npx")
        a = e["args"]
        self.assertEqual(e["command"], "/n/bin/npx")
        self.assertIn("@playwright/mcp@0.0.86", a)
        self.assertEqual(a[a.index("--allowed-origins") + 1], "http://localhost:8090")
        self.assertNotIn("--browser", a)
        self.assertEqual(a[a.index("--executable-path") + 1], "/y/chrome")
        self.assertTrue(a[a.index("--user-data-dir") + 1].endswith("browser/profile"))
        self.assertNotIn("--headless", a)
        self.assertTrue(e["env"]["PATH"].startswith("/n/bin:"))
        self.assertNotIn("--executable-path", ob_browser.server_entry(self.cfg(), "backoffice", "/n/bin/npx")["args"])

    def test_server_entry_pos(self):
        a = ob_browser.server_entry(self.cfg(pos_executable="/x/chrome"), "pos", "/n/bin/npx")["args"]
        self.assertEqual(a[a.index("--executable-path") + 1], "/x/chrome")
        self.assertTrue(a[a.index("--user-data-dir") + 1].endswith("browser/pos-profile"))

    def test_server_entry_without_browser_key(self):
        cfg = self.cfg()
        del cfg["browser"]
        self.assertIn("--allowed-origins", ob_browser.server_entry({k: v for k, v in cfg.items()}, "pos", "/n/npx")["args"])
        self.assertEqual(ob_browser.allowed_base(cfg), ("http://localhost:8090", "/openbravo"))

    def test_install_cmds(self):
        self.assertEqual(ob_browser.browser_install_cmd("pos", "n"), ["n", "-y", "playwright@1.38.1", "install", "chromium"])
        self.assertEqual(ob_browser.browser_dry_run_cmd("backoffice", "n"),
                         ["n", "-y", "playwright@1.66.0-alpha-2026-11-18", "install", "--dry-run", "chromium"])


class UnreadableTest(unittest.TestCase):
    def test_broken_symlink_js_is_skipped(self):
        t = Path(tempfile.mkdtemp())
        ob = fake_ob(t, "window.openDatabase(")
        src = ob / "modules/org.openbravo.mobile.core/web/org.openbravo.mobile.core/source/data"
        (src / "a-broken.js").symlink_to(t / "missing.js")
        self.assertEqual(ob_browser.pos_storage(ob), "websql")
        # broken link alone: the pre-fix code raised FileNotFoundError here every time
        t2 = Path(tempfile.mkdtemp())
        ob2 = fake_ob(t2, "x")
        d2 = ob2 / "modules/org.openbravo.mobile.core/web/org.openbravo.mobile.core/source/data"
        (d2 / "ob-dal.js").unlink()
        (d2 / "only-broken.js").symlink_to(t2 / "missing.js")
        self.assertEqual(ob_browser.pos_storage(ob2), "indexeddb")
        custom = t / "custom"
        custom.mkdir()
        out = t / "ws/.openbravo-kit"
        ob_scan.main(["--custom", str(custom), "--openbravo", str(ob), "--out", str(out), "--no-runtime"])
        self.assertEqual(json.loads((out / "config.json").read_text())["browser"]["pos"]["choice"], "old")


class ScanRecordsChoiceTest(unittest.TestCase):
    def test_scan_records_pos_choice(self):
        t = Path(tempfile.mkdtemp())
        ob = fake_ob(t, "window.openDatabase(")
        custom = t / "custom"
        custom.mkdir()
        out = t / "ws/.openbravo-kit"
        write(out / "config.json", json.dumps({"browser": {"enabled": True}}))
        scan = lambda: ob_scan.main(["--custom", str(custom), "--openbravo", str(ob), "--out", str(out), "--no-runtime"])
        scan()
        b = json.loads((out / "config.json").read_text())["browser"]
        self.assertEqual((b["pos"]["choice"], b["pos"]["ob_version"], b["enabled"]), ("old", "PR19Q3.4", True))
        write(ob / "modules/org.openbravo.mobile.core/web/org.openbravo.mobile.core/source/data/ob-dal.js", "indexedDB.open('a');")
        scan()
        self.assertEqual(json.loads((out / "config.json").read_text())["browser"]["pos"]["choice"], "current")


if __name__ == "__main__":
    unittest.main()
