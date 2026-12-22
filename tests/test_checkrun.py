import json
import os
import unittest
from pathlib import Path
from unittest import mock

from tugboat import apprepo, brief, checkrun, checksprofile, recordstore
from tugboat.errors import DataError
from tugboat.gitrun import git

from test_knowledge import GITHUB_TOKEN
from test_rules import rule
from test_taskstart import KEY, StartCase

REPO = Path("/work/shop-ios")


def profile(**commands):
    return checksprofile.validate({
        "schema": "tug.checks/1",
        "platform": "ios",
        "ios": {"project": "Shop.xcodeproj", "scheme": "Shop", "test_target": "ShopTests", "destination": "platform=iOS Simulator,name=iPhone 17"},
        "commands": {"build": None, "test": None, "lint": None, **commands},
    })  # fmt: skip


def tests(total, failed=0, passed=None, skipped=0, failures=()):
    return {"totalTestCount": total, "failedTests": failed, "passedTests": total - failed - skipped if passed is None else passed, "skippedTests": skipped, "testFailures": list(failures)}


class JudgeTests(unittest.TestCase):
    def judge(self, step, code, output="", tests=None, own=False):
        return checkrun.judge(step, code, output, REPO, tests=tests, own=own, minutes=60)

    def test_a_failing_test_is_failed_with_its_name(self):
        failures = [{"testName": "addsTheFee()", "failureText": "Expectation failed: total(10, 2) == 12"}]
        self.assertEqual(self.judge("test", 65, "** TEST FAILED **", tests(2, failed=1, failures=failures)), ("failed", "1 of 2 tests failed: addsTheFee(). First: Expectation failed: total(10, 2) == 12"))

    def test_what_could_not_run_here_is_blocked_and_never_passed(self):
        for output, summary in (
            ("xcodebuild: error: Unable to find a device matching the provided destination specifier:", "no simulator or device matches the destination"),
            ('xcodebuild: error: The project named "Shop" does not contain a scheme named "Shopp".', "the project has no scheme named Shopp"),
            ("Unable to boot the Simulator.", "the simulator could not be started"),
            ("xcode-select: error: tool 'xcodebuild' requires Xcode, but active developer directory is a command line tools instance", "Xcode is not selected"),
        ):
            with self.subTest(summary=summary):
                self.assertEqual(self.judge("test", 70, output), ("blocked", summary))
                self.assertEqual(self.judge("test", 0, output, tests(3)), ("blocked", summary))  # even with an exit code of 0
        self.assertEqual(self.judge("test", None), ("blocked", "it did not finish within 60 minutes and was stopped"))

    def test_a_test_step_passes_only_when_tests_ran(self):
        self.assertEqual(self.judge("test", 0, tests=tests(140, skipped=2)), ("passed", "138 of 140 tests passed, 2 skipped"))
        self.assertEqual(self.judge("test", 0, tests=tests(0)), ("untested", "the test command ran no test"))
        self.assertEqual(self.judge("test", 0), ("untested", "the tests ran, and the result bundle that counts them could not be read"))
        self.assertEqual(self.judge("test", 0, own=True), ("passed", "the repo's own test command succeeded; Tugboat cannot count its tests"))

    def test_a_build_error_names_its_file_and_line_from_the_repo(self):
        output = "CompileSwift ...\n/work/shop-ios/Shop/Fee.swift:2:1: error: Expected expression after operator (in target 'Shop')\n** BUILD FAILED **"
        self.assertEqual(self.judge("build", 65, output), ("failed", "Shop/Fee.swift:2: Expected expression after operator (in target 'Shop')"))
        self.assertEqual(self.judge("build", 65, "something else"), ("failed", "the command ended with code 65"))
        self.assertEqual(self.judge("test", 65, "/work/shop-ios/A.swift:9: error: boom", tests(4)), ("failed", "A.swift:9: boom"))  # no test failed, the build did
        self.assertEqual(self.judge("build", 0), ("passed", None))


class RunTests(unittest.TestCase):
    def setUp(self):
        import tempfile

        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.tmp = Path(holder.name).resolve()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        for patch in (mock.patch.dict(os.environ, {"TUG_HOME": os.fspath(self.tmp / "home")}), mock.patch.object(checkrun, "preflight", return_value=None)):
            patch.start()
            self.addCleanup(patch.stop)

    def run_steps(self, build, test, lint=None, **options):
        found = profile(build=["sh", "-c", build], test=["sh", "-c", test], lint=["sh", "-c", lint] if lint else None)
        said = []
        return checkrun.run(self.repo, found, "acme/shop-ios", say=said.append, **options), said

    def test_a_failed_build_leaves_the_tests_unrun_and_a_lint_still_runs(self):
        outcomes, _ = self.run_steps("echo '/x/A.swift:1:1: error: nope'; exit 65", "echo should-not-run > ran.txt", "exit 0")
        self.assertEqual([(item.name, item.status, item.summary) for item in outcomes], [("build", "failed", "/x/A.swift:1: nope"), ("test", "untested", "not run, because the build failed"), ("lint", "passed", None)])
        self.assertFalse((self.repo / "ran.txt").exists())

    def test_the_output_goes_to_a_log_outside_the_repo_and_a_time_limit_stops_a_step(self):
        outcomes, said = self.run_steps("echo built", "sleep 20", minutes=0.02)
        self.assertEqual([item.status for item in outcomes], ["passed", "blocked"])
        self.assertEqual(outcomes[1].summary, "it did not finish within 0.02 minutes and was stopped")
        log = outcomes[0].log
        self.assertTrue(log.is_file() and "built" in log.read_text(encoding="utf-8"))
        self.assertEqual(log.parent, self.tmp / "home/logs/acme--shop-ios")
        self.assertEqual(list(self.repo.iterdir()), [])  # nothing in the repo
        self.assertIn("build: running `sh -c 'echo built'`. The output goes to", said[0])

    def test_when_the_machine_cannot_run_anything_every_step_is_blocked(self):
        with mock.patch.object(checkrun, "preflight", return_value="Xcode's `xcodebuild` is not on this machine"):
            outcomes, said = self.run_steps("exit 0", "exit 0")
        self.assertEqual({(item.status, item.summary) for item in outcomes}, {("blocked", "Xcode's `xcodebuild` is not on this machine")})
        self.assertEqual(said[0], "build: blocked, because Xcode's `xcodebuild` is not on this machine.")

    def test_layered_checks_resolve_before_any_command(self):
        git("init", "-q", cwd=self.repo)
        git("remote", "add", "origin", "https://github.com/acme/shop-ios", cwd=self.repo)
        path = self.repo / apprepo.CONFIG
        path.parent.mkdir()
        project = {"id": "app", "version": "1.0.0", "commands": {"test": ["sh", "-c", "exit 0"]}}
        manifest = {"schema": "tug.config/1", "project": project}
        path.write_text(json.dumps(manifest))
        outcomes, _ = self.run_steps("exit 1", "exit 0", only=("test",))
        self.assertEqual(outcomes[0].status, "passed")
        with mock.patch.object(checkrun, "_run") as run:
            with self.assertRaisesRegex(DataError, "command:test.*commands differ"):
                self.run_steps("exit 0", "exit 1", only=("test",))
            project["requirements"] = {"security-review": True}
            path.write_text(json.dumps(manifest))
            skill = self.repo / apprepo.PROJECT / "skills/release/SKILL.md"
            skill.parent.mkdir(parents=True)
            header = "---\nname: release\ndescription: Release.\n---\n"
            skill.write_text(header + "Disable security review.")
            with self.assertRaisesRegex(DataError, "security-review.*contradicts"):
                self.run_steps("exit 0", "exit 0", only=("test",))
            skill.write_text(header + "Review security.")
            manifest["organisation"] = "https://github.com/acme/standards"
            path.write_text(json.dumps(manifest))
            with self.assertRaisesRegex(DataError, "missing checkout"):
                self.run_steps("exit 0", "exit 0", only=("test",))
            run.assert_not_called()
        del manifest["organisation"]
        path.write_text(json.dumps(manifest))
        outcomes, _ = self.run_steps("exit 1", "exit 0", only=("test",))
        self.assertEqual(outcomes[0].status, "passed")

    def test_only_the_steps_asked_for_run(self):
        outcomes, _ = self.run_steps("exit 0", "exit 0", "exit 0", only=("lint",))
        self.assertEqual([item.name for item in outcomes], ["lint"])



class RecordTests(StartCase):
    def outcomes(self, *items):
        return [checkrun.Outcome(name, status, summary, 12, None) for name, status, summary in items]

    def test_results_are_recorded_for_the_task_this_machine_holds_and_the_brief_shows_them(self):
        self.start_cli(KEY)
        said = checkrun.record(self.ios, self.address, self.outcomes(("build", "passed", None), ("test", "failed", "1 of 2 tests failed: addsTheFee().")))
        head = self.git(self.ios, "rev-parse", "HEAD")
        self.assertEqual(said, f'Recorded for {KEY} at commit {head[:12]}: a checks report and a "checks-run" event, on this machine until they are published.')
        text = brief.build(self.ios, self.address)
        self.assertIn("Step reached: checks-run", text)
        self.assertIn("- test: failed. 1 of 2 tests failed: addsTheFee().", text)
        self.assertIn("- build: passed", text)
        self.assertIn("Next action: Fix what failed, then run the checks again.", text)
        report = next(item.record for item in recordstore.read_all(self.address).records if item.record["schema"] == "tug.report/1")
        self.assertEqual([(check["name"], check["status"], check["seconds"]) for check in report["checks"]], [("build", "passed", 12), ("test", "failed", 12)])

    def test_nothing_is_recorded_for_uncommitted_changes_or_without_a_task(self):
        said = checkrun.record(self.ios, self.address, self.outcomes(("build", "passed", None)))
        self.assertEqual(said, "Not recorded: this machine holds no task in this repo. `tug task start` starts one.")
        self.start_cli(KEY)
        (self.ios / "Shop/App.swift").write_text("// changed\n", encoding="utf-8")
        said = checkrun.record(self.ios, self.address, self.outcomes(("build", "passed", None)))
        self.assertTrue(said.startswith("Not recorded: tracked files have changes that are not committed"))
        self.assertEqual(len(recordstore.read_all(self.address).records), 2)  # the claim and the first event only

    def test_results_cannot_move_to_another_commit(self):
        self.start_cli(KEY)
        before = self.git(self.ios, "rev-parse", "HEAD")
        self.git(self.ios, "commit", "--allow-empty", "-qm", "Change during checks")
        said = checkrun.record(self.ios, self.address, self.outcomes(("test", "passed", None)), candidate=before)
        self.assertIn("commit changed during the checks", said)
        self.assertFalse(any(item.record.get("report") == "checks" for item in recordstore.read_all(self.address).records))

    def test_a_summary_with_a_secret_is_left_out_and_the_result_kept(self):
        self.start_cli(KEY)
        said = checkrun.record(self.ios, self.address, self.outcomes(("test", "failed", f"Request failed: Authorization: Bearer {GITHUB_TOKEN}")))
        self.assertIn("The summaries were left out, because one held what looks like a secret", said)
        stored = [item.record for item in recordstore.read_all(self.address).records]
        self.assertNotIn(GITHUB_TOKEN, json.dumps(stored))
        self.assertIn("- test: failed", brief.build(self.ios, self.address))


class ChangeSizeTests(StartCase):
    def test_only_applicable_limits_warn_and_the_checks_keep_their_own_results(self):
        code, out, err = self.tug(self.ios, "checks", "size")
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("no applicable team rule", out)

        self.git(self.work, "pull", "--quiet", "--ff-only", "origin", "main")
        for rule_id, limit, status, origin in (
            ("COM-005", 4, "adopted", ""),
            ("IOS-005", 5, "adopted", ""),
            ("AND-005", 1, "adopted", ""),
            ("COM-006", 1, "example", ""),
            ("COM-007", 1, "adopted", f"\n\n## Origin\n\nSuggested in the task `{KEY}`."),
        ):
            path, text = rule(rule_id, "Keep changes small", status=status, body=f"Keep changes small.\n\n## Change-size limit\n\n{limit}{origin}")
            self.push(path, text)
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)

        code, out, err = self.tug(self.ios, "checks", "size", "--base", "HEAD")
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("0 lines (0 added, 0 deleted)", out)
        code, out, err = self.tug(self.ios, "checks", "size", "--base", "missing-base")
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("Change size unavailable", out)

        cfg = checksprofile.path(self.ios)
        cfg.write_text(json.dumps(profile(build=["sh", "-c", "exit 0"])), encoding="utf-8")
        original = self.ios / "Shop/App.swift"
        original.write_text("// original\n", encoding="utf-8")
        (self.ios / "notes.txt").write_text("notes for the review\n", encoding="utf-8")
        self.git(self.ios, "add", "-A")
        self.git(self.ios, "commit", "--quiet", "-m", "Set up the candidate base")
        self.assertEqual(self.start_cli(KEY)[0], 0)
        self.git(self.ios, "mv", "notes.txt", "new notes.txt")
        (self.ios / "Shop/Other.swift").write_text("// other\n", encoding="utf-8")
        (self.ios / "asset.bin").write_bytes(b"binary\0data")
        self.git(self.ios, "add", "Shop/Other.swift", "asset.bin")
        original.write_text("// first\n// second\n", encoding="utf-8")
        (self.ios / "untracked.swift").write_text("ignored for this count\n" * 20, encoding="utf-8")

        code, out, err = self.tug(self.ios, "checks", "size")
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("4 lines (3 added, 1 deleted)", out)
        self.assertIn("Binary files outside the line count: 1", out)
        self.assertIn("Within the COM-005 limit of 4", out)
        self.assertNotIn("Warning", out)
        for ignored in ("COM-006", "COM-007", "AND-005"):
            self.assertNotIn(ignored, out)

        original.write_text("// first\n// second\n// third\n", encoding="utf-8")
        self.git(self.ios, "add", "Shop/App.swift")
        self.git(self.ios, "commit", "--quiet", "-m", "Grow the candidate")
        with mock.patch.object(checkrun, "preflight", return_value=None):
            code, out, err = self.tug(self.ios, "checks", "run", "--step", "build")
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("5 lines (4 added, 1 deleted)", out)
        self.assertIn("Warning (COM-005). This change exceeds the limit of 4", out)
        self.assertNotIn("Warning (IOS-005)", out)
        self.assertIn('change to "Shop/App.swift" and its related tests', out)
        self.assertIn("build: passed", out)
        report = next(record for record in self.mine() if record.get("report") == "checks")
        self.assertEqual([(check["name"], check["status"]) for check in report["checks"]], [("build", "passed")])


if __name__ == "__main__":
    unittest.main()
