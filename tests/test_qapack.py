import json
import time
import unittest

from tugboat import analysis, checkrun, recordstore, stories

from test_acceptance import STORY, ReportCase
from test_knowledge import GITHUB_TOKEN
from test_init import TEAM
from test_taskstart import KEY, LISTED

ANDROID_KEY = "acme/shop-android#12"
JUDGED = {"criteria": [
    {"number": 1, "status": "met", "evidence": "CheckoutTests.testFeeLine checks the row and passed for this commit."},
    {"number": 2, "status": "not-met", "evidence": "The fee label has no bold style."},
]}  # fmt: skip
PACK = {
    "changes": ["The checkout total shows the delivery fee on its own line."],
    "risks": ["The checkout total is shared with the order summary screen."],
    "exploratory_tests": [{
        "preconditions": "Open checkout with a delivery address and one item.",
        "steps": ["Change the delivery address.", "Return to the order summary."],
        "expected": "The fee row shows the price for the new address.",
        "failure_path": "Disconnect before changing the address. Check for a retry message.",
    }],
    "build": "TestFlight 2.9.0 (412)",
    "feature_flags": [{"name": "delivery_fee_line", "state": "off in production, on for QA"}],
}


class PackCase(ReportCase):
    def accept(self, root=None, judgement=JUDGED):
        root = root or self.ios
        code, out, err = self.tug_in(root, "acceptance", "criteria", text=STORY)
        self.assertEqual((code, err), (0, ""), out)
        code, out, err = self.tug_in(root, "acceptance", "record", judgement=judgement)
        self.assertEqual((code, err), (0, ""), out)

    def tug_in(self, root, *argv, text=None, judgement=None):
        if text is not None:
            path = self.tmp / "story.md"
            path.write_text(text, encoding="utf-8")
            argv = (*argv, "--file", str(path))
        if judgement is not None:
            path = self.tmp / "review.json"
            path.write_text(json.dumps(judgement), encoding="utf-8")
            argv = (*argv, "--file", str(path))
        return self.tug(root, *argv)

    def pack(self, root=None, given=PACK):
        self.tug_in(root or self.ios, "acceptance", "compare", "--key", KEY if root in (None, self.ios) else ANDROID_KEY, text=getattr(self, "source_text", STORY))
        path = self.tmp / "pack.json"
        path.write_text(json.dumps(given), encoding="utf-8")
        return self.tug(root or self.ios, "qa-pack", "record", "--file", str(path))

    def packs(self):
        return [item.record for item in recordstore.read_all(self.address).records if item.record.get("report") == "qa-pack"]


class PackTests(PackCase):
    def test_a_pack_takes_the_criteria_from_the_acceptance_report_and_stays_a_local_file(self):
        self.accept()
        code, out, err = self.tug(self.ios, "qa-pack", "prepare")
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("1. [unverified] The total shows the delivery fee on its own line. Evidence: CheckoutTests.testFeeLine", out)
        self.assertIn("3. [unverified] It works offline.", out)
        code, out, err = self.pack()
        self.assertEqual((code, err), (0, ""), out)
        head = self.git(self.ios, "rev-parse", "HEAD")
        self.assertIn(f"Recorded the QA pack of {KEY} at commit {head[:12]}: 3 criteria", out)
        (pack,) = self.packs()
        self.assertEqual((pack["commit"], pack["build"], pack["feature_flags"]), (head, "TestFlight 2.9.0 (412)", PACK["feature_flags"]))
        self.assertEqual([(item["status"], item["evidence"]) for item in pack["criteria"]][:2], [("unverified", JUDGED["criteria"][0]["evidence"]), ("not-met", "The fee label has no bold style.")])
        # Tugboat's own risk lines come first: what is not met or not verified, and results that are not passed.
        self.assertIn("Criterion 2 is not met: The fee is <b>bold</b> when it is above 5 euros.", pack["risks"])
        self.assertIn("Criterion 3 is unverified: It works offline.", pack["risks"])
        self.assertEqual(pack["risks"][-1], PACK["risks"][0])
        page = self.ios / f".tugboat/reports/qa-pack-{head[:12]}.md"
        text = page.read_text(encoding="utf-8")
        for part in ("## What changed", "The checkout total shows the delivery fee", "TestFlight 2.9.0 (412)", "delivery\\_fee\\_line", "Change the delivery address"):
            self.assertIn(part, text)
        self.assertIn("&lt;b&gt;bold&lt;/b&gt;", (self.ios / f".tugboat/reports/qa-pack-{head[:12]}.html").read_text(encoding="utf-8"))  # story text is escaped
        self.assertEqual(self.git(self.ios, "status", "--porcelain"), "")  # nothing Git sees
        self.assertEqual(self.git(self.remote, "branch", "--list", "records"), "")  # nothing published, nothing posted

    def test_no_pack_without_an_acceptance_report_for_this_commit(self):
        code, _, err = self.tug(self.ios, "qa-pack", "prepare")
        self.assertEqual(code, 1)
        self.assertIn("there is no acceptance report for this task yet", err)
        self.accept()
        (self.ios / "Shop/App.swift").write_text("// changed\n", encoding="utf-8")
        code, _, err = self.pack()
        self.assertIn("tracked files have changes that are not committed", err)
        self.git(self.ios, "commit", "--quiet", "-am", "A new commit")
        code, _, err = self.pack()
        self.assertEqual(code, 1)
        self.assertIn("the acceptance report no longer counts for this commit (the commit changed)", err)
        self.assertEqual(self.packs(), [])

    def test_a_pack_that_invents_fields_or_holds_a_secret_is_refused(self):
        self.accept()
        code, _, err = self.pack(given={**PACK, "criteria": [{"text": "x", "status": "met", "evidence": "trust me"}]})
        self.assertIn("the pack was not recorded", err)
        code, _, err = self.pack(given={**PACK, "changes": []})
        self.assertEqual(code, 1)
        code, _, err = self.pack(given={**PACK, "exploratory_tests": [f"Log in with {GITHUB_TOKEN}"]})
        self.assertEqual(code, 1)
        self.assertNotIn(GITHUB_TOKEN, err)
        self.assertEqual(self.packs(), [])

    def test_a_story_without_criteria_gives_a_pack_that_says_so(self):
        self.source_text = "## Story\nOnly text."
        code, out, err = self.tug_in(self.ios, "acceptance", "criteria", text=self.source_text)
        self.assertEqual((code, err), (0, ""), out)
        code, out, err = self.pack(given={**PACK, "build": None, "feature_flags": []})
        self.assertEqual((code, err), (0, ""), out)
        (pack,) = self.packs()
        self.assertEqual(pack["criteria"], [])
        self.assertTrue(pack["risks"][0].startswith("The acceptance result is blocked at this commit."))
        self.assertTrue(any(line.startswith("The story has no acceptance criteria to test against: the story has no acceptance criteria") for line in pack["risks"]))


class AndroidPackTests(PackCase):
    def setUp(self):
        super().setUp()
        from test_init import ANDROID_FILES

        self.android = self.app("android", ANDROID_FILES, "acme/shop-android")
        self.ok(self.android, "--yes", "--team-repo", TEAM)
        self.merge()
        self.assertEqual(self.tug(self.android, "sync")[0], 0)
        listed = {**LISTED, "stories": [*LISTED["stories"], {"key": ANDROID_KEY, "title": "Fee row on Android", "url": "https://github.com/acme/shop-android/issues/12", "epic": "Checkout", "milestone": "2.9", "status": "open"}]}
        stories.save(self.address, stories.check(listed, "github-projects", ["acme/shop-ios", "acme/shop-android"]))
        code, out, err = self.tug(self.android, "task", "start", ANDROID_KEY)
        self.assertEqual((code, err), (0, ""), out)
        time.sleep(0.01)
        # The loop's order in the Android repo too: checks and analysis before the acceptance report.
        checkrun.record(self.android, self.address, [checkrun.Outcome("build", "passed", None, 3, None)], key=ANDROID_KEY)
        time.sleep(0.01)
        analysis.record(self.android, self.address, analysis.Verdict("passed", None, []), key=ANDROID_KEY)
        time.sleep(0.01)

    def test_one_ios_and_one_android_story_each_get_a_pack(self):
        self.accept(self.ios)
        self.assertEqual(self.pack(self.ios)[0], 0)
        self.accept(self.android)
        code, out, err = self.pack(self.android, given={**PACK, "build": "Firebase App Distribution 2.9.0 (88)"})
        self.assertEqual((code, err), (0, ""), out)
        by_platform = {pack["platform"]: pack for pack in self.packs()}
        self.assertEqual(set(by_platform), {"ios", "android"})
        self.assertEqual(by_platform["android"]["task"]["key"], ANDROID_KEY)
        self.assertEqual(by_platform["android"]["build"], "Firebase App Distribution 2.9.0 (88)")
        head = self.git(self.android, "rev-parse", "HEAD")
        self.assertTrue((self.android / f".tugboat/reports/qa-pack-{head[:12]}.md").is_file())


if __name__ == "__main__":
    unittest.main()
