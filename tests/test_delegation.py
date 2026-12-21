import copy
import json
import subprocess
import unittest
from datetime import datetime, timedelta, timezone

from tugboat import delegation, formats, taskreport
from tugboat.errors import DataError
from tugboat.strict_json import canonical_json
from test_acceptanceverify import executed_test, fee_review
from test_checkpoint import CheckpointCase
from test_signing import make_key


def receipt(snapshot, prefix=""):
    def identity(role):
        return {field: f"{prefix}{role}-{field}" for field in ("actor", "invocation", "context")}

    runs = {}
    for role in snapshot["roles"]:
        stage = "acceptance" if role == "acceptance-verifier" else "analysis"
        stamp = snapshot["evidence"][snapshot[stage]]["at"]
        runs[role] = dict(identity(role), started=stamp, finished=stamp, read_only=True, isolated=True)
    return {"schema": delegation.SCHEMA, "snapshot": snapshot, "implementer": identity("implementer"), "runs": runs}


def signed(key, body):
    result = subprocess.run(["ssh-keygen", "-Y", "sign", "-f", str(key), "-n", delegation.NAMESPACE],
                            input=canonical_json(body).encode(), capture_output=True, check=True)
    return {"receipt": body, "signature": result.stdout.decode()}


class IdentityTests(unittest.TestCase):
    def setUp(self):
        start = datetime.now(timezone.utc) - timedelta(hours=1)
        self.snapshot = {
            "roles": list(formats.REVIEW_ROLES), "checks": ["1"], "analysis": "2", "acceptance": "3",
            "evidence": {str(i): {"at": (start + timedelta(minutes=i)).isoformat()} for i in range(1, 4)},
        }
        self.body = receipt(self.snapshot)

    def test_self_review_and_shared_identity_across_roles(self):
        for field in ("actor", "context", "invocation"):
            for other in (self.body["implementer"], self.body["runs"]["security-reviewer"]):
                with self.subTest(field=field, other=other):
                    changed = copy.deepcopy(self.body)
                    changed["runs"]["reviewer"][field] = other[field]
                    with self.assertRaisesRegex(DataError, "Duplicate " + field):
                        delegation.validate_runs(changed, self.snapshot)

    def test_missing_role_permissions_and_timing(self):
        del self.body["runs"]["security-reviewer"]
        with self.assertRaisesRegex(DataError, "missing fields"):
            delegation.validate_runs(self.body, self.snapshot)
        for field, value in (("read_only", False), ("isolated", 1), ("actor", ""),
                             ("started", self.snapshot["evidence"]["1"]["at"]),
                             ("finished", datetime.now(timezone.utc).isoformat())):
            with self.subTest(field=field):
                changed = receipt(self.snapshot)
                changed["runs"]["acceptance-verifier"][field] = value
                with self.assertRaises(DataError):
                    delegation.validate_runs(changed, self.snapshot)


class SnapshotTests(unittest.TestCase):
    def test_passing_event_cannot_override_a_failed_or_unrelated_report(self):
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace

        from tugboat import taskstate

        stamp = "2026-01-01T00:00:00Z"
        task = {"tracker": "github-projects", "key": "org/app#1"}
        now = SimpleNamespace(repo="org/app", team_repo_revision="team")
        plan = SimpleNamespace(revision="team", roles=("reviewer", "acceptance-verifier"))
        results = {}
        history = []
        for name, kind, fields in (
            ("test", "checks", {"checks": [{"name": "test", "status": "passed"}]}),
            ("analysis", "analysis", {"status": "passed"}),
            ("acceptance", "acceptance", {"criteria": [{"status": "met"}], "blocked_reason": None}),
        ):
            results[name] = taskstate.Result(name, "passed", None, name, kind, "head", "team", stamp)
            history.append(SimpleNamespace(record=dict(id=name, task=task, repo=now.repo, commit="head", at=stamp,
                                                       team_repo_revision="team", report=kind, **fields)))
        state = SimpleNamespace(task=task, history=history)
        results["checks"] = [results.pop("test")]
        with tempfile.TemporaryDirectory() as folder:
            for index, change, message in (
                (0, {"checks": [{"name": "test", "status": "failed"}]}, "test result disagrees"),
                (1, {"status": "failed"}, "analysis result disagrees"),
                (2, {"criteria": [{"status": "not-met"}]}, "acceptance result disagrees"),
                (1, {"repo": "org/other"}, "different task"),
            ):
                with self.subTest(change=change), self.assertRaisesRegex(DataError, message):
                    changed = copy.deepcopy(state)
                    changed.history[index].record.update(change)
                    delegation.snapshot(Path(folder), None, changed, now, "head", "base", plan, results, ())


class ReceiptCase(CheckpointCase):
    def command(self, *args):
        return self.tug(self.ios, "analysis", "delegation", "--surface", "claude-code", *args)

    def submit(self, data):
        path = self.tmp / "receipt.json"
        path.write_text(json.dumps(data))
        return self.command("--file", str(path))

    def approve(self):
        self.key = make_key(self.tmp, "review-host")
        self.git(self.work, "pull", "--quiet", "--ff-only", "origin", "main")
        hosts = {"claude-code": self.key.with_suffix(".pub").read_text().strip()}
        self.push(delegation.FILE, json.dumps({"schema": "tug.review-hosts/1", "hosts": hosts}))
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)

    def inputs(self):
        code, out, err = self.command()
        self.assertEqual(code, 0, err)
        return json.loads(out)

    def verification_inputs(self, *, named=True):
        self.approve()
        source = {"kind": "task-list", "name": "body"}
        profile = json.loads((self.work / "profile.json").read_text())
        profile["tracker"]["criteria_source"] = source
        self.push("profile.json", json.dumps(profile))
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        return self.record_candidate(source, named=named)

    def record_candidate(self, source, *, named=True):
        from tugboat import acceptance, analysis, checkrun
        from test_acceptanceverify import TEST

        outcomes = [checkrun.Outcome("build", "passed", None, 1, None)]
        if named:
            outcomes.append(checkrun.Outcome("test", "passed", "1 of 1 tests passed", 1, None, passed_tests=(TEST,), assertions=(executed_test(),), complete=True))
        checkrun.record(self.ios, self.address, outcomes)
        from test_analysis import AnalysisCase, confirmed
        self.assertEqual(self.tug(self.ios, "analysis", "prepare", "--surface", "claude-code", "--fresh")[0], 0)
        pending = analysis.read_pending(self.ios)
        analysis.record(self.ios, self.address, analysis.judge(self.ios, confirmed(self, self.key, AnalysisCase.review(self, source="diff")), pending), pending=pending)
        state, _ = checkrun.held_task(self.ios, self.address, None)
        criteria = acceptance.take_criteria(self.ios, state.task, source, "- [ ] The fee shows.")
        acceptance.compare(self.ios, state, criteria, source=source)
        given = fee_review(state)
        acceptance.record(self.ios, self.address, acceptance.judge(self.ios, given, acceptance.read_pending(self.ios), context=(self.address, state)))
        return self.inputs()


class ReceiptTests(ReceiptCase):
    def test_sensitive_pass_requires_current_reviews_and_no_pending_replacement(self):
        from test_acceptanceverify import assessment
        from test_securityreview import result

        self.commit_change("let authorised = true\n")
        snapshot = self.verification_inputs()
        body = receipt(snapshot)
        body["runs"]["security-reviewer"]["result"] = result(snapshot["checks"][0])
        body["runs"]["acceptance-verifier"]["result"] = assessment(snapshot)
        code, _, err = self.submit(signed(self.key, body))
        self.assertEqual(code, 0, err)
        for _ in range(2):
            shown = self.cli("show")[1]
            self.assertIn("Recommended: leave the code unchanged", shown)
            self.assertIn("Rechecked original receipt for " + snapshot["acceptance"], shown)
            self.assertIn("No new review ran or cost was added", shown)
        code, _, err = self.tug(self.ios, "analysis", "prepare", "--fresh", "--surface", "claude-code")
        self.assertEqual(code, 0, err)
        self.assertIn("new code analysis is pending", self.command()[2])
        shown = self.cli("show")[1]
        self.assertIn("Recommended: inspect", shown)
        self.assertNotIn("Recommended: leave", shown)

    def test_security_scope_omits_superseded_step_and_preserves_failures_during_reassessment(self):
        from tugboat import acceptance, analysis, checkrun

        self.approve()
        self.commit_change("let authorised = true\n")
        self.reports()
        original = self.inputs()["checks"][0]
        checkrun.record(self.ios, self.address, [checkrun.Outcome("test", "failed", None, 1, None)])
        analysis.record(self.ios, self.address, analysis.Verdict("passed", None, []))
        state, _ = checkrun.held_task(self.ios, self.address, None)
        source = {"kind": "task-list", "name": "body"}
        acceptance.take_criteria(self.ios, state.task, source, "- [ ] The fee shows.")
        given = fee_review(state)
        acceptance.record(self.ios, self.address, acceptance.judge(self.ios, given, acceptance.read_pending(self.ios), context=(self.address, state)))
        checks = self.inputs()["security"]["checks"]
        self.assertEqual(checks.pop(original), {"build": "passed"})
        self.assertEqual(list(checks.values()), [{"test": "failed"}])
        acceptance.take_criteria(self.ios, state.task, source, "- [ ] The fee shows.")
        self.assertIn("new acceptance report is pending", self.command()[2])
        self.assertIn("Recommended: fix one finding", self.cli("show")[1])

    def test_partial_checks_and_later_rerun_require_new_reviews(self):
        from tugboat import checksprofile, checkrun
        from test_doctor import IOS_PROFILE

        checksprofile.write(self.ios, dict(IOS_PROFILE, commands=dict(IOS_PROFILE["commands"], lint=["./lint"])))
        self.approve()
        self.reports()
        self.assertIn("Missing configured checks (lint)", self.command()[2])
        checkrun.record(self.ios, self.address, [checkrun.Outcome("lint", "passed", None, 1, None)])
        self.assertIn("out of order", self.command()[2])

    def test_verified_criterion_in_checkpoint_and_reopened_history(self):
        from test_acceptanceverify import TEST, assessment
        from test_taskstart import KEY

        snapshot = self.verification_inputs()
        body = receipt(snapshot)
        body["runs"]["acceptance-verifier"]["result"] = assessment(snapshot)
        code, out, err = self.submit(signed(self.key, body))
        self.assertEqual(code, 0, err)
        self.assertIn("Acceptance verification: passed", out)
        shown = self.cli("show")[1]
        self.assertIn("Recommended: leave the code unchanged", shown)
        self.assertNotIn("lacks independent evidence", shown)
        self.assertEqual(self.tug(self.ios, "task", "report", KEY, "--run", snapshot["acceptance"])[0], 0)
        folder = taskreport.directory(self.address, snapshot["task"], snapshot["repo"])
        page = (folder / "selected.html").read_text()
        for text in ("Acceptance verification: passed", TEST, "The fee appears on a separate row.", "acceptance-verifier-invocation"):
            self.assertIn(text, page)
        (folder / (snapshot["verification"]["test_report"] + ".tests.json")).unlink()
        self.assertIn("Missing passing test index", self.cli("show")[1])

    def test_verifier_disagreement_and_changed_tracker_criteria(self):
        from test_acceptanceverify import assessment
        from test_taskstart import KEY

        snapshot = self.verification_inputs()
        body = receipt(snapshot)
        result = assessment(snapshot)
        result["criteria"][0].update(status="not-met", observation="The fee row was absent.")
        body["runs"]["acceptance-verifier"]["result"] = result
        self.assertEqual(self.submit(signed(self.key, body))[0], 0)
        shown = self.cli("show")[1]
        self.assertIn("Acceptance verification: failed", shown)
        self.assertIn("Conflicting assessments", shown)
        self.assertIn("Recommended: fix one finding", shown)
        from test_qapack import PACK

        text = self.tmp / "changed.md"
        text.write_text("- [ ] The fee shows.")
        self.assertEqual(self.tug(self.ios, "acceptance", "compare", "--key", KEY, "--file", str(text))[0], 0)
        self.assertIn("[not-met] The fee shows.", self.tug(self.ios, "qa-pack", "prepare")[1])
        text.write_text(json.dumps(PACK))
        code, _, err = self.tug(self.ios, "qa-pack", "record", "--file", str(text))
        self.assertEqual(code, 0, err)
        pages = self.ios / ".tugboat/reports"
        markdown = next(pages.glob("qa-pack-*.md")).read_text()
        self.assertIn("| The fee shows. | not met |", markdown)
        failed = markdown.split("Failed, blocked or unverified paths")[1].split("## Risk areas")[0]
        self.assertIn("The fee shows.", failed)
        html = next(pages.glob("qa-pack-*.html")).read_text()
        self.assertIn("<td>not met</td>", html)
        self.assertIn("Independent verification failed", html)
        self.assertIn(snapshot["acceptance"], html)
        self.assertEqual(self.tug(self.ios, "visual", "start", "--note", "Approved")[0], 0)
        visual = next((self.ios / ".tugboat/visual").glob("*/index.html")).read_text()
        self.assertIn("The fee shows. · not-met", visual)
        text.write_text("- [ ] The fee and tax are separate.")
        self.assertEqual(self.tug(self.ios, "acceptance", "compare", "--key", KEY, "--file", str(text))[0], 0)
        shown = self.cli("show")[1]
        self.assertIn("Acceptance report: stale", shown)
        self.assertNotIn("delegation verified by", shown)

    def test_build_alone_cannot_satisfy_signed_claim(self):
        from test_acceptanceverify import assessment

        snapshot = self.verification_inputs(named=False)
        body = receipt(snapshot)
        result = assessment(snapshot)
        result["criteria"][0]["tests"] = [{"report": snapshot["checks"][0], "test": "build"}]
        body["runs"]["acceptance-verifier"]["result"] = result
        self.assertEqual(self.submit(signed(self.key, body))[0], 0)
        shown = self.cli("show")[1]
        self.assertIn("Criterion 1: The fee shows.", shown)
        self.assertIn("Missing passing test evidence", shown)
        self.assertIn("Recommended: inspect", shown)

    def test_real_signature_checkpoint_history_and_replay(self):
        self.approve()
        self.commit_change("let authorised = true\n")
        self.reports()
        snapshot = self.inputs()
        self.assertEqual(set(snapshot["roles"]), set(formats.REVIEW_ROLES))
        data = signed(self.key, receipt(snapshot))
        code, out, err = self.submit(data)
        self.assertEqual(code, 0, err)
        self.assertEqual(out.count("delegation verified by claude-code"), 3)
        self.assertIn("already recorded", self.submit(data)[2])
        shown = self.cli("show")[1]
        self.assertIn("security-reviewer: delegation verified", shown)
        self.assertIn("Security review: blocked", shown)
        self.assertIn("Recommended: inspect", shown)
        folder = taskreport.directory(self.address, snapshot["task"], snapshot["repo"])
        self.assertIn("security-reviewer-invocation", (folder / "report.html").read_text())
        self.commit_change("let authorised = false\n")
        self.reports()
        self.assertIn("delegation unverified", self.cli("show")[1])
        self.assertIn("does not match", self.submit(data)[2])
        self.assertIn("Duplicate invocation", self.submit(signed(self.key, receipt(self.inputs())))[2])
        fresh = receipt(self.inputs(), "fresh-")
        stale = copy.deepcopy(fresh)
        stale["runs"]["reviewer"]["context"] = "reviewer-context"
        self.assertIn("Duplicate context", self.submit(signed(self.key, stale))[2])
        self.assertEqual(self.submit(signed(self.key, fresh))[0], 0)
        self.push("permissions/security-review.json", json.dumps({"schema": "tug.security-review/1", "always": True, "paths": []}))
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        self.assertNotIn("delegation verified by", self.cli("show")[1])

    def test_reject_wrong_signer_altered_or_unsigned_record_and_missing_definition(self):
        self.approve()
        self.reports()
        snapshot = self.inputs()
        body = receipt(snapshot)
        self.assertEqual(self.submit(body)[0], 1)
        self.assertIn("Invalid review host signature", self.submit(signed(make_key(self.tmp), body))[2])
        proof = signed(self.key, body)
        body["runs"]["reviewer"]["actor"] = "changed"
        self.assertIn("Invalid review host signature", self.submit(proof)[2])
        body["runs"]["reviewer"]["actor"] = body["implementer"]["actor"]
        self.assertIn("Self-review", self.submit(signed(self.key, body))[2])
        (self.ios / ".claude/agents/acceptance-verifier.md").unlink()
        self.assertIn("Missing or changed acceptance-verifier", self.command()[2])

    def test_security_failure_survives_choice_and_repair_in_history(self):
        from test_securityreview import FINDING, result
        from test_taskstart import KEY

        from tugboat import taskusage
        from test_acceptanceverify import assessment
        from test_taskreport import CHARGE

        self.commit_change("let authorised = true\n")
        snapshot = self.verification_inputs()
        body = receipt(snapshot)
        body["runs"]["acceptance-verifier"]["result"] = assessment(snapshot)
        review = result(snapshot["checks"][0])
        review.update(status="failed", findings=[FINDING], limitations=["Only simulator tests ran."])
        body["runs"]["security-reviewer"]["result"] = review
        proof = signed(self.key, body)
        altered = copy.deepcopy(proof)
        altered["receipt"]["runs"]["security-reviewer"]["result"]["findings"] = []
        self.assertIn("Invalid review host signature", self.submit(altered)[2])
        code, out, err = self.submit(proof)
        self.assertEqual(code, 0, err)
        self.assertIn("Security review: failed", out)
        fee = dict(CHARGE, id=body["runs"]["security-reviewer"]["invocation"], actor="security-reviewer")
        usage = self.tmp / "usage.json"
        usage.write_text(json.dumps({"schema": taskusage.SCHEMA, "entries": [fee]}))
        code, _, err = self.tug(self.ios, "task", "usage", KEY, "--repo", snapshot["repo"],
                                "--run", snapshot["acceptance"], "--file", str(usage))
        self.assertEqual(code, 0, err)
        self.assertIn("Recommended: fix one finding", self.cli("show")[1])
        self.assertEqual(self.cli("choose", "leave-unchanged", "--said", "Leave it as it is for now.")[0], 0)
        shown = self.cli("show")[1]
        for text in ("Security review: failed", "Finding 1, high: Missing access check", FINDING["evidence"],
                     "Only simulator tests ran.", "Shop/Fee.swift:1", "Security rule permissions"):
            self.assertIn(text, shown)
        self.assertEqual(self.cli("choose", "fix-findings", "--finding", "1", "--said", "Fix that finding.")[0], 0)
        self.commit_change("let authorised = false\n")
        repaired = self.record_candidate({"kind": "task-list", "name": "body"})
        shown = self.cli("show")[1]
        self.assertNotIn("Missing access check", shown)
        self.assertNotIn("Recommended: leave", shown)
        self.assertIn("does not match", self.submit(proof)[2])
        fresh = receipt(repaired, "repaired-")
        fresh["runs"]["security-reviewer"]["result"] = result(repaired["checks"][0])
        fresh["runs"]["acceptance-verifier"]["result"] = assessment(repaired)
        code, _, err = self.submit(signed(self.key, fresh))
        self.assertEqual(code, 0, err)
        self.assertIn("Recommended: leave the code unchanged", self.cli("show")[1])
        self.assertEqual(self.tug(self.ios, "task", "report", KEY, "--run", snapshot["acceptance"])[0], 0)
        folder = taskreport.directory(self.address, snapshot["task"], snapshot["repo"])
        page = (folder / "selected.html").read_text()
        for text in ("Security review: failed", "security-reviewer-invocation", FINDING["detail"], FINDING["evidence"],
                     "Only simulator tests ran.", snapshot["checks"][0], "Shop/Fee.swift:1"):
            self.assertIn(text, page)
        self.assertEqual(self.tug(self.ios, "task", "report", KEY)[0], 0)
        history = (folder / "report.html").read_text()
        for text in ("Security review: failed", "Security review: passed", "repaired-security-reviewer-invocation",
                     "Rechecked original receipt for " + snapshot["acceptance"]):
            self.assertIn(text, history)
        self.assertEqual(history.count("0.021 GBP"), 1)

    def test_clean_security_result_is_separate_from_acceptance_and_rechecked(self):
        from test_securityreview import result
        from test_taskstart import KEY

        self.approve()
        self.commit_change("let authorised = true\n")
        self.reports()
        snapshot = self.inputs()
        body = receipt(snapshot)
        body["runs"]["security-reviewer"]["result"] = result("unrelated")
        self.assertIn("current check report", self.submit(signed(self.key, body))[2])
        body["runs"]["security-reviewer"]["result"] = result(snapshot["checks"][0])
        proof = signed(self.key, body)
        self.assertEqual(self.submit(proof)[0], 0)
        shown = self.cli("show")[1]
        self.assertIn("Security review: passed", shown)
        self.assertIn("Recommended: inspect", shown)
        folder = taskreport.directory(self.address, snapshot["task"], snapshot["repo"])
        proof["receipt"]["runs"]["security-reviewer"]["result"]["rules"] = []
        (folder / (snapshot["acceptance"] + ".delegation.json")).write_text(json.dumps(proof))
        self.assertIn("Security review: blocked", self.cli("show")[1])
        self.assertEqual(self.tug(self.ios, "task", "report", KEY)[0], 0)
        page = (folder / "report.html").read_text()
        self.assertIn("Security receipt unavailable or invalid", page)
        self.assertNotIn("Security review: passed", page)

    def test_simulated_host_receipts_require_isolation_and_matching_host_on_every_surface(self):
        from tugboat import aitools, observed

        self.git(self.work, "pull", "--quiet", "--ff-only", "origin", "main")
        keys = {host: make_key(self.tmp, host) for host in observed.SURFACES}
        hosts = {host: key.with_suffix(".pub").read_text().strip() for host, key in keys.items()}
        self.push(aitools.FILE, json.dumps({
            "schema": "tug.ai-tools/1", "agent_tools": [aitools.agent_entry(host) for host in keys],
            "models": [], "mcp_servers": [],
        }))
        self.push(delegation.FILE, json.dumps({"schema": "tug.review-hosts/1", "hosts": hosts}))
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        self.commit_change("let authorised = true\n")
        path = self.tmp / "host-receipt.json"
        for host, key in keys.items():
            with self.subTest(host=host):
                self.reports()
                args = ("analysis", "delegation", "--surface", host)
                code, out, err = self.tug(self.ios, *args)
                self.assertEqual(code, 0, err)
                body = receipt(json.loads(out), host + "-")
                self.assertCountEqual(body["runs"], formats.REVIEW_ROLES)
                body["runs"]["security-reviewer"]["isolated"] = False
                path.write_text(json.dumps(signed(key, body)))
                self.assertIn("separate read-only context", self.tug(self.ios, *args, "--file", str(path))[2])
                self.assertNotIn("Recommended: leave", self.cli("show")[1])
                body["runs"]["security-reviewer"]["isolated"] = True
                path.write_text(json.dumps(signed(key, body)))
                other = next(item for item in keys if item != host)
                self.assertIn("another host", self.tug(self.ios, *args[:-1], other, "--file", str(path))[2])
                code, out, err = self.tug(self.ios, *args, "--file", str(path))
                self.assertEqual(code, 0, err)
                self.assertEqual(out.count(f"delegation verified by {host},"), 3)
                self.assertIn("Security review: blocked", out)
                self.assertNotIn("Recommended: leave", self.cli("show")[1])

    def test_team_member_cannot_sign_as_host(self):
        self.approve()
        public = self.key.with_suffix(".pub").read_text().split()
        self.push("signers", f'pat namespaces="git" {public[0]} {public[1]}\n')
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        self.reports()
        self.assertIn("dedicated host key", self.command()[2])

    def test_stored_receipt_is_rechecked(self):
        self.approve()
        self.reports()
        snapshot = self.inputs()
        proof = signed(self.key, receipt(snapshot))
        self.assertEqual(self.submit(proof)[0], 0)
        self.assertIn("reviewer: delegation verified", self.cli("show")[1])
        folder = taskreport.directory(self.address, snapshot["task"], snapshot["repo"])
        proof["receipt"]["runs"]["reviewer"]["invocation"] = "tampered"
        (folder / (snapshot["acceptance"] + ".delegation.json")).write_text(json.dumps(proof))
        out = self.cli("show")[1]
        self.assertIn("Delegation unverified", out)
        self.assertNotIn("delegation verified by", out)

    def test_local_key_cannot_grant_approval(self):
        self.reports()
        local = self.ios / ".tugboat/team" / delegation.FILE
        local.write_text(json.dumps({"schema": "tug.review-hosts/1", "hosts": {}}))
        self.assertIn("approved team revision", self.command()[2])
