import json
import os
import time
import unittest
from datetime import datetime, timedelta, timezone

from test_estate import APPS
from test_init import to_contract_2
from test_rules import rule
from test_signing import make_key
from test_taskstart import KEY, StartCase

from tugboat import analysis, brief, checkrun, estate, recordstore, reportpage

FINDING = {"severity": "high", "title": "Force unwrap of the fee", "detail": "The fee can be nil when the cart is empty.", "path": "Shop/Fee.swift", "line": 2, "rule": None}


def confirmed(case, key, response):
    from test_delegation import signed

    from tugboat import reviewcontract

    pending = analysis.read_pending(case.ios)
    evidence = reviewcontract.capture(pending["request"], response)
    body = reviewcontract.statement(case.address.url, pending["repo"], pending.get("review_surface", "claude-code"),
                                    evidence, {"actor": "reviewer", "context": "test-context", "invocation": pending["preparation_id"]})
    return {"response": response, "proof": signed(key, body)}


class AnalysisCase(StartCase):
    """A started task with one commit on top of where it started."""

    mock_host_key = True

    def setUp(self):
        super().setUp()
        from unittest.mock import patch

        from tugboat import signing

        self.review_key = make_key(self.tmp, "fixture-reviewer")
        if self.mock_host_key:
            public = signing.parse_public_key(self.review_key.with_suffix(".pub").read_text())
            self.enterContext(patch("tugboat.delegation._host_key", return_value=public))
        self.start_cli(KEY)
        time.sleep(0.01)
        (self.ios / "Shop/Fee.swift").write_text("let fees: [String: Int] = [:]\nlet fee = fees[\"cart\"]!\n", encoding="utf-8")
        self.git(self.ios, "add", "-A")
        self.git(self.ios, "commit", "--quiet", "-m", "Add the fee")
        self.checks_ran()

    def checks_ran(self):
        """The loop's order: the checks have a result for the commit before the analysis."""
        time.sleep(0.01)
        checkrun.record(self.ios, self.address, [checkrun.Outcome("build", "passed", None, 3, None)])
        time.sleep(0.01)

    def analysis_cli(self, *argv, review=None, sign=True):
        if review is not None:
            if sign and analysis.read_pending(self.ios):
                review = confirmed(self, self.review_key, review)
            given = self.tmp / "review.json"
            given.write_text(json.dumps(review), encoding="utf-8")
            argv = (*argv, "--file", os.fspath(given))
        return self.tug(self.ios, "analysis", *argv)

    def review(self, complete=True, files=("Shop/Fee.swift",), findings=(), reason=None, source="file"):
        pending = analysis.read_pending(self.ios)
        request = pending["request"]
        return {"schema": "tug.review-response/1", "run": request["run"], "candidate": request["candidate"],
                "request_digest": pending["request_digest"], "complete": complete, "feature_flags": [],
                "coverage": [{"path": path, "status": "inspected" if path in files else "omitted",
                              "source": source if path in files else "none", "reason": f"Read {source}" if path in files else "No time"}
                             for path in request["paths"]],
                "findings": [dict(f, id=f"F{i}", kind="defect", mode=None, confidence="certain", evidence="Forced unwrap",
                                  impact="Crash", revision=request["candidate"], limitations=None, next_check="Test empty cart")
                             for i, f in enumerate(findings)], "reason": reason if complete else reason or "Interrupted"}

    def result(self):
        text = brief.build(self.ios, self.address)
        return next(line for line in text.splitlines() if line.startswith("- analysis:"))


class PrepareTests(AnalysisCase):
    def test_prepare_names_the_candidate_the_files_and_the_diff_inside_the_repo(self):
        code, out, err = self.analysis_cli("prepare")
        self.assertEqual((code, err), (0, ""), out)
        head = self.git(self.ios, "rev-parse", "HEAD")
        self.assertIn(f"Candidate: commit {head[:12]}, compared with ", out)
        self.assertIn("Changed files (1):\n  Shop/Fee.swift\n", out)
        self.assertIn(f"The diff: .tugboat/analysis/{head[:12]}.diff", out)
        diff = (self.ios / f".tugboat/analysis/{head[:12]}.diff").read_text(encoding="utf-8")
        self.assertIn('+let fee = fees["cart"]!', diff)
        self.assertEqual(self.git(self.ios, "status", "--porcelain"), "")  # Git sees nothing of it

    def test_missing_dependency_blocks_reuse_and_records_the_gap(self):
        self.assertEqual(self.analysis_cli("prepare")[0], 0)
        self.assertEqual(self.analysis_cli("record", review=self.review())[0], 0)
        self.assertIn("analysis: passed", self.result())
        code, out, err = self.analysis_cli("prepare", "--dependency", "Provider/Retry.swift")
        self.assertEqual((code, err), (1, ""), out)
        self.assertIn("Provider/Retry.swift", out)
        self.assertIn("Check that the file is readable", out)
        self.assertIn("analysis: blocked", self.result())
        self.assertIsNone(analysis.read_pending(self.ios))

    def test_dependency_must_remain_readable_through_recording(self):
        path = "Shop/App.swift"
        code, out, err = self.analysis_cli("prepare", "--dependency", path)
        self.assertEqual((code, err), (0, ""), out)
        self.assertEqual(analysis.read_pending(self.ios)["request"]["dependencies"], [path])
        (self.ios / path).unlink()
        self.analysis_cli("record", review=self.review(findings=[FINDING]))
        report = next(r for r in self.mine() if r.get("report") == "analysis")
        self.assertEqual(report["status"], "untested")
        self.assertIn(path, report["reason"])
        self.assertEqual(report["findings"][0]["title"], FINDING["title"])

    def test_codex_cannot_use_the_claude_reviewer(self):
        self.assertTrue((self.ios / analysis.REVIEWER).is_file())
        code, out, _ = self.analysis_cli("prepare", "--surface", "codex")
        self.assertEqual(code, 1, out)
        self.assertIn("- analysis: blocked", self.result())

    def test_changed_reviewer_blocks_the_report(self):
        code, out, err = self.analysis_cli("prepare", "--surface", "claude-code")
        self.assertEqual(code, 0, (out, err))
        (self.ios / analysis.REVIEWER).unlink()
        self.analysis_cli("record", review=self.review())
        self.assertIn("- analysis: blocked", self.result())

    def test_uncommitted_changes_or_no_reviewer_give_no_analysis(self):
        (self.ios / "Shop/Fee.swift").write_text("// changed\n", encoding="utf-8")
        code, _, err = self.analysis_cli("prepare")
        self.assertIn("tracked files have changes that are not committed", err)
        self.git(self.ios, "checkout", "--quiet", "--", "Shop/Fee.swift")
        (self.ios / analysis.REVIEWER).unlink()
        code, out, _ = self.analysis_cli("prepare")
        self.assertEqual(code, 1)
        self.assertIn("Blocked: no reviewer agent in this repo.", out)
        self.assertIn("- analysis: blocked", self.result())  # a missing reviewer is never a clean result


class RecordTests(AnalysisCase):
    def setUp(self):
        super().setUp()
        self.analysis_cli("prepare")

    def test_a_finding_is_recorded_as_failed_and_shown_in_the_brief(self):
        code, out, err = self.analysis_cli("record", review=self.review(findings=[FINDING]))
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn(": failed, 1 finding.", out)
        self.assertEqual(self.result(), "- analysis: failed. 1 finding")
        report = next(item.record for item in recordstore.read_all(self.address).records if item.record.get("report") == "analysis")
        self.assertEqual([finding["title"] for finding in report["findings"]], ["Force unwrap of the fee"])
        self.assertIn("Next action: Show the findings to the developer, and let them choose what happens next.", brief.build(self.ios, self.address))
        self.assertFalse((self.ios / ".tugboat/analysis/pending.json").exists())

    def test_only_a_complete_review_of_every_file_in_time_is_passed(self):
        for name, review, expected in (
            ("incomplete", self.review(complete=False, reason="no diff was given"), "the reviewer called its review incomplete: no diff was given"),
            ("a file not covered", self.review(files=()), "the review did not cover every changed file: Shop/Fee.swift"),
        ):
            with self.subTest(name=name):
                verdict = analysis.judge(self.ios, review, analysis.read_pending(self.ios))
                self.assertEqual((verdict.status, verdict.reason), ("untested", expected))
        late = analysis.judge(self.ios, self.review(), analysis.read_pending(self.ios), now=datetime.now(timezone.utc) + timedelta(minutes=21))
        self.assertEqual((late.status, late.reason), ("untested", "the review took longer than 20 minutes"))  # a forced timeout
        self.assertEqual(analysis.judge(self.ios, self.review(), None).status, "untested")  # not set up
        self.assertEqual(analysis.judge(self.ios, confirmed(self, self.review_key, self.review()), analysis.read_pending(self.ios)), analysis.Verdict("passed", None, []))

    def test_a_file_or_a_commit_that_changed_during_the_review_gives_untested(self):
        (self.ios / "Shop/App.swift").write_text("// the reviewer must not write\n", encoding="utf-8")
        verdict = analysis.judge(self.ios, self.review(), analysis.read_pending(self.ios))
        self.assertEqual((verdict.status, verdict.reason), ("untested", "files in the repo changed while the review ran"))
        self.git(self.ios, "commit", "--quiet", "-am", "Another change")
        verdict = analysis.judge(self.ios, self.review(), analysis.read_pending(self.ios))
        self.assertEqual(verdict.reason, "the candidate changed while it was reviewed: a new commit was made")

    def test_changed_contract_prevents_reuse_and_retains_interrupted_findings(self):
        from unittest.mock import patch
        from tugboat import promptcontracts

        pending = analysis.read_pending(self.ios)
        response = self.review(findings=[FINDING])
        changed = promptcontracts.manifest()
        changed["prompts"]["reviewer"]["contract"]["version"] += 1
        with patch.object(promptcontracts, "manifest", return_value=changed):
            verdict = analysis.judge(self.ios, response, pending)
            self.assertEqual(verdict.status, "untested")
            self.assertEqual(verdict.findings, response["findings"])
            self.assertIn("review prompts changed", verdict.reason)
        self.assertEqual(self.analysis_cli("record", review=self.review())[0], 0)
        self.assertIn("is current", self.analysis_cli("prepare")[1])
        with patch.object(promptcontracts, "manifest", return_value=changed):
            self.assertIn("Changed files", self.analysis_cli("prepare")[1])

    def test_an_unchanged_candidate_reuses_its_report_and_a_changed_one_is_analysed_again(self):
        self.analysis_cli("record", review=self.review())
        code, out, _ = self.analysis_cli("prepare")
        self.assertEqual(code, 0)
        self.assertIn("The analysis of this candidate is current: passed. no findings in the reviewed change. It is not run again.", out)
        self.git(self.ios, "commit", "--quiet", "--amend", "-m", "Add the fee, reworded")  # the same files
        self.assertIn("is current", self.analysis_cli("prepare")[1])
        (self.ios / "Shop/Fee.swift").write_text("let fee = 1\n", encoding="utf-8")
        self.git(self.ios, "commit", "--quiet", "-am", "Fix the fee")
        code, _, err = self.analysis_cli("prepare")
        self.assertIn("the checks have no result for this commit yet. Run `tug checks run` first", err)  # the order of the loop
        self.assertFalse((self.ios / ".tugboat/analysis/pending.json").exists())
        self.checks_ran()
        out = self.analysis_cli("prepare")[1]
        self.assertIn("Changed files (1):", out)  # analysed again

    def test_the_agent_can_record_that_the_review_could_not_run(self):
        code, out, _ = self.analysis_cli("record", "--blocked", "this agent tool cannot run the reviewer in a context of its own")
        self.assertEqual(code, 0)
        self.assertIn("manual review", out)
        self.assertIn("Keep automated verification blocked", out)
        self.assertEqual(self.result(), "- analysis: blocked. this agent tool cannot run the reviewer in a context of its own")


class FeatureFlagTests(AnalysisCase):
    def adopt_flag_rules(self, mode):
        sensitive = '## Feature flag paths\n\n["Shop/**"]'
        self.git(self.work, "pull", "--quiet", "--ff-only", "origin", "main")
        self.push(*rule("COM-005", "Protect the checkout", mode=mode, body=sensitive))
        self.push(*rule("AND-005", "Protect Android", mode="required", body=sensitive))
        self.push(*rule("IOS-005", "Example only", mode="required", status="example", body=sensitive))
        origin = f"\n\n## Origin\n\nSuggested in the task `{KEY}`."
        self.push(*rule("COM-006", "Suggested in this task", mode="required", body=sensitive + origin))
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)

    def test_an_advisory_warning_keeps_its_rule_id_and_the_review_can_continue(self):
        self.adopt_flag_rules("advisory")
        code, out, err = self.analysis_cli("prepare")
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn('Remote feature flags to verify:\n  COM-005 (advisory): "Shop/Fee.swift"', out)
        for ignored in ("AND-005", "IOS-005", "COM-006"):
            self.assertNotIn(ignored, out)
        code, out, err = self.analysis_cli("record", review=self.review())
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("Warning (COM-005). The review did not verify a remote flag with a named owner", out)
        saved = next(item for item in self.mine() if item.get("report") == "analysis")
        self.assertEqual(saved["status"], "failed")
        (finding,) = saved["findings"]
        self.assertEqual((finding["rule"], finding["path"], finding["severity"]), ("COM-005", "Shop/Fee.swift", "low"))

    def test_blocked_flag_preserves_defect_and_gate_evidence(self):
        self.adopt_flag_rules("required")
        self.assertEqual(self.analysis_cli("prepare")[0], 0)
        response = self.review(findings=[FINDING])
        response["feature_flags"] = [{"paths": ["Shop/Fee.swift"], "name": "fee", "owner": "Payments team",
                                      "remote": False, "gate": "Shop/App.swift"}]
        self.assertEqual(self.analysis_cli("record", review=response)[0], 1)
        report = next(r for r in self.mine() if r.get("report") == "analysis")
        self.assertEqual(report["status"], "blocked")
        self.assertEqual(report["findings"], response["findings"])
        self.assertIn("Payments team", reportpage.report_html(report))

    def test_a_required_rule_needs_remote_evidence_from_the_candidate_commit(self):
        self.adopt_flag_rules("required")
        flag = {"paths": ["Shop/Fee.swift"], "name": "checkout-fee", "owner": "Payments team", "remote": True, "gate": "Shop/App.swift"}
        (self.ios / "Shop/Uncommitted.swift").write_text("let gate = false\n", encoding="utf-8")
        for invalid in ({**flag, "remote": False}, {**flag, "gate": "Shop/Uncommitted.swift"}):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.analysis_cli("prepare")[0], 0)
                code, out, err = self.analysis_cli("record", review={**self.review(), "feature_flags": [invalid]})
                self.assertEqual((code, err), (1, ""), out)
                self.assertIn('Required remote feature flags were not verified. COM-005 needs evidence for "Shop/Fee.swift"', out)
                self.assertIn("- analysis: blocked", self.result())
        self.assertEqual(self.analysis_cli("prepare")[0], 0)
        pending = analysis.read_pending(self.ios)
        incomplete = analysis.judge(self.ios, self.review(complete=False), pending)
        self.assertTrue(incomplete.feature_flag_blocked)
        code, out, err = self.analysis_cli("record", review={**self.review(), "feature_flags": [flag]})
        self.assertEqual((code, err), (0, ""), out)
        self.assertEqual(self.result(), "- analysis: passed. no findings in the reviewed change")


class OwnershipTests(AnalysisCase):
    def test_a_rename_names_both_modules_and_records_the_owners_used_at_prepare(self):
        checkout = {"id": "checkout", "owner": "@pat", "paths": ["Shop/App.swift"]}
        payments = {"id": "payments", "owner": "@sam", "paths": ["Shop/Payments/**", "Shop/Fee.swift"]}
        app = {**APPS[0], "modules": [checkout, payments]}
        map_file = self.ios / estate.COPY_PATH
        map_file.unlink()
        map_file.write_text(json.dumps({"schema": "tug.estate/1", "apps": [app]}), encoding="utf-8")
        files = ("Shop/App.swift", "Shop/Fee.swift", "Shop/Payments/Café View.swift", "release.txt")
        (self.ios / "Shop/Payments").mkdir()
        self.git(self.ios, "mv", files[0], files[2])
        (self.ios / files[3]).write_text("Release notes.\n", encoding="utf-8")
        self.git(self.ios, "add", "-A")
        self.git(self.ios, "commit", "--quiet", "-m", "Move the app and add release notes")
        self.checks_ran()

        code, out, err = self.analysis_cli("prepare")
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("Changed files (4):\n" + "".join(f"  {path}\n" for path in files), out)
        self.assertIn("shop-ios / checkout: @pat", out)
        self.assertEqual(out.count("shop-ios / payments: @sam"), 1)
        self.assertIn("shop-ios (app owner): ios-team", out)

        map_file.unlink()
        code, out, err = self.analysis_cli("record", review=self.review(files=files))
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn(": passed, no findings", out)
        self.assertIn("shop-ios / payments: @sam", out)
        report = next(record for record in self.mine() if record.get("report") == "analysis")
        self.assertEqual(report["schema"], "tug.report/18")
        self.assertEqual(report["ownership"], {"reason": None, "owners": [
            {"app": "shop-ios", "module": None, "owner": "ios-team"},
            {"app": "shop-ios", "module": "checkout", "owner": "@pat"},
            {"app": "shop-ios", "module": "payments", "owner": "@sam"},
        ]})
        html = reportpage.report_html(report)
        self.assertIn("<td>shop-ios</td><td>checkout</td><td>@pat</td>", html)
        self.assertIn("<td>shop-ios</td><td>payments</td><td>@sam</td>", html)

    def test_unavailable_ownership_has_a_reason_and_does_not_fail_the_review(self):
        to_contract_2(self)
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        map_file = self.ios / estate.COPY_PATH
        code, out, err = self.analysis_cli("prepare")
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("acme/shop-ios is absent from the estate map", out)
        map_file.unlink()
        self.assertIn("The team repo has no estate map", self.analysis_cli("prepare")[1])
        map_file.write_text("{broken", encoding="utf-8")
        self.assertIn("the estate map estate/estate.json was not loaded", self.analysis_cli("prepare")[1])
        code, out, err = self.analysis_cli("record", review=self.review())
        self.assertEqual((code, err), (0, ""), out)
        report = next(record for record in self.mine() if record.get("report") == "analysis")
        self.assertEqual((report["schema"], report["tool"], report["status"]), ("tug.report/19", "tugboat", "passed"))
        self.assertEqual(report["ownership"]["owners"], [])
        self.assertIn("invalid JSON", report["ownership"]["reason"])


class ReviewEvidenceTests(AnalysisCase):
    def test_partial_findings_survive_reload_and_edits_are_detected(self):
        from copy import deepcopy

        from tugboat import checkpoint, records
        from tugboat.errors import DataError

        (self.ios / "Shop/Other.swift").write_text("let other = 1\n")
        self.git(self.ios, "add", "-A")
        self.git(self.ios, "commit", "--quiet", "-m", "Add another file")
        self.checks_ran()
        self.assertEqual(self.analysis_cli("prepare")[0], 0)
        response = self.review(findings=[FINDING, FINDING | {"title": "Second problem", "severity": "medium"}])
        response["findings"][0]["confidence"] = "likely"
        response["findings"][1].update(severity="low", limitations="No device available")
        response["questions"] = [{"path": "Shop/Other.swift", "question": "Does a retry reuse the key?",
                                  "next_check": "Inspect retry storage."}]
        self.analysis_cli("record", review=response)
        report = next(r for r in self.mine() if r.get("report") == "analysis")
        self.assertEqual(report["status"], "untested")
        self.assertEqual(report["review"]["response"], response)
        view = checkpoint.build(self.ios, self.address, *checkrun.held_task(self.ios, self.address, None))
        self.assertEqual(list(view.findings), response["findings"])
        for text in ("\n".join(checkpoint.render(view)), reportpage.report_html(report)):
            for value in ("F0", "F1", "Does a retry reuse the key?", "Inspect retry storage.",
                          "likely", "certain", "Forced unwrap", "No device available", "Test empty cart", "Shop/Other.swift", "omitted"):
                self.assertIn(value, text)
        for remove in (False, True):
            edited = deepcopy(report)
            if remove:
                edited["findings"].pop()
            else:
                edited["findings"][0]["severity"] = "low"
            with self.assertRaises(DataError):
                records.validate_record(edited)
        self.assertNotEqual(self.analysis_cli("record", review=response)[0], 0)

    def test_unsigned_or_edited_relay_cannot_pass_or_be_reused(self):
        self.assertEqual(self.analysis_cli("prepare")[0], 0)
        original = self.review(findings=[FINDING, FINDING | {"title": "Second defect"}])
        envelope = confirmed(self, self.review_key, original)
        reduced = [original["findings"][0] | {"severity": "low"}, original["findings"][1]]
        for edits in ([], reduced):
            altered = envelope | {"response": original | {"findings": edits}}
            code, _, err = self.analysis_cli("record", review=altered, sign=False)
            self.assertNotEqual(code, 0)
            self.assertIn("confirmation does not match", err)
        from tugboat import taskreport

        stripped = original | {"findings": []}
        forged = envelope["proof"] | {"receipt": envelope["proof"]["receipt"] | {"response": taskreport.identity(stripped)}}
        code, _, err = self.analysis_cli("record", review={"response": stripped, "proof": forged}, sign=False)
        self.assertNotEqual(code, 0)
        self.assertIn("Invalid review host signature", err)
        self.assertEqual(self.analysis_cli("record", review=stripped, sign=False)[0], 0)
        self.assertIn("untested", self.result())
        self.assertIn("Changed files", self.analysis_cli("prepare")[1])
        self.assertEqual(self.analysis_cli("record", review=self.review())[0], 0)
        self.assertIn("is current", self.analysis_cli("prepare")[1])

    def test_interrupted_complete_response_cannot_pass_and_keeps_both_findings(self):
        from tugboat import checkpoint

        self.assertEqual(self.analysis_cli("prepare")[0], 0)
        response = self.review(findings=[FINDING, FINDING | {"title": "Second problem"}], source="diff")
        self.assertEqual(self.analysis_cli("record", review=response, sign=False)[0], 0)
        view = checkpoint.build(self.ios, self.address, *checkrun.held_task(self.ios, self.address, None))
        self.assertEqual(view.reports["analysis"].status, "untested")
        self.assertEqual(list(view.findings), response["findings"])
        self.assertEqual(view.review["response"], response)
        self.assertNotIn("proof", view.review)

    def test_late_result_and_bad_bindings(self):
        from tugboat.errors import DataError

        self.assertEqual(self.analysis_cli("prepare")[0], 0)
        pending = analysis.read_pending(self.ios)
        response = self.review(findings=[FINDING])
        for bad in ({"candidate": pending["base"]}, {"coverage": []}, {"coverage": response["coverage"] * 2},
                    {"run": "another"}, {"findings": [{}]}, {"request_digest": "wrong"}):
            with self.assertRaises(DataError):
                analysis.judge(self.ios, response | bad, pending)
        started = datetime.fromisoformat(pending["started_at"])
        late = analysis.judge(self.ios, response, pending, now=started + timedelta(minutes=21))
        analysis.record(self.ios, self.address, late, pending=pending)
        report = next(r for r in self.mine() if r.get("report") == "analysis")
        self.assertEqual(report["status"], "untested")
        self.assertEqual(report["findings"], response["findings"])

    def test_cutoff_and_binary_require_more_than_diff(self):
        from tugboat.errors import DataError

        (self.ios / "large.txt").write_text("a" * (analysis.MAX_DIFF_BYTES + 1))
        (self.ios / "data.bin").write_bytes(b"\0binary")
        self.git(self.ios, "add", "-A")
        self.git(self.ios, "commit", "--quiet", "-m", "Large change")
        self.checks_ran()
        self.assertEqual(self.analysis_cli("prepare")[0], 0)
        pending = analysis.read_pending(self.ios)
        self.assertTrue(pending["request"]["truncated"])
        self.assertEqual(pending["request"]["binary"], ["data.bin"])
        response = self.review(files=pending["files"])
        response["coverage"][0]["source"] = "diff"
        with self.assertRaises(DataError):
            analysis.judge(self.ios, response, pending)


if __name__ == "__main__":
    unittest.main()
