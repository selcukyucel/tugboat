import json
import os
from unittest import mock

from tugboat import checkrun, checksprofile, guardrails

from test_checkrun import profile
from test_init import FIRST, TEAM, InitCase
from test_rules import rule


class GuardrailTests(InitCase):
    def setUp(self):
        super().setUp()
        self.ok(self.ios, "--yes", "--team-repo", TEAM, *FIRST)
        self.merge()
        self.git(self.work, "pull", "--quiet", "--ff-only", "origin", "main")

    def check(self, *args):
        return self.tug(self.ios, "guardrails", "check", "--app", "acme/shop-ios", *args)

    def test_rules_use_approved_scope_and_their_existing_ids(self):
        base = self.git(self.ios, "rev-parse", "HEAD")
        (self.ios / "Shop/New.swift").write_text("let first = 1\nlet second = 2\n", encoding="utf-8")
        self.git(self.ios, "add", "-A")
        self.git(self.ios, "commit", "-m", "Add a new file")
        for rule_id, mode, status, body in (
            ("IOS-005", "advisory", "adopted", '## Forbidden added paths\n\n["Shop/New.swift"]'),
            ("COM-005", "advisory", "adopted", "## Change-size limit\n\n1"),
            ("COM-006", "required", "adopted", "Review whether the change matches the story."),
            ("COM-007", "required", "example", '## Forbidden added paths\n\n["Shop/**"]'),
            ("AND-005", "required", "adopted", '## Forbidden added paths\n\n["Shop/**"]'),
        ):
            path, text = rule(rule_id, "Policy", mode=mode, status=status, body=body)
            self.push(path, text)
        # A staged edit is outside the committed pull request snapshot.
        (self.ios / "Shop/New.swift").write_text("\n", encoding="utf-8")
        self.git(self.ios, "add", "-A")

        args = ("--base", base, "--team", os.fspath(self.work), "--github")
        code, out, err = self.check(*args)
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn('::warning::IOS-005: failed (advisory). New files match forbidden paths: "Shop/New.swift".', out)
        self.assertIn("COM-005 change size: failed (advisory). 2 changed lines", out)
        self.assertIn("Consider splitting the change", out)
        self.assertIn("COM-006: untested", out)
        self.assertNotIn("COM-007", out)
        self.assertNotIn("AND-005", out)

        path, text = rule("IOS-005", "Policy", mode="required", body='## Forbidden added paths\n\n["Shop/New.swift"]')
        self.push(path, text)
        code, out, err = self.check(*args)
        self.assertEqual((code, err), (guardrails.REQUIRED_RULE_FAILED, ""), out)
        self.assertIn("::error::IOS-005: failed.", out)

    def test_missing_team_policy_does_not_prevent_tests_or_call_them_passed(self):
        build = profile(test=["sh", "-c", "exit 1"])
        checksprofile.path(self.ios).write_text(json.dumps(build), encoding="utf-8")
        platform = self.tmp / "output"
        summary = self.tmp / "summary"
        with mock.patch.dict(os.environ, {"GITHUB_OUTPUT": os.fspath(platform), "GITHUB_STEP_SUMMARY": os.fspath(summary)}):
            code, out, err = self.check("--base", "HEAD", "--github")
            self.assertEqual((code, err), (0, ""), out)
            self.assertIn("Engineering rules: untested", out)
            self.assertIn("Change size: untested", out)
            self.assertEqual(platform.read_text(), "platform=ios\n")
            with mock.patch.object(checkrun, "preflight", return_value=None):
                code, out, err = self.tug(self.ios, "guardrails", "test", "--github")
            self.assertEqual((code, err), (0, ""), out)
            self.assertIn("::warning::Project tests: failed (advisory)", out)
        self.assertIn("Project tests: failed (advisory)", summary.read_text())
