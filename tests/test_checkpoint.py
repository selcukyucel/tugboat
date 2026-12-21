import time
import unittest

from tugboat import acceptance, analysis, brief, checkpoint, checkrun, recordstore

from test_acceptanceverify import executed_test, fee_review
from test_taskstart import KEY, StartCase

FINDINGS = [
    {"severity": "high", "title": "Division by zero in averageFee", "detail": "An empty cart crashes.", "path": "Shop/Fee.swift", "line": 7, "rule": None},
    {"severity": "low", "title": "No test for the fee", "detail": "Nothing checks it.", "path": None, "line": None, "rule": None},
]


class CheckpointCase(StartCase):
    def setUp(self):
        super().setUp()
        self.start_cli(KEY)
        time.sleep(0.01)
        self.commit_change("let fee = 1\n")

    def commit_change(self, text):
        (self.ios / "Shop/Fee.swift").write_text(text, encoding="utf-8")
        self.git(self.ios, "add", "-A")
        self.git(self.ios, "commit", "--quiet", "-m", "change")
        time.sleep(0.01)

    def reports(self, *, checks="passed", findings=(), acceptance_status="met"):
        """The three reports for the current commit, as the loop records them."""
        checkrun.record(self.ios, self.address, [checkrun.Outcome("build", "passed", None, 3, None), checkrun.Outcome("test", checks, None, 9, None, passed_tests=(executed_test()["test"],), assertions=(executed_test(),), complete=True)])
        time.sleep(0.01)
        analysis.record(self.ios, self.address, analysis.Verdict("failed" if findings else "passed", None, list(findings)))
        time.sleep(0.01)
        state, _ = checkrun.held_task(self.ios, self.address, None)
        source = {"kind": "task-list", "name": "body"}
        criteria = acceptance.take_criteria(self.ios, state.task, source, "- [ ] The fee shows.\n")
        acceptance.compare(self.ios, state, criteria, source=source)
        given = fee_review(state) if acceptance_status == "met" else {"criteria": [{"number": 1, "status": acceptance_status, "evidence": None}]}
        acceptance.record(self.ios, self.address, acceptance.judge(self.ios, given, acceptance.read_pending(self.ios), context=(self.address, state)))
        time.sleep(0.01)

    def cli(self, *argv):
        if argv[0] == "choose" and "--snapshot" not in argv:
            argv = (*argv, "--snapshot", self.checkpoint_id)
        result = self.tug(self.ios, "checkpoint", *argv)
        if argv[0] == "show" and result[0] == 0:
            self.checkpoint_id = result[1].split("Checkpoint ID: ")[-1].splitlines()[0]
        return result

    def text(self):
        return brief.build(self.ios, self.address)


class ShowTests(CheckpointCase):
    def test_after_the_reports_one_recommendation_and_the_other_choices_are_shown(self):
        self.reports(findings=FINDINGS)
        code, out, err = self.cli("show")
        self.assertEqual((code, err), (0, ""), out)
        head = self.git(self.ios, "rev-parse", "HEAD")[:12]
        for line in (
            f"Checkpoint of {KEY} at commit {head}:",
            "  Checks: build passed, test passed",
            "  Code analysis: failed. 2 findings",
            "  Acceptance report: passed. 1 criteria: 1 met",
            "  Finding 1, high: Division by zero in averageFee (Shop/Fee.swift:7)",
            "  Finding 2, low: No test for the fee",
            "Recommended: fix one finding, because something failed: a check, a finding of the analysis, or a criterion that is not met.",
            "Or: inspect the findings; leave the code unchanged; pause; switch task.",
            "Nothing is chosen until the developer says which. Silence or a greeting chooses nothing.",
        ):
            with self.subTest(line=line):
                self.assertIn(line + "\n", out)
        self.assertIn("Records waiting to be published:", out)
        # The open question is kept: a later session's brief shows it.
        self.assertIn("The developer was asked and has not answered: Recommended: fix one finding, because something failed", self.text())

    def test_green_reports_without_independent_execution_recommend_inspection(self):
        self.reports()
        out = self.cli("show")[1]
        self.assertIn("Recommended: inspect the findings, because the reports do not establish independent review", out)
        self.assertIn("acceptance-verifier: delegation unverified", out)
        self.assertIn("manual review of this commit", out)
        self.assertIn("Criterion 1 lacks independent evidence: The fee shows.", out)
        self.assertIn("Security review skipped by policy", out)
        self.assertNotIn("Recommended: leave the code unchanged", out)

    def test_sensitive_change_remains_unverified_after_explicit_choice(self):
        self.commit_change("let authorised = true\n")
        self.reports()
        self.assertIn("security-reviewer: delegation unverified", self.cli("show")[1])
        self.assertEqual(self.cli("choose", "leave-unchanged", "--said", "Leave it as it is for now.")[0], 0)
        self.assertIn("security-reviewer: delegation unverified", self.cli("show")[1])

    def test_an_unverified_criterion_recommends_inspecting(self):
        self.reports(acceptance_status="unverified")
        self.assertIn("Recommended: inspect the findings, because a result is blocked or untested", self.cli("show")[1])

    def test_missing_reports_allow_inspection_and_named_repairs(self):
        self.cli("show")
        self.assertEqual(self.cli("choose", "inspect-findings", "--said", "Inspect the blockers.")[0], 0)
        self.cli("show")
        self.assertEqual(self.cli("choose", "fix-findings", "--detail", "Repair the build", "--said", "Repair the build.")[0], 0)
        self.assertEqual(self.cli("choose", "leave-unchanged", "--said", "Keep it unchanged.")[0], 1)

    def test_missing_or_stale_reports_prevent_other_choices(self):
        out = self.cli("show")[1]
        self.assertIn("Before other choices: the checks, the code analysis, the acceptance report are not there or not current for this commit: run them first.", out)
        code, _, err = self.cli("choose", "pause", "--said", "Let us pause here.")
        self.assertEqual(code, 1)
        self.assertIn("the reports are not all current for this commit", err)


class ChooseTests(CheckpointCase):
    def setUp(self):
        super().setUp()
        self.reports(findings=FINDINGS)
        self.cli("show")

    def test_silence_or_a_greeting_changes_nothing(self):
        before = len(recordstore.read_all(self.address).records)
        for said in ("", "hi", "Hello!", "ok", "OK, thanks!", "sounds good", "thanks", "yes"):
            with self.subTest(said=said):
                code, _, err = self.cli("choose", "leave-unchanged", "--said", said)
                self.assertEqual(code, 1)
                self.assertIn("what the developer said chooses nothing", err)
        self.assertEqual(len(recordstore.read_all(self.address).records), before)
        self.assertIn("The developer was asked and has not answered", self.text())

    def test_one_repair_is_one_finding_and_afterwards_the_three_reports_are_fresh(self):
        code, _, err = self.cli("choose", "fix-findings", "--said", "fix it")
        self.assertIn("a repair covers one correction", err)
        code, _, err = self.cli("choose", "fix-findings", "--finding", "3", "--said", "fix the third")
        self.assertIn("there is no finding 3", err)
        code, out, err = self.cli("choose", "fix-findings", "--finding", "1", "--said", "Fix the division by zero, please.")
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("Recorded the developer's choice for acme/shop-ios#311: fix one finding (finding 1: Division by zero in averageFee).", out)
        text = self.text()
        self.assertIn("Next action: Fix finding 1: Division by zero in averageFee, and nothing else. Commit it, then run the checks, the code analysis, and the acceptance report again.", text)
        self.assertNotIn("has not answered", text)
        # The repair: a new commit makes the three reports stale, and the checkpoint waits for them.
        self.commit_change("let fee = cart.isEmpty ? 0 : 1\n")
        self.assertIn("Before other choices:", self.cli("show")[1])
        self.reports()
        out = self.cli("show")[1]
        self.assertIn("  Code analysis: passed", out)
        self.assertNotIn("stale", out)
        self.assertIn("Recommended: inspect the findings", out)

    def test_leaving_the_code_unchanged_keeps_the_findings_visible(self):
        code, out, _ = self.cli("choose", "leave-unchanged", "--said", "Leave it as it is for now.")
        self.assertEqual(code, 0)
        text = self.text()
        self.assertIn("- analysis: failed. 2 findings", text)
        self.assertIn("Next action: The code stays as it is. The findings and the open criteria stay visible.", text)
        self.assertIn("  Finding 1, high: Division by zero in averageFee", self.cli("show")[1])


if __name__ == "__main__":
    unittest.main()
