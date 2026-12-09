import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from tugboat import radar, recordstore
from tugboat.errors import DataError

from test_analysis import AnalysisCase

RADAR = {"schema": "tug.radar/1", "entries": [
    {"name": "Alamofire", "ecosystem": "swiftpm", "ring": "hold", "platform": "ios", "reason": "We use URLSession for networking."},
    {"name": "https://github.com/pointfreeco/swift-snapshot-testing", "ecosystem": "swiftpm", "ring": "assess", "platform": "ios", "reason": "Being evaluated for UI tests."},
    {"name": "com.squareup.okhttp3:*", "ecosystem": "maven", "ring": "adopt", "platform": "android", "reason": "Our HTTP client."},
    {"name": "Firebase", "ecosystem": "cocoapods", "ring": "trial", "platform": "any", "reason": "Analytics only."},
]}
RESOLVED = {"pins": [{"identity": "alamofire", "kind": "remoteSourceControl", "location": "https://github.com/Alamofire/Alamofire.git", "state": {"version": "5.9.1"}},
                     {"identity": "swift-snapshot-testing", "location": "https://github.com/pointfreeco/swift-snapshot-testing", "state": {"version": "1.17.0"}}], "version": 2}


class FormatTests(unittest.TestCase):
    def test_a_valid_radar_is_read_and_a_wrong_one_is_refused(self):
        self.assertEqual([entry.ring for entry in radar.validate(RADAR)], ["hold", "assess", "adopt", "trial"])
        for broken, message in (
            ({**RADAR, "schema": "tug.radar/2"}, 'must have "schema": "tug.radar/1"'),
            ({**RADAR, "entries": [{**RADAR["entries"][0], "ring": "maybe"}]}, "ring must be one of"),
            ({**RADAR, "entries": [{**RADAR["entries"][0], "ecosystem": "npm"}]}, "ecosystem must be one of"),
            ({**RADAR, "entries": [RADAR["entries"][0], RADAR["entries"][0]]}, "more than once"),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(DataError, message):
                radar.validate(broken)


class ReadingTests(unittest.TestCase):
    def test_each_lock_and_build_file_gives_its_dependencies(self):
        swift = radar._swiftpm(json.dumps(RESOLVED), "App.xcodeproj/project.xcworkspace/xcshareddata/swiftpm/Package.resolved")
        self.assertEqual([(d.name, d.version) for d in swift], [("alamofire", "5.9.1"), ("swift-snapshot-testing", "1.17.0")])
        old = radar._swiftpm(json.dumps({"object": {"pins": [{"package": "Kingfisher", "repositoryURL": "https://github.com/onevcat/Kingfisher.git", "state": {"version": "7.0.0"}}]}, "version": 1}), "Package.resolved")
        self.assertEqual(old[0].name, "kingfisher")
        pods = radar._cocoapods("PODS:\n  - Firebase/Analytics (10.0.0):\n    - Firebase/Core\n  - Lottie (4.4.0)\n\nDEPENDENCIES:\n  - Lottie\n", "Podfile.lock")
        self.assertEqual([(d.name, d.version) for d in pods], [("Firebase", "10.0.0"), ("Lottie", "4.4.0")])
        gradle = radar._gradle('dependencies {\n  implementation("com.squareup.okhttp3:okhttp:4.12.0")\n  testImplementation "junit:junit:4.13.2"\n}\n', "app/build.gradle.kts")
        self.assertEqual(sorted(d.name for d in gradle), ["com.squareup.okhttp3:okhttp", "junit:junit"])
        toml = radar._gradle('[libraries]\nretrofit = { module = "com.squareup.retrofit2:retrofit", version.ref = "retrofit" }\ncoil = { group = "io.coil-kt", name = "coil", version = "2.6.0" }\n', "gradle/libs.versions.toml")
        self.assertEqual(sorted(d.name for d in toml), ["com.squareup.retrofit2:retrofit", "io.coil-kt:coil"])

    def test_names_match_by_identity_url_group_or_pod(self):
        entries = radar.validate(RADAR)
        deps = [radar.Dependency("swiftpm", "alamofire", "5.9.1", "Package.resolved", "https://github.com/Alamofire/Alamofire.git"),
                radar.Dependency("swiftpm", "swift-snapshot-testing", "1.17.0", "Package.resolved", "https://github.com/pointfreeco/swift-snapshot-testing"),
                radar.Dependency("maven", "com.squareup.okhttp3:logging-interceptor", "4.12.0", "app/build.gradle.kts"),
                radar.Dependency("cocoapods", "Firebase", "10.0.0", "Podfile.lock"),
                radar.Dependency("maven", "io.coil-kt:coil", None, "gradle/libs.versions.toml")]
        placed = radar.place(entries, deps)
        self.assertEqual([item.entry.ring if item.entry else None for item in placed], ["hold", "assess", "adopt", "trial", None])
        found = radar.findings(placed)
        self.assertEqual([finding["title"] for finding in found], ["alamofire is on hold on the team's tech radar"])
        self.assertIn("We use URLSession for networking.", found[0]["detail"])
        lines = radar.describe(placed, entries)
        self.assertIn("on hold. We use URLSession for networking. This is a finding of the code analysis.", lines[0])
        self.assertIn("not on the team's tech radar", lines[-1])

    def test_only_the_added_dependencies_count(self):
        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder)
            def git(*args):
                return subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()
            git("init", "--quiet", "-b", "main")
            (repo / "Package.resolved").write_text(json.dumps({"pins": [RESOLVED["pins"][1]], "version": 2}), encoding="utf-8")
            git("add", "-A"); git("commit", "--quiet", "-m", "base")
            base = git("rev-parse", "HEAD")
            (repo / "Package.resolved").write_text(json.dumps(RESOLVED), encoding="utf-8")
            git("commit", "--quiet", "-am", "add alamofire")
            self.assertEqual([d.name for d in radar.added(repo, base)], ["alamofire"])

    def test_the_agent_gets_hold_and_assess_for_its_platform(self):
        text = radar.render(radar.validate(RADAR), None, "android")
        self.assertIn("## Tech radar", text)
        self.assertIn("Do not add one on `hold`", text)
        self.assertNotIn("Alamofire", text)  # an iOS entry, and this is an Android repo
        self.assertIn("The team repo has no tech radar.", radar.render(None, None, "ios"))


class AnalysisRadarTests(AnalysisCase):
    """REQ-G34M-28: a dependency on hold is a finding of the code analysis."""

    def setUp(self):
        super().setUp()
        self.push("radar/radar.json", json.dumps(RADAR) + "\n")
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        (self.ios / "Package.resolved").write_text(json.dumps(RESOLVED), encoding="utf-8")
        self.git(self.ios, "add", "-A")
        self.git(self.ios, "commit", "--quiet", "-m", "Add Alamofire")
        self.checks_ran()

    def test_prepare_lists_the_added_dependencies_and_a_clean_review_records_the_hold_finding(self):
        code, out, err = self.analysis_cli("prepare")
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("Dependencies the change adds, on the team's tech radar:", out)
        self.assertIn("alamofire 5.9.1 (swiftpm, in Package.resolved): on hold.", out)
        self.assertIn("swift-snapshot-testing 1.17.0 (swiftpm, in Package.resolved): assess.", out)
        code, out, err = self.analysis_cli("record", review=self.review(files=("Package.resolved", "Shop/Fee.swift")))
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn(": failed, 1 finding.", out)
        report = next(item.record for item in recordstore.read_all(self.address).records if item.record.get("report") == "analysis" and item.record["findings"])
        self.assertEqual(report["findings"][0]["title"], "alamofire is on hold on the team's tech radar")

    def test_the_agent_and_the_developer_can_check_a_branch(self):
        code, out, _ = self.tug(self.ios, "radar", "check", "--base", "HEAD~1")
        self.assertEqual(code, 0)
        self.assertIn("alamofire 5.9.1 (swiftpm, in Package.resolved): on hold.", out)
        code, out, _ = self.tug(self.ios, "radar", "show")
        self.assertIn("Hold: Alamofire (swiftpm)", out)
        self.assertIn("Assess: https://github.com/pointfreeco/swift-snapshot-testing (swiftpm)", out)
        self.assertIn("Adopt: none", out)  # the adopt entry is for Android
        rules = (self.ios / ".claude/rules/tugboat.md").read_text(encoding="utf-8")
        self.assertIn("## Tech radar", rules)
        self.assertIn("- Hold: Alamofire", rules)


if __name__ == "__main__":
    unittest.main()
