import contextlib
import io
import json
import unittest
from unittest import mock

from tugboat import inversion
from tugboat.errors import DataError
from tugboat.strict_json import parse_json

from test_init import TEAM, InitCase
from test_knowledge import GITHUB_TOKEN
from test_stories import GITHUB, JIRA
from test_sync import run


DRAFT = {
    "outcome": "Show the delivery fee on the checkout screen.",
    "criteria": ["Checkout shows the fee returned by the quote API."],
    "risks": [{
        "criterion": 1,
        "condition": "The quote response arrives after checkout opens.",
        "failure": "The fee remains blank after the response arrives.",
        "check": "Delay the response and check the displayed fee after it arrives.",
    }],
}
GITHUB_KEY = GITHUB["stories"][0]["key"]
GITHUB_REPORT = ".tugboat/reports/inversion/github-projects/acme/shop-ios/311/report.html"
JIRA_REPORT = ".tugboat/reports/inversion/jira/SHOP-123/report.html"


class DraftTests(unittest.TestCase):
    def test_derive_support_and_unknown_frequency(self):
        risk = DRAFT["risks"][0]
        evidence = dict(priority="important", evidence="Missing response timing data", impact="Fee invisible",
                        detectability="Delay the quote", reversibility="Retry", mitigation="Refresh", reason="Checkout blocked")

        def assess(criterion, **changes):
            scenario = risk | {"assessment": evidence | changes}
            return inversion.validate(DRAFT | {"criteria": [criterion], "risks": [scenario]}).risks[0].assessment

        result = assess(DRAFT["criteria"][0])
        self.assertEqual((result.basis, result.likelihood), ("hypothetical", "unknown"))
        self.assertEqual(assess(risk["condition"] + " Show the fee.").basis, "supported")
        for changes in ({"basis": "supported"}, {"likelihood": "rare"}, {"likelihood": "99.97%"}):
            with self.assertRaises(DataError):
                assess(DRAFT["criteria"][0], **changes)

    def test_risks_must_have_a_check_and_reference_the_agreed_scope(self):
        risk = DRAFT["risks"][0]
        for changes, reason in (
            ({"risks": [{**risk, "criterion": 2}]}, "must be a listed criterion number"),
            ({"risks": [{**risk, "criterion": True}]}, "must be a listed criterion number"),
            ({"risks": [{**risk, "check": " "}]}, "risk 1 check cannot be empty"),
            ({"risks": []}, "risks must have between 1 and 20 items"),
            ({"new_criteria": ["Add an unrelated option."]}, "unknown fields: new_criteria"),
            ({"outcome": GITHUB_TOKEN}, "the agreed outcome holds what looks like a secret"),
        ):
            with self.subTest(reason=reason), self.assertRaisesRegex(DataError, reason):
                inversion.validate({**DRAFT, **changes})

    def test_a_failure_can_refer_to_the_overall_outcome_without_numbered_criteria(self):
        draft = inversion.validate({**DRAFT, "criteria": [], "risks": [{**DRAFT["risks"][0], "criterion": None}]})
        self.assertEqual(draft.outcome, DRAFT["outcome"])
        self.assertEqual(draft.criteria, ())
        self.assertIsNone(draft.risks[0].criterion)


class CommandTests(InitCase):
    def save_story(self, given):
        self.ok(self.ios, "--yes", "--team-repo", TEAM, "--tracker", given["tracker"], "--approval", "owner")
        file = self.tmp / "stories.json"
        file.write_text(json.dumps(given), encoding="utf-8")
        code, out, err = self.tug(self.ios, "stories", "save", "--file", str(file))
        self.assertEqual((code, err), (0, ""), out)

    def write_report(self, key, draft=DRAFT):
        file = self.tmp / "report.json"
        file.write_text(json.dumps(draft), encoding="utf-8")
        return self.tug(self.ios, "inversion", key, "--file", str(file))

    def test_priorities(self):
        self.save_story(JIRA)
        skill = (self.ios / ".claude/skills/tug-inversion-report/SKILL.md").read_text()
        draft = parse_json(skill.split("<<'JSON'")[1].split("\n   JSON")[0])
        original = draft["risks"][0]
        assessment = original["assessment"]
        minor = {**original, "failure": "Flicker", "assessment": {**assessment, "priority": "routine",
                 "impact": "Minor delay", "likelihood": "frequent", "likelihood_source": "Slow network trials, 18 of 20 runs"}}
        major = {**original, "failure": "An order commits without a fee", "assessment": {**assessment,
                 "priority": "urgent", "likelihood": "rare", "likelihood_source": "One failover in six months", "reversibility": "Irreversible after settlement",
                 "reason": "Settlement prevents recovery.", "mitigation": "Block purchase until the fee arrives."}}
        draft["risks"] = [minor, major, original]
        self.assertEqual(self.write_report("SHOP-123", draft)[0], 0)
        html = (self.ios / JIRA_REPORT).read_text()
        self.assertLess(html.index("Scenario 2"), html.index("Scenario 3"))
        self.assertLess(html.index("Scenario 3"), html.index("Scenario 1"))
        for expected in ("frequent", "rare", "Irreversible", "unknown", "hypothetical", "Block purchase", "Flicker"):
            self.assertIn(expected, html)
        self.assertEqual(inversion.validate(draft).risks[0].failure, "Flicker")
        for change in ({"priority": 0.99}, {"mitigation": ""}, {"basis": "supported"}, {"reason": GITHUB_TOKEN},
                       {"likelihood": "99.972%"}, {"likelihood": "frequent", "likelihood_source": ""}):
            with self.assertRaises(DataError):
                inversion.validate({**draft, "risks": [{**original, "assessment": {**assessment, **change}}]})

    def test_a_picked_story_gets_escaped_html_before_the_task_starts(self):
        given = {**GITHUB, "stories": [{**GITHUB["stories"][0], "title": "Delivery fee <script>alert(1)</script>"}]}
        self.save_story(given)
        head = self.git(self.ios, "rev-parse", "HEAD")
        branches = self.branches()
        saved = self.tug(self.ios, "stories", "show", GITHUB_KEY)[1]

        code, out, err = self.write_report(GITHUB_KEY.upper())
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn(GITHUB_REPORT, out)
        page = (self.ios / GITHUB_REPORT).read_text(encoding="utf-8")
        risk = DRAFT["risks"][0]
        for expected in (
            "Delivery fee &lt;script&gt;alert(1)&lt;/script&gt;", "https://github.com/acme/shop-ios/issues/311",
            "Planning report", DRAFT["outcome"], DRAFT["criteria"][0], "Criterion 1",
            risk["condition"], risk["failure"], risk["check"],
        ):
            self.assertIn(expected, page)
        self.assertNotIn("<script>", page)
        self.assertEqual(head, self.git(self.ios, "rev-parse", "HEAD"))
        self.assertEqual(branches, self.branches())
        self.assertEqual(saved, self.tug(self.ios, "stories", "show", GITHUB_KEY)[1])
        self.assertEqual(self.git(self.ios, "status", "--porcelain"), "")
        instructions = (self.ios / ".claude/rules/tugboat.md").read_text(encoding="utf-8")
        skill = (self.ios / ".claude/skills/tug-inversion-report/SKILL.md").read_text(encoding="utf-8")
        self.assertIn("For a risky story, use `tug-inversion-report`", instructions)
        self.assertIn("tug inversion 'SHOP-123'", skill)

    def test_a_jira_report_accepts_standard_input_and_replaces_its_previous_page(self):
        self.save_story(JIRA)
        with contextlib.chdir(self.ios), mock.patch("sys.stdin", io.StringIO(json.dumps(DRAFT))):
            code, out, err = run("inversion", "SHOP-123")
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn(JIRA_REPORT, out)
        report = self.ios / JIRA_REPORT
        original = report.read_text(encoding="utf-8")
        self.assertIn("https://acme.atlassian.net/browse/SHOP-123", original)

        code, _, err = self.write_report("SHOP-123", {**DRAFT, "risks": []})
        self.assertEqual(code, 1)
        self.assertIn("the inversion report was not written", err)
        self.assertEqual(report.read_text(encoding="utf-8"), original)

        revised = {**DRAFT, "risks": [{**DRAFT["risks"][0], "check": "Verify the fee after a delayed response."}]}
        self.assertEqual(self.write_report("SHOP-123", revised)[0], 0)
        self.assertIn("Verify the fee after a delayed response.", report.read_text(encoding="utf-8"))
        self.assertEqual(list(report.parent.iterdir()), [report])

    def test_a_story_outside_the_saved_list_cannot_get_a_report(self):
        self.save_story(GITHUB)
        code, _, err = self.write_report("acme/shop-ios#999")
        self.assertEqual(code, 1)
        self.assertIn("the story is not in the saved list", err)
        self.assertFalse((self.ios / ".tugboat/reports/inversion").exists())

    def test_a_report_cannot_replace_a_tracked_file_or_write_through_a_link(self):
        self.save_story(GITHUB)
        report = self.ios / GITHUB_REPORT
        report.parent.mkdir(parents=True)
        source = self.ios / "Shop/App.swift"
        original = source.read_bytes()
        report.symlink_to(source)
        code, _, err = self.write_report(GITHUB_KEY)
        self.assertEqual(code, 1)
        self.assertIn("through a symbolic link", err)
        self.assertEqual(source.read_bytes(), original)

        report.unlink()
        report.write_text("Existing project file.\n", encoding="utf-8")
        self.git(self.ios, "add", "-f", GITHUB_REPORT)
        code, _, err = self.write_report(GITHUB_KEY)
        self.assertEqual(code, 1)
        self.assertIn("over tracked files", err)
        self.assertEqual(report.read_text(encoding="utf-8"), "Existing project file.\n")


if __name__ == "__main__":
    unittest.main()
