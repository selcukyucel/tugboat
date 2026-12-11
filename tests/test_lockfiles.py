import json
import tempfile
import unittest
from pathlib import Path

from test_cli import run


class InventoryTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)

    def write(self, name, text):
        file = self.root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")
        return file

    def inventory(self):
        return run("deps", "inventory", "--repo", str(self.root))

    def test_prints_resolved_pins_from_each_lockfile_without_git_or_builds(self):
        swift = "iOS App.xcworkspace/xcshareddata/swiftpm/Package.resolved"
        legacy_gradle = "library/gradle/dependency-locks/runtimeClasspath.lockfile"
        self.write(swift, json.dumps({"version": 3, "originHash": "example", "pins": [
            {"identity": "Alamofire", "state": {"version": "5.9.1", "revision": "abcdef"}},
            {"identity": "tracked-branch", "state": {"branch": "main", "revision": "fedcba"}},
        ]}))
        self.write("Package.resolved", json.dumps({"version": 1, "object": {"pins": [
            {"repositoryURL": "https://example.invalid/Alamofire.git", "state": {"version": "5.8.0"}},
        ]}}))
        self.write("Podfile.lock", "PODS:\n - 'Firebase/Analytics (11.2.0)':\n   - Firebase/Core (~> 11.0)\n\nDEPENDENCIES:\n - Firebase/Analytics\n")
        self.write("app/gradle.lockfile", "# Generated lockfile\norg.example:core:2.0=testRuntime, compileClasspath\norg.example:core:1.0=debugRuntime\nempty=other\n")
        self.write("buildscript-gradle.lockfile", "org.example:plugin:3.0=classpath\n")
        self.write(legacy_gradle, "org.example:core:1.5\n")
        self.write("gradle/libs.versions.toml", '[libraries]\nfoo = "org.example:declared:1.0"\n')
        self.write(".build/checkouts/other/Package.resolved", "Not an app lockfile.")
        linked = self.write("unrelated.txt", "Not a lockfile.")
        (self.root / "other").mkdir()
        (self.root / "other/Podfile.lock").symlink_to(linked)

        code, out, err = self.inventory()
        self.assertEqual((code, err), (0, ""), out)
        self.assertNotIn("example.invalid", out)
        report = json.loads(out)
        self.assertEqual(report["schema"], "tug.dependency-inventory/1")
        self.assertEqual(report["lockfiles"], sorted(["Package.resolved", "Podfile.lock", "app/gradle.lockfile", "buildscript-gradle.lockfile", swift, legacy_gradle]))
        self.assertEqual(report["dependencies"], [
            {"ecosystem": "swiftpm", "name": "alamofire", "version": "5.8.0", "lockfile": "Package.resolved"},
            {"ecosystem": "cocoapods", "name": "Firebase/Analytics", "version": "11.2.0", "lockfile": "Podfile.lock"},
            {"ecosystem": "maven", "name": "org.example:core", "version": "1.0", "configurations": ["debugRuntime"], "lockfile": "app/gradle.lockfile"},
            {"ecosystem": "maven", "name": "org.example:core", "version": "2.0", "configurations": ["compileClasspath", "testRuntime"], "lockfile": "app/gradle.lockfile"},
            {"ecosystem": "maven", "name": "org.example:plugin", "version": "3.0", "configurations": ["classpath"], "lockfile": "buildscript-gradle.lockfile"},
            {"ecosystem": "swiftpm", "name": "alamofire", "version": "5.9.1", "revision": "abcdef", "lockfile": swift},
            {"ecosystem": "swiftpm", "name": "tracked-branch", "version": None, "revision": "fedcba", "branch": "main", "lockfile": swift},
            {"ecosystem": "maven", "name": "org.example:core", "version": "1.5", "configurations": ["runtimeClasspath"], "lockfile": legacy_gradle},
        ])
        self.assertEqual(self.inventory(), (0, out, ""))

    def test_empty_files_and_no_lockfiles_are_distinct(self):
        code, out, err = self.inventory()
        self.assertEqual((code, err), (0, ""), out)
        self.assertEqual(json.loads(out)["lockfiles"], [])
        self.write("Package.resolved", '{"version":2,"pins":[]}')
        self.write("Podfile.lock", "PODS:\n  []\n\nDEPENDENCIES:\n  []\n")
        self.write("gradle.lockfile", "empty=compileClasspath\n")
        code, out, err = self.inventory()
        self.assertEqual((code, err), (0, ""), out)
        report = json.loads(out)
        self.assertEqual(report["lockfiles"], ["Package.resolved", "Podfile.lock", "gradle.lockfile"])
        self.assertEqual(report["dependencies"], [])

    def test_malformed_lockfiles_name_the_source_and_emit_no_inventory(self):
        self.write("valid/Package.resolved", '{"version":2,"pins":[]}')
        for filename, content, explanation in (
            ("x/Package.resolved", '{"version":3,"pins":[null]}', "SwiftPM pin 1"),
            ("x/Podfile.lock", "PODS:\n  - Example\n", "version on line 2"),
            ("x/gradle.lockfile", "example:missing-version=compileClasspath\n", "group:artifact:version on line 1"),
            ("x/gradle.lockfile", "<<<<<<< HEAD\n", "merge conflict"),
        ):
            with self.subTest(filename=filename, explanation=explanation):
                path = self.write(filename, content)
                code, out, err = self.inventory()
                self.assertEqual((code, out), (1, ""))
                self.assertIn(f"{filename}:", err)
                self.assertIn(explanation, err)
                path.unlink()
