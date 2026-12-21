import json
import unittest

from tugboat import brief, pullrequest, records, recordstore

from test_taskstart import KEY, StartCase

HEAD = "a" * 40
PR = {
    "number": 12,
    "url": "https://github.com/acme/shop-ios/pull/12",
    "title": "Show the delivery fee",
    "state": "open",
    "merged": False,
    "draft": False,
    "head_sha": HEAD,
    "head_branch": "feat/fee",
    "base_branch": "main",
    "checks": [dict(check, head_sha=HEAD, attempt=1) for check in (
        {"name": "build", "status": "completed", "conclusion": "success", "url": "https://github.com/acme/shop-ios/actions/runs/1"},
        {"name": "unit tests", "status": "completed", "conclusion": "failure"},
        {"name": "ci/lint", "state": "error"},
        {"name": "ui tests", "status": "in_progress"},
        {"name": "danger", "status": "completed", "conclusion": "skipped"},
    )],
}


class MappingTests(unittest.TestCase):
    def test_github_words_become_the_four_results_and_are_kept(self):
        for check, expected in (
            ({"status": "completed", "conclusion": "success"}, ("passed", "success")),
            ({"status": "completed", "conclusion": "failure"}, ("failed", "failure")),
            ({"status": "completed", "conclusion": "timed_out"}, ("failed", "timed_out")),
            ({"status": "completed", "conclusion": "cancelled"}, ("blocked", "cancelled")),
            ({"status": "completed", "conclusion": "action_required"}, ("blocked", "action_required")),
            ({"status": "completed", "conclusion": "neutral"}, ("untested", "neutral")),
            ({"status": "queued"}, ("untested", "queued")),
            ({"state": "success"}, ("passed", "success")),
            ({"state": "pending"}, ("untested", "pending")),
            ({"state": "error"}, ("blocked", "error")),
            ({"status": "completed"}, ("untested", "unknown")),
            ({"conclusion": "something new"}, ("untested", "something new")),
        ):
            with self.subTest(check=check):
                self.assertEqual(pullrequest.status_of(check), expected)


class RecordTests(StartCase):
    def setUp(self):
        super().setUp()
        self.start_cli(KEY)

    def record(self, given=PR):
        path = self.tmp / "pr.json"
        path.write_text(json.dumps(given), encoding="utf-8")
        return self.tug(self.ios, "pr", "record", "--file", str(path))

    def stored(self):
        return [item.record for item in recordstore.read_all(self.address).records if item.record.get("report") == records.PULL_REQUEST]

    def test_a_linked_pull_request_and_its_checks_appear_in_the_brief_bound_to_its_head(self):
        status_before = self.git(self.ios, "status", "--porcelain")
        code, out, err = self.record()
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn(f"Recorded pull request #12 (open) for {KEY}, at its head {HEAD[:12]}: checks failed. Tugboat opened, changed, and pushed nothing.", out)
        (report,) = self.stored()
        self.assertEqual((report["schema"], report["commit"], report["branch"]), ("tug.report/22", HEAD, "feat/fee"))
        self.assertEqual([(item["name"], item["status"], item["conclusion"]) for item in report["ci_checks"]], [
            ("build", "passed", "success"), ("unit tests", "failed", "failure"), ("ci/lint", "blocked", "error"), ("ui tests", "untested", "in_progress"), ("danger", "untested", "skipped"),
        ])  # fmt: skip
        text = brief.build(self.ios, self.address)
        self.assertIn(f"Pull request: #12 Show the delivery fee (open), https://github.com/acme/shop-ios/pull/12. Its head is {HEAD[:12]} on feat/fee. This checkout is at another commit, so these results are not for the code here.", text)
        self.assertRegex(text, rf"Its checks for {HEAD[:12]}, read .+? UTC: 1 failed: unit tests \(failure\); 1 blocked: ci/lint \(error\); 2 untested: ui tests \(in_progress\), danger \(skipped\); 1 passed\.")
        code, out, _ = self.tug(self.ios, "pr", "show")
        self.assertIn("Pull request: #12", out)
        # Nothing in the app repo changed, and nothing was pushed or published.
        self.assertEqual(self.git(self.ios, "status", "--porcelain"), status_before)
        self.assertEqual(self.git(self.remote, "branch", "--list", "records"), "")

    def test_force_push_and_rerun_keep_only_current_attempts(self):
        green = PR["checks"][0]
        self.assertEqual(self.record({**PR, "checks": [green]})[0], 0)
        new_head = "b" * 40
        pushed = {**PR, "head_sha": new_head}
        code, _, err = self.record({**pushed, "checks": [green]})
        self.assertEqual(code, 1)
        self.assertIn("check head_sha differs", err)
        pending = {**green, "head_sha": new_head, "attempt": 2, "status": "queued"}
        status = {"head_sha": new_head, "name": "build", "attempt": 10, "state": "pending"}
        checks = [pending, {**green, "head_sha": new_head}, status, {**status, "attempt": 8, "state": "success"}]
        code, out, err = self.record({**pushed, "checks": checks})
        self.assertEqual((code, err), (0, ""))
        self.assertIn("checks untested", out)
        shown = self.tug(self.ios, "pr", "show")[1]
        self.assertIn("run build attempt 2: queued", shown)
        self.assertIn("status build attempt 10: pending", shown)
        self.assertNotIn("passed", shown)
        self.assertNotIn(HEAD[:12], shown)
        earlier = min(r["at"] for r in self.stored())
        self.assertEqual(self.record({**PR, "observed_at": earlier})[0], 1)

    def test_later_read_cannot_restore_superseded_run_or_status(self):
        green = PR["checks"][0]
        status = {"name": "build", "state": "success", "head_sha": HEAD, "attempt": 8}
        queued = {**green, "attempt": 2, "status": "queued", "conclusion": None}
        self.assertEqual(self.record({**PR, "checks": [green]})[0], 0)
        self.assertEqual(self.record({**PR, "checks": [queued, {**status, "attempt": 9, "state": "pending"}]})[0], 0)
        for stale in (green, status):
            code, _, err = self.record({**PR, "checks": [stale]})
            self.assertEqual(code, 1)
            self.assertIn("Stale check attempt", err)
        self.assertIn("attempt 2: queued", self.tug(self.ios, "pr", "show")[1])
        self.assertEqual(self.record({**PR, "checks": [], "checks_error": "403"})[0], 0)
        self.assertEqual(self.record({**PR, "checks": [green]})[0], 1)
        self.assertEqual(self.record({**PR, "checks": [{**green, "attempt": 2}, {**status, "attempt": 10}]})[0], 0)
        self.assertIn("2 passed", self.tug(self.ios, "pr", "show")[1])

    def test_legacy_record_still_reads_without_attempts(self):
        self.assertEqual(self.record()[0], 0)
        report, = self.stored()
        report["schema"] = "tug.report/2"
        for check in report["ci_checks"]:
            del check["attempt"], check["source"]
        self.assertEqual(records.validate_record(report), report)

    def test_at_the_head_the_brief_says_the_results_are_for_this_checkout(self):
        head = self.git(self.ios, "rev-parse", "HEAD")
        self.assertEqual(self.record({**PR, "head_sha": head, "state": "closed", "merged": True, "checks": []})[0], 0)
        text = brief.build(self.ios, self.address)
        self.assertIn("(merged)", text)
        self.assertIn("This checkout is at that commit.", text)
        self.assertRegex(text, rf"Its checks, read .+? UTC: none reported for {head[:12]}\.")

    def test_a_pull_request_of_another_repo_or_without_a_full_head_is_refused(self):
        code, _, err = self.record({**PR, "url": "https://github.com/acme/other/pull/12"})
        self.assertEqual(code, 1)
        self.assertIn("pull_request is in acme/other, and the record is about acme/shop-ios", err)
        code, _, err = self.record({**PR, "head_sha": "abc123"})
        self.assertIn("head_sha must be the full commit ID", err)
        code, _, err = self.record({**PR, "url": "https://github.com/acme/shop-ios/pull/13"})
        self.assertIn("must be the GitHub link of pull request 12", err)
        code, _, err = self.record({**PR, "checks": [{"name": "x", "verdict": "fine"}]})
        self.assertIn("the pull request was not recorded", err)
        self.assertEqual(self.stored(), [])
        code, out, _ = self.tug(self.ios, "pr", "show")
        self.assertIn("No pull request is linked to this task yet.", out)

    def test_checks_that_could_not_be_read_are_blocked_and_never_none(self):
        error = "403 Resource not accessible by personal access token"
        code, out, err = self.record({**PR, "checks": [], "checks_error": error})
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("checks blocked, because they could not be read", out)
        text = brief.build(self.ios, self.address)
        self.assertRegex(text, rf"Its checks for {HEAD[:12]} could not be read, read .+? UTC: {error}\. They are not known: blocked, not passed\.")
        self.assertNotIn("none reported", text)
        code, _, err = self.record({**PR, "checks_error": error})  # with checks listed as well: refused
        self.assertIn("has checks and a checks_error", err)

    def test_an_older_tool_skips_the_record_as_written_by_a_newer_tug(self):
        self.assertEqual(self.record()[0], 0)
        (report,) = self.stored()
        older = dict(records.VERSIONS, report=1)
        from unittest import mock

        with mock.patch.dict(records.VERSIONS, older), self.assertRaises(records.NewerSchema):
            records.validate_record(report)
        # The reports that were already there keep tug.report/1, so an older tool still reads them.
        self.assertEqual(records.schema_name(records.REPORT), "tug.report/1")


if __name__ == "__main__":
    unittest.main()
