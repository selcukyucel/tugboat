"""Common test workflow for host processes with scripted responses."""

import json
import os
from unittest.mock import patch

from tugboat import acceptance, aitools, analysis, checkrun, delegation, reviewhost, reviewplan
from tugboat.errors import DataError
from test_acceptanceverify import TEST, assessment, executed_test, fee_review
from test_delegation import ReceiptCase
from test_securityreview import result
from test_signing import make_key


class WorkerCase(ReceiptCase):

    def command(self, *args):
        return self.tug(self.ios, "analysis", "delegation", "--surface", self.surface, *args)

    def check_signed_reviews(self, *, routine=False, always=False, with_findings=False):
        if not routine:
            self.commit_change("let authorised = true\n")
        self.key = make_key(self.tmp, "review-host")
        self.git(self.work, "pull", "--quiet", "--ff-only", "origin", "main")
        tools = [aitools.agent_entry(self.surface)]
        if self.surface == "copilot-cli":
            tools.append(aitools.agent_entry("copilot-vscode"))
        self.push(aitools.FILE, json.dumps({"schema": "tug.ai-tools/1", "agent_tools": tools,
                                          "models": [], "mcp_servers": []}))
        self.push(delegation.FILE, json.dumps({"schema": "tug.review-hosts/1",
                                             "hosts": {self.surface: self.key.with_suffix(".pub").read_text().strip()}}))
        if always:
            self.push(reviewplan.FILE, json.dumps({"schema": reviewplan.SCHEMA, "always": True, "paths": []}))
        source = {"kind": "task-list", "name": "body"}
        profile = json.loads((self.work / "profile.json").read_text())
        profile["tracker"]["criteria_source"] = source
        self.push("profile.json", json.dumps(profile))
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        checkrun.record(self.ios, self.address, [checkrun.Outcome("build", "passed", None, 1, None),
                        checkrun.Outcome("test", "passed", "1 of 1 tests passed", 1, None, passed_tests=(TEST,), assertions=(executed_test(),), complete=True)])
        self.assertEqual(self.command("--initial")[0], 1)
        dependency = "Shop/App.swift"
        code, _, err = self.tug(self.ios, "analysis", "prepare", "--surface", self.surface, "--dependency", dependency)
        self.assertEqual(code, 0, err)
        code, out, err = self.command("--initial")
        self.assertEqual(code, 0, err)
        scope = json.loads(out)
        requires_security = always or not routine
        self.assertEqual("security-reviewer" in scope["roles"], requires_security)
        self.assertEqual("security" in scope, requires_security)
        self.assertNotIn("acceptance", scope)
        self.assertEqual(self.command("--request-id")[0], 1)
        implementer = {"actor": "dev", "invocation": "dev-i", "context": "dev-c"}
        actors = {role: "test-" + role for role in scope["roles"]}
        worker = self.worker(implementer, actors)
        checks = {r["id"]: r for r in self.mine() if r["id"] in scope["checks"]}
        material = {"checks": checks, "rules": ["permissions"]}

        def run(role, answer):
            self.answer(answer)
            definition = (self.ios / self.definition.format(role=role)).read_text()
            with patch.dict(os.environ, TUG_PUBLISHER_TEST="publisher-canary", SSH_AUTH_SOCK="publisher-canary"):
                return worker.run(scope, role, definition, material)

        from test_analysis import AnalysisCase
        findings = []
        if with_findings:
            findings = [dict(path="Shop/Fee.swift", line=1, rule=None, severity="high",
                             title="Permission check bypassed", detail="The flag is always true."),
                        dict(path="Shop/Fee.swift", line=1, rule=None, severity="low",
                             title="Fee value removed", detail="The change replaces the fee declaration.")]
        answer = AnalysisCase.review(self, source="diff", findings=findings)
        if with_findings:
            answer["findings"][0].update(confidence="likely", evidence="let authorised = true",
                                         impact="Unauthorised action", next_check="Try a revoked role.")
            answer["findings"][1].update(evidence="No fee declaration", impact="Missing display value",
                                         next_check="Inspect the fee label.")
        answer["questions"] = [{"path": answer["coverage"][0]["path"], "question": "Is an offline mode planned?",
                                "next_check": "Check the next release plan."}]
        with self.assertRaisesRegex(DataError, "Missing evidence for Shop/App.swift"), patch.object(worker, "_execute") as execute:
            run("reviewer", answer)
        execute.assert_not_called()
        material["dependencies"] = {dependency: (self.ios / dependency).read_text()}
        given = run("reviewer", answer)
        del material["dependencies"]
        self.assertEqual(given, answer)
        if requires_security:
            run("security-reviewer", result(scope["checks"][0]))
        pending = analysis.read_pending(self.ios)
        root = self.tmp / "publisher"
        root.mkdir(mode=0o700)
        self.key.rename(root / "host-key")
        proof = json.loads(reviewhost.confirm_review(root, scope["team"], self.surface, worker.confirmation()))
        verdict = analysis.judge(self.ios, {"response": given, "proof": proof}, pending)
        self.assertEqual(verdict.status, "failed" if with_findings else "passed")
        analysis.record(self.ios, self.address, verdict, pending=pending)
        if with_findings:
            saved = next(row for row in self.mine() if row.get("report") == "analysis")
            self.assertEqual(saved["review"]["response"], answer)
            self.assertEqual(saved["findings"], answer["findings"])
            return
        state, _ = checkrun.held_task(self.ios, self.address, None)
        criteria = acceptance.take_criteria(self.ios, state.task, source, "- [ ] The fee shows.")
        acceptance.compare(self.ios, state, criteria, source=source)
        given = fee_review(state)
        acceptance.record(self.ios, self.address, acceptance.judge(self.ios, given, acceptance.read_pending(self.ios), context=(self.address, state)))
        self.assertEqual(self.command("--initial")[0], 1)
        scope = self.inputs()
        records = {r["id"]: r for r in self.mine()}
        material = {"checks": checks, "acceptance": records[scope["acceptance"]], "originals": ["The fee shows."], "tests": [TEST]}
        run("acceptance-verifier", assessment(scope))
        observation = worker.observation(scope, records[scope["analysis"]])
        # Simulate the worker account at the publisher boundary. No account changes.
        publisher = root, scope["team"], self.surface
        with patch.object(os, "geteuid", return_value=os.geteuid() + 1):
            with self.assertRaisesRegex(DataError, "owned by the publisher"):
                reviewhost.record(*publisher, observation)
        self.assertEqual(list(root.iterdir()), [root / "host-key"])
        key = reviewhost.record(*publisher, observation)
        with patch.object(os, "geteuid", return_value=os.geteuid() + 1):
            with self.assertRaisesRegex(DataError, "owned by the publisher"):
                reviewhost.publish(*publisher, key)
        self.assertFalse((root / "receipts.sqlite").exists())
        # Even a complete observation signed by the worker's own key cannot pass.
        other = self.tmp / "worker-state"
        other.mkdir(mode=0o700)
        make_key(other, "host-key")
        unapproved = other, scope["team"], self.surface
        self.assertEqual(reviewhost.record(*unapproved, observation), key)
        rejected = reviewhost.publish(*unapproved, key)
        code, _, err = self.submit(json.loads(rejected))
        self.assertEqual(code, 1, err)
        self.assertIn("Invalid review host signature", err)
        self.assertIn("Recommended: inspect", self.cli("show")[1])
        proof = reviewhost.publish(*publisher, key)
        code, out, err = self.submit(json.loads(proof))
        self.assertEqual(code, 0, err)
        self.assertEqual(out.count(f"delegation verified by {self.surface}"), 3 if requires_security else 2)
        shown = self.cli("show")[1]
        self.assertIn("Recommended: leave the code unchanged", shown)
        if not requires_security:
            self.assertIn("Security review skipped by policy. No sensitive rule matched.", shown)
        elif always:
            self.assertIn("Team policy requires review for every change.", shown)
