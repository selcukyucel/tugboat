import unittest

from tugboat import securityreview
from tugboat.errors import DataError
from test_knowledge import GITHUB_TOKEN

PATH = "Shop/Fee.swift"
FINDING = {
    "severity": "high", "rule": "permissions", "path": PATH, "line": 1,
    "title": "Missing access check", "detail": "The fee is visible to signed-out users.",
    "evidence": "Line 1 sets authorised to true.",
}


def result(report):
    return {"status": "passed", "inspected": [PATH], "rules": ["permissions"], "limitations": [], "findings": [],
            "evidence": [{"report": report, "check": "test", "observation": "FeeTests checks access before showing fees."}]}


class SecurityTests(unittest.TestCase):
    def evaluate(self, outcome="passed", **changes):
        scope = {"paths": [PATH], "rules": ["permissions"]}
        run = {"invocation": "security-1", "started": "start", "finished": "end", "result": result("current") | changes}
        return securityreview.evaluate(run, scope | {"checks": {"current": {"test": outcome}}})

    def test_pass_requires_coverage_and_current_evidence(self):
        self.assertEqual(self.evaluate().status, "passed")
        for field in ("rules", "inspected", "evidence"):
            with self.subTest(field=field):
                self.assertEqual(self.evaluate(**{field: []}).status, "untested")
        self.assertEqual(self.evaluate("failed").status, "untested")
        self.assertEqual(self.evaluate(limitations=["Missing scan"]).status, "untested")
        self.assertEqual(securityreview.evaluate({}, {}).status, "blocked")

    def test_reported_failure_survives_incomplete_evidence(self):
        for status in ("blocked", "untested"):
            self.assertEqual(self.evaluate(status=status, limitations=["Incomplete"]).status, status)
        review = self.evaluate(findings=[FINDING], evidence=[])
        self.assertEqual(review.status, "failed")
        self.assertEqual(review.findings[0], FINDING)

    def test_reject_stale_unsafe_and_contradictory_results(self):
        for changes in ({"evidence": result("old")["evidence"]},
                        {"evidence": [result("current")["evidence"][0] | {"check": "unknown"}]},
                        {"limitations": [GITHUB_TOKEN]}, {"status": "failed"}, {"status": "blocked"},
                        {"inspected": ["../File.swift"]}, {"inspected": [PATH, PATH]},
                        {"findings": [FINDING | {"rule": "unrelated"}]},
                        {"findings": [FINDING | {"path": "Other.swift"}]},
                        {"findings": [FINDING | {"severity": "unknown"}]}):
            with self.subTest(fields=changes.keys()), self.assertRaises(DataError):
                self.evaluate(**changes)
