import json
import os
import time
import unittest
from html.parser import HTMLParser

from tugboat import acceptance, analysis, brief, checkrun, note_evidence, recordstore
from tugboat.strict_json import pretty_json

from test_knowledge import note
from test_taskstart import KEY, StartCase

STORY = """## Story
As a shopper I want to see the delivery fee.

## Acceptance criteria

- [ ] The total shows the delivery fee on its own line.
- [x] The fee is <b>bold</b> when it is above 5 euros.
- [ ] It works offline.

## Out of scope
- Taxes.
"""
SOURCE = {"kind": "task-list", "name": "Acceptance criteria"}


class ExtractTests(unittest.TestCase):
    def test_each_source_kind_keeps_the_tracker_text(self):
        criteria, notes = acceptance.extract(STORY, SOURCE)
        self.assertEqual(criteria, ["The total shows the delivery fee on its own line.", "The fee is <b>bold</b> when it is above 5 euros.", "It works offline."])
        self.assertEqual(notes, [])
        section = acceptance.extract("# Acceptance criteria\n\nThe fee is shown.\n\nIt is rounded\nto cents.\n# Next\nx", {"kind": "section", "name": "Acceptance criteria"})
        self.assertEqual(section[0], ["The fee is shown.", "It is rounded to cents."])  # no list: one criterion per paragraph
        field = acceptance.extract("1. The fee is shown.\n2) It is rounded.", {"kind": "field", "name": "Acceptance Criteria (customfield_10042)"})
        self.assertEqual(field[0], ["The fee is shown.", "It is rounded."])
        body = acceptance.extract("Text\n- [ ] One.\n- plain\n- [x] Two.", {"kind": "task-list", "name": "body"})
        self.assertEqual(body[0], ["One.", "Two."])

    def test_stories_written_another_way_are_read_and_the_difference_is_named(self):
        for name, text, expected, notes in (
            ("a shorter heading", "## Acceptance\n\n- [x] Staff create a plan.\n## Notes", ["Staff create a plan."], ['the criteria were found under "Acceptance", and the project profile names "Acceptance criteria"']),
            ("a bold line", "Intro\n**Acceptance**\n- [ ] Events work.\n\n**Depends on:** S9", ["Events work."], ['the criteria were found under "Acceptance", and the project profile names "Acceptance criteria"']),
            ("a plain list", "**Acceptance criteria**\n- Note attached.", ["Note attached."], ["they are a plain list, not check boxes"]),
        ):
            with self.subTest(name=name):
                self.assertEqual(acceptance.extract(text, SOURCE), (expected, notes))
        self.assertEqual(acceptance.extract("## Story\nOnly text.\n## Accessibility\n- [ ] Large text.", SOURCE), ([], []))  # another heading that starts alike is not taken


class ReportCase(StartCase):
    def setUp(self):
        super().setUp()
        code, out, err = self.tug(self.ios, "profile", "set-criteria", "--kind", "task-list", "--name", "Acceptance criteria", "--yes")
        self.assertEqual((code, err), (0, ""), out)
        self.merge()
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        self.start_cli(KEY)
        time.sleep(0.01)
        self.earlier_steps()

    def earlier_steps(self):
        """The loop's order: the checks and the analysis have a result for the commit before the acceptance report."""
        checkrun.record(self.ios, self.address, [checkrun.Outcome("build", "passed", None, 3, None)])
        time.sleep(0.01)
        analysis.record(self.ios, self.address, analysis.Verdict("passed", None, []))
        time.sleep(0.01)

    def cli(self, *argv, text=None, judgement=None):
        if text is not None:
            path = self.tmp / "story.md"
            path.write_text(text, encoding="utf-8")
            argv = (*argv, "--file", os.fspath(path))
        if judgement is not None:
            path = self.tmp / "review.json"
            path.write_text(json.dumps(judgement), encoding="utf-8")
            argv = (*argv, "--file", os.fspath(path))
        return self.tug(self.ios, "acceptance", *argv)

    def test_fresh_tracker_comparison_reports_affected_note_without_repeating_it(self):
        name = "checkout.md"
        title = "Original checkout instructions"
        source_file = "Shop/App.swift"
        self.push(*note(name, title, [source_file]))
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        self.assertEqual(self.cli("compare", "--key", KEY, text=STORY)[0], 0)
        code, out, err = self.tug(self.ios, "notes", "--snapshot", name, "--story", KEY, "--criteria", source_file)
        self.assertEqual((code, err), (0, ""), out)
        self.push(note_evidence.FILE, pretty_json({
            "schema": note_evidence.SCHEMA, "repos": ["acme/shop-ios"], "notes": json.loads(out),
        }))
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        self.assertIn(title, self.tug(self.ios, "notes", source_file)[1])
        code, out, err = self.cli("compare", "--key", KEY, text=STORY.replace("It works offline.", "It requires a connection."))
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("Knowledge notes: 1 evidence entry needs review", out)
        self.assertNotIn(title, out)
        self.assertNotIn(title, self.tug(self.ios, "notes", source_file)[1])

    def report(self):
        return [item.record for item in recordstore.read_all(self.address).records if item.record.get("report") == "acceptance"][-1]

    def result(self):
        return next(line for line in brief.build(self.ios, self.address).splitlines() if line.startswith("- acceptance:"))


class ReportTests(ReportCase):
    def test_criteria_are_listed_with_their_tracker_text_and_judged_by_number(self):
        code, out, err = self.cli("criteria", text=STORY)
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("Acceptance criteria of acme/shop-ios#311, from the task-list \"Acceptance criteria\", as the tracker has them:\n  1. The total shows the delivery fee on its own line.\n  2. The fee is <b>bold</b>", out)
        judgement = {"criteria": [
            {"number": 1, "status": "met", "evidence": "CheckoutTests.testFeeLine checks the row and passed for this commit."},
            {"number": 2, "status": "not-met", "evidence": "The fee label has no bold style."},
        ]}  # fmt: skip
        code, out, err = self.cli("record", judgement=judgement)
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("Note: criterion 3 was not judged, so it is unverified.", out)
        self.assertIn(": failed, 3 criteria: 1 met, 1 not met, 1 unverified. It grants no product acceptance.", out)
        report = self.report()
        self.assertEqual([(item["text"], item["status"]) for item in report["criteria"]], [
            ("The total shows the delivery fee on its own line.", "met"),
            ("The fee is <b>bold</b> when it is above 5 euros.", "not-met"),
            ("It works offline.", "unverified"),
        ])  # fmt: skip
        self.assertEqual(report["commit"], self.git(self.ios, "rev-parse", "HEAD"))
        self.assertEqual(self.result(), "- acceptance: failed (not compared with the tracker's criteria as they are now). 3 criteria: 1 met, 1 not met, 1 unverified")

    def test_a_passing_build_does_not_make_a_criterion_met(self):
        self.cli("criteria", text=STORY)
        judgement = {"criteria": [
            {"number": 1, "status": "met", "evidence": "The build passed."},
            {"number": 2, "status": "met", "evidence": "Analysis clean"},
            {"number": 3, "status": "met", "evidence": None},
        ]}  # fmt: skip
        code, out, _ = self.cli("record", judgement=judgement)
        self.assertEqual(code, 0)
        self.assertIn("Note: criterion 1 is unverified, not met: a passing build or a clean analysis does not show the behaviour.", out)
        self.assertIn("Note: criterion 3 is unverified, not met: it names no evidence.", out)
        self.assertEqual([item["status"] for item in self.report()["criteria"]], ["unverified", "unverified", "unverified"])
        self.assertEqual(self.result(), "- acceptance: untested (not compared with the tracker's criteria as they are now). 3 criteria: 3 unverified")

    def test_a_story_with_no_criteria_gives_a_blocked_report_never_an_empty_pass(self):
        code, out, err = self.cli("criteria", text="## Story\nShow the fee.\n")
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn('Blocked: Recorded the acceptance report of acme/shop-ios#311', out)
        report = self.report()
        self.assertEqual((report["criteria"], report["blocked_reason"]), ([], 'the story has no acceptance criteria in its task-list "Acceptance criteria"'))
        self.assertTrue(self.result().startswith("- acceptance: blocked"))

    def test_the_page_is_written_bound_to_the_commit_and_shows_tracker_text_as_text(self):
        self.cli("criteria", text=STORY)
        code, out, _ = self.cli("record", judgement={"criteria": [{"number": 1, "status": "met", "evidence": "FeeTests.testRow passed."}]})
        head = self.git(self.ios, "rev-parse", "HEAD")[:12]
        self.assertIn(f"The page: .tugboat/reports/acceptance-{head}.html", out)
        page = (self.ios / f".tugboat/reports/acceptance-{head}.html").read_text(encoding="utf-8")
        tags = []

        class Seen(HTMLParser):
            def handle_starttag(self, tag, attrs):
                tags.append(tag)

        Seen().feed(page)
        self.assertNotIn("b", tags)  # the tracker's <b> is shown as text
        self.assertIn("&lt;b&gt;bold&lt;/b&gt;", page)
        self.assertIn("This report grants no product acceptance.", page)
        self.assertTrue((self.ios / f".tugboat/reports/acceptance-{head}.md").is_file())
        self.assertEqual(self.git(self.ios, "status", "--porcelain"), "")

    def test_the_acceptance_report_waits_for_the_checks_and_the_analysis_of_the_commit(self):
        (self.ios / "Shop/App.swift").write_text("// next\n", encoding="utf-8")
        self.git(self.ios, "commit", "--quiet", "-am", "Next")
        code, _, err = self.cli("criteria", text=STORY)
        self.assertEqual(code, 1)
        self.assertIn("the checks have no result for this commit yet. Run `tug checks run` first; the acceptance report follows.", err)
        time.sleep(0.01)
        checkrun.record(self.ios, self.address, [checkrun.Outcome("build", "passed", None, 3, None)])
        code, _, err = self.cli("criteria", text=STORY)
        self.assertIn("the code analysis has no result for this commit yet. Run the skill `tug-analyse-code` first", err)
        self.assertIsNone(acceptance.read_pending(self.ios))

    def test_a_judgement_for_another_commit_is_refused(self):
        self.cli("criteria", text=STORY)
        (self.ios / "Shop/App.swift").write_text("// next\n", encoding="utf-8")
        self.git(self.ios, "commit", "--quiet", "-am", "Next")
        code, _, err = self.cli("record", judgement={"criteria": []})
        self.assertEqual(code, 1)
        self.assertIn("the commit changed after the criteria were read", err)

    def test_without_a_criteria_source_the_report_is_blocked(self):
        self.tug(self.ios, "profile", "set-criteria", "--kind", "task-list", "--name", "x", "--yes")  # irrelevant: the approved profile counts
        pending = acceptance.take_criteria(self.ios, {"tracker": "github-projects", "key": KEY}, None, STORY)
        self.assertEqual(pending, [])
        judged = acceptance.judge(self.ios, None, acceptance.read_pending(self.ios))
        self.assertEqual(judged.blocked_reason, "where this project keeps acceptance criteria is not chosen yet; the skill `tug-criteria-source` chooses it")


if __name__ == "__main__":
    unittest.main()
