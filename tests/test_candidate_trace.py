"""End-to-end regressions for the shared checkpoint, handoff and narrative."""
import json
import unittest

from tugboat import checkpoint, checkrun, visual
from test_checkpoint import CheckpointCase, FINDINGS
from test_knowledge import GITHUB_TOKEN
from test_qapack import PackCase, PACK, STORY
from test_taskstart import KEY


class ChoiceTests(CheckpointCase):
    def test_interruption_reordering_replay_and_new_commit(self):
        self.reports(findings=FINDINGS)
        self.cli("show")
        original = self.snapshot
        self.assertIn("still awaits", self.cli("show")[1])
        self.assertEqual(original, self.snapshot)
        self.reports(findings=FINDINGS[::-1])
        repair = ("choose", "fix-findings", "--finding", "1", "--said", "Fix that finding.")
        self.assertIn("changed", self.cli(*repair)[2])
        self.assertIn(checkpoint.finding_id(FINDINGS[1]), self.cli("show")[1])
        self.assertNotEqual(original, self.snapshot)
        self.assertEqual(self.cli(*repair, "--snapshot", original)[0], 1)
        self.assertEqual(self.cli("choose", "fix-findings", "--finding", checkpoint.finding_id(FINDINGS[1]),
                                  "--said", "Fix that finding.")[0], 0)
        self.assertEqual(self.cli(*repair)[0], 1)
        choices = [item for item in self.mine() if item.get("step") == "choice-made"]
        self.assertEqual(len(choices), 1)
        self.assertIn(checkpoint.finding_id(FINDINGS[1]), choices[0]["choice"]["detail"])
        self.cli("show")
        self.git(self.ios, "commit", "--allow-empty", "-qm", "New candidate")
        self.assertEqual(self.cli(*repair)[0], 1)

    def test_narrative_does_not_override_observation_or_decide(self):
        self.reports(checks="blocked", acceptance_status="unverified")
        self.cli("show")
        state, _ = checkrun.held_task(self.ios, self.address, KEY)
        directory = visual.folder(self.ios, state)
        self.assertFalse(directory.exists())
        def run(*args):
            return self.tug(self.ios, "visual", *args)
        self.assertEqual(run("start", "--note", "Private request")[0], 0)
        report = next(result.report for result in state.results if result.name == "test")
        update = ("update", "--stage", "reviewed", "--note", "Approved <script>", "--evidence", report)
        for _ in range(2):
            self.assertEqual(run(*update)[0], 0)
        self.assertEqual(run("update", "--stage", "completed", "--note", GITHUB_TOKEN)[0], 1)
        self.assertEqual(len(list(directory.glob("*.json"))), 2)
        page = (directory / "index.html").read_text()
        for part in ("Reported human review", "Observed verification", "test · Blocked", "The fee shows. · unverified",
                     "Approved &lt;script&gt;", report, state.commit, state.claims[0].author):
            self.assertIn(part, page)
        exported = self.tmp / "out.html"
        self.assertEqual(run("export", "--stage", "reviewed", "--output", str(exported))[0], 0)
        text = exported.read_text()
        self.assertNotIn("Private request", text)
        self.assertNotIn("Observed verification", text)
        self.assertEqual(text.count("Approved"), 1)
        after, _ = checkrun.held_task(self.ios, self.address, KEY)
        self.assertEqual(state, after)
        self.assertEqual(self.cli("choose", "leave-unchanged", "--said", "Leave it unchanged.")[0], 0)
        self.assertIn("test blocked", self.cli("show")[1])


class HandoffTests(PackCase):
    def test_each_handoff_requires_a_new_exact_read(self):
        self.accept()
        path = self.tmp / "qa.json"
        path.write_text(json.dumps(PACK))
        def record():
            return self.tug(self.ios, "qa-pack", "record", "--file", str(path))
        self.assertIn("outdated", record()[2])
        self.tug_in(self.ios, "acceptance", "compare", "--key", KEY, text=STORY)
        self.assertEqual(self.tug(self.ios, "acceptance", "compare", "--key", KEY, "--file", str(self.tmp / "missing"))[0], 1)
        self.assertIn("unavailable", record()[2])
        self.tug_in(self.ios, "acceptance", "compare", "--key", KEY, text=STORY)
        self.tug(self.ios, "acceptance", "compare", "--key", KEY, "--unavailable")
        self.assertIn("unavailable", record()[2])
        self.assertEqual(self.packs(), [])
        self.assertEqual(self.pack()[0], 0)
        self.assertEqual(record()[0], 1)
        pack, = self.packs()
        page = (self.ios / f".tugboat/reports/qa-pack-{pack['commit'][:12]}.html").read_text()
        for part in (pack["criteria"][0]["id"], "Tested build and environment unknown", "Preconditions",
                     "Expected outcomes", "unverified", "Independent acceptance verification"):
            self.assertIn(part, page)
        self.assertEqual(self.git(self.remote, "branch", "--list", "records"), "")


if __name__ == "__main__":
    unittest.main()
