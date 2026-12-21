import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from xml.sax.saxutils import escape

from tugboat import checkrun, checksprofile

REPO = Path("/work/shop-android")


def profile(jdk=21, **commands):
    return checksprofile.validate({
        "schema": "tug.checks/1",
        "platform": "android",
        "android": {"gradle_wrapper": "gradlew", "jdk": jdk, "module": ":app", "variant": "debug"},
        "commands": {"build": None, "test": None, "lint": None, **commands},
    })  # fmt: skip


def report(*cases, suite="com.shop.FeeTest"):
    """A JUnit XML report as Gradle writes it. Each case is (name, None | "failure: message" | "error: message" | "skipped")."""
    lines = [f'<?xml version="1.0" encoding="UTF-8"?>', f'<testsuite name="{suite}" tests="{len(cases)}">']
    for name, problem in cases:
        if problem is None:
            lines.append(f'  <testcase name="{name}" classname="{suite}" time="0.01"/>')
        elif problem == "skipped":
            lines.append(f'  <testcase name="{name}" classname="{suite}"><skipped/></testcase>')
        else:
            kind, _, message = problem.partition(": ")
            text = escape(message, {'"': "&quot;"})
            lines.append(f'  <testcase name="{name}" classname="{suite}"><{kind} message="{text}" type="java.lang.AssertionError">{text}\n\tat {suite}.{name}</{kind}></testcase>')
    lines += ["  <system-out><![CDATA[]]></system-out>", "</testsuite>"]
    return "\n".join(lines) + "\n"


def tests(total, failed=0, skipped=0, failures=()):
    return {"totalTestCount": total, "failedTests": failed, "passedTests": total - failed - skipped, "skippedTests": skipped, "testFailures": list(failures)}


class JudgeTests(unittest.TestCase):
    def judge(self, step, code, output="", tests=None, own=False):
        return checkrun.judge(step, code, output, REPO, tests=tests, own=own, minutes=60, platform="android")

    def test_a_failing_test_is_failed_with_its_name_and_first_message(self):
        failures = [{"testName": "FeeTest.addsTheFee", "failureText": "expected:<12> but was:<13>"}]
        self.assertEqual(self.judge("test", 1, "There were failing tests.", tests(3, failed=1, failures=failures)), ("failed", "1 of 3 tests failed: FeeTest.addsTheFee. First: expected:<12> but was:<13>"))

    def test_a_test_that_fails_on_a_network_error_failed_and_was_not_blocked(self):
        failures = [{"testName": "ApiTest.loads", "failureText": "java.net.SocketTimeoutException: Read timed out"}]
        output = "ApiTest > loads FAILED\n    java.net.SocketTimeoutException: Read timed out\n"
        self.assertEqual(self.judge("test", 1, output, tests(2, failed=1, failures=failures))[0], "failed")

    def test_what_could_not_run_here_is_blocked_and_never_passed(self):
        for output, summary in (
            ("* What went wrong:\nCould not determine the dependencies of task ':app:compileDebugKotlin'.\n> SDK location not found. Define a valid SDK location", "the Android SDK was not found: set ANDROID_HOME, or sdk.dir in local.properties"),
            ("> com.android.builder.testing.api.DeviceException: No connected devices!", "no Android device or emulator is connected"),
            ("* What went wrong:\nCannot locate tasks that match ':app:testDebgUnitTest' as task 'testDebgUnitTest' not found in project ':app'.", "Gradle has no :app:testDebgUnitTest: check `module` and `variant` in tugboat-checks.json"),
            ("* What went wrong:\nProject 'ap' not found in root project 'Shop'.", "Gradle has no ap: check `module` and `variant` in tugboat-checks.json"),
            ("> Could not GET 'https://dl.google.com/dl/android/maven2/x.pom'.\n   > dl.google.com: nodename nor servname provided", "Gradle could not download what the build needs"),
            ("Exception in thread \"main\" java.net.UnknownHostException: services.gradle.org", "Gradle could not download what the build needs"),
            ("> Android Gradle plugin requires Java 17 to run. You are currently using Java 11.", "the Java that runs Gradle does not fit this build"),
            ("Failed to install the following Android SDK packages as some licences have not been accepted.", "Android SDK licences are not accepted on this machine (`sdkmanager --licenses`)"),
            ("Gradle build daemon disappeared unexpectedly (it may have been killed or may have crashed)", "Gradle stopped unexpectedly, often for lack of memory"),
        ):
            with self.subTest(summary=summary):
                self.assertEqual(self.judge("build", 1, output), ("blocked", summary))
        # A step that succeeded is not blocked by words in its output.
        self.assertEqual(self.judge("build", 0, "warning: Read timed out once, retried"), ("passed", None))
        self.assertEqual(self.judge("test", None), ("blocked", "it did not finish within 60 minutes and was stopped"))

    def test_a_test_step_passes_only_when_tests_ran(self):
        self.assertEqual(self.judge("test", 0, tests=tests(140, skipped=2)), ("passed", "138 of 140 tests passed, 2 skipped"))
        self.assertEqual(self.judge("test", 0, tests=tests(0)), ("untested", "the test command ran no test"))
        self.assertEqual(self.judge("test", 0), ("untested", "Gradle wrote no test report, so whether any test ran cannot be told"))
        self.assertEqual(self.judge("test", 0, own=True), ("passed", "the repo's own test command succeeded; Tugboat cannot count its tests"))

    def test_a_compile_or_lint_error_names_its_file_and_line_from_the_repo(self):
        for output, summary in (
            ("e: file:///work/shop-android/app/src/main/java/com/shop/Fee.kt:12:5 Unresolved reference 'totl'.", "app/src/main/java/com/shop/Fee.kt:12: Unresolved reference 'totl'."),
            ("e: /work/shop-android/app/src/main/java/com/shop/Fee.kt: (12, 5): Unresolved reference: totl", "app/src/main/java/com/shop/Fee.kt:12: Unresolved reference: totl"),
            ("/work/shop-android/app/src/main/java/com/shop/Pay.java:7: error: ';' expected", "app/src/main/java/com/shop/Pay.java:7: ';' expected"),
            ("ERROR: /work/shop-android/app/src/main/res/layout/main.xml:4: AAPT: error: attribute android:txt not found.", "app/src/main/res/layout/main.xml:4: attribute android:txt not found."),
            ("Lint found 1 error. First failure:\n\n/work/shop-android/app/src/main/java/com/shop/Fee.kt:3: Error: Call requires API level 26 [NewApi]", "app/src/main/java/com/shop/Fee.kt:3: Call requires API level 26 [NewApi]"),
            ("* What went wrong:\nExecution failed for task ':app:mergeDebugResources'.\n> A failure occurred while executing a worker", "Execution failed for task ':app:mergeDebugResources'. A failure occurred while executing a worker"),
        ):
            with self.subTest(summary=summary):
                self.assertEqual(self.judge("build", 1, output), ("failed", summary))
        self.assertEqual(self.judge("build", 1, "nothing known"), ("failed", "the command ended with code 1"))


class Folder(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.tmp = Path(holder.name).resolve()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()

    def put(self, relative, text, executable=False):
        file = self.repo / relative
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")
        if executable:
            file.chmod(file.stat().st_mode | stat.S_IXUSR)
        return file


class ReportTests(Folder):
    def test_the_reports_of_every_module_are_counted_and_old_ones_are_cleared_first(self):
        self.put("app/build/test-results/testDebugUnitTest/TEST-com.shop.FeeTest.xml", report(("addsTheFee", "failure: expected:<12> but was:<13>"), ("roundsDown", None)))
        self.put("feature/clubhub/build/test-results/testDebugUnitTest/TEST-com.shop.ClubTest.xml", report(("lists", None), ("old", "skipped"), suite="com.shop.ClubTest"))
        self.put("app/build/outputs/androidTest-results/connected/debug/TEST-Pixel.xml", report(("opens", "error: java.lang.IllegalStateException: no view"), suite="com.shop.MainTest"))
        self.put(".worktrees/other/app/build/test-results/testDebugUnitTest/TEST-x.xml", report(("elsewhere", "failure: not this checkout")))
        found = checkrun.junit_summary(self.repo)
        self.assertEqual((found["totalTestCount"], found["failedTests"], found["skippedTests"], found["passedTests"]), (5, 2, 1, 2))
        self.assertEqual([item["testName"] for item in found["testFailures"]], ["FeeTest.addsTheFee", "MainTest.opens"])
        self.assertEqual(found["testFailures"][0]["failureText"], "expected:<12> but was:<13>")
        checkrun.clear_reports(self.repo)
        self.assertIsNone(checkrun.junit_summary(self.repo))
        self.assertTrue((self.repo / ".worktrees/other/app/build/test-results").is_dir())  # another checkout's reports are not touched
        self.assertTrue((self.repo / "app/build").is_dir())  # only the reports go, not the build

    def test_a_report_that_cannot_be_read_is_left_out(self):
        self.put("app/build/test-results/testDebugUnitTest/TEST-broken.xml", "<testsuite><testcase")
        self.assertIsNone(checkrun.junit_summary(self.repo))
        self.put("app/build/test-results/testDebugUnitTest/TEST-good.xml", report(("works", None)))
        self.assertEqual(checkrun.junit_summary(self.repo)["totalTestCount"], 1)

    def test_a_device_test_is_recognised_by_its_task(self):
        for argv, expected in (
            (("./gradlew", ":app:connectedDebugAndroidTest"), True),
            (("./gradlew", "connectedCheck"), True),
            (("./gradlew", ":app:pixel2api30DebugAndroidTest"), False),
            (("./gradlew", ":app:testDebugUnitTest"), False),
            (("./gradlew", "--offline", ":app:assembleDebug"), False),
        ):
            with self.subTest(argv=argv):
                self.assertEqual(checkrun.needs_device(argv), expected)


class PrepareTests(Folder):
    def setUp(self):
        super().setUp()
        self.sdk = self.tmp / "sdk"
        self.sdk.mkdir()
        self.put("gradlew", "#!/bin/sh\n", executable=True)
        self.put("local.properties", f"sdk.dir={self.sdk}\n")
        env = mock.patch.dict(os.environ, {"JAVA_HOME": "/jdk/25"})
        env.start()
        self.addCleanup(env.stop)

    def prepare(self, majors, finder=None):
        """Prepare with Java homes of these versions: {home: major}. The finder answers `java_home -v N`."""

        def major(java):
            return majors.get(java.rsplit("/bin/java", 1)[0])

        def run(argv, **_):
            return mock.Mock(returncode=0 if finder else 1, stdout=f"{finder}\n" if finder else "")

        real = os.path.isfile
        with mock.patch.object(checkrun, "_java_major", side_effect=major), mock.patch.object(checkrun.subprocess, "run", side_effect=run), mock.patch.object(checkrun.os.path, "isfile", side_effect=lambda path: path == checkrun.JAVA_HOME_FINDER or real(path)):
            return checkrun.prepare(self.repo, profile())

    def test_the_jdk_that_runs_gradle_is_the_one_the_profile_names(self):
        self.assertEqual(self.prepare({"/jdk/21": 21}, finder=None)[:2], ("the profile names JDK 21, and this Mac has no JDK 21 (no Java answers here)", None))
        self.assertEqual(self.prepare({"/jdk/25": 21}), checkrun.Ready(None, None, "JDK 21 from JAVA_HOME"))
        chosen = self.prepare({"/jdk/25": 25, "/jdk/21": 21}, finder="/jdk/21")
        self.assertEqual((chosen.reason, chosen.env["JAVA_HOME"], chosen.note), (None, "/jdk/21", "JDK 21 at /jdk/21, as the profile names; this shell's Java is 25"))
        missing = self.prepare({"/jdk/25": 25}, finder=None)
        self.assertEqual(missing.reason, "the profile names JDK 21, and this Mac has no JDK 21 (the Java here is 25)")
        wrong = self.prepare({"/jdk/25": 25, "/jdk/17": 17}, finder="/jdk/17")  # java_home gave another version
        self.assertIn("this Mac has no JDK 21", wrong.reason)

    def test_a_java_home_in_gradle_properties_is_the_one_gradle_uses(self):
        self.put("gradle.properties", "org.gradle.jvmargs=-Xmx2g\norg.gradle.java.home=/jdk/17\n")
        self.assertEqual(self.prepare({"/jdk/25": 21, "/jdk/17": 17}).reason, "gradle.properties sets org.gradle.java.home to a Java that is version 17, and the profile names JDK 21")
        self.put("gradle.properties", "org.gradle.java.home=/jdk/21\n")
        self.assertEqual(self.prepare({"/jdk/21": 21}), checkrun.Ready(None, None, "JDK 21 from org.gradle.java.home in gradle.properties"))

    def test_no_wrapper_or_no_sdk_blocks_every_step(self):
        (self.repo / "gradlew").chmod(0o644)
        self.assertEqual(self.prepare({"/jdk/25": 21}).reason, "the Gradle wrapper `gradlew` may not be run: `chmod +x gradlew`, and commit it")
        (self.repo / "gradlew").unlink()
        self.assertEqual(self.prepare({"/jdk/25": 21}).reason, "the Gradle wrapper `gradlew` is not in the repo")
        self.put("gradlew", "#!/bin/sh\n", executable=True)
        self.put("local.properties", "sdk.dir=/nowhere/sdk\n")
        self.assertEqual(self.prepare({"/jdk/25": 21}).reason, "no Android SDK is named, in `local.properties` or in ANDROID_HOME, or the one named is not there")


GRADLEW = """#!/bin/sh
# A stand-in for the Gradle wrapper: each task does what the test asks, through files.
for task in "$@"; do
  case "$task" in
    *assemble*) cat build-says.txt 2>/dev/null; exit "$(cat build-code.txt 2>/dev/null || echo 0)" ;;
    *UnitTest*|*AndroidTest*)
      echo "JAVA_HOME=$JAVA_HOME" > used-java.txt
      if [ -f new-report.xml ]; then mkdir -p app/build/test-results/testDebugUnitTest && cp new-report.xml app/build/test-results/testDebugUnitTest/TEST-new.xml; fi
      exit "$(cat test-code.txt 2>/dev/null || echo 0)" ;;
    *lint*) exit 0 ;;
  esac
done
"""


class RunTests(Folder):
    def setUp(self):
        super().setUp()
        self.sdk = self.tmp / "sdk"
        (self.sdk / "platform-tools").mkdir(parents=True)
        self.put("gradlew", GRADLEW, executable=True)
        self.put("local.properties", f"sdk.dir={self.sdk}\n")
        for patch in (
            mock.patch.dict(os.environ, {"TUG_HOME": os.fspath(self.tmp / "home")}),
            mock.patch.object(checkrun, "_choose_java", return_value=checkrun.Ready(None, {**os.environ, "JAVA_HOME": "/jdk/21"}, "JDK 21 at /jdk/21, as the profile names; this shell's Java is 25")),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def run_steps(self, **commands):
        said = []
        return checkrun.run(self.repo, profile(**commands), "acme/shop-android", say=said.append), said

    def test_structured_assertions_come_from_the_current_junit_case(self):
        xml = """<testsuite name="Shop" tests="1">
        <testcase classname="Shop" name="fee"><properties>
        <property name="tug.attempt" value="1"/>
        <property name="tug.environment" value="API 35"/>
        <property name="tug.outcome" value="The fee shows."/>
        <property name="tug.assertions" value='{"fee.visible":{"expected":"true","actual":"true"}}'/>
        </properties></testcase></testsuite>"""
        self.put("new-report.xml", xml)
        test = self.run_steps()[0][1]
        self.assertTrue(test.complete)
        self.assertEqual(test.assertions, ({"test": "Shop.fee", "environment": "API 35", "attempt": 1,
                                           "result": "passed", "outcome": "The fee shows.",
                                           "observations": {"fee.visible": {"expected": "true", "actual": "true"}}},))
        for partial in (xml.replace('tests="1"', 'tests="2"'), xml.replace("</testcase>", "<skipped/></testcase>"),
                        xml.replace("</testcase>", "<flakyFailure/></testcase>")):
            self.put("new-report.xml", partial)
            self.assertFalse(self.run_steps()[0][1].complete)

    def test_nonexecuted_cases_and_inconsistent_suite_counters(self):
        for suite, case in (('disabled="1"', 'status="notrun" result="suppressed"'),
                            ('', 'status="notrun"'), ('', 'result="suppressed"'),
                            ('', 'status="skipped"'), ('', 'status="unknown"'),
                            ('failures="1"', ''), ('errors="1"', ''), ('skipped="1"', ''),
                            ('disabled="1"', ''), ('failures="unknown"', '')):
            with self.subTest(suite=suite, case=case):
                self.put("new-report.xml", f'<testsuite tests="1" {suite}><testcase classname="Shop" name="fee" {case}/></testsuite>')
                test = self.run_steps()[0][1]
                self.assertFalse(test.complete)
                self.assertFalse(test.passed_tests)
                self.assertNotEqual(test.status, "passed")

    def test_uncleared_reports_cannot_support_a_new_run(self):
        self.put("app/build/test-results/debug/TEST-old.xml", report(("old", None)))
        with mock.patch.object(checkrun.shutil, "rmtree"):
            test = self.run_steps()[0][1]
        self.assertEqual((test.status, test.assertions), ("untested", ()))

    def test_a_seeded_failing_test_is_failed_and_an_old_report_is_not_read(self):
        self.put("app/build/test-results/testDebugUnitTest/TEST-old.xml", report(("fromLastWeek", "failure: old")))
        self.put("new-report.xml", report(("addsTheFee", "failure: expected:<12> but was:<13>"), ("roundsDown", None)))
        self.put("test-code.txt", "1")
        outcomes, said = self.run_steps()
        self.assertEqual([(item.name, item.status) for item in outcomes], [("build", "passed"), ("test", "failed"), ("lint", "passed")])
        self.assertEqual(outcomes[1].summary, "1 of 2 tests failed: FeeTest.addsTheFee. First: expected:<12> but was:<13>")
        self.assertEqual(said[0], "Using JDK 21 at /jdk/21, as the profile names; this shell's Java is 25.")
        self.assertEqual((self.repo / "used-java.txt").read_text(encoding="utf-8"), "JAVA_HOME=/jdk/21\n")  # Gradle ran with the profile's JDK
        self.assertIn("build: running `./gradlew :app:assembleDebug`.", said[1])

    def test_passing_tests_pass_with_their_count_and_no_report_is_untested(self):
        self.put("new-report.xml", report(("a", None), ("b", None), ("c", "skipped")))
        outcomes, _ = self.run_steps()
        self.assertEqual((outcomes[1].status, outcomes[1].summary), ("passed", "2 of 3 tests passed, 1 skipped"))
        self.assertEqual(outcomes[1].passed_tests, ("com.shop.FeeTest.a", "com.shop.FeeTest.b"))
        (self.repo / "new-report.xml").unlink()
        outcomes, _ = self.run_steps()
        self.assertEqual((outcomes[1].status, outcomes[1].summary), ("untested", "Gradle wrote no test report, so whether any test ran cannot be told"))

    def test_a_failed_compile_leaves_the_tests_unrun(self):
        self.put("build-says.txt", "e: file:///x/Fee.kt:3:1 Unresolved reference 'totl'.\n")
        self.put("build-code.txt", "1")
        outcomes, _ = self.run_steps()
        self.assertEqual([(item.name, item.status, item.summary) for item in outcomes][:2], [("build", "failed", "/x/Fee.kt:3: Unresolved reference 'totl'."), ("test", "untested", "not run, because the build failed")])

    def test_a_missing_jdk_blocks_every_step_and_nothing_runs(self):
        with mock.patch.object(checkrun, "_choose_java", return_value=checkrun.Ready("the profile names JDK 21, and this Mac has no JDK 21 (the Java here is 25)")):
            outcomes, said = self.run_steps()
        self.assertEqual({(item.status, item.summary) for item in outcomes}, {("blocked", "the profile names JDK 21, and this Mac has no JDK 21 (the Java here is 25)")})
        self.assertEqual(len(outcomes), 3)
        self.assertFalse((self.repo / "used-java.txt").exists())

    def test_a_device_test_without_a_device_is_blocked_before_it_runs(self):
        adb = self.sdk / "platform-tools" / "adb"
        adb.write_text("#!/bin/sh\nprintf 'List of devices attached\\n\\n'\n", encoding="utf-8")
        adb.chmod(0o755)
        own = {"test": ["./gradlew", ":app:connectedDebugAndroidTest"]}
        outcomes, _ = self.run_steps(**own)
        self.assertEqual((outcomes[1].status, outcomes[1].summary), ("blocked", "no Android device or emulator is connected, and the test command runs on one"))
        self.assertFalse((self.repo / "used-java.txt").exists())
        adb.write_text("#!/bin/sh\nprintf 'List of devices attached\\nemulator-5554\\tdevice\\n\\n'\n", encoding="utf-8")
        self.put("new-report.xml", report(("opens", None)))
        outcomes, _ = self.run_steps(**own)
        self.assertEqual((outcomes[1].status, outcomes[1].summary), ("passed", "1 of 1 tests passed"))


if __name__ == "__main__":
    unittest.main()
