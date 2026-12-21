import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from tugboat import acceptance, checkrun, decisionpolicy, profile, records, risks, storyreport, taskstate
from tugboat.errors import DataError, TugError

from test_checkpoint import CheckpointCase
from test_confirmation import DecisionCase
from test_decisionpolicy import POLICY
from test_formats import PROFILE
from test_init import to_contract_2
from test_team_repo import TeamRepoCase
from test_qapack import PACK, PackCase
from test_questions import REPO, TASK
from test_taskstart import KEY

ROUTE = {"type": "qa-risk", "mode": "one", "roles": ["product"], "repo": REPO,
         "exceptions": [{"rule": "IOS-004", "source": "check:qa"}]}


class RiskTests(DecisionCase):
    def prepare(self, *, conditions=False, source="check:qa"):
        path = self.work / "policies/ios/IOS-004.md"
        path.write_text(path.read_text().replace("status: example", "status: adopted"))
        self.git(self.work, "add", "policies/ios/IOS-004.md")
        if source == "criterion:1":
            config = self.work / "profile.json"
            settings = json.loads(config.read_text())
            settings["tracker"]["criteria_source"] = {"kind": "task-list", "name": "body"}
            config.write_text(json.dumps(settings))
            self.git(self.work, "add", "profile.json")
        self.update_policy(rules=[{**ROUTE, "exceptions": [{"rule": "IOS-004", "source": risks.source_kind(source)}]}])
        self.assertEqual(self.start_cli(KEY)[0], 0)
        self.sha = self.git(self.ios, "rev-parse", "HEAD")
        CheckpointCase.reports(self)
        if source == "criterion:1":
            acceptance.take_criteria(self.ios, TASK, {"kind": "task-list", "name": "body"}, "- [ ] The fee shows.")
            judgement = {"criteria": [{"number": 1, "status": "not-met", "evidence": "The fee label is absent."}]}
            code, out, err = PackCase.tug_in(self, self.ios, "acceptance", "record", judgement=judgement)
            self.assertEqual((code, err), (0, ""), out)
            report = next(r for r in self.mine() if r.get("report") == records.ACCEPTANCE and r["criteria"][0]["status"] == "not-met")
        else:
            checkrun.record(self.ios, self.address, [checkrun.Outcome("qa", "failed", "Untranslated fee label.", 3, None)])
            report = next(r for r in self.mine() if r.get("report") == records.CHECKS and r["checks"][0]["name"] == "qa")
        condition = {"repo": REPO, "commit": self.sha, "role": "product", "check": "build", "evidence": "Recheck build."}
        self.open_for_review("qa-risk", conditions=[condition] if conditions else [])
        day = datetime.now(timezone.utc).date()
        self.item = {"source": source, "rule": "IOS-004", "commit": self.sha, "report_id": report["id"],
                     "impact": "Some shoppers see English.", "mitigation": "Limit rollout to English.",
                     "corrective_action": "Localise the fee label.", "owner": "Lee",
                     "review_on": str(day + timedelta(days=2)), "expires": str(day + timedelta(days=4))}
        self.draft.update(exception=self.item, terms="Accept the untranslated label for the pilot.")
        self.file.write_text(json.dumps(self.draft))

    def release(self, candidate, qa="failed"):
        entry = {"repo": REPO, "commit": candidate, "approved_commit": candidate, "review": "approved",
                 "checks": "passed", "checks_commit": candidate, "qa_commit": candidate, "qa": qa}
        data = {"tracker": "github-projects", "complete": True, "stories": [
            {"key": KEY, "status": "closed", "links": [], "milestone": "2.9", "assignees": [], "repos": [REPO], "evidence": [entry]}]}
        return storyreport.render(self.address, profile.load(self.address).profile, "release", data, version="2.9")

    def test_failure_remains_in_all_reports_and_does_not_follow_commit(self):
        self.prepare()
        preview = self.question("review", KEY, self.identifier, "--type", "qa-risk")
        self.assertIn(self.item["report_id"], preview)
        self.assertIn("Untranslated fee label", preview)
        self.decide("qa", error="cannot take this action")
        self.decide(answer=["yes"], error="cancelled")
        response = self.decide()
        self.assertNotIn("Risk accepted", self.show())
        self.share()
        decision = next(r for r in self.mine() if r["id"] == response)
        self.assertEqual(decision["schema"], "tug.report/14")
        with self.assertRaises(DataError):
            records.validate_record({**decision, "schema": "tug.report/8"})
        self.assertIn("(risk-accepted)", self.show())
        for args in (("checkpoint", "show"), ("qa-pack", "prepare"), ("stories", "progress", KEY), ("task", "recover", KEY)):
            code, out, err = self.tug(self.ios, *args)
            self.assertEqual((code, err), (0, ""), out)
            self.assertIn("Risk accepted by pat-dev", out)
            self.assertIn("failed", out)
            self.assertIn(self.item["expires"], out)
        # Refresh the same tracker task list used by CheckpointCase.reports before handoff.
        state, _ = checkrun.held_task(self.ios, self.address, KEY)
        acceptance.compare(self.ios, state, ["The fee shows."], source={"kind": "task-list", "name": "body"})
        code, out, err = PackCase.tug_in(self, self.ios, "qa-pack", "record", judgement=PACK)
        self.assertEqual((code, err), (0, ""), out)
        pack, = PackCase.packs(self)
        self.assertTrue(any("failed" in s and "Risk accepted by" in s for s in pack["risks"]))
        release = self.release(self.sha)
        self.assertIn("QA failed", release)
        self.assertIn("Risk accepted by", release)
        self.assertIn("0/1", self.release(self.sha, qa="passed"))
        self.git(self.ios, "commit", "--quiet", "--allow-empty", "-m", "Candidate B")
        other = self.git(self.ios, "rev-parse", "HEAD")
        self.assertIn("another commit", self.show())
        code, preview, err = self.tug(self.ios, "task", "recover", KEY)
        self.assertEqual((code, err), (0, ""), preview)
        self.assertIn("another commit", preview)
        self.assertNotIn("(risk-accepted)", preview)
        self.assertNotIn("Risk accepted by", self.release(other))
        self.assertIn("QA failed", self.release(other))

    def test_review_expiry_changed_evidence_and_rule_revision(self):
        to_contract_2(self)
        self.prepare()
        response = self.decide()
        self.share()
        self.assertEqual(next(r["schema"] for r in self.mine() if r["id"] == response), "tug.report/15")
        with mock.patch.object(risks, "today", return_value=self.item["review_on"]):
            self.assertIn("Review due", self.show())
        with mock.patch.object(risks, "today", return_value=self.item["expires"]):
            self.assertIn("exception expired", self.show())
            self.assertNotIn("Risk accepted by", self.release(self.sha))
            self.decide(error="expired")
        checkrun.record(self.ios, self.address, [checkrun.Outcome("qa", "failed", "A second failure.", 4, None)])
        self.assertNotIn("Risk accepted by", self.show())
        self.share()
        self.assertIn("failure evidence changed", self.show())
        self.update_policy(rules=[{**ROUTE, "roles": ["qa"]}])
        self.assertIn("Earlier team revision", self.show())
        self.assertNotIn("Risk accepted by", self.show())

    def test_criterion_exception_tracks_local_requirement_changes(self):
        self.prepare(source="criterion:1")
        state = taskstate.load(self.address, TASK, REPO).state
        acceptance.compare(self.ios, state, ["The fee shows."])
        self.decide()
        self.share()
        progress = self.tug(self.ios, "stories", "progress", KEY)[1]
        self.assertIn("Risk accepted by", progress)
        self.assertIn("The fee label is absent.", progress)
        acceptance.unavailable(self.ios, TASK)
        self.assertIn("criteria are unverified", self.show())
        acceptance.compare(self.ios, state, ["The fee and tax show."])
        self.assertIn("criteria changed", self.tug(self.ios, "stories", "progress", KEY)[1])
        self.assertNotIn("Risk accepted by", self.show())

    def test_scope_conditions_and_withdrawal(self):
        self.prepare(conditions=True)
        for changed, error in (({"rule": "IOS-001"}, "does not permit"), ({"commit": "f" * 40}, "same exception commit"),
                               ({"report_id": records.new_id()}, "failure evidence changed"),
                               ({"expires": self.item["review_on"]}, "before its expiry date")):
            self.file.write_text(json.dumps({**self.draft, "exception": {**self.item, **changed}}))
            self.decide(error=error)
        self.file.write_text(json.dumps(self.draft))
        vote = self.decide()
        self.share()
        self.assertIn("Condition 1 pending", self.release(self.sha))
        self.assertNotIn("Risk accepted by", self.show())
        report = next(r for r in self.mine() if r.get("report") == records.CHECKS and r["checks"][0]["name"] == "build")
        self.decide(action="evidence", extra=("--condition", "1", "--report", report["id"], "--check", "build"))
        self.share()
        self.assertIn("Risk accepted by", self.show())
        self.decide(action="withdraw", extra=("--response", vote))
        self.share()
        self.assertNotIn("Risk accepted by", self.release(self.sha))


class PolicyTests(TeamRepoCase):
    def test_rule_must_be_adopted_and_have_one_authority(self):
        self.write("profile.json", json.dumps(PROFILE))
        self.write(decisionpolicy.FILE, json.dumps({**POLICY, "rules": [ROUTE]}))
        self.assert_one_error("eligible adopted rule")
        file = self.repo / "policies/ios/IOS-004.md"
        file.write_text(file.read_text().replace("status: example", "status: adopted"))
        self.assertEqual(self.problems(), [])
        self.write(decisionpolicy.FILE, json.dumps({**POLICY, "rules": [ROUTE, {**ROUTE, "type": "other"}]}))
        self.assert_one_error("one authority")
        path = self.repo / "policies/company/COM-002.md"
        path.write_text(path.read_text().replace("status: example", "status: adopted"))
        self.write(decisionpolicy.FILE, json.dumps({**POLICY, "rules": [ROUTE]}).replace("IOS-004", "COM-002"))
        self.assert_one_error("eligible adopted rule")


class EligibilityTests(unittest.TestCase):
    def test_only_specific_failures(self):
        for value in ("check:secret-scan", "check:permission-audit", "check:*", "any"):
            with self.assertRaises(DataError):
                risks.allowed([{"rule": "IOS-004", "source": value}], "ios")
        for status in ("blocked", "passed", "untested"):
            self.assertFalse(risks.failures({"checks": [{"name": "qa", "status": status}]}, "IOS-004", "check:qa"))
        analysis = {"status": "failed", "findings": [{"title": "Label", "rule": "IOS-004"}]}
        self.assertFalse(risks.failures(analysis, "IOS-001", "analysis"))
        self.assertEqual(risks.failures(analysis, "IOS-004", "analysis"), {"finding:1": "Label"})
        criteria = {"criteria": [{"status": "not-met", "text": "Label", "evidence": None}]}
        self.assertFalse(risks.failures(criteria, "IOS-004", "acceptance"))
        criteria["criteria"][0]["evidence"] = "QA reported missing label."
        self.assertEqual(risks.failures(criteria, "IOS-004", "acceptance"), {"criterion:1": "Label"})
        with self.assertRaises(TugError):
            risks.authorize({}, {"exception": {"source": "check:qa", "rule": "IOS-004"}})
