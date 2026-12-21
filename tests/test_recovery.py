import hashlib

from tugboat import acceptance, profile, publish, records, recordstore, recovery, stories, storychanges, taskstate

from test_checkpoint import CheckpointCase
from test_init import InitCase, TEAM
from test_questions import Commands, PRODUCT, REPO, TASK
from test_stories import JIRA
from test_taskstart import KEY, StartCase


def snapshot(*roots):
    return {p: hashlib.sha256(p.read_bytes()).digest() for root in roots for p in root.rglob("*") if p.is_file()}


class RecoveryTests(CheckpointCase):
    def recover(self, *args):
        code, out, err = self.tug(self.ios, "task", "recover", KEY, *args)
        self.assertEqual((code, err), (0, ""), out)
        return out

    def test_all_cases_preserve_dirty_work_claims_history_and_cache_even_with_gaps(self):
        self.reports(checks="failed")
        publish.publish(self.address, publish.plan(self.address))
        (self.ios / "staged.swift").write_text("private staged work")
        self.git(self.ios, "add", "staged.swift")
        (self.ios / "Shop/Fee.swift").write_text("private unstaged work")
        (self.ios / "notes").write_text("private untracked work")
        for partial in (False, True):
            if partial:
                (self.store / recordstore.task_path(TASK) / (records.new_id() + recordstore.SUFFIX)).write_text("{")
            before = snapshot(self.ios, self.tmp / "home", self.remote)
            for case in recovery.CASES:
                with self.subTest(case=case, partial=partial):
                    text = self.recover("--case", case)
                    self.assertEqual("Incomplete history" in text, partial, text)
                    for expected in ("published pat-dev", "test failed", "Claim: pat-dev", "staged.swift",
                                     "Shop/Fee.swift", "?? notes", f"Recovery options for {case}", "2. ",
                                     "Preserves:", "Consequence:", "Verify again:"):
                        self.assertIn(expected, text)
                    self.assertNotIn("private", text)
                    after = snapshot(self.ios, self.tmp / "home", self.remote)
                    self.assertFalse([p for p in before.keys() | after.keys() if before.get(p) != after.get(p)])

    def test_infer_story_branch_and_older_candidate(self):
        self.reports()
        old = self.git(self.ios, "rev-parse", "HEAD")
        self.git(self.ios, "switch", "-qc", "feature/issue-999")
        self.commit_change("let fee = 2")
        text = self.recover()
        for expected in ("wrong-story", "wrong-branch", "earlier-review", "missing-step", old[:12],
                         self.git(self.ios, "rev-parse", "HEAD"), "Git ", "Earliest missing or stale evidence: checks"):
            self.assertIn(expected, text)

    def test_requirements_trace_does_not_store_or_show_tracker_values(self):
        self.reports()
        target = storychanges.observation_file(self.address, TASK["tracker"], KEY)
        for description in ("before", "confidential value"):
            storychanges.compare(self.address, profile.approved(self.clone), KEY, {"key": KEY, "description": description})
        acceptance.compare(self.ios, taskstate.load(self.address, TASK, REPO).state, ["New fee wording"])
        text = self.recover()
        for expected in ("changed: description", "requirements", "Earlier criterion 1", "The fee shows.", "Shop/Fee.swift"):
            self.assertIn(expected, text)
        self.assertNotIn("confidential value", target.with_suffix(".changes").read_text() + text)
        self.assertNotIn("New fee wording", text)
        self.assertIn("Earlier evidence: The fee is visible.", text)
        self.assertIn("Current criterion 1", text)
        for n in range(31):
            storychanges.compare(self.address, profile.approved(self.clone), KEY, {"key": KEY, "description": str(n)})
        self.assertEqual(len(storychanges.history(target)), 30)
        target.with_suffix(".changes").write_text("{")
        self.assertIn("history is unreadable", self.recover())

    def test_incident_learning_requires_the_reported_fix_to_match_head(self):
        head = self.git(self.ios, "rev-parse", "HEAD")
        args = ("--case", "incident")
        self.assertNotIn("tug-bug-learning", self.recover(*args))
        self.assertIn("tug-bug-learning", self.recover(*args, "--confirmed-fix", head))
        for prefix, fix in ((args, "1" * 40), (args, head[:7]), ((), head)):
            self.assertEqual(self.tug(self.ios, "task", "recover", KEY, *prefix, "--confirmed-fix", fix)[0], 1)


class RoutineRecovery(StartCase):
    def test_no_new_gate(self):
        self.start_cli(KEY)
        code, out, err = self.tug(self.ios, "task", "recover", KEY)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("No extra decision required", out)
        self.assertNotIn("Recovery options", out)


class JiraRecovery(Commands, InitCase):
    def test_before_claim(self):
        self.ok(self.ios, "--yes", "--team-repo", TEAM, "--tracker", "jira", "--approval", "owner")
        self.merge()
        self.tug(self.ios, "sync")
        stories.save(self.address, stories.check(JIRA, "jira"))
        identifier = self.open_question((*PRODUCT, "--login", "pat-dev"), key="SHOP-123")
        code, out, err = self.tug(self.ios, "task", "recover", "SHOP-123", "--case", "reopened")
        self.assertEqual((code, err), (0, ""))
        self.assertIn(identifier, out)
        self.assertIn("No recorded start", out)


class ReopenedRecovery(Commands, CheckpointCase):
    def test_changed_criteria_and_missing_checks_after_handover(self):
        self.reports()
        question = self.open_question()
        report = next(r for r in self.mine() if r.get("report") == "checks")
        code, out, err = self.tug(self.ios, "task", "release", KEY, "--reason", "Owner absent.", "--next", "Check the fee.")
        self.assertEqual((code, err), (0, ""), out)
        (self.store / recordstore.record_path(report)).unlink()
        acceptance.compare(self.ios, taskstate.load(self.address, TASK, REPO).state, ["Show the fee before tax."])
        (self.ios / "Shop/Fee.swift").write_text("work in progress")
        before = snapshot(self.ios, self.tmp / "home")
        code, out, err = self.tug(self.ios, "task", "recover", KEY, "--case", "reopened")
        self.assertEqual((code, err), (0, ""), out)
        for expected in ("Handover: Owner absent. Next: Check the fee.", "No active claim", question,
                         "Earliest missing or stale evidence: checks", "missing report", taskstate.CRITERION_CHANGED):
            self.assertIn(expected, out)
        self.assertRegex(out, r"(?m)^analysis: passed at [0-9a-f]{12}$")
        self.assertEqual(before, snapshot(self.ios, self.tmp / "home"))

    def test_reopened_after_handover_with_missing_check(self):
        self.reports()
        report = next(r for r in self.mine() if r.get("report") == "checks")
        code, out, err = self.tug(self.ios, "task", "release", KEY, "--reason", "Owner absent.", "--next", "Check the fee.")
        self.assertEqual((code, err), (0, ""), out)
        (self.store / recordstore.record_path(report)).unlink()
        code, out, err = self.tug(self.ios, "task", "recover", KEY, "--case", "reopened")
        self.assertEqual((code, err), (0, ""), out)
        for expected in ("Owner absent.", "Check the fee.", "Earliest missing or stale evidence: checks", "QA handoff"):
            self.assertIn(expected, out)
