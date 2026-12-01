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
        e = ob_browser.server_entry(self.cfg(backoffice_executable="/y/chrome"), "backoffice", "/n/bin/npx", KIT)
        a = e["args"]
        self.assertEqual(e["command"], "/n/bin/npx")
        self.assertIn("@playwright/mcp@0.0.86", a)
        self.assertEqual(a[a.index("--allowed-origins") + 1], "http://localhost:8090")
        self.assertNotIn("--browser", a)
        self.assertEqual(a[a.index("--executable-path") + 1], "/y/chrome")
        self.assertTrue(a[a.index("--user-data-dir") + 1].endswith("browser/profile"))
        self.assertNotIn("--headless", a)
        self.assertTrue(e["env"]["PATH"].startswith("/n/bin:"))
        self.assertNotIn("--executable-path", ob_browser.server_entry(self.cfg(), "backoffice", "/n/bin/npx", KIT)["args"])

    def test_server_entry_pos(self):
        a = ob_browser.server_entry(self.cfg(pos_executable="/x/chrome"), "pos", "/n/bin/npx", KIT)["args"]
        self.assertEqual(a[a.index("--executable-path") + 1], "/x/chrome")
        self.assertTrue(a[a.index("--user-data-dir") + 1].endswith("browser/pos-profile"))

    def test_server_entry_own_output_dir(self):  # each server's snapshots stay apart (the guard reads them per server)
        for kind, out in (("backoffice", "browser/out-ob-browser"), ("pos", "browser/out-ob-pos-browser")):
            a = ob_browser.server_entry(self.cfg(), kind, "/n/bin/npx", KIT)["args"]
            self.assertTrue(a[a.index("--output-dir") + 1].endswith(out), a)

    def test_server_entry_paths_under_the_instance_kit(self):  # never the kit source install.py runs from
        for kind, server in (("backoffice", "ob-browser"), ("pos", "ob-pos-browser")):
            a = ob_browser.server_entry(self.cfg(), kind, "/n/bin/npx", KIT)["args"]
            for flag in ("--user-data-dir", "--output-dir"):
                self.assertTrue(a[a.index(flag) + 1].startswith(KIT + "/browser/"), a)
            self.assertEqual(a[a.index("--output-dir") + 1], str(ob_browser.out_dir(KIT, server)))

    def test_server_entry_without_browser_key(self):
        cfg = self.cfg()
        del cfg["browser"]
        self.assertIn("--allowed-origins", ob_browser.server_entry({k: v for k, v in cfg.items()}, "pos", "/n/npx", KIT)["args"])
        self.assertEqual(ob_browser.allowed_base(cfg), ("http://localhost:8090", "/openbravo"))

    def test_install_cmds(self):
        self.assertEqual(ob_browser.browser_install_cmd("pos", "n"), ["n", "-y", "playwright@1.38.1", "install", "chromium"])
        self.assertEqual(ob_browser.browser_dry_run_cmd("backoffice", "n"),
                         ["n", "-y", "playwright@1.66.0-alpha-2026-11-18", "install", "--dry-run", "chromium"])


SNAP = """- generic [ref=e1]:
  - toolbar "Toolbar" [ref=e2]:
    - button "Search" [ref=e3]
    - button "Complete" [ref=e5]
  - textbox "User" [ref=e7]
  - textbox "Password" [ref=e8]
  - textbox "Passport no." [ref=e9]
  - generic [ref=e42]:
    - text: Complete
  - button [ref=e50]:
    - img [ref=e51]
"""
PAGE = "http://localhost:8080/openbravo/"
KIT = "/i/ob/.openbravo-kit"


class VerdictTest(unittest.TestCase):
    def setUp(self):
        base = Path(tempfile.mkdtemp())
        write(base / "conf/server.xml", '<Server><Connector port="8080" protocol="HTTP/1.1"/></Server>')
        self.cfg = {"tomcat": {"catalina_base": str(base)}, "instance": {"context_name": "openbravo"}}

    def v(self, tool, page=PAGE, snap=SNAP, requests=None, **args):
        return ob_browser.verdict(tool, args, self.cfg, snap, page, requests=requests)[0]

    def test_navigate(self):
        for url, want in (("https://erp.example.com/openbravo/", "deny"), ("http://localhost:8080/openbravo", "allow"),
                          ("http://localhost:8080/openbravo/?a=1#b", "allow"), ("about:blank", "allow"),
                          ("http://localhost:8080/openbravo/../other/", "deny"), ("http://localhost:8080/other/", "deny"),
                          ("http://localhost:8080/openbravoX/", "deny"), ("http://localhost:8080@evil.com/openbravo/", "deny"),
                          ("http://localhost:8080/openbravo/%2e%2e/other/", "deny"), ("http://localhost:8081/openbravo/", "deny"),
                          ("http://localhost:8080/openbravo\\..\\other/", "deny"),
                          ("http://localhost:8080/openbravo/..;/manager/html", "deny"),  # Tomcat drops ;params
                          ("http://localhost:8080/openbravo/x;jsessionid=1", "deny"),
                          ("http://localhost:8080/openbravo/%2e%2e%3b/manager/html", "deny")):
            with self.subTest(url=url):
                self.assertEqual(self.v("browser_navigate", url=url), want)
        self.assertEqual(self.v("browser_navigate"), "deny")
        self.assertEqual(self.v("browser_navigate", url=["http://localhost:8080/openbravo/"]), "deny")

    def test_any_url_arg(self):
        self.assertEqual(self.v("browser_tabs", action="new", url="https://erp.example.com/"), "deny")
        self.assertEqual(self.v("browser_tabs", action="new", url="http://localhost:8080/openbravo/"), "allow")

    def test_click(self):
        self.assertEqual(self.v("browser_click", target="e5", element="Complete"), "ask")
        self.assertEqual(self.v("browser_click", target="e3", element="Search"), "allow")
        self.assertEqual(self.v("browser_click", target="e42", element="Search"), "ask")  # label is in the child
        self.assertEqual(self.v("browser_click", target="e99", element="Search"), "ask")  # ref not in the snapshot
        self.assertEqual(self.v("browser_click", target="text=Search", element="Search"), "ask")  # raw locator
        self.assertEqual(self.v("browser_click", target="e3", element="Search", snap=""), "ask")  # no snapshot yet
        self.assertEqual(self.v("browser_click", target="e50", element="Search"), "ask")  # unlabeled icon button

    def test_ref_only_in_line_head(self):  # page text cannot plant a ref (finding 2)
        snap = SNAP + '  - textbox "Description" [ref=e60]: note [ref=e57]\n  - text: x [ref=e58]\n' \
                      '  - button "a [ref=e59]" [ref=e61]\n  - \'button "Save: draft" [ref=e62]\'\n'
        for t in ("e57", "e58", "e59"):
            with self.subTest(t=t):
                self.assertFalse(ob_browser.label({"target": t}, snap)[1])
                self.assertEqual(self.v("browser_click", target=t, element="Search", snap=snap), "ask")
        self.assertTrue(ob_browser.label({"target": "e61"}, snap)[1])
        self.assertTrue(ob_browser.label({"target": "e62"}, snap)[1])  # whole key YAML-quoted

    def test_type_only_into_text_fields(self):  # slowly types keys: Space on a button presses it (finding 3)
        snap = SNAP + '  - combobox "Business Partner" [ref=e70]\n  - searchbox "Find" [ref=e71]\n' \
                      '  - spinbutton "Qty" [ref=e72]\n  - textbox "Total Gross" [ref=e73]\n  - textbox [ref=e74]\n'
        self.assertEqual(self.v("browser_type", target="e5", element="field", text=" ", slowly=True), "ask")
        self.assertEqual(self.v("browser_type", target="e3", element="field", text=" ", slowly=True), "ask")
        for t in ("e70", "e71", "e72"):
            with self.subTest(t=t):
                self.assertEqual(self.v("browser_type", target=t, element="field", text="1", snap=snap), "allow")
        self.assertEqual(self.v("browser_type", target="e73", element="field", text="1", snap=snap), "ask")  # RISKY
        self.assertEqual(self.v("browser_type", target="e74", element="field", text="1", snap=snap), "ask")  # no label
        self.assertEqual(self.v("browser_fill_form", fields=[{"target": "e5", "name": "x", "value": "1"}]), "ask")

    def test_risky_words(self):  # Ruling 14
        for w in ("Total", "Yes", "Accept", "Aceptar", "Completar", "Procesar", "Contabilizar", "Eliminar", "Borrar",
                  "Anular", "Reactivar", "Pagar", "Complete", "OK"):
            with self.subTest(w=w):
                self.assertTrue(ob_browser.RISKY.search(f"button {w}"))
        for w in ("Totals", "Yesterday", "Acceptance", "Search", "Pagare"):
            with self.subTest(w=w):
                self.assertFalse(ob_browser.RISKY.search(f"button {w}"))

    def test_label(self):
        text, found = ob_browser.label({"target": "e42", "element": "x"}, SNAP)
        self.assertTrue(found)
        self.assertIn("Complete", text)
        self.assertNotIn("Passport", text)
        self.assertEqual(ob_browser.label({"target": "e4"}, SNAP)[1], False)  # e4 is not e42

    def test_password_and_login(self):
        self.assertEqual(self.v("browser_type", target="e8", element="Password", text="x"), "deny")
        self.assertEqual(self.v("browser_type", target="e8", element="field", text="x"), "deny")  # from the snapshot
        self.assertEqual(self.v("browser_type", target="e7", element="User", text="x",
                                page="http://localhost:8080/openbravo/security/Login"), "deny")
        self.assertEqual(self.v("browser_type", target="e7", element="User", text="x",
                                page="http://localhost:8080/openbravo/web/org.openbravo.retail.posterminal/?wasm=true#login"),
                         "deny")
        self.assertEqual(self.v("browser_fill_form", fields=[{"target": "e7", "name": "User", "value": "a"},
                                                             {"target": "e9", "name": "Contraseña", "value": "b"}]), "deny")
        self.assertEqual(self.v("browser_type", target="e9", element="Passport no.", text="X123"), "allow")
        self.assertIn("log in in the browser window",
                      ob_browser.verdict("browser_type", {"target": "e8", "text": "x"}, self.cfg, SNAP, PAGE)[1])

    def test_type_asks(self):
        self.assertEqual(self.v("browser_type", target="e9", element="Passport no.", text="X", submit=True), "ask")
        self.assertEqual(self.v("browser_type", target="e9", element="Passport no.", text="X\n"), "ask")  # Enter
        self.assertEqual(self.v("browser_type", target="#pp", element="Passport no.", text="X"), "ask")
        self.assertEqual(self.v("browser_fill_form", fields=[{"target": "#u", "name": "User", "value": "a"}]), "ask")
        self.assertEqual(self.v("browser_fill_form", fields="x"), "ask")

    def test_press_key(self):
        for key, want in (("Enter", "ask"), ("Control+s", "ask"), (" ", "ask"), ("Space", "ask"), ("Delete", "ask"),
                          ("Backspace", "ask"), ("Meta+a", "ask"), ("Alt+F4", "ask"), ("ArrowDown", "allow"), ("Tab", "allow")):
            with self.subTest(key=key):
                self.assertEqual(self.v("browser_press_key", key=key), want)

    def test_unsafe_tools_ask(self):
        for tool in ("browser_handle_dialog", "browser_evaluate", "browser_run_code_unsafe", "browser_file_upload",
                     "browser_drag", "browser_whatever"):
            with self.subTest(tool=tool):
                self.assertEqual(self.v(tool), "ask")
        self.assertEqual(self.v("browser_hover", target="e5"), "allow")
        self.assertEqual(self.v("browser_wait_for", text="Done"), "allow")

    def test_network_request(self):
        reqs = {"2": "http://localhost:8080/openbravo/secureApp/LoginHandler.html",
                "3": "http://localhost:8080/openbravo/org.openbravo.mobile.core/LoginHandler",
                "4": "http://localhost:8080/openbravo/org.openbravo.service.datasource/Order"}
        self.assertEqual(self.v("browser_network_request", requests=reqs, index=2, part="request-body"), "deny")
        self.assertEqual(self.v("browser_network_request", requests=reqs, index=3), "deny")
        self.assertEqual(self.v("browser_network_request", requests=reqs, index=4, part="request-body"), "allow")
        self.assertEqual(self.v("browser_network_request", requests=reqs, index=9), "ask")  # not listed: may be the login
        self.assertEqual(self.v("browser_network_request", index=2), "ask")

    def test_filename_denied(self):  # the server writes it anywhere in the workspace, past the edit guard
        self.assertEqual(self.v("browser_take_screenshot", filename="../src-core/x.png"), "deny")
        self.assertEqual(self.v("browser_snapshot", filename=".openbravo-kit/browser/out-ob-browser/page-x.yml"), "deny")

    def test_snapshot_on_login_page_asks(self):  # a typed password shows unmasked in the snapshot
        self.assertEqual(self.v("browser_snapshot", page="http://localhost:8080/openbravo/security/Login"), "ask")
        self.assertEqual(self.v("browser_snapshot"), "allow")

    def test_typed_control_characters_ask(self):  # slowly: Tab moves to the next button, then Space presses it
        for text in ("x\t ", "a\x1b", "a\x7f", "a\x00"):
            with self.subTest(text=text):
                self.assertEqual(self.v("browser_type", target="e9", element="Passport no.", text=text, slowly=True), "ask")
                self.assertEqual(self.v("browser_fill_form", fields=[{"target": "e9", "name": "Passport no.", "value": text}]),
                                 "ask")
        self.assertEqual(self.v("browser_fill_form", fields=[{"target": "e9", "name": "Passport no.", "value": "X1"}]),
                         "allow")

    def test_click_inside_risky_button_asks(self):  # the label of a child does not hide the button it sits in
        snap = SNAP + ('  - button "Pay" [ref=e80]:\n    - generic [ref=e81]: 12.50 EUR\n'
                       '  - button "Complete" [ref=e82]:\n    - generic [ref=e83]:\n      - generic [ref=e84]: Go\n'
                       '  - button "Search" [ref=e85]:\n    - generic [ref=e86]: Go\n'
                       '  - row "Total 12.50" [ref=e87]:\n    - cell "Go" [ref=e88]\n')
        for t in ("e81", "e84"):
            with self.subTest(t=t):
                self.assertEqual(self.v("browser_click", target=t, element="Go", snap=snap), "ask")
        self.assertEqual(self.v("browser_click", target="e86", element="Go", snap=snap), "allow")
        self.assertEqual(self.v("browser_click", target="e88", element="Go", snap=snap), "allow")  # a row is not a button

    def test_navigate_to_servlet_commands_asks(self):  # a GET to an old servlet command can process a document
        base = "http://localhost:8080/openbravo/"
        for url, want in ((base + "SalesOrder/Header_Edition.html?Command=SAVE_EDIT_EDIT", "ask"),
                          (base + "SalesOrder/Header_Edition.html?command=Save", "ask"),
                          (base + "x.html?Command=", "ask"),
                          (base + "ad_actionButton/ActionButton_Responser.html?inpKey=1", "ask"),
                          (base + "ad_process/RescheduleProcess.html", "ask"),
                          (base + "x.html?Command=DEFAULT", "allow"), (base + "x.html?inpCommand=1", "allow")):
            with self.subTest(url=url):
                self.assertEqual(self.v("browser_navigate", url=url), want)

    def test_config_without_tomcat_raises(self):
        for cfg in ({}, {"tomcat": {}, "instance": {"context_name": "openbravo"}},
                    {"tomcat": {"catalina_base": "/x"}, "instance": {}}):
            with self.subTest(cfg=cfg), self.assertRaises((KeyError, ValueError, TypeError)):
                ob_browser.verdict("browser_click", {"target": "e3"}, cfg, SNAP, PAGE)


class RecordTest(unittest.TestCase):
    def setUp(self):
        self.kit = Path(tempfile.mkdtemp()) / ".openbravo-kit"
        self.out = ob_browser.out_dir(self.kit, "ob-browser")
        self.out.mkdir(parents=True)

    def rec(self, text, tool="browser_click"):
        ob_browser.record(self.kit, "ob-browser", tool, {}, [{"type": "text", "text": text}])
        return json.loads((self.kit / "run/browser-ob-browser.json").read_text())

    def test_first_page_url_wins(self):  # page text later in the response must not set the page
        st = self.rec("### Page state\n- Page URL: http://localhost:8080/openbravo/security/Login\n"
                      "### Snapshot\n- Page URL: http://localhost:8080/openbravo/\n")
        self.assertEqual(st["page_url"], "http://localhost:8080/openbravo/security/Login")

    def test_unreadable_page_file_does_not_stop_the_sweep(self):
        (self.out / "page-0.yml").mkdir()  # read_text fails on it
        (self.out / "page-1.yml").write_text('- textbox "Password" [ref=e8]: s3cretPW\n')
        (self.out / "page-2.yml").write_text('- textbox "Password" [ref=e8]: s3cretPW\n')
        self.rec("- Page URL: http://localhost:8080/openbravo/\n")
        for f in ("page-1.yml", "page-2.yml"):
            self.assertNotIn("s3cretPW", (self.out / f).read_text())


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
