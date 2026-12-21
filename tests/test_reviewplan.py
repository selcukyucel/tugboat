import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tugboat import analysis, formats, frontmatter, reviewplan, taskreport, team_repo
from tugboat.errors import DataError
from tugboat.gitrun import git
from test_analysis import AnalysisCase


class PolicyTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo = Path(folder.name)
        self.run_git("init", "-q")
        self.run_git("config", "user.email", "test@example.com")
        self.run_git("config", "user.name", "Test")
        self.policy = self.repo / reviewplan.FILE
        self.policy.parent.mkdir()
        self.policy.write_text(team_repo.starter_layout()[reviewplan.FILE])
        (self.repo / "Auth.swift").write_text("let x = 1")
        (self.repo / "Permissions.swift").write_text("let y = 2")
        self.base = self.approve()
        clone = patch.object(reviewplan.paths, "team_repo_clone", return_value=self.repo)
        clone.start()
        self.addCleanup(clone.stop)

    def run_git(self, *args):
        return git(*args, cwd=self.repo)

    def approve(self):
        self.run_git("add", "-A")
        self.run_git("commit", "-qm", "team decision")
        revision = self.run_git("rev-parse", "HEAD")
        self.run_git("update-ref", "refs/remotes/origin/main", revision)
        return revision

    def test_policy_uses_only_fetched_commit_and_fails_closed(self):
        self.policy.write_text(json.dumps({"schema": reviewplan.SCHEMA, "always": True, "paths": ["Shop/**"]}))
        self.assertFalse(reviewplan.evaluate(None, ("Shop/Fee.swift",)).reasons)
        self.approve()
        plan = reviewplan.evaluate(None, ("Shop/Fee.swift",))
        self.assertIn("every change", plan.reasons[0])
        self.assertIn(("team path Shop/**", "Shop/Fee.swift"), plan.matches)
        self.policy.write_text('{"always": "false"}')
        self.approve()
        self.assertIn("invalid", reviewplan.evaluate(None, ("a",)).reasons[0])
        self.policy.unlink()
        self.approve()
        self.assertIn("missing", reviewplan.evaluate(None, ("a",)).reasons[0])

    def test_deleted_and_renamed_paths_and_binary_changes(self):
        self.run_git("mv", "Auth.swift", "Other.swift")
        self.run_git("rm", "-q", "Permissions.swift")
        (self.repo / "image").write_bytes(b"abc\x00def")
        commit = self.approve()
        files = tuple(self.run_git("diff", "--name-only", "--no-renames", self.base, commit).splitlines())
        plan = reviewplan.evaluate(None, files, candidate=(self.repo, self.base, commit))
        self.assertEqual(plan.matches, (("authentication", "Auth.swift"), ("permissions", "Permissions.swift"),
                                        ("uncertain scope", "image")))

    def test_all_categories_and_unknown_scope(self):
        paths = ("Login.swift", "Permissions.kt", ".env", "PrivacyInfo.xcprivacy", "Payments.kt",
                 "Network.swift", "Podfile", ".github/workflows/test.yml", ".codex/config.toml", "policies/a.md")
        self.assertEqual({rule for rule, _ in reviewplan.evaluate(None, paths).matches}, set(reviewplan.RULES))
        self.assertTrue(reviewplan.evaluate(None, ()).reasons)

    def test_review_roles_cannot_acquire_write_access(self):
        for role in formats.REVIEW_ROLES:
            fields, body = frontmatter.parse(team_repo.starter_layout()[f"agents/{role}.md"])
            with self.assertRaises(DataError):
                formats.validate_agent({**fields, "tools": ["Read", "Write"]}, body)


class PlanTests(AnalysisCase):
    def test_criteria_and_check_changes_invalidate_reuse(self):
        from tugboat import acceptance, checkrun

        state, _ = checkrun.held_task(self.ios, self.address, None)
        acceptance.compare(self.ios, state, ["Show fees"])
        self.assertEqual(self.analysis_cli("prepare")[0], 0)
        self.assertEqual(self.analysis_cli("record", review=self.review())[0], 0)
        self.assertIn("is current", self.analysis_cli("prepare")[1])
        acceptance.compare(self.ios, state, ["Hide fees"])
        self.assertIn("Changed files", self.analysis_cli("prepare")[1])
        self.assertEqual(self.analysis_cli("record", review=self.review())[0], 0)
        self.checks_ran()
        self.assertIn("Changed files", self.analysis_cli("prepare")[1])

    def test_changed_team_policy_prevents_reuse(self):
        self.assertEqual(self.analysis_cli("prepare")[0], 0)
        self.assertEqual(self.analysis_cli("record", review=self.review())[0], 0)
        self.git(self.work, "pull", "--quiet", "--ff-only", "origin", "main")
        self.push(reviewplan.FILE, json.dumps({"schema": reviewplan.SCHEMA, "always": True, "paths": []}))
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        code, out, err = self.analysis_cli("prepare")
        self.assertEqual(code, 0, err)
        self.assertIn("every change", out)
        self.assertIn("Changed files", out)

    def test_isolation_is_unverified_for_all_hosts(self):
        from tugboat import observed

        code, out, err = self.tug(self.ios, "setup", "--check")
        self.assertEqual(code, 0, err)
        for name in observed.NAMES.values():
            self.assertIn(f"{name}: independent review isolation is unverified.", out)


    def test_late_authorisation_change_and_forced_review(self):
        code, preview, err = self.analysis_cli("plan", "Shop/Fee.swift")
        self.assertEqual(code, 0, err)
        self.assertIn("skipped by policy", preview)
        self.assertIn("skipped by policy", self.analysis_cli("prepare")[1])
        self.assertEqual(self.analysis_cli("record", review=self.review())[0], 0)
        self.assertIn("Changed files", self.analysis_cli("prepare", "--fresh")[1])
        self.assertIn("Changed files", self.analysis_cli("prepare")[1])
        (self.ios / "Shop/Fee.swift").write_text("let authorised = true\n")
        self.git(self.ios, "commit", "-qam", "Change fee")
        self.checks_ran()
        code, out, err = self.analysis_cli("prepare")
        self.assertEqual(code, 0, err)
        self.assertIn("Security review required", out)
        self.assertIn('permissions: "Shop/Fee.swift"', out)
        self.assertIn("security-reviewer", " ".join(analysis.read_pending(self.ios)["review_plan"]))
        report = next(item for item in self.mine() if item.get("report") == "checks")
        page = taskreport.directory(self.address, report["task"], report["repo"]) / "report.html"
        self.assertIn("Security review required", page.read_text())
