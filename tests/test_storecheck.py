import plistlib
import subprocess
import tempfile
import unittest
from pathlib import Path

from tugboat import recordstore, storecheck

from test_analysis import AnalysisCase


def plist(data):
    return plistlib.dumps(data).decode("utf-8")


INFO_BEFORE = {"CFBundleName": "Shop", "NSCameraUsageDescription": "To scan a card.", "NSContactsUsageDescription": "To invite friends."}
INFO_AFTER = {
    "CFBundleName": "Shop",
    "NSCameraUsageDescription": "To scan a card.",
    "NSLocationWhenInUseUsageDescription": "To find courts near you.",
    "NSUserTrackingUsageDescription": "To measure ads.",
    "UIBackgroundModes": ["remote-notification"],
    "NSAppTransportSecurity": {"NSAllowsArbitraryLoads": True, "NSExceptionDomains": {"legacy.example.com": {"NSExceptionAllowsInsecureHTTPLoads": True}}},
}
PRIVACY_AFTER = {
    "NSPrivacyTracking": True,
    "NSPrivacyTrackingDomains": ["ads.example.com"],
    "NSPrivacyCollectedDataTypes": [{"NSPrivacyCollectedDataType": "NSPrivacyCollectedDataTypePreciseLocation"}],
    "NSPrivacyAccessedAPITypes": [{"NSPrivacyAccessedAPIType": "NSPrivacyAccessedAPICategoryUserDefaults", "NSPrivacyAccessedAPITypeReasons": ["CA92.1"]}],
}
MANIFEST_BEFORE = """<manifest xmlns:android="http://schemas.android.com/apk/res/android" xmlns:tools="http://schemas.android.com/tools">
    <uses-permission android:name="android.permission.INTERNET" />
    <uses-permission android:name="android.permission.READ_CONTACTS" />
    <application android:label="Shop" />
</manifest>
"""
MANIFEST_AFTER = """<manifest xmlns:android="http://schemas.android.com/apk/res/android" xmlns:tools="http://schemas.android.com/tools">
    <uses-permission android:name="android.permission.INTERNET" />
    <uses-permission android:name="android.permission.CAMERA" />
    <uses-permission
        android:name="android.permission.ACCESS_BACKGROUND_LOCATION" />
    <uses-permission android:name="android.permission.VIBRATE" />
    <uses-permission android:name="android.permission.FOREGROUND_SERVICE_DATA_SYNC" />
    <uses-permission android:name="com.google.android.gms.permission.AD_ID" tools:node="remove" />
    <application android:label="Shop" android:usesCleartextTraffic="true">
        <service android:name=".Sync" android:foregroundServiceType="dataSync" />
    </application>
</manifest>
"""
CATALOG = '[libraries]\nfirebase-analytics = { module = "com.google.firebase:firebase-analytics", version = "22.1.0" }\ncoil = "io.coil-kt:coil:2.6.0"\n'


class RepoCase(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.repo = Path(self.folder.name)
        self.git("init", "--quiet", "-b", "main")

    def git(self, *args):
        return subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", *args],
                              cwd=self.repo, check=True, capture_output=True, text=True).stdout.strip()

    def write(self, files):
        for path, text in files.items():
            target = self.repo / path
            if text is None:
                target.unlink()
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "change")
        return self.git("rev-parse", "HEAD")

    def titles(self, items, *, findings_only=False):
        return {item.title: item.severity for item in items if item.severity or not findings_only}


class IOSTests(RepoCase):
    def test_usage_descriptions_background_modes_and_transport_security(self):
        base = self.write({"Shop/Info.plist": plist(INFO_BEFORE)})
        self.write({"Shop/Info.plist": plist(INFO_AFTER)})
        found = self.titles(storecheck.check(self.repo, base))
        self.assertEqual(found["The app will ask for location when in use (NSLocationWhenInUseUsageDescription)"], "low")
        self.assertEqual(found["The app will ask for user tracking (NSUserTrackingUsageDescription)"], "medium")
        self.assertIsNone(found["The app no longer asks for contacts (NSContactsUsageDescription)"])  # reported, not a finding
        self.assertEqual(found["Adds the background mode remote-notification"], "low")
        self.assertEqual(found["Turns off App Transport Security (NSAllowsArbitraryLoads)"], "medium")
        self.assertEqual(found["Allows plain HTTP to legacy.example.com"], "low")
        self.assertNotIn("camera", " ".join(found).lower())  # unchanged

    def test_usage_descriptions_in_the_build_settings_count_too(self):
        base = self.write({"Shop.xcodeproj/project.pbxproj": "INFOPLIST_KEY_NSCameraUsageDescription = \"Scan\";\n"})
        self.write({"Shop.xcodeproj/project.pbxproj": "INFOPLIST_KEY_NSCameraUsageDescription = \"Scan\";\nINFOPLIST_KEY_NSMicrophoneUsageDescription = \"Talk\";\n"})
        self.assertEqual(self.titles(storecheck.check(self.repo, base)), {"The app will ask for microphone (NSMicrophoneUsageDescription)": "low"})

    def test_entitlements_and_the_privacy_manifest(self):
        base = self.write({"Shop/Shop.entitlements": plist({"aps-environment": "development"}), "Shop/README.md": "x"})
        self.write({"Shop/Shop.entitlements": plist({"aps-environment": "development", "com.apple.developer.healthkit": True}),
                    "Shop/PrivacyInfo.xcprivacy": plist(PRIVACY_AFTER)})
        found = self.titles(storecheck.check(self.repo, base))
        self.assertEqual(found["Adds the entitlement com.apple.developer.healthkit"], "low")
        self.assertIsNone(found["Adds a privacy manifest"])
        self.assertEqual(found["The privacy manifest now says the app tracks (NSPrivacyTracking)"], "medium")
        self.assertEqual(found["Adds the tracking domain ads.example.com"], "low")
        self.assertEqual(found["Declares a new collected data type: PreciseLocation"], "low")
        self.assertIsNone(found["Declares the required-reason API UserDefaults"])
        base = self.git("rev-parse", "HEAD")
        self.write({"Shop/PrivacyInfo.xcprivacy": None})
        self.assertEqual(self.titles(storecheck.check(self.repo, base)), {"Removes a privacy manifest": "medium"})

    def test_a_required_reason_api_needs_a_declaration_in_a_privacy_manifest(self):
        base = self.write({"Shop/App.swift": "import SwiftUI\n"})
        self.write({"Shop/App.swift": "import SwiftUI\nlet seen = UserDefaults.standard.bool(forKey: \"seen\")\nlet up = ProcessInfo.processInfo.systemUptime\n",
                    "ShopTests/AppTests.swift": "let free = NSFileSystemFreeSize\n",  # tests do not ship
                    "Pods/Lib/Lib.m": "mach_absolute_time();\n"})  # nor does a library's own code here
        found = self.titles(storecheck.check(self.repo, base))
        self.assertEqual(found, {"The change uses a required-reason API (system boot time) that no privacy manifest declares": "medium",
                                 "The change uses a required-reason API (user defaults) that no privacy manifest declares": "medium"})
        self.write({"Shop/PrivacyInfo.xcprivacy": plist(PRIVACY_AFTER)})  # declares user defaults
        found = self.titles(storecheck.check(self.repo, base), findings_only=True)
        self.assertIn("The change uses a required-reason API (system boot time) that no privacy manifest declares", found)
        self.assertNotIn("The change uses a required-reason API (user defaults) that no privacy manifest declares", found)


class AndroidTests(RepoCase):
    def test_permissions_cleartext_and_foreground_services(self):
        base = self.write({"app/src/main/AndroidManifest.xml": MANIFEST_BEFORE, "app/src/main/res/xml/network.xml": "<network-security-config/>\n"})
        self.write({"app/src/main/AndroidManifest.xml": MANIFEST_AFTER,
                    "app/src/main/res/xml/network.xml": '<network-security-config><base-config cleartextTrafficPermitted="true"/></network-security-config>\n'})
        found = self.titles(storecheck.check(self.repo, base))
        self.assertEqual(found["Adds the runtime permission CAMERA"], "low")
        self.assertEqual(found["Adds the permission ACCESS_BACKGROUND_LOCATION, which Google Play restricts"], "medium")
        self.assertIsNone(found["Adds the permission VIBRATE"])  # a normal permission
        self.assertIsNone(found["Adds the permission FOREGROUND_SERVICE_DATA_SYNC"])  # the service type below is the finding
        self.assertEqual(found["Adds a foreground service of type dataSync"], "low")
        self.assertIsNone(found["Removes the permission READ_CONTACTS"])
        self.assertNotIn("Adds the permission AD_ID, which Google Play restricts", found)  # tools:node="remove" takes it out
        self.assertEqual(found["Allows plain HTTP for the whole app (usesCleartextTraffic)"], "medium")
        self.assertEqual(found["The network security configuration allows plain HTTP (cleartextTrafficPermitted)"], "medium")

    def test_an_sdk_known_to_collect_data_is_a_finding_and_another_is_reported(self):
        base = self.write({"gradle/libs.versions.toml": "[libraries]\n"})
        self.write({"gradle/libs.versions.toml": CATALOG})
        items = storecheck.check(self.repo, base)
        found = self.titles(items)
        self.assertEqual(found["Adds com.google.firebase:firebase-analytics, an SDK known to collect data"], "low")
        self.assertIsNone(found["Adds io.coil-kt:coil"])
        self.assertIn("the Play Console data safety form", next(item.detail for item in items if item.severity))
        findings = storecheck.findings(items)
        self.assertEqual([f["title"] for f in findings], ["Store and privacy: Adds com.google.firebase:firebase-analytics, an SDK known to collect data"])
        self.assertEqual(set(findings[0]), {"severity", "title", "detail", "path", "line", "rule"})

    def test_a_change_the_stores_do_not_see_gives_nothing(self):
        base = self.write({"app/src/main/java/Shop.kt": "class Shop\n"})
        self.write({"app/src/main/java/Shop.kt": "class Shop { val x = 1 }\n"})
        self.assertEqual(storecheck.check(self.repo, base), [])


class AnalysisStoreTests(AnalysisCase):
    """REQ-G34M-35: the store and privacy findings join the code analysis."""

    def setUp(self):
        super().setUp()
        info = self.ios / "Shop/Info.plist"
        info.parent.mkdir(parents=True, exist_ok=True)
        info.write_text(plist({"NSCameraUsageDescription": "To scan a card."}), encoding="utf-8")
        self.git(self.ios, "add", "-A")
        self.git(self.ios, "commit", "--quiet", "-m", "Ask for the camera")
        self.checks_ran()

    def test_prepare_lists_them_and_a_clean_review_records_the_finding(self):
        code, out, err = self.analysis_cli("prepare")
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("What the change does to what the App Store and Google Play see:", out)
        self.assertIn("Shop/Info.plist: The app will ask for camera (NSCameraUsageDescription).", out)
        code, out, err = self.analysis_cli("record", review=self.review(files=("Shop/Info.plist", "Shop/Fee.swift")))
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn(": failed, 1 finding.", out)
        report = next(item.record for item in recordstore.read_all(self.address).records if item.record.get("report") == "analysis" and item.record["findings"])
        self.assertEqual(report["findings"][0]["title"], "Store and privacy: The app will ask for camera (NSCameraUsageDescription)")

    def test_the_command_and_the_instruction_file(self):
        code, out, _ = self.tug(self.ios, "store", "check", "--base", "HEAD~1")
        self.assertEqual(code, 0)
        self.assertIn("1 change the stores see, 1 of them a finding:", out)
        self.assertIn("Advisory: nothing is blocked.", out)
        rules = (self.ios / ".claude/rules/tugboat.md").read_text(encoding="utf-8")
        self.assertIn("## Store and privacy", rules)


if __name__ == "__main__":
    unittest.main()
