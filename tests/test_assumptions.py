import json
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

from tugboat import acceptance, assumptions, brief, checkrun, publish, qapack, records, recordverify, reassessment, taskstate
from tugboat.errors import DataError

from test_init import to_contract_2
from test_knowledge import GITHUB_TOKEN
from test_qapack import PackCase
from test_questions import REPO, TASK
from test_taskstart import KEY, StartCase

SERVICE = "acme/shop-ios#312"
FIELDS = ("--statement", "Pricing is delayed.", "--source", "Service team", "--owner", "Product",
          "--confidence", "medium", "--impact", "The estimate could be wrong.", "--work", "Temporary fee label")
METHOD = ("--verify", "Check the service ticket.")


def refresh(case, state, **more):
    path = case.tmp / "refresh.json"
    data = {"key": KEY, "links": [{"kind": "depends-on", "key": SERVICE, "state": state}], **more}
    path.write_text(json.dumps(data))
    code, out, err = case.tug(case.ios, "stories", "changes", KEY, "--file", str(path))
    case.assertEqual((code, err), (0, ""), out)
    return out


class InputTests(unittest.TestCase):
    def test_midnight_and_commit_changes(self):
        date = "date:2027-04-01"
        names = reassessment.watch(["commit", date], TASK)
        checked = SimpleNamespace(published=frozenset())
        inputs = reassessment.Inputs(None, None, TASK, REPO, "a" * 40, [], checked, False)
        with mock.patch.object(reassessment, "datetime") as clock:
            clock.now.return_value = datetime(2027, 3, 31, 23, 59, tzinfo=timezone.utc)
            before = reassessment.baseline(inputs.snapshot(names), names)
            self.assertEqual(reassessment.blockers(before), [])
            clock.now.return_value = datetime(2027, 4, 1, tzinfo=timezone.utc)
            inputs.commit = "b" * 40
            after = inputs.snapshot(names)
        changed, missing = reassessment.changes(before, after)
        self.assertEqual(missing, [])
        self.assertEqual(len(changed), 2)
        self.assertIn("before to due", changed[1])
        self.assertEqual(reassessment.blockers(after), [date])

    def test_invalid_selectors_and_snapshot_types(self):
        for name in ("dependency:" + KEY, "criterion:0", "evidence:-1", "date:2027-02-30", "assumption:" + records.new_id()):
            with self.assertRaises(DataError):
                reassessment.watch([name], TASK)
        with self.assertRaises(DataError):
            reassessment.baseline({"check:build": "open"}, ["check:build"])


class AssumptionTests(StartCase):
    def command(self, action, *args):
        code, out, err = self.tug(self.ios, "assumption", action, KEY, *args)
        self.assertEqual((code, err), (0, ""), out)
        return out

    def add(self, *names):
        return self.command("add", *FIELDS, *METHOD, *(a for name in names for a in ("--watch", name))).split()[2]

    def assess(self, identifier, status="confirmed"):
        self.command("assess", identifier, "--status", status, "--evidence", "Checked with the service owner.")

    def test_assessment_cannot_establish_an_assumption_after_its_opening_ages_out(self):
        identifier = self.add()
        self.assess(identifier)
        at = datetime.now(timezone.utc)
        checked = recordverify.load(self.address, TASK)
        rows = [item._replace(record={**item.record, "at": (taskstate.cutoff(at) - timedelta(seconds=1)).isoformat()})
                if item.record["id"] == identifier else item for item in checked.listing.records]
        kept, expired = taskstate.within_window(rows, at)
        self.assertEqual(expired, 1)
        inputs = reassessment.Inputs(self.address, self.ios, TASK, REPO, None, kept, checked, False)
        status = assumptions.states(inputs)[identifier]
        self.assertEqual(status.status, "unverified")
        self.assertIn("Incomplete history", status.reasons[0])

    def test_dependency_change_and_partial_read(self):
        refresh(self, "open", description="Original")
        service = self.add("dependency:" + SERVICE)
        requirement = self.add("description")
        self.assertIn("(unverified)", self.command("show", service))
        self.assertIsNone(taskstate.load(self.address, TASK, REPO).state)
        self.assess(service)
        self.assess(requirement)
        for state, extra in (("unknown", {}), ("done", {"complete": False})):
            text = refresh(self, state, description="Original", **extra)
            self.assertIn("Unverified inputs", text)
            self.assertNotIn("outdated", text)
        refresh(self, "open", description="Original")
        self.assertIn("(confirmed)", self.command("show", requirement))
        changed = refresh(self, "done", description="Original")
        self.assertIn(service + " (outdated)", changed)
        self.assertIn("open to done", changed)
        code, preview, err = self.tug(self.ios, "task", "recover", KEY)
        self.assertEqual((code, err), (0, ""), preview)
        self.assertIn(service + " (outdated)", preview)
        self.assertIn(requirement + " (confirmed)", preview)
        self.assertIn("changed: links", preview)
        self.assertNotIn(requirement, changed)
        self.assertIn("Earlier evidence", brief.build(self.ios, self.address))
        self.assess(service, "disproved")
        self.assertIn("(disproved)", self.command("list"))
        self.assertIn("(confirmed)", self.command("show", requirement))
        self.assertEqual(len(self.mine()), 5)

    def test_criteria_reorder_then_edit_and_resume(self):
        self.assertEqual(self.start_cli(KEY)[0], 0)
        state = taskstate.load(self.address, TASK, REPO).state
        acceptance.compare(self.ios, state, ["Show fee", "Show tax"])
        selected = self.add("criterion:1")
        self.assess(selected)
        acceptance.compare(self.ios, state, ["Show VAT", "Show fee"])
        self.assertIn("(confirmed)", self.command("show", selected))
        self.assess(selected)
        self.assertIn("unverified", self.tug(self.ios, "acceptance", "compare", "--key", KEY, "--unavailable")[1])
        acceptance.compare(self.ios, state, ["Show VAT", "Hide fee"])
        self.assertIn("criterion:1 changed", self.command("show", selected))
        code, out, err = self.tug(self.ios, "task", "resume", KEY)
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn(selected + " (outdated)", out)
        acceptance.compare(self.ios, state, [])
        self.assertIn("(unverified)", self.command("show", selected))

    def test_evidence_needs_publication_and_failure_reopens_review(self):
        self.assertEqual(self.start_cli(KEY)[0], 0)
        identifier = self.add("check:build")
        checkrun.record(self.ios, self.address, [checkrun.Outcome("build", "passed", None, 3, None)])
        args = ("assumption", "assess", KEY, identifier, "--status", "confirmed", "--evidence", "Build passed")
        self.assertIn("cannot confirm", self.tug(self.ios, *args)[2])
        publish.publish(self.address, publish.plan(self.address))
        self.assess(identifier)
        self.assertIn("(confirmed)", self.command("show", identifier))
        checkrun.record(self.ios, self.address, [checkrun.Outcome("build", "failed", "Compilation error", 3, None)])
        self.assertIn("passed to failed", self.command("show", identifier))
        risks = assumptions.alerts(self.ios, self.address, KEY)
        found = SimpleNamespace(results=[], acceptance={"blocked_reason": None, "criteria": []}, reviews=risks)
        self.assertIn("outdated", qapack._risks_from_results(found)[0])

    def test_risk_import_validation_and_contracts(self):
        risk = self.tmp / "risk.json"
        risk.write_text(json.dumps({"outcome": "Correct fee", "criteria": [], "risks": [
            {"criterion": None, "condition": "Late", "failure": "Wrong fee", "check": "Replay a late response."}]}))
        identifier = self.command("add", *FIELDS, "--risk-file", str(risk), "--scenario", "1").split()[2]
        self.assertIn("Replay a late response.", self.command("show", identifier))
        first, = self.mine()
        self.assertEqual(first["schema"], "tug.report/10")
        for changes in ({"statement": GITHUB_TOKEN}, {"watch": ["bad"]}, {"basis": {"commit": "unknown"}}):
            with self.assertRaises(DataError):
                records.validate_record({**first, "assumption": {**first["assumption"], **changes}})
        to_contract_2(self)
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        self.assess(identifier)
        last = next(r for r in self.mine() if r["id"] != identifier)
        self.assertEqual((last["schema"], last["tool"]), ("tug.report/11", "tugboat"))

    def test_concurrent_assessments_and_missing_context(self):
        identifier = self.add()
        self.assess(identifier)
        checked = recordverify.load(self.address)
        items = list(checked.listing.records)
        def read(items):
            inputs = reassessment.Inputs(self.address, self.ios, TASK, REPO, None, items, checked, False)
            return assumptions.states(inputs)[identifier]
        one = next(s for s in items if s.record["id"] != identifier)
        concurrent = one._replace(record={**one.record, "id": records.new_id(),
                                          "assumption": {**one.record["assumption"], "status": "disproved"}})
        self.assertIn("Concurrent", read([concurrent, *items]).summary())
        self.assertEqual(read([one]).status, "unverified")


class AcceptanceEvidenceTests(PackCase):
    def test_new_evidence_for_same_requirement_and_qa_risks(self):
        from test_acceptanceverify import TEST, executed_test, fee_review
        from tugboat import taskreport

        # A prose-only claim cannot confirm a watched assumption. Supply a matching run.
        criterion = "The total shows the delivery fee on its own line."
        assertion = executed_test(outcome=criterion)
        checkrun.record(self.ios, self.address, [checkrun.Outcome(
            "test", "passed", None, 1, None, passed_tests=(TEST,), assertions=(assertion,), complete=True)])
        state, _ = checkrun.held_task(self.ios, self.address, KEY)
        review = fee_review(state)
        review["criteria"][0]["reference"]["criterion"] = taskreport.identity(criterion)
        self.accept(judgement=review)
        publish.publish(self.address, publish.plan(self.address))
        code, out, err = self.tug(self.ios, "assumption", "add", KEY, *FIELDS, *METHOD, "--watch", "evidence:1")
        self.assertEqual((code, err), (0, ""), out)
        identifier = out.split()[2]
        code, out, err = self.tug(self.ios, "assumption", "assess", KEY, identifier, "--status", "confirmed",
                                  "--evidence", "The checkout test passed.")
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("(confirmed)", self.tug(self.ios, "assumption", "show", KEY, identifier)[1])
        self.accept(judgement={"criteria": [{"number": 1, "status": "not-met", "evidence": "The row disappeared."}]})
        self.assertIn("met to not-met", self.tug(self.ios, "qa-pack", "prepare")[1])
        self.assertEqual(self.pack()[0], 0)
        self.assertTrue(any(identifier in line and "outdated" in line for line in self.packs()[0]["risks"]))
