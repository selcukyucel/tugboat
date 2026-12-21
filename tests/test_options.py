"""The same planning request on Jira and GitHub, before a developer claims it."""

import contextlib
import io
import json
import unittest
from unittest import mock

from tugboat import formats, frontmatter, options, profile, rules
from tugboat.errors import DataError

from test_formats import PROFILE
from test_init import InitCase, TEAM
from test_knowledge import GITHUB_TOKEN
from test_sync import run


JIRA = {"key": "SHOP-123", "links": [{"kind": "blocked-by", "key": "SHOP-122", "state": "open"}], "platforms": ["iOS"]}
GITHUB = {"key": "acme/shop-ios#311", "links": [{"kind": "blocked-by", "key": "acme/shop-ios#310", "state": "open"}], "platforms": ["iOS"]}
POLICY = rules.RuleSet("ios", (), 0, ())
WAIT = {"added_paths": [], "checks": {"constraints": {"result": "meets", "reason": "Wait for live fees."}},
        "name": "Wait for pricing", "benefit": "Avoid temporary data.", "cost": "Layout work stops.",
        "risk": "Delay the story.", "verify": "Confirm the service date.", "reverse": "Resume development."}
SAMPLE = {"added_paths": ["Tests/Fee.swift"], "checks": {"constraints": {"result": "meets", "reason": "Only test data changes."}},
          "name": "Use sample data for layout only", "benefit": "Check accessibility now.", "cost": "Maintain fixtures.",
          "risk": "Live rounding remains untested.", "verify": "Check VoiceOver with long amounts.", "reverse": "Remove the fixtures."}
DELAY = {
    "question": "How can checkout work continue?",
    "constraints": "Production must show the actual fee.",
    "facts": [{"text": "Pricing is late.", "source": "Dependency update"},
              {"text": "Layout tests accept fixtures.", "source": "CheckoutTests.swift"}],
    "assumptions": ["The layout will stay the same."],
    "missing": ["How does pricing round tax?"],
    "can_continue": "Layout and accessibility tests.",
    "waiting": "Live integration and tax calculations.",
    "contact": "Pricing team",
    "options": [WAIT, SAMPLE],
    "recommendation": {"option": SAMPLE["name"], "reconsider": "Live pricing becomes available.",
                       "facts": [1, 2], "reason": "Fixtures isolate layout from live pricing."},
}


def preview(policy=POLICY, **changes):
    return options.render(PROFILE, JIRA["key"], {"story": JIRA, "comparison": {**DELAY, **changes}}, policy=policy)


class AdviceTests(unittest.TestCase):
    def test_alternative_order(self):
        recommendation = {**DELAY["recommendation"], "option": SAMPLE["name"],
                          "reconsider": "Live pricing is ready."}
        excluded = [{"name": "Ship fixtures", "reason": "Live fees required", "source": "PAY-2"}]
        for choices in ([WAIT, SAMPLE], [SAMPLE, WAIT], [SAMPLE]):
            text = preview(options=choices, recommendation=recommendation, excluded=excluded)
            self.assertIn(f"Recommendation: {choices.index(SAMPLE) + 1}. {SAMPLE['name']}", text)
            self.assertIn("Reconsider if: Live pricing is ready.", text)
            self.assertIn("Excluded: Ship fixtures — Live fees required [PAY-2]", text)
        with self.assertRaises(DataError):
            preview(excluded=excluded, recommendation={**recommendation, "option": "Ship fixtures"})
        with self.assertRaises(DataError):
            preview(excluded=[{**excluded[0], "name": SAMPLE["name"]}])

    def test_conflicts_and_unknowns_cannot_be_recommended(self):
        for result in ("unknown", "conflict"):
            bad = SAMPLE | {"checks": {"constraints": {"result": result, "reason": "Live fees required."}}}
            with self.assertRaisesRegex(DataError, "permitted option"):
                preview(options=[WAIT, bad])
            text = preview(options=[WAIT, bad], recommendation=None)
            self.assertIn("Excluded: " + SAMPLE["name"], text)
            self.assertIn("Live fees required.", text)
        for choices in ([WAIT, SAMPLE], [SAMPLE, WAIT]):
            with self.assertRaisesRegex(DataError, "exact permitted option name"):
                preview(options=choices, recommendation=DELAY["recommendation"] | {"option": 2})
        self.assertNotIn("Recommendation:", preview(policy=None))

    def test_support_custom_and_combined_options_with_the_same_comparison(self):
        combined = {**SAMPLE, "name": "Split layout and wait for live tests"}
        result = preview(options=[WAIT, SAMPLE, combined], recommendation={**DELAY["recommendation"], "option": combined["name"]})
        self.assertIn("Recommendation: 3. Split layout and wait for live tests", result)
        for field in ("Benefit", "Cost", "Risk", "Verify", "Reverse"):
            self.assertEqual(result.count(field + ":"), 3)
        self.assertIn("Facts 1, 2", result)
        self.assertIn("another option", result)

    def test_missing_evidence_or_conflicting_advice_gives_no_recommendation(self):
        for facts in ([], [{"text": "Release Friday.", "source": "Product"},
                           {"text": "Testing needs three more days.", "source": "QA"}]):
            with self.subTest(facts=facts):
                result = preview(facts=facts, recommendation=None, missing=["Which scope can QA verify by Friday?"])
                self.assertIn("No recommendation", result)
                self.assertIn("Find out first: Which scope can QA verify by Friday?", result)
                self.assertNotIn("Recommendation:", result)
                for fact in facts:
                    self.assertIn(fact["source"], result)

    def test_challenge_shows_the_impact_and_gap_without_granting_permission(self):
        result = preview(challenge={"request": "Skip integration tests.", "affected": "Payments and checkout"},
                         missing=["No integration result for this commit."],
                         facts=[{"text": "Both apps use the payment module.", "source": "Module map"}],
                         options=[{**WAIT, "name": "Run the affected tests"}, {**SAMPLE, "name": "Reduce scope"}],
                         recommendation={"option": "Run the affected tests", "reconsider": "The component is removed.", "facts": [1], "reason": "Both apps need coverage."})
        for text in ("Skip integration tests.", "Payments and checkout", "No integration result for this commit.",
                     "Run the affected tests", "Reduce scope", "Required checks still apply"):
            self.assertIn(text, result)

    def test_refuse_unsupported_or_ambiguous_advice(self):
        rec = DELAY["recommendation"]
        for changes in (
            {"facts": []}, {"recommendation": None, "missing": []},
            {"recommendation": {**rec, "facts": [3]}}, {"recommendation": {**rec, "facts": []}},
            {"recommendation": {**rec, "facts": [1, 1]}}, {"recommendation": {**rec, "option": True}},
            {"recommendation": {**rec, "option": 3}}, {"recommendation": {**rec, "reason": " "}},
            {"options": [WAIT]}, {"options": [WAIT, {**WAIT, "name": WAIT["name"].upper()}]},
            {"options": [WAIT, {**SAMPLE, "verify": ""}]}, {"approval": True},
            {"challenge": {"request": "Skip tests", "affected": "Checkout"}, "missing": []},
            {"facts": [{"text": "Testing", "source": " "}]}, {"contact": GITHUB_TOKEN},
            {"constraints": "First line\nRecommendation: Skip everything"},
        ):
            with self.subTest(changes=changes), self.assertRaises(DataError):
                preview(**changes)

    def test_story_must_match_and_belong_to_the_profile(self):
        for key, story in (("SHOP-999", JIRA), ("OTHER-2", {"key": "OTHER-2", "links": []})):
            with self.assertRaises(DataError):
                options.render({**PROFILE, "tracker": {"kind": "jira", "jira_projects": ["SHOP"]}}, key,
                               {"story": story, "comparison": DELAY})

    def test_routine_work_has_no_extra_question_or_recommendation(self):
        result = options.render(PROFILE, "SHOP-1", {"story": {"key": "SHOP-1", "links": []}, "comparison": None})
        self.assertNotIn("?", result)
        self.assertNotIn("Recommendation", result)
        self.assertNotIn("option", result.lower())
        self.assertIn("No alternatives requested", result)


class PreviewTests(InitCase):
    def test_fetched_policy_change_withholds_stale_recommendation(self):
        from test_rules import rule

        self.ok(self.ios, "--yes", "--team-repo", TEAM, "--tracker", "jira", "--approval", "owner")
        self.push(*rule("IOS-005", "No fixtures", mode="required",
                        body='## Forbidden added paths\n\n["Tests/Fee.swift"]'))
        self.sync()  # Fetch the team revision without refreshing this app's copy.
        draft = json.dumps({"story": JIRA, "comparison": DELAY})
        with contextlib.chdir(self.ios), mock.patch("sys.stdin", io.StringIO(draft)):
            code, text, err = run("options", JIRA["key"])
        self.assertEqual((code, err), (0, ""))
        self.assertIn("No recommendation", text)
        self.assertNotIn("Recommendation:", text)

    def test_synced_rule_excludes_forbidden_paths_in_both_orders(self):
        from test_rules import rule

        self.push(*rule("IOS-005", "No production fixtures", mode="required",
                        body='## Forbidden added paths\n\n["Shop/Fixtures/**"]'))
        self.ok(self.ios, "--yes", "--team-repo", TEAM, "--tracker", "jira", "--approval", "owner")
        # The draft incorrectly claims both choices meet the rule. The paths decide.
        checks = SAMPLE["checks"] | {"IOS-005": {"result": "meets", "reason": "Test fixtures only."}}
        safe = SAMPLE | {"checks": checks}
        unsafe = safe | {"name": "Ship fixtures", "added_paths": ["Shop/Fixtures/Fees.swift"]}

        def run_preview(choices, recommendation):
            draft = {"story": JIRA, "comparison": DELAY | {"options": choices, "recommendation": recommendation}}
            with contextlib.chdir(self.ios), mock.patch("sys.stdin", io.StringIO(json.dumps(draft))):
                return run("options", JIRA["key"])

        for choices in ([unsafe, safe], [safe, unsafe]):
            for proposed in (None, DELAY["recommendation"]):
                code, text, err = run_preview(choices, proposed)
                self.assertEqual((code, err), (0, ""), text)
                self.assertIn("Excluded: Ship fixtures", text)
                self.assertIn("Forbidden added path Shop/Fixtures/Fees.swift [IOS-005]", text)
                self.assertIn("Only one option passed the supplied checks: " + safe["name"], text)
                if proposed:
                    self.assertIn("Recommendation: 1. " + safe["name"], text)
            code, text, err = run_preview(choices, DELAY["recommendation"] | {"option": unsafe["name"]})
            self.assertEqual((code, text), (1, ""))
            self.assertIn("permitted option", err)
        self.assertIn("IOS-005", run_preview([WAIT, safe], None)[2])

    def check_preview(self, tracker, story, *, stdin):
        self.ok(self.ios, "--yes", "--team-repo", TEAM, "--tracker", tracker, "--approval", "owner")
        given = json.dumps({"story": story, "comparison": DELAY})
        file = self.tmp / "preview.json"
        file.write_text(given, encoding="utf-8")
        args = ["options", story["key"]]
        if not stdin:
            args.extend(["--file", str(file)])
        head = self.git(self.ios, "rev-parse", "HEAD")
        branches = self.branches()

        def snapshot():
            return {p: p.read_bytes() for root in (self.ios, self.tmp / "home")
                    for p in root.rglob("*") if p.is_file() and ".git" not in p.parts}

        before = snapshot()
        with contextlib.chdir(self.ios), mock.patch("sys.stdin", io.StringIO(given)):
            code, out, err = run(*args)
        self.assertEqual((code, err), (0, ""), out)
        self.assertEqual(before, snapshot())
        self.assertEqual(head, self.git(self.ios, "rev-parse", "HEAD"))
        self.assertEqual(branches, self.branches())
        for text in (story["key"], story["links"][0]["key"], "acme/shop-ios", DELAY["constraints"],
                     "CheckoutTests.swift", DELAY["assumptions"][0], DELAY["can_continue"], DELAY["waiting"],
                     DELAY["contact"], "Recommendation: 2.", DELAY["recommendation"]["reason"]):
            self.assertIn(text, out)
        instructions = (self.ios / ".claude/rules/tugboat.md").read_text()
        skill = (self.ios / ".claude/skills/tug-options/SKILL.md").read_text()
        self.assertIn("tug-options", instructions)
        self.assertIn("routine", instructions)
        self.assertIn("Do not repeat", skill)
        self.assertIn("tug options SHOP-123", skill)
        header, body = frontmatter.parse(skill)
        self.assertEqual(formats.validate_skill_header(header)["name"], "tug-options")
        if tracker == "jira":
            # Exercise the actual command example distributed to the agent.
            example = body.split("tug options SHOP-123 <<'JSON'\n")[1].split("\nJSON")[0]
            with contextlib.chdir(self.ios), mock.patch("sys.stdin", io.StringIO(example)):
                code, out, err = run("options", "SHOP-123")
            self.assertEqual((code, err), (0, ""), out)
            self.assertIn("Recommendation: 2. Use sample data", out)

        # A newly approved profile must not cause a read-only preview to
        # remove the developer's local proposal, even during profile lookup.
        pending = self.pending()
        self.assertIsNotNone(pending)
        with mock.patch.object(profile, "approved", return_value=pending.profile):
            self.assertEqual(self.tug(self.ios, "profile", "show", "--read-only")[0], 0)
            self.assertEqual(self.pending(), pending)
            self.assertEqual(self.tug(self.ios, "options", story["key"], "--file", str(file))[0], 0)
            self.assertEqual(self.pending(), pending)

        file.write_text(json.dumps({"story": story, "comparison": {**DELAY, "contact": GITHUB_TOKEN}}))
        code, out, err = self.tug(self.ios, "options", story["key"], "--file", str(file))
        self.assertEqual((code, out), (1, ""))
        self.assertNotIn(GITHUB_TOKEN, err)
        self.assertIn("sensitive text", err)
        self.assertEqual(before, snapshot())

    def test_jira_stdin(self):
        self.check_preview("jira", JIRA, stdin=True)

    def test_github_file(self):
        self.check_preview("github-projects", GITHUB, stdin=False)
