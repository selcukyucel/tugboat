import json
import os
import time
import unittest
from datetime import datetime, timedelta, timezone

from tugboat import analysis, brief, checkrun, recordstore

from test_taskstart import KEY, StartCase

FINDING = {"severity": "high", "title": "Force unwrap of the fee", "detail": "The fee can be nil when the cart is empty.", "path": "Shop/Fee.swift", "line": 2, "rule": None}


class AnalysisCase(StartCase):
    """A started task with one commit on top of where it started."""

    def setUp(self):
        super().setUp()
        self.start_cli(KEY)
        time.sleep(0.01)
        (self.ios / "Shop/Fee.swift").write_text("let fees: [String: Int] = [:]\nlet fee = fees[\"cart\"]!\n", encoding="utf-8")
        self.git(self.ios, "add", "-A")
        self.git(self.ios, "commit", "--quiet", "-m", "Add the fee")
        self.checks_ran()

    def checks_ran(self):
        """The loop's order: the checks have a result for the commit before the analysis."""
        time.sleep(0.01)
        checkrun.record(self.ios, self.address, [checkrun.Outcome("build", "passed", None, 3, None)])
        time.sleep(0.01)

    def analysis_cli(self, *argv, review=None):
        if review is not None:
            given = self.tmp / "review.json"
            given.write_text(json.dumps(review), encoding="utf-8")
            argv = (*argv, "--file", os.fspath(given))
        return self.tug(self.ios, "analysis", *argv)

    def review(self, complete=True, files=("Shop/Fee.swift",), findings=(), reason=None):
        return {"complete": complete, "files_reviewed": list(files), "findings": list(findings), "reason": reason}

    def result(self):
        text = brief.build(self.ios, self.address)
        return next(line for line in text.splitlines() if line.startswith("- analysis:"))


class PrepareTests(AnalysisCase):
    def test_prepare_names_the_candidate_the_files_and_the_diff_inside_the_repo(self):
        code, out, err = self.analysis_cli("prepare")
        self.assertEqual((code, err), (0, ""), out)
        head = self.git(self.ios, "rev-parse", "HEAD")
        self.assertIn(f"Candidate: commit {head[:12]}, compared with ", out)
        self.assertIn("Changed files (1):\n  Shop/Fee.swift\n", out)
        self.assertIn(f"The diff: .tugboat/analysis/{head[:12]}.diff", out)
        diff = (self.ios / f".tugboat/analysis/{head[:12]}.diff").read_text(encoding="utf-8")
        self.assertIn('+let fee = fees["cart"]!', diff)
        self.assertEqual(self.git(self.ios, "status", "--porcelain"), "")  # Git sees nothing of it

    def test_uncommitted_changes_or_no_reviewer_give_no_analysis(self):
        (self.ios / "Shop/Fee.swift").write_text("// changed\n", encoding="utf-8")
        code, _, err = self.analysis_cli("prepare")
        self.assertIn("tracked files have changes that are not committed", err)
        self.git(self.ios, "checkout", "--quiet", "--", "Shop/Fee.swift")
        (self.ios / analysis.REVIEWER).unlink()
        code, out, _ = self.analysis_cli("prepare")
        self.assertEqual(code, 1)
        self.assertIn("Blocked: no reviewer agent in this repo.", out)
        self.assertIn("- analysis: blocked", self.result())  # a missing reviewer is never a clean result


class RecordTests(AnalysisCase):
    def setUp(self):
        super().setUp()
        self.analysis_cli("prepare")

    def test_a_finding_is_recorded_as_failed_and_shown_in_the_brief(self):
        code, out, err = self.analysis_cli("record", review=self.review(findings=[FINDING]))
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn(": failed, 1 finding.", out)
        self.assertEqual(self.result(), "- analysis: failed. 1 finding")
        report = next(item.record for item in recordstore.read_all(self.address).records if item.record.get("report") == "analysis")
        self.assertEqual([finding["title"] for finding in report["findings"]], ["Force unwrap of the fee"])
        self.assertIn("Next action: Show the findings to the developer, and let them choose what happens next.", brief.build(self.ios, self.address))
        self.assertFalse((self.ios / ".tugboat/analysis/pending.json").exists())

    def test_only_a_complete_review_of_every_file_in_time_is_passed(self):
        for name, review, expected in (
            ("incomplete", self.review(complete=False, reason="no diff was given"), "the reviewer called its review incomplete: no diff was given"),
            ("a file not covered", self.review(files=()), "the review did not cover every changed file: Shop/Fee.swift"),
        ):
            with self.subTest(name=name):
                verdict = analysis.judge(self.ios, review, analysis.read_pending(self.ios))
                self.assertEqual((verdict.status, verdict.reason), ("untested", expected))
        late = analysis.judge(self.ios, self.review(), analysis.read_pending(self.ios), now=datetime.now(timezone.utc) + timedelta(minutes=21))
        self.assertEqual((late.status, late.reason), ("untested", "the review took longer than 20 minutes"))  # a forced timeout
        self.assertEqual(analysis.judge(self.ios, self.review(), None).status, "untested")  # not set up
        self.assertEqual(analysis.judge(self.ios, self.review(), analysis.read_pending(self.ios)), analysis.Verdict("passed", None, []))

    def test_a_file_or_a_commit_that_changed_during_the_review_gives_untested(self):
        (self.ios / "Shop/App.swift").write_text("// the reviewer must not write\n", encoding="utf-8")
        verdict = analysis.judge(self.ios, self.review(), analysis.read_pending(self.ios))
        self.assertEqual((verdict.status, verdict.reason), ("untested", "files in the repo changed while the review ran"))
        self.git(self.ios, "commit", "--quiet", "-am", "Another change")
        verdict = analysis.judge(self.ios, self.review(), analysis.read_pending(self.ios))
        self.assertEqual(verdict.reason, "the candidate changed while it was reviewed: a new commit was made")

    def test_an_unchanged_candidate_reuses_its_report_and_a_changed_one_is_analysed_again(self):
        self.analysis_cli("record", review=self.review())
        code, out, _ = self.analysis_cli("prepare")
        self.assertEqual(code, 0)
        self.assertIn("The analysis of this candidate is current: passed. no findings in the reviewed change. It is not run again.", out)
        self.git(self.ios, "commit", "--quiet", "--amend", "-m", "Add the fee, reworded")  # the same files
        self.assertIn("is current", self.analysis_cli("prepare")[1])
        (self.ios / "Shop/Fee.swift").write_text("let fee = 1\n", encoding="utf-8")
        self.git(self.ios, "commit", "--quiet", "-am", "Fix the fee")
        code, _, err = self.analysis_cli("prepare")
        self.assertIn("the checks have no result for this commit yet. Run `tug checks run` first", err)  # the order of the loop
        self.assertFalse((self.ios / ".tugboat/analysis/pending.json").exists())
        self.checks_ran()
        out = self.analysis_cli("prepare")[1]
        self.assertIn("Changed files (1):", out)  # analysed again

    def test_the_agent_can_record_that_the_review_could_not_run(self):
        code, out, _ = self.analysis_cli("record", "--blocked", "this agent tool cannot run the reviewer in a context of its own")
        self.assertEqual(code, 0)
        self.assertEqual(self.result(), "- analysis: blocked. this agent tool cannot run the reviewer in a context of its own")


if __name__ == "__main__":
    unittest.main()
