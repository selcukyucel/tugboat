import copy
import json
import unittest

from tugboat import acceptance, checkrun, records, taskreport
from tugboat.errors import DataError
from test_acceptance import ReportCase, SOURCE
from test_acceptanceverify import TEST, executed_test, fee_review

FEE = "The fee shows."


class ExtractionTests(unittest.TestCase):
    def test_continuations_and_limits(self):
        for kind, marker in (("task-list", "- [ ] "), ("section", "- "), ("field", "1. ")):
            source = dict(SOURCE, kind=kind)
            heading = "" if kind == "field" else "## Acceptance criteria\n"
            body = heading + marker + "Show an error.\n  The subscription stays inactive.\n" + marker + "Next."
            self.assertEqual(acceptance.extract(body, source)[0], ["Show an error. The subscription stays inactive.", "Next."])
            many = heading + "\n".join(marker + str(n) for n in range(101))
            with self.assertRaisesRegex(DataError, "100"):
                acceptance.extract(many, source)


class EvidenceTests(ReportCase):
    def take(self, text=FEE):
        code, out, err = self.cli("criteria", text="## Acceptance criteria\n- [ ] " + text)
        self.assertEqual(code, 0, err)
        return acceptance.read_pending(self.ios)

    def test_unsubstantiated_claims_at_both_boundaries(self):
        for status, evidence in (("met", "All tests passed"), ("met", "CheckoutTests.testImaginary passed for this commit."),
                                 ("not-applicable", None)):
            with self.subTest(evidence=evidence):
                pending = self.take()
                given = {"criteria": [{"number": 1, "status": status, "evidence": evidence}]}
                judged = acceptance.judge(self.ios, given, pending)
                self.assertEqual(acceptance.overall(judged), "untested")
                self.assertEqual(judged.criteria[0]["status"], "unverified")
                code, out, err = self.cli("record", judgement=given)
                self.assertEqual(code, 0, err)
                self.assertIn("untested", out)
                row, = self.report()["criteria"]
                self.assertEqual((row["original"], row["status"]), (status, "unverified"))
                self.assertTrue(row["gap"])

    def test_inspection_and_exclusion(self):
        for status, text in (("met", "[static] Shop/App.swift exists."), ("not-applicable", FEE)):
            pending = self.take(text)
            ref = {"kind": "static", "criterion": taskreport.identity(text), "revision": pending["commit"],
                   "path": "Shop/App.swift", "start": 1, "end": 1, "method": "Read the app declaration."}
            row = {"number": 1, "status": status, "reference": ref, "evidence": "Only the other platform displays fees."}
            for changes in ({"revision": "a"*40}, {"end": 99999}, {"path": "../outside"}):
                judged = acceptance.judge(self.ios, {"criteria": [dict(row, reference={**ref, **changes})]}, pending)
                self.assertEqual(judged.criteria[0]["status"], "unverified")
            code, out, err = self.cli("record", judgement={"criteria": [row]})
            self.assertEqual(code, 0, err)
            self.assertIn("passed" if status == "met" else "untested, All criteria excluded", out)
            self.assertEqual(self.report()["criteria"][0]["reference"], ref)

    def test_duplicate_and_changed_text(self):
        pending = self.take()
        row = {"number": 1, "status": "unverified", "evidence": None}
        with self.assertRaises(DataError):
            acceptance.judge(self.ios, {"criteria": [row, row]}, pending)
        with self.assertRaises(DataError):
            acceptance.take_criteria(self.ios, pending["task"], SOURCE, "## Acceptance criteria\n- [ ] Same\n- [ ] Same")
        self.assertEqual(self.cli("compare", "--key", pending["task"]["key"], text="## Acceptance criteria\n- [ ] THE FEE SHOWS.")[0], 0)
        self.assertEqual(self.cli("record", judgement={"criteria": [row]})[0], 1)

    def test_invalid_new_read_cannot_reuse_earlier_scope(self):
        pending = self.take()
        too_many = "## Acceptance criteria\n" + "\n".join(f"- [ ] Item {i}" for i in range(101))
        code, _, err = self.cli("compare", "--key", pending["task"]["key"], text=too_many)
        self.assertEqual(code, 1)
        self.assertIn("100", err)
        self.assertEqual(self.cli("record", judgement={"criteria": []})[0], 1)

    def test_executed_claim_and_revalidation(self):
        checkrun.record(self.ios, self.address, [checkrun.Outcome("test", "passed", None, 1, None,
                        passed_tests=(TEST,), assertions=(executed_test(),), complete=True)])
        pending = self.take()
        state, _ = checkrun.held_task(self.ios, self.address, None)
        given = fee_review(state)
        run = given["criteria"][0]["reference"]["run"]
        path = taskreport.directory(self.address, state.task, state.repo) / (run + ".assertions.json")
        data = json.loads(path.read_text())
        def judge(candidate):
            return acceptance.judge(self.ios, given, pending, context=(self.address, candidate))
        self.assertEqual(acceptance.overall(judge(state)), "passed")
        self.assertEqual(acceptance.overall(judge(state._replace(task={**state.task, "key": "other"}))), "untested")
        wrong = tuple(r._replace(commit="f"*40) if r.name == "test" else r for r in state.results)
        self.assertEqual(acceptance.overall(judge(state._replace(results=wrong))), "untested")
        code, out, err = self.cli("record", judgement=given)
        self.assertEqual(code, 0, err)
        self.assertIn("passed", out)
        report = self.report()
        row, = report["criteria"]
        self.assertEqual(row["reference"]["artifact"], taskreport.identity(data))
        for field in ("source_digest", "id", "reference"):
            changed = copy.deepcopy(report)
            (changed if field == "source_digest" else changed["criteria"][0])[field] = None
            with self.assertRaises(DataError):
                records.validate_record(changed)
        self.assertEqual(self.tug(self.ios, "qa-pack", "prepare")[0], 0)
        for required in (acceptance._observation_file(self.ios, state.task), path.with_name(run + ".tests.json")):
            saved = required.read_bytes()
            required.unlink()
            self.assertEqual(self.tug(self.ios, "qa-pack", "prepare")[0], 1)
            required.write_text("[]")
            self.assertEqual(self.tug(self.ios, "qa-pack", "prepare")[0], 1)
            required.write_bytes(saved)
        path.write_text("{}")
        self.assertEqual(acceptance.overall(judge(state)), "untested")
        path.unlink()
        self.assertEqual(self.tug(self.ios, "qa-pack", "prepare")[0], 1)
        self.assertNotIn("Recommended: leave", self.tug(self.ios, "checkpoint", "show")[1])

    def test_multiline_payment_through_junit_and_cli(self):
        text = "After failed payment, an error appears. The subscription stays inactive."
        folder = self.ios / "app/build/test-results/debug"
        folder.mkdir(parents=True)
        xml = folder / "payment.xml"
        observations = {"error.visible": {"expected": "true", "actual": "true"}}
        for include_state in (False, True):
            if include_state:
                observations["subscription.active"] = {"expected": "false", "actual": "false"}
            xml.write_text(f"""<testsuite tests="1"><testcase classname="Payment" name="declined">
              <properties><property name="tug.attempt" value="1"/><property name="tug.environment" value="API 35"/>
              <property name="tug.outcome" value="{text}"/>
              <property name="tug.assertions" value='{json.dumps(observations)}'/></properties>
              </testcase></testsuite>""")
            summary = checkrun.junit_summary(self.ios)
            checkrun.record(self.ios, self.address, [checkrun.Outcome("test", "passed", None, 1, None,
                passed_tests=checkrun.passing_tests(summary, ""), assertions=tuple(summary["assertions"]), complete=summary["complete"])])
            pending = self.take(text.replace(". The", ".\n  The"))
            self.assertEqual(pending["criteria"], [text])
            state, _ = checkrun.held_task(self.ios, self.address, None)
            given = fee_review(state)
            given["criteria"][0]["reference"].update(test="Payment.declined", criterion=taskreport.identity(text))
            code, out, err = self.cli("record", judgement=given)
            self.assertEqual(code, 0, err)
            self.assertEqual(self.report()["criteria"][0]["status"], "met" if include_state else "unverified", out)

    def test_payment_requires_state_and_rejects_contradictions(self):
        text = "After failed payment, the subscription stays inactive."
        for rows, complete, expected in (
            ([executed_test(outcome="An error appears.")], True, "full criterion"),
            ([executed_test(outcome=text, result="skipped")], False, "Skipped"),
            ([executed_test(outcome=text)], False, "partial"),
            ([executed_test(outcome=text), executed_test(outcome=text, attempt=2)], True, "retry"),
            ([executed_test(outcome=text), executed_test("Other.test", text, result="failed")], True, "Contradictory failure"),
            ([executed_test(outcome=text)], True, "subscription.active"),
            ([dict(executed_test(outcome=text), observations={})], True, "observations"),
            ([dict(executed_test(outcome=text), observations={"subscription.active": {"expected": "false", "actual": "true"}})], True, "Contradictory"),
            ([dict(executed_test(outcome=text), observations={"subscription.active": {"expected": "false", "actual": "false"}})], True, None),
        ):
            with self.subTest(expected=expected):
                checkrun.record(self.ios, self.address, [checkrun.Outcome("test", "passed", None, 1, None,
                                passed_tests=(TEST,), assertions=tuple(rows), complete=complete)])
                state, _ = checkrun.held_task(self.ios, self.address, None)
                pending = acceptance.take_criteria(self.ios, state.task, SOURCE, "## Acceptance criteria\n- [ ] " + text)
                given = fee_review(state)
                given["criteria"][0]["reference"]["criterion"] = taskreport.identity(text)
                judged = acceptance.judge(self.ios, given, acceptance.read_pending(self.ios), context=(self.address, state))
                self.assertEqual(pending, [text])
                self.assertEqual(acceptance.overall(judged), "untested" if expected else "passed")
                if expected:
                    self.assertIn(expected, judged.criteria[0]["gap"])


if __name__ == "__main__":
    unittest.main()
