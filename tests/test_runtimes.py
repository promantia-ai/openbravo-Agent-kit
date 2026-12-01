"""ob_runtimes: versions the developer asked for vs installed, build.xml minimums, verified downloads."""
import hashlib
import io
import json
import os
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "template/kit/bin"))
import ob_deploy  # noqa: E402
import ob_runtimes as rt  # noqa: E402
import ob_setup  # noqa: E402

BUILD_XML = """<target name="init">
    <fail message="Unsupported Java version ${ant.java.version}. Minimum required is 8 (1.8).">
    </fail>
    <antversion property="min.ant.version" atleast="1.9.2" />
</target>"""


def tgz(members):
    """{name: bytes or ('sym', target)} -> tar.gz bytes."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            if isinstance(data, tuple):
                info.type, info.linkname = tarfile.SYMTYPE, data[1]
                t.addfile(info)
            else:
                info.size = len(data)
                t.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class Versions(unittest.TestCase):
    def test_parts_and_matches(self):
        self.assertEqual(rt.parts("java", "1.8.0_392"), [8, 0, 392])
        self.assertEqual(rt.parts("java", "11.0.22+7"), [11, 0, 22, 7])
        self.assertTrue(rt.matches("java", "1.8", "1.8.0_392"))
        self.assertTrue(rt.matches("java", "8", "1.8.0_392"))
        self.assertFalse(rt.matches("java", "11", "1.8.0_392"))
        self.assertTrue(rt.matches("tomcat", "9.0", "9.0.124"))
        self.assertFalse(rt.matches("tomcat", "9.0", "8.5.100"))
        self.assertTrue(rt.matches("node", "20", "v20.11.1"))
        self.assertTrue(rt.at_least("ant", "1.10.14", "1.9.2"))
        self.assertFalse(rt.at_least("ant", "1.9.1", "1.9.2"))

    def test_parse_requires(self):
        self.assertEqual(rt.parse_requires(["jdk=11", "Tomcat=9.0", "pg=10"]),
                         {"java": "11", "tomcat": "9.0", "postgresql": "10"})
        for bad in (["java"], ["java=eleven"], ["mysql=8"]):
            with self.assertRaises(ValueError):
                rt.parse_requires(bad)

    def test_build_minimums(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "build.xml").write_text(BUILD_XML)
            self.assertEqual(rt.build_minimums(d), {"java": "8", "ant": "1.9.2"})
            self.assertEqual(rt.build_minimums(Path(d, "nope")), {})


class FromProfile(unittest.TestCase):
    def test_requirements_then_platform(self):
        self.assertEqual(rt.from_profile({"platform": {"java": "1.8.0_392", "tomcat": "8.5.100"}}),
                         {"java": "8", "tomcat": "8.5"})
        self.assertEqual(rt.from_profile({"platform": {"java": "11.0.2"}, "requirements": {"java": "17", "pg": "14"}}),
                         {"java": "17", "postgresql": "14"})
        self.assertEqual(rt.from_profile({"platform": "x", "requirements": ["java=11"]}), {})


class Resolve(unittest.TestCase):
    def test_ant_picks_newest_in_line(self):
        listing = '<a href="apache-ant-1.9.16-bin.tar.gz">x</a> <a href="apache-ant-1.10.13-bin.tar.gz">x</a>' \
                  ' <a href="apache-ant-1.10.14-bin.tar.gz">x</a>'
        texts = {"https://archive.apache.org/dist/ant/binaries/": listing,
                 "https://archive.apache.org/dist/ant/binaries/apache-ant-1.10.14-bin.tar.gz.sha512": "ab" * 64 + " *f"}
        with mock.patch.object(rt, "_text", texts.__getitem__), mock.patch.object(rt, "_size", lambda u: 7):
            r = rt.resolve("ant", "1.10")
        self.assertEqual((r["version"], r["folder"], r["digest"]), ("1.10.14", "apache-ant-1.10.14", "ab" * 64))

    def test_tomcat_line_and_missing(self):
        listing = '<a href="v9.0.97/">v9.0.97/</a> <a href="v9.0.98/">v9.0.98/</a>'
        texts = {"https://archive.apache.org/dist/tomcat/tomcat-9/": listing,
                 "https://archive.apache.org/dist/tomcat/tomcat-9/v9.0.98/bin/apache-tomcat-9.0.98.tar.gz.sha512": "cd" * 64}
        with mock.patch.object(rt, "_text", texts.__getitem__), mock.patch.object(rt, "_size", lambda u: 0):
            self.assertEqual(rt.resolve("tomcat", "9.0")["url"],
                             "https://archive.apache.org/dist/tomcat/tomcat-9/v9.0.98/bin/apache-tomcat-9.0.98.tar.gz")
            with self.assertRaises(LookupError):
                rt.resolve("tomcat", "9.1")

    def test_java_from_adoptium(self):
        asset = [{"version": {"openjdk_version": "11.0.25+9"}, "release_name": "jdk-11.0.25+9",
                  "binary": {"package": {"link": "https://x/jdk.tar.gz", "checksum": "ef" * 32, "size": 190e6}}}]
        with mock.patch.object(rt, "_text", lambda u: json.dumps(asset)), mock.patch.object(rt, "_arch", lambda k: "x64"):
            r = rt.resolve("java", "11")
        self.assertEqual((r["folder"], r["algo"]), ("jdk-11.0.25+9", "sha256"))

    def test_node_from_shasums(self):
        sums = "aa" * 32 + "  node-v20.18.0-linux-x64.tar.xz\n" + "bb" * 32 + "  node-v20.18.0-linux-arm64.tar.xz\n"
        with mock.patch.object(rt, "_text", lambda u: sums), mock.patch.object(rt, "_size", lambda u: 0), \
                mock.patch.object(rt, "_arch", lambda k: "x64"):
            r = rt.resolve("node", "20")
        self.assertEqual((r["version"], r["digest"]), ("20.18.0", "aa" * 32))


class Download(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())

    def get(self, data):
        return mock.patch.object(rt, "_get", lambda url, timeout=60: io.BytesIO(data))

    def rel(self, data, digest=None):
        return {"url": "https://x/a.tar.gz", "algo": "sha256", "folder": "apache-ant-1.10.14",
                "digest": digest or hashlib.sha256(data).hexdigest()}

    def test_verified_download_unpacks_top_folder(self):
        data = tgz({"apache-ant-1.10.14/bin/ant": b"#!/bin/sh\n", "apache-ant-1.10.14/lib/x": ("sym", "../bin/ant")})
        with self.get(data):
            dest = rt.download(self.rel(data), self.d)
        self.assertTrue((dest / "bin/ant").is_file())
        self.assertEqual(sorted(p.name for p in self.d.iterdir()), ["apache-ant-1.10.14"])

    def test_checksum_mismatch_leaves_nothing(self):
        data = tgz({"apache-ant-1.10.14/bin/ant": b"x"})
        with self.get(data), self.assertRaises(ValueError):
            rt.download(self.rel(data, digest="00" * 32), self.d)
        self.assertEqual(list(self.d.iterdir()), [])

    def test_unsafe_archive_refused(self):
        data = tgz({"../evil": b"x"})
        with self.get(data), self.assertRaises((ValueError, tarfile.TarError)):
            rt.download(self.rel(data), self.d)
        self.assertFalse((self.d.parent / "evil").exists())
        self.assertEqual(list(self.d.iterdir()), [])

    def test_existing_folder_is_reused(self):
        (self.d / "apache-ant-1.10.14").mkdir()
        with mock.patch.object(rt, "_get", side_effect=AssertionError("no download")):
            self.assertEqual(rt.download(self.rel(b""), self.d), self.d / "apache-ant-1.10.14")


class Report(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.jdk = self.d / "jdk8"
        (self.jdk / "bin").mkdir(parents=True)
        java = self.jdk / "bin/java"
        java.write_text('#!/bin/sh\necho \'openjdk version "1.8.0_392"\' >&2\n')
        java.chmod(0o755)
        Path(self.d, "build.xml").write_text(BUILD_XML)
        self.cfg = {"openbravo_root": str(self.d), "tomcat": {"java_home": str(self.jdk)}}
        self.patches = [mock.patch.object(ob_setup, "jdk_candidates", lambda cfg: []),
                        mock.patch.object(rt, "RUNTIMES", self.d / "runtimes")]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def test_wanted_version_in_use(self):
        ok, probs = rt.report(self.cfg, {"java": "8"})
        self.assertEqual(probs, [])
        self.assertIn("java 8: 1.8.0_392 in use", ok[0])

    def test_wrong_version_gives_download_fix(self):
        ok, probs = rt.report(self.cfg, {"java": "11"})
        self.assertEqual(len(probs), 1)
        self.assertIn("java 11: 1.8.0_392 in use", probs[0])
        self.assertIn("ob_runtimes.py install java 11", probs[0])

    def test_asked_below_build_minimum(self):
        ok, probs = rt.report(self.cfg, {"java": "7"})
        self.assertTrue(any("build.xml needs 8 or newer" in p for p in probs), probs)

    def test_postgresql_fix_is_for_the_developer(self):
        with mock.patch.object(rt, "pg_versions", lambda: []), mock.patch.object(rt.shutil, "which", lambda t: "/usr/bin/" + t):
            ok, probs = rt.report(self.cfg, {"postgresql": "14"})
        self.assertIn("run yourself", probs[0])
        self.assertIn("postgresql-14", probs[0])


class AntEnv(unittest.TestCase):
    def test_downloaded_ant_first_on_path(self):
        env = ob_deploy.ant_env({"runtimes": {"ant_home": "/r/apache-ant-1.10.14"}})
        self.assertEqual(env["ANT_HOME"], "/r/apache-ant-1.10.14")
        self.assertTrue(env["PATH"].startswith("/r/apache-ant-1.10.14/bin" + os.pathsep))


if __name__ == "__main__":
    unittest.main()
