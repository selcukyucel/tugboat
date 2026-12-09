import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tugboat import cli, depcheck, radar

RADAR = {"schema": "tug.radar/1", "entries": [
    {"name": "Alamofire", "ecosystem": "swiftpm", "ring": "hold", "platform": "ios", "reason": "We use URLSession for networking."},
    {"name": "com.squareup.okhttp3:*", "ecosystem": "maven", "ring": "adopt", "platform": "android", "reason": "Our HTTP client."},
]}
BASE_RESOLVED = {"pins": [], "version": 2}
HEAD_RESOLVED = {"pins": [
    {"identity": "alamofire", "location": "https://github.com/Alamofire/Alamofire.git", "state": {"version": "5.9.1"}},
    {"identity": "swift-collections", "location": "https://github.com/apple/swift-collections", "state": {"branch": "main", "revision": "abc"}},
], "version": 2}
CATALOG = """[versions]
okhttp = "4.12.0"
[libraries]
okhttp = { module = "com.squareup.okhttp3:okhttp", version.ref = "okhttp" }
retorfit = { group = "com.squareup.retorfit2", name = "retrofit", version = "2.11.0" }
compose-ui = { module = "androidx.compose.ui:ui" }
dynamic = "com.example:dynamic:1.+"
"""
METADATA = "<metadata><versioning><versions><version>4.12.0</version><version>2.11.0</version></versions></versioning></metadata>"


def registry(answers):
    """A fake GET: the first answer whose key is in the URL, else 404."""
    def get(url):
        for key, answer in answers.items():
            if key in url:
                return answer
        return 404, ""
    return get


class RepoCase(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.repo = Path(self.folder.name)
        self.git("init", "--quiet", "-b", "main")
        (self.repo / "App.xcodeproj").mkdir()
        (self.repo / "Package.resolved").write_text(json.dumps(BASE_RESOLVED), encoding="utf-8")
        (self.repo / "gradle").mkdir()
        (self.repo / "gradle/libs.versions.toml").write_text("[libraries]\n", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "base")
        self.base = self.git("rev-parse", "HEAD")
        (self.repo / "Package.resolved").write_text(json.dumps(HEAD_RESOLVED), encoding="utf-8")
        (self.repo / "gradle/libs.versions.toml").write_text(CATALOG, encoding="utf-8")
        self.git("commit", "--quiet", "-am", "add libraries")

    def git(self, *args):
        return subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", *args],
                              cwd=self.repo, check=True, capture_output=True, text=True).stdout.strip()


class CatalogTests(unittest.TestCase):
    def test_versions_are_resolved_from_the_catalog(self):
        found = {d.name: d.version for d in depcheck._catalog(CATALOG, "gradle/libs.versions.toml")}
        self.assertEqual(found, {"com.squareup.okhttp3:okhttp": "4.12.0", "com.squareup.retorfit2:retrofit": "2.11.0",
                                 "androidx.compose.ui:ui": None, "com.example:dynamic": "1.+"})

    def test_a_pin_is_an_exact_version(self):
        for version, expected in (("4.12.0", "passed"), ("1.+", "failed"), ("[1.0,2.0)", "failed"), ("latest.release", "failed"), ("1.0-SNAPSHOT", "failed")):
            with self.subTest(version=version):
                self.assertEqual(depcheck._pinned(radar.Dependency("maven", "a:b", version, "x")), expected)
        self.assertEqual(depcheck._pinned(radar.Dependency("maven", "a:b", None, "x")), "managed")  # a BOM pins it
        self.assertEqual(depcheck._pinned(radar.Dependency("swiftpm", "a", None, "x")), "failed")  # a branch is not a version


class VerifyTests(RepoCase):
    def verify(self, get, tags=lambda url: ["5.9.1", "1.1.0"], entries=None):
        return depcheck.verify(self.repo, self.base, "HEAD", entries, get=get, tags=tags)

    def test_each_added_dependency_is_checked_against_its_registry(self):
        get = registry({"com/squareup/okhttp3/okhttp/": (200, METADATA), "androidx/compose/ui/ui/": (200, METADATA), "com/example/dynamic/": (200, METADATA)})
        checks = {c.dependency.name: c for c in self.verify(get)}
        self.assertEqual(sorted(checks), ["alamofire", "androidx.compose.ui:ui", "com.example:dynamic", "com.squareup.okhttp3:okhttp",
                                          "com.squareup.retorfit2:retrofit", "swift-collections"])
        self.assertEqual((checks["com.squareup.okhttp3:okhttp"].pinned, checks["com.squareup.okhttp3:okhttp"].exists), ("passed", "passed"))
        self.assertEqual(checks["com.squareup.retorfit2:retrofit"].exists, "failed")  # the typing error is not in any registry
        self.assertEqual(checks["androidx.compose.ui:ui"].pinned, "managed")
        self.assertEqual(checks["com.example:dynamic"].pinned, "failed")
        self.assertEqual(checks["alamofire"].exists, "passed")
        self.assertEqual(checks["swift-collections"].pinned, "failed")

    def test_a_version_the_registry_does_not_have_fails(self):
        get = registry({"com/squareup/okhttp3/okhttp/": (200, "<version>4.11.0</version>")})
        check = next(c for c in self.verify(get) if c.dependency.name == "com.squareup.okhttp3:okhttp")
        self.assertEqual((check.exists, check.note), ("failed", "version 4.12.0 is not in the registry"))
        check = next(c for c in self.verify(get, tags=lambda url: ["5.8.0"]) if c.dependency.name == "alamofire")
        self.assertEqual((check.exists, check.note), ("failed", "the repository has no tag 5.9.1"))

    def test_a_version_in_a_later_repository_passes(self):
        # Maven Central keeps old versions of the Android Gradle plugin. Google's repository has the new ones.
        get = registry({"repo1.maven.org/maven2/com/squareup/okhttp3/okhttp/": (200, "<version>3.0.0</version>"),
                        "dl.google.com/dl/android/maven2/com/squareup/okhttp3/okhttp/": (200, METADATA)})
        check = next(c for c in self.verify(get) if c.dependency.name == "com.squareup.okhttp3:okhttp")
        self.assertEqual(check.exists, "passed")

    def test_a_registry_that_cannot_be_reached_gives_untested_never_passed(self):
        checks = self.verify(lambda url: None, tags=lambda url: None)
        self.assertEqual({c.exists for c in checks}, {"untested"})
        lines = depcheck.report(checks, False, None)
        self.assertIn("untested (no Maven repository could be reached)", "\n".join(lines))

    def test_findings_name_typing_errors_hold_and_what_the_radar_does_not_name(self):
        get = registry({"com/squareup/okhttp3/okhttp/": (200, METADATA)})
        checks = self.verify(get, entries=radar.validate(RADAR))
        messages = [message for _dependency, message in depcheck.findings(checks, True)]
        self.assertIn("alamofire 5.9.1 is on hold on the team's tech radar: We use URLSession for networking.", messages)
        self.assertTrue(any("com.squareup.retorfit2:retrofit 2.11.0: it is in no Maven repository" in m and "look-alike package" in m for m in messages))
        self.assertIn("com.example:dynamic 1.+ does not pin a version. Give an exact version.", messages)
        self.assertTrue(any("com.example:dynamic 1.+ is not on the team's tech radar" in m for m in messages))
        self.assertFalse(any("okhttp" in m for m in messages))  # pinned, in the registry, and adopted
        notes = depcheck.annotations(checks, True)
        self.assertTrue(all(line.startswith("::warning file=") and ",title=Dependency verification::" in line for line in notes))
        self.assertEqual(len(notes), len(messages))

    def test_without_a_radar_nothing_is_said_about_rings(self):
        checks = self.verify(registry({}))
        messages = [message for _dependency, message in depcheck.findings(checks, False)]
        self.assertFalse(any("radar" in m for m in messages))
        self.assertIn("radar not checked", "\n".join(depcheck.report(checks, False, "No radar.")))


class CommandTests(RepoCase):
    def run_cli(self, *args, env=None):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.dict(os.environ, env or {}), \
                mock.patch.object(depcheck, "fetch", registry({})), mock.patch.object(depcheck, "git_tags", lambda url: None):
            code = cli.main(["deps", "verify", "--repo", str(self.repo), *args])
        return code, out.getvalue()

    def test_in_ci_it_writes_warnings_and_a_summary_and_never_fails(self):
        (self.repo / "radar.json").write_text(json.dumps(RADAR), encoding="utf-8")
        summary = self.repo / "summary.md"
        code, out = self.run_cli("--base", self.base, "--radar", str(self.repo / "radar.json"), "--github", env={"GITHUB_STEP_SUMMARY": str(summary)})
        self.assertEqual(code, 0)
        self.assertIn("Dependencies added: 6.", out)
        self.assertIn("::warning file=Package.resolved,title=Dependency verification::alamofire 5.9.1 is on hold", out)
        self.assertIn("The check is advisory: it does not fail the pull request.", out)
        self.assertIn("## Dependency verification", summary.read_text(encoding="utf-8"))

    def test_a_missing_radar_is_reported_with_its_reason(self):
        code, out = self.run_cli("--base", self.base, "--github", "--no-radar-reason", "The secret TEAM_REPO_TOKEN is not set.", env={"GITHUB_STEP_SUMMARY": ""})
        self.assertEqual(code, 0)
        self.assertIn("The secret TEAM_REPO_TOKEN is not set.", out)
        self.assertIn("radar not checked", out)

    def test_a_base_that_cannot_be_read_is_a_warning_in_ci(self):
        code, out = self.run_cli("--base", "0" * 40, "--github", env={"GITHUB_STEP_SUMMARY": ""})
        self.assertEqual(code, 0)
        self.assertIn("::warning title=Dependency verification::the dependencies could not be read", out)


if __name__ == "__main__":
    unittest.main()
