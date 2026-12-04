import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tugboat import checksprofile
from tugboat.errors import DataError, TugError

from test_doctor import IOS_PROFILE, SCHEME, SIMULATORS, DoctorCase

ANDROID_PROFILE = {
    "schema": "tug.checks/1",
    "platform": "android",
    "android": {"gradle_wrapper": "gradlew", "jdk": 17, "module": ":app", "variant": "debug"},
    "commands": {"build": None, "test": None, "lint": None},
}


def changed(profile, path, value):
    """A copy of the profile with one field set. A value of KeyError removes the field."""
    result = copy.deepcopy(profile)
    *parents, last = path.split(".")
    place = result
    for part in parents:
        place = place[part]
    if value is KeyError:
        del place[last]
    else:
        place[last] = value
    return result


class FormatTests(unittest.TestCase):
    def test_an_ios_and_an_android_profile_validate(self):
        self.assertEqual(checksprofile.validate(IOS_PROFILE), IOS_PROFILE)
        self.assertEqual(checksprofile.validate(ANDROID_PROFILE), ANDROID_PROFILE)
        workspace = changed(IOS_PROFILE, "ios.project", "App/App.xcworkspace")
        self.assertEqual(checksprofile.validate(workspace)["ios"]["project"], "App/App.xcworkspace")
        own = changed(ANDROID_PROFILE, "commands.lint", ["./gradlew", "ktlintCheck"])
        self.assertEqual(checksprofile.validate(own)["commands"]["lint"], ["./gradlew", "ktlintCheck"])

    def test_a_wrong_field_is_refused_with_its_name(self):
        cases = [
            (changed(IOS_PROFILE, "extra", 1), "unknown fields: extra"),
            (changed(IOS_PROFILE, "ios.scheme", KeyError), "missing fields: scheme"),
            (changed(IOS_PROFILE, "android", ANDROID_PROFILE["android"]), "unknown fields: android"),
            (changed(IOS_PROFILE, "platform", "web"), "platform must be one of: android, ios"),
            (changed(IOS_PROFILE, "platform", ["ios"]), "platform must be text"),
            (changed(IOS_PROFILE, "schema", "tug.checks/2"), "schema must be tug.checks/1"),
            (changed(IOS_PROFILE, "ios.project", "Shop.swift"), "project must be an .xcodeproj or an .xcworkspace"),
            (changed(IOS_PROFILE, "ios.project", "../Shop.xcodeproj"), "must be a relative path"),
            (changed(IOS_PROFILE, "ios.scheme", "a/b"), "scheme cannot contain '/'"),
            (changed(IOS_PROFILE, "ios.destination", "generic/platform=iOS Simulator"), "tests need a real one"),
            (changed(IOS_PROFILE, "ios.destination", "name=iPhone 17"), "must name a platform"),
            (changed(IOS_PROFILE, "ios.destination", "platform=iOS Simulator,device=x"), "key=value pairs"),
            (changed(IOS_PROFILE, "commands.test", []), "commands test must have between 1 and 64 items"),
            (changed(IOS_PROFILE, "commands.test", ["make", "test\n"]), "no control characters"),
            (changed(IOS_PROFILE, "commands.build", ["fastlane", "build", "token=ghp_" + "a" * 36]), "looks like it holds a secret"),
            (changed(IOS_PROFILE, "commands", {"build": None, "test": None}), "missing fields: lint"),
            (changed(ANDROID_PROFILE, "android.gradle_wrapper", "build.sh"), "the path of the `gradlew` script"),
            (changed(ANDROID_PROFILE, "android.jdk", True), "jdk must be a whole number"),
            (changed(ANDROID_PROFILE, "android.jdk", "21"), "jdk must be a whole number"),
            (changed(ANDROID_PROFILE, "android.module", "app"), "module must be a Gradle project path"),
            (changed(ANDROID_PROFILE, "android.variant", "Debug"), "variant must be a variant name"),
        ]
        for profile, expected in cases:
            with self.subTest(expected=expected):
                with self.assertRaises(DataError) as caught:
                    checksprofile.validate(profile)
                self.assertIn(expected, str(caught.exception))

    def test_a_duplicate_field_and_a_link_are_refused_and_no_file_is_none(self):
        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder)
            self.assertIsNone(checksprofile.load(repo))
            (repo / "tugboat-checks.json").write_text('{"schema": "tug.checks/1", "schema": "tug.checks/1"}', encoding="utf-8")
            with self.assertRaises(DataError):
                checksprofile.load(repo)
            (repo / "elsewhere.json").write_text(json.dumps(IOS_PROFILE), encoding="utf-8")
            (repo / "tugboat-checks.json").unlink()
            (repo / "tugboat-checks.json").symlink_to(repo / "elsewhere.json")
            with self.assertRaises(DataError) as caught:
                checksprofile.load(repo)
            self.assertIn("is a link", str(caught.exception))

    def test_write_never_replaces_the_file(self):
        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder)
            checksprofile.write(repo, IOS_PROFILE)
            self.assertEqual(json.loads((repo / "tugboat-checks.json").read_text(encoding="utf-8")), IOS_PROFILE)
            with self.assertRaises(TugError):
                checksprofile.write(repo, ANDROID_PROFILE)
            self.assertEqual(json.loads((repo / "tugboat-checks.json").read_text(encoding="utf-8"))["platform"], "ios")


class CommandTests(unittest.TestCase):
    def commands(self, profile):
        return {step.name: (step.argv, step.own) for step in checksprofile.steps(profile)}

    def test_ios_commands_come_from_the_fields_and_ios_has_no_lint_of_its_own(self):
        found = self.commands(IOS_PROFILE)
        common = ("-project", "Shop.xcodeproj", "-scheme", "Shop", "-destination", "platform=iOS Simulator,name=iPhone 17")
        self.assertEqual(found["build"], (("xcodebuild", "build", *common), False))
        self.assertEqual(found["test"], (("xcodebuild", "test", *common, "-only-testing:ShopTests"), False))
        self.assertEqual(found["lint"], (None, False))
        workspace = self.commands(changed(IOS_PROFILE, "ios.project", "Shop.xcworkspace"))
        self.assertEqual(workspace["build"][0][2:4], ("-workspace", "Shop.xcworkspace"))

    def test_android_commands_name_the_module_and_variant(self):
        found = self.commands(changed(ANDROID_PROFILE, "android.variant", "prodDebug"))
        self.assertEqual(found["build"][0], ("./gradlew", ":app:assembleProdDebug"))
        self.assertEqual(found["test"][0], ("./gradlew", ":app:testProdDebugUnitTest"))
        self.assertEqual(found["lint"][0], ("./gradlew", ":app:lintProdDebug"))
        nested = self.commands(changed(ANDROID_PROFILE, "android.gradle_wrapper", "android/gradlew"))
        self.assertEqual(nested["build"][0], ("android/gradlew", "-p", "android", ":app:assembleDebug"))

    def test_the_repos_own_command_wins_and_show_says_which_is_which(self):
        profile = changed(IOS_PROFILE, "commands.lint", ["swiftlint", "lint", "--config", "a b.yml"])
        self.assertEqual(self.commands(profile)["lint"], (("swiftlint", "lint", "--config", "a b.yml"), True))
        text = checksprofile.render(profile)
        self.assertIn("  lint: swiftlint lint --config 'a b.yml'\n", text + "\n")
        self.assertIn("-only-testing:ShopTests   (Tugboat makes this from the fields above)", text)
        self.assertIn("lint: nothing.", checksprofile.render(IOS_PROFILE))


class XcodeFileTests(unittest.TestCase):
    def setUp(self):
        self.repo = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.repo))

    def scheme(self, container, name, text=SCHEME, shared=True):
        folder = self.repo / container / ("xcshareddata/xcschemes" if shared else "xcuserdata/sam.xcuserdatad/xcschemes")
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{name}.xcscheme").write_text(text, encoding="utf-8")

    def test_a_shared_scheme_is_found_before_a_developers_own(self):
        self.scheme("Shop.xcodeproj", "Shop", shared=False)
        found = checksprofile.find_scheme(self.repo, "Shop.xcodeproj", "Shop")
        self.assertFalse(found.shared)
        self.scheme("Shop.xcodeproj", "Shop")
        self.assertTrue(checksprofile.find_scheme(self.repo, "Shop.xcodeproj", "Shop").shared)
        self.assertIsNone(checksprofile.find_scheme(self.repo, "Shop.xcodeproj", "Other"))

    def test_a_workspace_reaches_the_schemes_of_its_projects_inside_the_repo(self):
        (self.repo / "Shop.xcworkspace").mkdir()
        (self.repo / "Shop.xcworkspace/contents.xcworkspacedata").write_text(
            '<?xml version="1.0"?><Workspace version="1.0"><Group location="group:App"><FileRef location="group:Shop.xcodeproj"></FileRef></Group>'
            '<FileRef location="group:Pods/Pods.xcodeproj"></FileRef><FileRef location="absolute:/elsewhere/X.xcodeproj"></FileRef>'
            '<FileRef location="group:../outside/Y.xcodeproj"></FileRef></Workspace>',
            encoding="utf-8",
        )
        self.scheme("App/Shop.xcodeproj", "Shop")
        self.scheme("Pods/Pods.xcodeproj", "Pods-Shop")
        self.assertEqual(checksprofile.shared_schemes(self.repo, "Shop.xcworkspace"), ["Shop", "Pods-Shop"])
        self.assertTrue(checksprofile.find_scheme(self.repo, "Shop.xcworkspace", "Shop").shared)
        self.assertEqual([path.name for path in checksprofile.containers(self.repo, "Shop.xcworkspace")], ["Shop.xcworkspace", "Shop.xcodeproj", "Pods.xcodeproj"])

    def test_the_test_targets_of_a_scheme_leave_out_skipped_ones_and_read_its_test_plans(self):
        self.scheme("Shop.xcodeproj", "Shop")
        found = checksprofile.testables(checksprofile.find_scheme(self.repo, "Shop.xcodeproj", "Shop"))
        self.assertEqual(found.names, ("ShopTests", "ShopUITests"))
        plan_scheme = '<Scheme><TestAction><TestPlans><TestPlanReference reference="container:Plans/Unit.xctestplan" default="YES"/><TestPlanReference reference="container:Missing.xctestplan"/></TestPlans></TestAction></Scheme>'
        self.scheme("Shop.xcodeproj", "Plans", plan_scheme, shared=False)
        (self.repo / "Plans").mkdir()
        (self.repo / "Plans/Unit.xctestplan").write_text(json.dumps({"testTargets": [{"target": {"name": "CoreTests"}}, {"enabled": False, "target": {"name": "OffTests"}}]}), encoding="utf-8")
        found = checksprofile.testables(checksprofile.find_scheme(self.repo, "Shop.xcodeproj", "Plans"))
        self.assertEqual((found.names, found.unread), (("CoreTests",), ("Missing.xctestplan",)))
        self.scheme("Shop.xcodeproj", "Broken", "<Scheme")
        self.assertIsNone(checksprofile.testables(checksprofile.find_scheme(self.repo, "Shop.xcodeproj", "Broken")))

    def test_simulators_are_matched_by_name_version_and_id(self):
        found = checksprofile.simulators(SIMULATORS)
        self.assertEqual(found[0].version, (27, 2))

        def match(text):
            simulator = checksprofile.matching_simulator(found, checksprofile.destination_parts(text))
            return simulator and (simulator.name, simulator.version)

        self.assertEqual(match("platform=iOS Simulator,name=iPhone 17"), ("iPhone 17", (26, 0)))
        self.assertEqual(match("platform=iOS Simulator,name=iPhone 17,OS=26"), ("iPhone 17", (26, 0)))
        self.assertEqual(match("platform=iOS Simulator,name=iPhone 17,OS=26.0.1"), None)
        self.assertEqual(match("platform=iOS Simulator,name=iPhone 18,OS=latest"), ("iPhone 18", (27, 2)))
        self.assertEqual(match("platform=iOS Simulator,name=iPhone 18,OS=26.0"), None)
        self.assertEqual(match("platform=iOS Simulator,id=B2"), ("iPhone 17 Pro", (27, 2)))
        self.assertEqual(match("platform=tvOS Simulator,name=iPhone 17"), None)
        self.assertIsNone(checksprofile.simulators("not json"))
        self.assertEqual(checksprofile.choose_destination(SIMULATORS), "platform=iOS Simulator,name=iPhone 18")

    def test_the_java_major_version_is_read_from_both_old_and_new_forms(self):
        self.assertEqual(checksprofile.java_major('openjdk version "21.0.5" 2024-10-15'), 21)
        self.assertEqual(checksprofile.java_major('java version "1.8.0_392"'), 8)
        self.assertEqual(checksprofile.java_major('openjdk version "17" 2021-09-14'), 17)
        self.assertIsNone(checksprofile.java_major("The operation couldn't be completed. Unable to locate a Java Runtime."))


class DoctorWithProfileTests(DoctorCase):
    def android_profile(self, profile=ANDROID_PROFILE, wrapper=True, module=True):
        (self.android / "tugboat-checks.json").write_text(json.dumps(profile), encoding="utf-8")
        if wrapper:
            (self.android / "gradlew").write_text("#!/bin/sh\n", encoding="utf-8")
        if module:
            (self.android / "app/build.gradle.kts").write_text('plugins { id("com.android.application") }\n', encoding="utf-8")
        sdk = self.tmp / "sdk"
        sdk.mkdir(exist_ok=True)
        (self.android / "local.properties").write_text(f"sdk.dir={sdk}\n", encoding="utf-8")

    def test_a_repo_without_a_profile_fails_and_names_the_command_that_writes_it(self):
        code, out = self.doctor(self.ios)
        self.assertEqual(code, 1)
        self.assertIn("This repo has no build and test profile `tugboat-checks.json`", self.group(out, "Failed"))
        self.assertIn("To repair: Run `tug checks new`", out)
        self.assertIn("iOS toolchain: Xcode 26.3 is selected.", self.group(out, "Passed"))  # the platform check still runs

    def test_a_good_ios_profile_passes_every_line_it_adds(self):
        self.build_profile()
        out = self.doctor(self.ios)[1]
        passed = self.group(out, "Passed")
        for expected in (
            "The build and test profile `tugboat-checks.json` is valid.",
            "iOS: the scheme Shop is shared in `Shop.xcodeproj`.",
            "iOS: the scheme Shop runs the test target ShopTests.",
            "iOS: the simulator iPhone 17 (iOS 26.0) is there for platform=iOS Simulator,name=iPhone 17.",
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, passed)
        self.assertNotIn("not committed", out)

    def test_a_missing_scheme_fails(self):
        self.build_profile(profile=changed(IOS_PROFILE, "ios.scheme", "Shopp"))
        failed = self.group(self.doctor(self.ios)[1], "Failed")
        self.assertIn("iOS: the scheme Shopp is not in `Shop.xcodeproj`, so nothing can be built with it. Its shared schemes: Shop.", failed)

    def test_a_scheme_only_in_a_developers_own_data_fails(self):
        self.build_profile(scheme=None)
        folder = self.ios / "Shop.xcodeproj/xcuserdata/sam.xcuserdatad/xcschemes"
        folder.mkdir(parents=True)
        (folder / "Shop.xcscheme").write_text(SCHEME, encoding="utf-8")
        out = self.doctor(self.ios)[1]
        self.assertIn("iOS: the scheme Shop is only in this developer's own Xcode data (`xcuserdata`)", self.group(out, "Failed"))
        self.assertIn("iOS: the scheme Shop runs the test target ShopTests.", self.group(out, "Passed"))

    def test_a_test_target_the_scheme_does_not_run_fails_and_a_skipped_one_counts_as_not_run(self):
        self.build_profile(profile=changed(IOS_PROFILE, "ios.test_target", "ShopSlowTests"))
        failed = self.group(self.doctor(self.ios)[1], "Failed")
        self.assertIn("iOS: the scheme Shop does not run the test target ShopSlowTests. It runs: ShopTests, ShopUITests.", failed)

    def test_a_missing_project_and_a_missing_simulator_fail_and_an_unreadable_list_is_untested(self):
        self.build_profile(profile=changed(IOS_PROFILE, "ios.destination", "platform=iOS Simulator,name=iPhone 4"))
        out = self.doctor(self.ios)[1]
        self.assertIn("iOS: no available simulator matches the destination platform=iOS Simulator,name=iPhone 4, so the tests have nowhere to run. This Mac has: iPhone 17 Pro, iPhone 18, iPhone 17.", self.group(out, "Failed"))
        self.simctl = (False, "xcrun: error: unable to find utility \"simctl\"")
        self.assertIn('iOS: the list of simulators could not be read (xcrun: error: unable to find utility "simctl")', self.group(self.doctor(self.ios)[1], "Untested"))
        (self.ios / "tugboat-checks.json").write_text(json.dumps(changed(IOS_PROFILE, "ios.project", "Gone.xcodeproj")), encoding="utf-8")
        self.assertIn("names the Xcode project `Gone.xcodeproj`, and it is not in the repo", self.group(self.doctor(self.ios)[1], "Failed"))

    def test_without_xcode_the_files_are_still_read_and_the_simulator_is_untested(self):
        self.build_profile()
        del self.programs["xcodebuild"]
        out = self.doctor(self.ios)[1]
        self.assertIn("iOS: the scheme Shop runs the test target ShopTests.", self.group(out, "Passed"))
        self.assertIn("the simulator for platform=iOS Simulator,name=iPhone 17 was not checked, because Xcode is missing", self.group(out, "Untested"))

    def test_an_uncommitted_profile_is_advisory_and_a_broken_or_wrong_platform_one_fails(self):
        self.build_profile(commit=False)
        out = self.doctor(self.ios)[1]
        self.assertIn("`tugboat-checks.json` is not committed yet", self.group(out, "Advisory"))
        (self.ios / "tugboat-checks.json").write_text("{", encoding="utf-8")
        self.assertIn("The build and test profile `tugboat-checks.json` cannot be used:", self.group(self.doctor(self.ios)[1], "Failed"))
        (self.ios / "tugboat-checks.json").write_text(json.dumps(ANDROID_PROFILE), encoding="utf-8")
        self.assertIn("is for Android, and the project profile says this repo is iOS", self.group(self.doctor(self.ios)[1], "Failed"))

    def test_an_android_profile_passes_with_its_jdk_and_module(self):
        self.android_profile()
        passed = self.group(self.doctor(self.android)[1], "Passed")
        for expected in (
            "the Gradle wrapper `gradlew` is in the repo",
            'JDK 17 answers, as the build and test profile names (openjdk version "17.0.9" 2023-10-17, from the PATH)',
            "Android: the module :app has its build file.",
            "the Android SDK named in `local.properties` is there",
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, passed)

    def test_a_missing_jdk_or_another_version_fails(self):
        self.android_profile(changed(ANDROID_PROFILE, "android.jdk", 21))
        failed = self.group(self.doctor(self.android)[1], "Failed")
        self.assertIn('the build and test profile names JDK 21, and the Java that `./gradlew` uses is 17 (openjdk version "17.0.9" 2023-10-17, from the PATH)', failed)
        self.assertIn("Install JDK 21 and set JAVA_HOME to it.", self.doctor(self.android)[1])
        del self.programs["java"]
        self.assertIn("no Java was found", self.group(self.doctor(self.android)[1], "Failed"))
        self.programs["java"] = (False, "The operation couldn't be completed. Unable to locate a Java Runtime.")
        self.assertIn("`java -version` did not work (from the PATH)", self.group(self.doctor(self.android)[1], "Failed"))

    def test_the_fix_names_the_jdk_this_mac_has(self):
        self.android_profile(changed(ANDROID_PROFILE, "android.jdk", 21))
        self.programs["java_home"] = (True, "/Library/Java/JavaVirtualMachines/jdk-21.jdk/Contents/Home")
        with mock.patch("os.path.isfile", lambda path: True):
            out = self.doctor(self.android)[1]
        self.assertIn("This Mac has JDK 21 at /Library/Java/JavaVirtualMachines/jdk-21.jdk/Contents/Home", out)

    def test_a_missing_module_or_wrapper_fails(self):
        self.android_profile(changed(changed(ANDROID_PROFILE, "android.module", ":feature:login"), "android.gradle_wrapper", "android/gradlew"), wrapper=False)
        failed = self.group(self.doctor(self.android)[1], "Failed")
        self.assertIn("the build and test profile names the Gradle wrapper `android/gradlew`, and it is not in the repo", failed)
        self.assertIn("Android: the module :feature:login has no `build.gradle.kts` or `build.gradle` in `android/feature/login/`", failed)


class ChecksCommandTests(DoctorCase):
    def test_new_writes_an_ios_profile_from_the_repo_and_never_replaces_it(self):
        folder = self.ios / "Shop.xcodeproj/xcshareddata/xcschemes"
        folder.mkdir(parents=True)
        (folder / "Shop.xcscheme").write_text(SCHEME, encoding="utf-8")
        code, out, err = self.tug(self.ios, "checks", "new")
        self.assertEqual((code, err), (0, ""))
        written = json.loads((self.ios / "tugboat-checks.json").read_text(encoding="utf-8"))
        self.assertEqual(written, changed(IOS_PROFILE, "ios.destination", "platform=iOS Simulator,name=iPhone 18"))
        self.assertIn("commit it", out)
        self.assertEqual(self.tug(self.ios, "checks", "new")[0], 1)
        code, out, _ = self.tug(self.ios, "checks", "show")
        self.assertEqual(code, 0)
        self.assertIn("  test: xcodebuild test -project Shop.xcodeproj -scheme Shop -destination 'platform=iOS Simulator,name=iPhone 18' -only-testing:ShopTests", out)

    def test_new_asks_for_what_it_cannot_choose(self):
        folder = self.ios / "Shop.xcodeproj/xcshareddata/xcschemes"
        folder.mkdir(parents=True)
        for name in ("Shop Dev", "Shop Prod"):
            (folder / f"{name}.xcscheme").write_text(SCHEME, encoding="utf-8")
        code, _, err = self.tug(self.ios, "checks", "new")
        self.assertEqual(code, 1)
        self.assertIn("more than one shared scheme: Shop Dev, Shop Prod. Name one with --scheme.", err)
        self.assertFalse((self.ios / "tugboat-checks.json").exists())
        code, _, err = self.tug(self.ios, "checks", "new", "--scheme", "Shop Dev", "--destination", "platform=iOS Simulator,name=iPhone 17", "--lint", "swiftlint lint --strict")
        self.assertEqual((code, err), (0, ""))
        written = json.loads((self.ios / "tugboat-checks.json").read_text(encoding="utf-8"))
        self.assertEqual((written["ios"]["scheme"], written["commands"]["lint"]), ("Shop Dev", ["swiftlint", "lint", "--strict"]))

    def test_new_writes_an_android_profile_with_the_java_of_this_machine(self):
        (self.android / "gradlew").write_text("#!/bin/sh\n", encoding="utf-8")
        (self.android / "app/build.gradle.kts").write_text('plugins { alias(libs.plugins.android.application) }\nkotlin { jvmToolchain(21) }\n', encoding="utf-8")
        code, out, err = self.tug(self.android, "checks", "new")
        self.assertEqual((code, err), (0, ""), out)
        self.assertEqual(json.loads((self.android / "tugboat-checks.json").read_text(encoding="utf-8")), ANDROID_PROFILE)
        self.assertIn("  lint: ./gradlew :app:lintDebug", out)

    def test_without_java_new_takes_the_toolchain_of_the_build_files_or_asks(self):
        del self.programs["java"]
        (self.android / "gradlew").write_text("#!/bin/sh\n", encoding="utf-8")
        (self.android / "app/build.gradle").write_text("apply plugin: 'com.android.application'\n", encoding="utf-8")
        code, _, err = self.tug(self.android, "checks", "new")
        self.assertEqual(code, 1)
        self.assertIn("Give --jdk, such as --jdk 21.", err)
        (self.android / "build.gradle").write_text("java { toolchain { languageVersion = JavaLanguageVersion.of(17) } }\n", encoding="utf-8")
        self.assertEqual(self.tug(self.android, "checks", "new")[0], 0)
        self.assertEqual(json.loads((self.android / "tugboat-checks.json").read_text(encoding="utf-8"))["android"]["jdk"], 17)

    def test_show_without_a_profile_names_the_command_that_writes_it(self):
        code, _, err = self.tug(self.ios, "checks", "show")
        self.assertEqual(code, 1)
        self.assertIn("`tug checks new` writes it", err)


if __name__ == "__main__":
    unittest.main()
