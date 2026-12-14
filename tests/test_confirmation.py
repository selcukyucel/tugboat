import json
from datetime import datetime, timedelta, timezone
from unittest import mock

from tugboat import brief, checkrun, decisionpolicy, paths, publish, records, recordverify, signing
from tugboat.errors import DataError

from test_decisionpolicy import POLICY, RULE, proposal
from test_formats import PROFILE
from test_init import ANDROID_FILES, IOS_FILES, TEAM, to_contract_2
from test_questions import Commands, OTHER, PRODUCT, REPO
from test_signing import make_key
from test_taskstart import KEY, StartCase
from test_verify_helpers import push_signed


class DecisionCase(Commands, StartCase):
    def setUp(self):
        super().setUp()
        self.file = self.tmp / "terms.json"
        self.keys = {"pat-dev": self.key}
        self.policy = {**POLICY, "confirmation": "ssh", "roles": [
            {"name": "product", "accounts": ["pat-dev"]},
            {"name": "qa", "accounts": ["kim"]},
            {"name": "lead", "accounts": ["lee"]},
        ]}

    def register(self, *names):
        for name in names:
            path = make_key(self.tmp, name)
            self.keys[name] = path
            self.list_key(name, signing.parse_public_key((self.tmp / f"{name}.pub").read_text()))

    def switch(self, name):
        signing.use_key(self.clone, str(self.keys[name]))

    def update_policy(self, **changes):
        self.policy.update(changes)
        (self.work / decisionpolicy.FILE).write_text(json.dumps(self.policy))
        self.git(self.work, "add", decisionpolicy.FILE)
        self.git(self.work, "commit", "--quiet", "-m", "Decision policy")
        self.git(self.work, "push", "--quiet", "origin", "HEAD:main")
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)

    def share(self):
        publish.publish(self.address, publish.plan(self.address))

    def open_for_review(self, kind="design", *, scope=PRODUCT, conditions=None):
        self.identifier = self.open_question(scope)
        self.draft = {**proposal(self.identifier), "type": kind, "conditions": conditions or []}
        self.file.write_text(json.dumps(self.draft))
        self.share()

    def show(self, repo=None):
        return self.question("show", KEY, self.identifier, repo=repo)

    def decide(self, role="product", choice="approve", *, action="confirm", extra=(), error=None, answer=True, repo=None):
        identifier = records.new_id()
        args = ["question", action, KEY, self.identifier, "--role", role, "--reason", "Reviewed the exact scope.",
                "--file", str(self.file), *extra]
        if action in ("confirm", "resolve"):
            args.extend(["--choice", choice])
        answers = [f"{choice if action in ('confirm', 'resolve') else action} {identifier[-8:]}"] if answer is True else answer
        with mock.patch.object(records, "new_id", return_value=identifier):
            code, out, err = self.tug(repo or self.ios, *args, answers=answers)
        if error:
            self.assertEqual(code, 1, (out, err))
            self.assertIn(error, err)
            self.assertNotIn(identifier, [r["id"] for r in self.mine()])
        else:
            self.assertEqual((code, err), (0, ""), out)
            self.assertIn(self.draft["terms"], out)
            self.assertIn(identifier, out)
        return identifier


class PersonalDecisions(DecisionCase):
    def test_historical_approval_does_not_supply_a_current_decision(self):
        from tugboat import decisionstate, questionstate, taskstate
        from test_questions import TASK

        self.update_policy()
        self.open_for_review()
        vote = self.decide()
        self.share()
        self.assertIn("(approved)", self.show())

        checked = recordverify.load(self.address, TASK, read_only=True)
        later = datetime.now(timezone.utc) + timedelta(days=220)
        kept, count = taskstate.within_window(checked.listing.records, later)
        self.assertGreaterEqual(count, 2)
        self.assertIn(vote, {item.record["id"] for item in checked.listing.records})
        questions = questionstate.compute(kept, REPO, task=TASK)
        self.assertEqual(decisionstate.apply(self.address, questions, kept, checked, REPO, None), [])

    def test_only_the_watched_approval_needs_review(self):
        from test_assumptions import SERVICE, refresh
        from test_questions import TAX

        self.update_policy()
        self.open_for_review(scope=TAX)
        independent = self.identifier
        self.decide()
        self.share()
        self.open_for_review()
        self.draft["watch"] = ["dependency:" + SERVICE]
        self.file.write_text(json.dumps(self.draft))
        self.decide(error="cannot approve")
        refresh(self, "open")
        args = ("review", KEY, self.identifier, "--type", "design", "--file", str(self.file))
        preview = self.question(*args)
        self.assertIn("Watch dependency:" + SERVICE + ": open", preview)
        vote = self.decide()
        self.share()
        self.assertIn("(approved)", self.show())
        decision = next(r for r in self.mine() if r["id"] == vote)
        self.assertEqual(decision["schema"], "tug.report/12")
        with self.assertRaises(DataError):
            records.validate_record({**decision, "schema": "tug.report/8"})
        refresh(self, "done", complete=False)
        self.assertIn("(unverified)", self.show())
        text = refresh(self, "done")
        self.assertIn("Review required for Fee label", text)
        self.assertNotIn(independent, text)
        self.assertIn("(approved)", self.question("show", KEY, independent))
        self.assertIn("open to done", text)
        self.assertIn("Reviewed the exact scope", text)
        self.assertNotEqual(preview.split("Review reference: ")[1].splitlines()[0],
                            self.question(*args).split("Review reference: ")[1].splitlines()[0])
        self.assertIn("(pending)", self.show())
        self.decide(action="resolve", extra=("--addresses", vote))
        self.share()
        self.assertIn("(approved)", self.show())

    def test_changed_input_during_confirmation_aborts_and_rejection_can_need_review(self):
        from test_assumptions import SERVICE, refresh
        from tugboat import confirmation, profile, storychanges

        self.update_policy()
        self.open_for_review()
        self.draft["watch"] = ["dependency:" + SERVICE]
        self.file.write_text(json.dumps(self.draft))
        refresh(self, "open")
        sign = confirmation.sign

        def finish(*args):
            sign(*args)
            storychanges.compare(self.address, profile.load(self.address).profile, KEY,
                                 {"key": KEY, "links": [{"key": SERVICE, "kind": "depends-on", "state": "done"}]})

        with mock.patch.object(confirmation, "sign", side_effect=finish):
            self.decide(error="watched inputs changed")
        self.decide(choice="reject")
        self.share()
        self.assertIn("(rejected)", self.show())
        refresh(self, "open")
        self.assertIn("done to open", self.show())
        self.assertIn("(pending)", self.show())

    def test_approval_uses_only_shared_confirmed_assumptions(self):
        from test_assumptions import FIELDS, METHOD

        to_contract_2(self)
        self.update_policy()
        self.open_for_review()
        identifier = self.tug(self.ios, "assumption", "add", KEY, *FIELDS, *METHOD)[1].split()[2]
        self.draft["watch"] = ["assumption:" + identifier]
        self.file.write_text(json.dumps(self.draft))
        self.assertEqual(self.tug(self.ios, "assumption", "assess", KEY, identifier, "--status", "confirmed", "--evidence", "Owner checked")[0], 0)
        self.decide(error="cannot approve")
        self.share()
        vote = self.decide()
        self.assertEqual(next(r for r in self.mine() if r["id"] == vote)["schema"], "tug.report/13")
        self.share()
        self.assertIn("(approved)", self.show())
        self.assertEqual(self.tug(self.ios, "assumption", "assess", KEY, identifier, "--status", "disproved", "--evidence", "Scope changed")[0], 0)
        self.assertIn("(unverified)", self.show())
        self.share()
        self.assertIn("confirmed to disproved", self.show())

    def test_requires_a_person_and_a_separate_proof_then_publication(self):
        self.update_policy()
        self.open_for_review()
        self.decide(answer=None, error="interactive terminal")
        self.decide(answer=["yes"], error="cancelled")
        self.decide("qa", error="cannot take this action")
        identifier = self.decide()
        self.assertIn("unpublished", self.show())
        self.assertIn(self.identifier, self.question("list", KEY))
        self.share()
        self.assertIn("(approved)", self.show())
        self.assertNotIn(self.identifier, self.question("list", KEY))
        self.assertEqual(json.loads(self.question("show", KEY, self.identifier, "--proposal", identifier)), self.draft)
        self.file.write_text(json.dumps({**self.draft, "terms": "A materially different offer."}))
        preview = self.question("review", KEY, self.identifier, "--type", "design", "--file", str(self.file))
        self.assertIn("Different proposal", preview)
        self.assertNotIn("Approved proposal", preview)
        decision = next(r for r in self.mine() if r["id"] == identifier)
        self.assertEqual(decision["schema"], "tug.report/8")
        with mock.patch.dict(records.VERSIONS, report=7), self.assertRaises(records.NewerSchema):
            records.validate_record(decision)
        with self.assertRaises(DataError):
            records.validate_record({**decision, "proof": "yes"})
        # Even a valid publication signature by the right account cannot change the confirmed terms.
        changed = {**decision["decision"], "choice": "reject"}
        push_signed(self, {**decision, "decision": changed}, self.key)
        recordverify.fetch(self.address)
        self.assertIn("(unverified)", self.show())
        code, out, _ = self.tug(self.ios, "question", "show", KEY, self.identifier, "--proposal", identifier)
        self.assertEqual((code, out), (1, ""))

    def test_opt_in_and_current_policy(self):
        self.update_policy(confirmation="off")
        self.open_for_review()
        self.decide(error="disabled")
        self.update_policy(confirmation="ssh")
        self.decide()
        self.share()
        self.assertIn("(approved)", self.show())
        self.update_policy(rules=[RULE])
        self.assertIn("Earlier team revision", self.show())
        self.assertIn("(pending)", self.show())

    def test_final_decider_must_address_the_reviews_and_dissent_remains_visible(self):
        self.register("kim", "lee")
        self.update_policy()
        self.open_for_review("release")
        first = self.decide()
        self.share()
        self.switch("lee")
        self.decide("lead", action="resolve", extra=("--addresses", first), error="waiting for review")
        self.switch("kim")
        second = self.decide("qa", "object")
        self.share()
        self.assertIn("(conflict)", self.show())
        refs = ("--addresses", first, "--addresses", second)
        self.decide("qa", action="resolve", extra=refs, error="cannot take this action")
        self.switch("lee")
        self.decide("lead", action="resolve", extra=("--addresses", second), error="once for each")
        self.decide("lead", "reject", action="resolve", extra=refs)
        self.share()
        text = self.show()
        for expected in ("(rejected)", second, "object", "lee (lead)", "resolve reject"):
            self.assertIn(expected, text)

    def test_all_roles_and_new_objection_reopens_the_dispute(self):
        self.register("kim")
        self.update_policy()
        self.open_for_review("product")
        first = self.decide()
        self.share()
        self.assertIn("Waiting for qa", self.show())
        self.switch("kim")
        second = self.decide("qa")
        self.share()
        self.assertIn("(approved)", self.show())
        third = self.decide("qa", "object")
        self.share()
        self.assertIn("(conflict)", self.show())
        refs = ("--addresses", first, "--addresses", second, "--addresses", third)
        fourth = self.decide("qa", action="resolve", extra=refs)
        self.share()
        self.assertIn("Waiting for product", self.show())
        self.switch("pat-dev")
        self.decide(action="resolve", extra=(*refs, "--addresses", fourth))
        self.share()
        self.assertIn("(approved)", self.show())
        self.decide(choice="object")
        self.share()
        self.assertIn("(conflict)", self.show())

    def test_conditional_approval_and_verified_check_are_local_to_one_build(self):
        self.register("kim", "lee")
        to_contract_2(self, app_repos=PROFILE["app_repos"])
        self.update_policy(rules=[{**RULE, "mode": "one", "roles": ["product"]}, {**RULE, "repo": OTHER, "mode": "one"}])
        android = self.app("android", ANDROID_FILES, OTHER)
        self.ok(android, "--yes", "--team-repo", TEAM)
        self.assertEqual(self.start_cli(KEY)[0], 0)
        condition = {"repo": REPO, "commit": self.git(self.ios, "rev-parse", "HEAD"),
                     "role": "qa", "evidence": "Verify the fee label.", "check": "ui-tests"}
        self.open_for_review("product", scope=(*PRODUCT, "--repo", OTHER), conditions=[condition])
        vote = self.decide()
        self.share()
        self.assertEqual(next(r["schema"] for r in self.mine() if r["id"] == vote), "tug.report/9")
        self.assertIn("Condition 1 pending", self.show())
        def check(status):
            checkrun.record(self.ios, self.address, [checkrun.Outcome("ui-tests", status, None, 3, None)])
            self.share()
            return next(r["id"] for r in self.mine() if r.get("report") == records.CHECKS and r["checks"][0]["status"] == status)
        report = check("passed")
        self.assertIn(report, self.question("review", KEY, self.identifier, "--type", "product", "--file", str(self.file)))
        refs = ("--condition", "1", "--report", report, "--check", "ui-tests")
        self.decide(action="evidence", extra=refs, error="must match")
        self.switch("kim")
        self.decide("qa", action="evidence", extra=(*refs[:-1], "build"), error="must match")
        self.decide("qa", action="evidence", extra=("--report", vote, "--condition", "1", "--check", "ui-tests"),
                    error="matching published")
        self.decide("qa", action="evidence", extra=refs)
        self.share()
        self.assertIn("(approved)", self.show())
        self.assertIn("(pending)", self.show(android))
        self.draft["repos"] = [OTHER]
        self.draft["conditions"] = []
        self.file.write_text(json.dumps(self.draft))
        objection = self.decide("qa", "object", repo=android)
        self.share()
        self.assertIn("(conflict)", self.show(android))
        self.switch("lee")
        self.decide("lead", action="resolve", extra=("--addresses", objection), repo=android, error="cannot take this action")
        self.assertIn("(approved)", self.show())
        self.assertNotIn("Outstanding questions", brief.build(self.ios, self.address))
        self.switch("pat-dev")
        self.assertNotIn(self.identifier, self.start_cli(KEY)[1])
        check("failed")
        self.assertIn("subsequent", self.show())
        self.assertIn("Outstanding questions", brief.build(self.ios, self.address))
        self.git(self.ios, "commit", "--allow-empty", "-qm", "Next build")
        self.assertIn("differs from the candidate", self.show())

    def test_independent_checkouts_reconcile_competing_proposals(self):
        self.register("kim")
        self.update_policy()
        self.open_for_review()
        other = self.app("another", IOS_FILES, REPO)
        self.use_home("other", TUG_MACHINE="kim-mac")
        self.ok(other, "--yes", "--team-repo", TEAM)
        self.assertEqual(self.tug(other, "sync")[0], 0)
        signing.use_key(paths.team_repo_clone(self.address), str(self.keys["kim"]))
        self.file.write_text(json.dumps({**self.draft, "terms": "Show a fee range."}))
        self.draft = json.loads(self.file.read_text())
        remote_vote = self.decide("qa", repo=other)
        self.use_home("home", TUG_MACHINE="pats-macbook")
        self.draft["terms"] = "Show an estimate."
        self.file.write_text(json.dumps(self.draft))
        local_vote = self.decide()
        self.share()
        self.use_home("other", TUG_MACHINE="kim-mac")
        self.share()
        self.assertIn("(conflict)", self.show(other))
        self.use_home("home", TUG_MACHINE="pats-macbook")
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        self.assertIn("(conflict)", self.show())
        self.decide(action="resolve", extra=("--addresses", local_vote, "--addresses", remote_vote))
        self.share()
        self.use_home("other", TUG_MACHINE="kim-mac")
        self.assertEqual(self.tug(other, "sync")[0], 0)
        text = self.show(other)
        for expected in ("(approved)", "Show a fee range.", "Show an estimate.", "resolve approve"):
            self.assertIn(expected, text)

    def test_delegation_is_scoped_and_revocation_invalidates_the_substitute_vote(self):
        self.register("sam", "kim")
        self.policy["roles"][0]["substitutes"] = ["sam"]
        self.update_policy()
        self.open_for_review()
        self.decide(action="delegate", extra=("--to", "kim"), error="listed substitute")
        referral = self.decide(action="delegate", extra=("--to", "sam"))
        self.share()
        self.assertIn("delegate to sam", self.show())
        self.assertIn(self.identifier, self.question("list", KEY))
        self.switch("kim")
        self.decide(extra=("--via", referral), error="cannot take this action")
        self.switch("sam")
        self.decide(error="cannot take this action")
        self.file.write_text(json.dumps({**self.draft, "terms": "Different terms."}))
        self.decide(extra=("--via", referral), error="exact proposal")
        self.file.write_text(json.dumps(self.draft))
        vote = self.decide(extra=("--via", referral))
        self.share()
        self.assertIn("(approved)", self.show())
        self.switch("pat-dev")
        self.decide(action="withdraw", extra=("--response", vote), error="your own response")
        self.decide(action="withdraw", extra=("--response", referral))
        self.share()
        self.assertIn("(pending)", self.show())
        self.assertIn("Review affected work", brief.build(self.ios, self.address))
        self.switch("sam")
        self.decide(extra=("--via", referral), error="withdrawn")

    def test_escalation_follows_the_policy_without_granting_final_authority(self):
        self.register("lee")
        self.policy["roles"][0]["escalate_to"] = "lead"
        self.update_policy()
        self.open_for_review()
        escalation = self.decide(action="escalate")
        self.share()
        self.assertIn("escalate to lead", self.show())
        self.switch("lee")
        self.decide(error="cannot take this action")
        self.decide("lead", action="escalate", error="no escalation route")
        self.decide(extra=("--via", escalation))
        self.share()
        self.assertIn("(approved)", self.show())

    def test_deferral_never_grants_approval_and_withdrawal_reopens_work(self):
        self.update_policy()
        self.open_for_review()
        self.decide(action="defer", extra=("--until", "2025-01-01"), error="future review date")
        self.decide(action="defer", extra=("--until", "2099-03-01"), answer=None, error="interactive terminal")
        self.decide(action="defer", extra=("--until", "2099-03-01"))
        self.share()
        self.assertIn("Review scheduled (2099-03-01 UTC)", self.show())
        self.decide(action="defer", extra=("--event", "Pricing service returns."))
        self.share()
        self.assertIn("Pricing service returns.", brief.build(self.ios, self.address))
        self.assertNotIn("Review scheduled", self.show())
        self.assertIn("(pending)", self.show())
        approval = self.decide()
        self.share()
        self.assertIn("(approved)", self.show())
        self.decide(action="defer", extra=("--event", "More research."), error="already decided")
        self.decide(action="withdraw", extra=("--response", approval))
        self.share()
        self.assertIn("Fee label", self.show())
        self.assertIn("Withdrawn", self.show())
        self.assertIn(self.identifier, self.question("list", KEY))
        self.decide(action="withdraw", extra=("--response", approval), error="already been withdrawn")
        self.decide(choice="reject")
        self.share()
        self.assertIn("(rejected)", self.show())
