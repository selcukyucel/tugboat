import copy
import json
import tempfile
import unittest
from pathlib import Path

from tugboat import acceptanceverify, checkrun, taskreport
from tugboat.errors import DataError
from test_knowledge import GITHUB_TOKEN

REPORT = "20261220T120000Z-123456abcdef"
TEST = "ShopTests.testFee"


def assessment(snapshot):
    scope = snapshot["verification"]
    return {"criteria": [
        {"number": criterion["number"], "digest": criterion["digest"], "status": "met",
         "observation": "The fee appears on a separate row.",
         "tests": [{"report": scope["test_report"], "test": TEST}], "limitations": []}
        for criterion in scope["criteria"]
    ]}


class VerificationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        index = [taskreport.identity(TEST)]
        self.file = self.folder / f"{REPORT}.tests.json"
        self.file.write_text(json.dumps(index))
        self.criteria = [{"text": "The fee shows.", "status": "met"}]
        self.scope = {"test_report": REPORT, "test_index": taskreport.identity(index), "originals_confirmed": True,
                      "criteria": [{"number": 1, "digest": taskreport.identity("The fee shows."), "claim": "met"}]}
        self.result = assessment({"verification": self.scope})

    def evaluate(self, **changes):
        result = copy.deepcopy(self.result)
        if result["criteria"]:
            result["criteria"][0].update(changes)
        run = {"invocation": "verified-1", "started": "start", "finished": "end", "result": result}
        return acceptanceverify.evaluate(run, self.scope, self.folder, self.criteria)

    def test_requires_a_named_test_and_behaviour_for_every_claim(self):
        self.assertEqual(self.evaluate().status, "passed")
        for changes in ({"tests": []}, {"observation": None}, {"observation": "Build passed."}, {"observation": "Clean review."},
                        {"observation": "The analysis is clean."}, {"limitations": ["Missing coverage."]},
                        {"tests": [{"report": REPORT, "test": "Unknown"}]},
                        {"tests": [{"report": "older-run", "test": TEST}]}):
            with self.subTest(changes=changes):
                self.assertEqual(self.evaluate(**changes).status, "untested")
        self.result["criteria"] = []
        self.assertIn("Missing verifier assessment", " ".join(self.evaluate().lines))

    def test_one_unverified_criterion_prevents_the_entire_result_from_passing(self):
        self.criteria.append({"text": "The tax shows.", "status": "met"})
        self.scope["criteria"].append({"number": 2, "digest": taskreport.identity("The tax shows."), "claim": "met"})
        result = self.evaluate()
        self.assertEqual(result.status, "untested")
        self.assertIn("Criterion 2: The tax shows.", " ".join(result.lines))

    def test_incomplete_tracker_observation_and_tampered_index(self):
        self.scope["originals_confirmed"] = False
        self.assertEqual(self.evaluate().status, "untested")
        self.scope["originals_confirmed"] = True
        self.file.write_text(json.dumps([taskreport.identity(TEST), taskreport.identity("fake")]))
        self.assertEqual(self.evaluate().status, "untested")
        self.file.unlink()
        self.assertEqual(self.evaluate().status, "untested")

    def test_conflicts_and_unavailable_evidence_never_pass(self):
        self.assertEqual(self.evaluate(status="not-met").status, "failed")
        self.assertEqual(self.evaluate(status="blocked").status, "blocked")
        self.assertEqual(self.evaluate(status="unverified").status, "untested")
        self.criteria[0]["status"] = "not-met"
        self.assertIn("Conflicting assessments", " ".join(self.evaluate().lines))
        self.assertEqual(self.evaluate().status, "untested")

    def test_rejects_changed_text_duplicate_rows_and_secret_values(self):
        for changes in ({"number": True}, {"digest": "stale"}, {"observation": GITHUB_TOKEN}):
            with self.assertRaises(DataError):
                self.evaluate(**changes)
        self.result["criteria"] *= 2
        with self.assertRaises(DataError):
            self.evaluate()

    def test_xctest_requires_matching_pass_count(self):
        output = "Test Case '-[ShopTests testFee]' passed (0.001 seconds).\n"
        self.assertEqual(checkrun.passing_tests({"passedTests": 1}, output), ("-[ShopTests testFee]",))
        self.assertEqual(checkrun.passing_tests({"passedTests": 2}, output), ())
        self.assertEqual(checkrun.passing_tests({"passedTests": 1, "failedTests": 1}, output), ())
