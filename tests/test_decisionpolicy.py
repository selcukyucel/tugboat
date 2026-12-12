import json

from tugboat import decisionpolicy, publish, stories

from test_formats import PROFILE
from test_init import TEAM, InitCase, to_contract_2
from test_knowledge import GITHUB_TOKEN
from test_questions import Commands, OTHER, PRODUCT, REPO
from test_stories import JIRA
from test_taskstart import KEY, StartCase
from test_team_repo import TeamRepoCase

ROLES = [
    {"name": "product", "accounts": ["lee"], "substitutes": ["sam"], "escalate_to": "lead"},
    {"name": "lead", "accounts": ["morgan"]},
    {"name": "qa", "accounts": ["kim"]},
]
RULE = {"type": "product", "repo": REPO, "mode": "all", "roles": ["product", "qa"]}
POLICY = {"schema": decisionpolicy.SCHEMA, "roles": ROLES, "rules": [
    RULE, {**RULE, "type": "design", "mode": "one"},
    {**RULE, "type": "release", "mode": "final", "final_role": "lead"},
]}
CHECK = {"repo": REPO, "commit": "c" * 40, "role": "qa", "evidence": "Check the fee label."}


def proposal(identifier):
    return {"key": KEY, "question_id": identifier, "type": "product", "terms": "Show an estimate.",
            "reason": "Pricing is late.", "repos": [REPO], "conditions": [CHECK]}


class PolicyTests(TeamRepoCase):
    def test_optional_policy_and_invalid_routes(self):
        self.write("profile.json", json.dumps(PROFILE))
        self.assertEqual(self.problems(), [])
        self.write(decisionpolicy.FILE, json.dumps(POLICY))
        self.assertEqual(self.problems(), [])
        for change, error in (
            ({"confirmation": "touch"}, "confirmation must be one of: off, ssh"),
            ({"roles": ROLES + [ROLES[0]]}, "duplicate role"),
            ({"roles": [{**ROLES[0], "accounts": ["lee", "LEE"]}]}, "more than once"),
            ({"roles": [{**ROLES[0], "substitutes": ["lee"]}]}, "repeats an account"),
            ({"roles": [ROLES[0]]}, "unknown escalation"),
            ({"roles": [ROLES[0], {**ROLES[1], "escalate_to": "product"}]}, "circular escalation"),
            ({"rules": [RULE, {**RULE, "repo": REPO.upper()}]}, "duplicate product"),
            ({"rules": [{**RULE, "mode": "final"}]}, "final_role"),
            ({"rules": [{**RULE, "final_role": "lead"}]}, "final_role"),
            ({"rules": [{**RULE, "repo": "acme/other"}]}, "outside"),
            ({"rules": [{**RULE, "roles": ["manager"]}]}, "unknown role"),
        ):
            with self.subTest(change=change):
                self.write(decisionpolicy.FILE, json.dumps({**POLICY, **change}))
                self.assert_one_error(error)


class ReviewTests(Commands, StartCase):
    def propose_policy(self):
        before = set(self.proposals())
        path = self.tmp / "policy.json"
        path.write_text(json.dumps(POLICY))
        code, out, err = self.tug(self.ios, "team", "propose", "--title", "Define decision authority",
                                  "--file", f"{decisionpolicy.FILE}={path}", "--yes")
        self.assertEqual((code, err), (0, ""), out)
        branch, = set(self.proposals()) - before
        return branch

    def sync_policy(self, branch):
        self.merge(branch)
        code, out, err = self.tug(self.ios, "sync")
        self.assertEqual((code, err), (0, ""), out)

    def test_only_the_fetched_team_revision_sets_authority(self):
        identifier = self.open_question()
        branch = self.propose_policy()
        args = ("review", KEY, identifier, "--type")
        self.assertIn("Authority unknown", self.question(*args, "product"))
        self.sync_policy(branch)
        for root in (self.clone, self.ios / ".tugboat/team"):
            path = root / decisionpolicy.FILE
            path.chmod(0o600)  # Simulate a local edit to the read-only copy.
            path.write_text("{}")
        before = self.mine()
        text = self.question(*args, "product")
        for expected in (self.git(self.work, "rev-parse", "HEAD"), "Every listed role", "qa: kim",
                         "product: lee", "Possible substitutes: sam", "Escalate to lead: morgan"):
            self.assertIn(expected, text)
        self.assertIn("One listed account", self.question(*args, "design"))
        self.assertIn("Final decision by lead: morgan", self.question(*args, "release"))
        self.assertIn("no assigned authority", self.question(*args, "engineering"))
        self.assertEqual(before, self.mine())

    def test_signed_answer_does_not_satisfy_a_condition_or_another_repository(self):
        to_contract_2(self, app_repos=PROFILE["app_repos"])
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        self.sync_policy(self.propose_policy())
        identifier = self.open_question((*PRODUCT, "--repo", OTHER))
        path = self.tmp / "proposal.json"
        draft = proposal(identifier)
        path.write_text(json.dumps(draft))
        args = ("review", KEY, identifier, "--type", "product", "--file", str(path))

        def reference(text):
            return text.split("Review reference: ")[1].splitlines()[0]

        original = reference(self.question(*args))
        self.question("respond", KEY, identifier, "--answer", "Product agreed.")
        publish.publish(self.address, publish.plan(self.address))
        before = self.mine()
        text = self.question(*args)
        for expected in ("Reported by pat-dev", "Product agreed.", "No approval", "Pending evidence", CHECK["commit"],
                         "qa: kim", f"{OTHER}: outside this proposal. Still pending."):
            self.assertIn(expected, text)
        self.assertNotEqual(original, reference(text))
        self.assertEqual(text, self.question(*args))
        path.write_text(json.dumps({**draft, "terms": "Show a range."}))
        self.assertNotEqual(reference(text), reference(self.question(*args)))
        self.assertEqual(before, self.mine())

    def test_invalid_terms_do_not_change_the_question(self):
        identifier = self.open_question()
        path = self.tmp / "proposal.json"
        before = self.mine()
        for change in ({"key": "SHOP-123"}, {"question_id": "other"}, {"type": "design"}, {"terms": GITHUB_TOKEN},
                       {"repos": [OTHER]}, {"conditions": [{**CHECK, "repo": OTHER}]},
                       {"conditions": [{**CHECK, "commit": "HEAD"}]}, {"approved": True}):
            with self.subTest(change=change):
                path.write_text(json.dumps({**proposal(identifier), **change}))
                code, out, err = self.tug(self.ios, "question", "review", KEY, identifier, "--type", "product", "--file", str(path))
                self.assertEqual((code, out), (1, ""))
                self.assertNotIn(GITHUB_TOKEN, err)
                self.assertNotIn("internal error", err)
        self.assertEqual(before, self.mine())


class JiraReviewTests(Commands, InitCase):
    def test_pending_profile_and_question_owner_grant_no_authority(self):
        self.ok(self.ios, "--yes", "--team-repo", TEAM, "--tracker", "jira", "--approval", "owner")
        stories.save(self.address, stories.check(JIRA, "jira"))
        identifier = self.open_question((*PRODUCT, "--login", "pat-dev"), "SHOP-123")
        self.assertIn("Authority unknown", self.question("review", "SHOP-123", identifier, "--type", "product"))
