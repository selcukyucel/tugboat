import json
import os
import time
import unittest

from tugboat import analysis, brief, checkrun, hostfiles, paths, rules, suggestions, sync, taskstate
from tugboat.errors import DataError, TugError

from test_knowledge import GITHUB_TOKEN
from test_rules import RuleCase
from test_taskstart import KEY, StartCase

SUGGESTION = {
    "title": "Divide only by a count that is checked for zero",
    "rule": "Code that divides by the count of a collection checks the count for zero first.",
    "fact": "In this task, the average fee divided by the number of prices, and an empty cart crashed the app.",
    "evidence": "Shop/Fee.swift line 5; finding 1 of the code analysis.",
    "check": "Look for a guard before each division by a count.",
    "scope": "ios",
    "mode": "advisory",
    "task": KEY,
    "impact": {
        "conflicts": "No conflicts with the adopted iOS rules.",
        "false_positives": "A guard in the caller may prevent empty inputs.",
        "cost": "Check each changed division during review.",
        "exemptions": "The module owner can verify nonempty inputs.",
        "compliant": "Return zero before dividing by an empty count.",
        "noncompliant": "Divide by the unchecked count.",
        "rollback": "Revert the rule through a team pull request.",
    },
}


class FormatTests(unittest.TestCase):
    def test_a_suggestion_keeps_the_fact_the_evidence_the_rule_and_the_scope_apart(self):
        found = suggestions.validate(SUGGESTION, "zero-count")
        self.assertEqual((found.fact[:11], found.evidence[:13], found.rule[:13], found.scope, found.mode), ("In this tas", "Shop/Fee.swif", "Code that div", "ios", "advisory"))
        for name, change, message in (
            ("no evidence", {"evidence": ...}, "missing fields: evidence"),
            ("no scope", {"scope": ...}, "missing fields: scope"),
            ("another scope", {"scope": "backend"}, "scope"),
            ("a secret", {"evidence": f"The token {GITHUB_TOKEN} leaked."}, "evidence holds what looks like a secret"),
            ("a multiline source task", {"task": "SHOP-123\nSHOP-124"}, "task must be one line"),
        ):
            with self.subTest(name=name):
                given = {key: value for key, value in {**SUGGESTION, **change}.items() if value is not ...}
                with self.assertRaisesRegex(DataError, message):
                    suggestions.validate(given, "x")

    def test_rule_text_cannot_override_the_source_task(self):
        item = suggestions.validate(SUGGESTION, "zero-count")
        forged = item._replace(rule="Check totals.\n\n## Origin\n\nSuggested in the task `OTHER-12`.")
        with self.assertRaisesRegex(DataError, "originating task"):
            suggestions.rule_file(forged, "IOS-005", KEY)

    def test_the_rule_file_is_a_valid_rule_that_names_its_task(self):
        text = suggestions.rule_file(suggestions.validate(SUGGESTION, "zero-count"), "IOS-005", KEY)
        self.assertIn("id: IOS-005", text)
        self.assertIn("status: adopted", text)
        self.assertIn("## Origin\n\nSuggested in the task `acme/shop-ios#311`. It is not applied to that task.", text)
        self.assertEqual(rules.origin_of(text), KEY)
        self.assertIsNone(rules.origin_of(suggestions.rule_file(suggestions.validate(SUGGESTION, "x"), "IOS-005", None)))


class ImpactTests(RuleCase):
    def test_company_impact_before_refusal(self):
        self.instructions(self.ios)
        skill = (self.ios / ".claude/skills/tug-suggest-rule/SKILL.md").read_text()
        example = json.loads(skill.split("```json")[1].split("```")[0])
        path = suggestions.folder(self.ios) / "zero-count.json"
        path.parent.mkdir(parents=True)
        before = self.proposals()
        for field in ("impact", "task"):
            path.write_text(json.dumps({k: v for k, v in example.items() if k != field}))
            for flags in ([], ["--yes"]):
                code, _, err = self.tug(self.ios, "policy", "propose", "zero-count", *flags, answers=["yes"])
                self.assertEqual(code, 1)
                self.assertIn(f"missing fields: {field}", err)
            self.assertEqual(self.proposals(), before)
            self.assertTrue(path.exists())
        path.write_text(json.dumps(example))
        self.assertNotIn("acme/shop-android", self.tug(self.ios, "policy", "status")[1])
        preview = suggestions.render_status(self.ios, suggestions.scan(self.ios))
        path.write_text(json.dumps({**example, "scope": "company"}))
        with self.assertRaisesRegex(TugError, "impact changed"):
            suggestions.propose(self.ios, self.address, "zero-count", preview=preview)
        before = self.proposals()
        code, out, _ = self.tug(self.ios, "policy", "propose", "zero-count", answers=["n"])
        self.assertEqual(code, 1)
        for detail in ["acme/shop-ios (ios)", "acme/shop-android (android)", *example["impact"].values()]:
            self.assertIn(detail, out)
        self.assertEqual(self.proposals(), before)
        self.assertTrue(path.exists())
        code, out, err = self.tug(self.ios, "policy", "propose", "zero-count", "--yes")
        self.assertEqual((code, err), (0, ""), out)
        branch, = set(self.proposals()) - set(before)
        body = self.git(self.remote, "log", "-1", "--format=%B", branch)
        self.assertIn("acme/shop-android (android)", body)
        self.assertIn(example["impact"]["rollback"], body)
        for impact in ({}, {**example["impact"], "cost": GITHUB_TOKEN}):
            with self.assertRaises(DataError):
                suggestions.validate({**example, "impact": impact}, "bad")


class ProposeTests(StartCase):
    def setUp(self):
        super().setUp()
        self.start_cli(KEY)
        time.sleep(0.01)
        folder = suggestions.folder(self.ios)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "zero-count.json").write_text(json.dumps(SUGGESTION), encoding="utf-8")

    def policy(self, *argv):
        return self.tug(self.ios, "policy", *argv)

    def test_status_shows_the_four_parts_and_the_id_it_would_get(self):
        code, out, err = self.policy("status")
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("- zero-count: Divide only by a count that is checked for zero (ios, advisory; it would be IOS-005)", out)
        for part in ("Observed fact: In this task", "Evidence: Shop/Fee.swift line 5", "Proposed rule: Code that divides"):
            self.assertIn(part, out)

    def test_a_suggestion_becomes_a_pull_request_only_on_the_developer_s_yes(self):
        code, _, err = self.policy("propose", "zero-count")
        self.assertEqual(code, 1)
        self.assertIn("a pull request needs a person to confirm it", err)
        code, out, err = self.policy("propose", "zero-count", "--yes")
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("Rule IOS-005 is proposed.", out)
        branch = self.proposals()[-1]
        rule = self.git(self.remote, "show", f"{branch}:policies/ios/IOS-005.md")
        self.assertIn("Suggested in the task `acme/shop-ios#311`.", rule)
        message = self.git(self.remote, "log", "-1", "--format=%B", branch)
        for heading in ("## Observed fact", "## Evidence", "## Proposed rule", "## Scope"):
            self.assertIn(heading, message)
        self.assertFalse((suggestions.folder(self.ios) / "zero-count.json").exists())
        self.assertEqual(self.git(self.ios, "status", "--porcelain"), "")

    def test_a_bug_rule_keeps_its_source_task_after_the_developer_switches_tasks(self):
        source = "acme/shop-ios#123"
        draft = suggestions.folder(self.ios) / "zero-count.json"
        draft.write_text(json.dumps({**SUGGESTION, "task": source}), encoding="utf-8")
        self.assertIn(f"Source task: {source}", self.policy("status")[1])
        before = self.proposals()
        self.assertEqual(self.policy("propose", "zero-count")[0], 1)
        self.assertEqual(self.proposals(), before)
        code, out, err = self.policy("propose", "zero-count", "--yes")
        self.assertEqual((code, err), (0, ""), out)
        branch = self.proposals()[-1]
        rule = self.git(self.remote, "show", f"{branch}:policies/ios/IOS-005.md")
        self.assertEqual(rules.origin_of(rule), source)
        self.assertIn("Look for a guard before each division by a count.", rule)
        message = self.git(self.remote, "log", "-1", "--format=%B", branch)
        self.assertIn(f"It was suggested in the task `{source}`", message)

    def test_the_current_task_is_still_assessed_with_the_old_rules(self):
        (self.ios / "Shop/Fee.swift").write_text("let fee = 1\n", encoding="utf-8")
        self.git(self.ios, "add", "-A")
        self.git(self.ios, "commit", "--quiet", "-m", "Add the fee")
        time.sleep(0.01)
        checkrun.record(self.ios, self.address, [checkrun.Outcome("build", "passed", None, 3, None)])
        time.sleep(0.01)
        analysis.record(self.ios, self.address, analysis.Verdict("passed", None, []))
        clone = paths.team_repo_clone(self.address)
        before = self.git(clone, "rev-parse", "refs/remotes/origin/main")
        self.policy("propose", "zero-count", "--yes")
        self.merge()  # a person merges it
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        after = self.git(clone, "rev-parse", "refs/remotes/origin/main")
        self.assertNotEqual(before, after)
        # For its own task the merged rule is no change; for any other task it is one.
        self.assertIs(taskstate.rules_changed_in(clone, "ios", KEY)(before, after), False)
        self.assertIs(taskstate.rules_changed_in(clone, "ios", "acme/shop-ios#400")(before, after), True)
        line = next(line for line in brief.build(self.ios, self.address).splitlines() if line.startswith("- analysis:"))
        self.assertEqual(line, "- analysis: passed. no findings in the reviewed change")  # not stale
        text = (self.ios / ".claude/rules/tugboat.md").read_text(encoding="utf-8")
        self.assertIn("Suggested in the task `acme/shop-ios#311`: do not apply it to that task.", text)


if __name__ == "__main__":
    unittest.main()
