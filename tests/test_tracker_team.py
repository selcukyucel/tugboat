import json
import unittest
from unittest import mock

from tugboat import brief, recordstore, recordverify, storychanges, teamwork, trackercheck
from tugboat.errors import DataError

from test_formats import PROFILE
from test_init import InitCase
from test_records import AGENT_SESSION, CLAIM, HANDOVER, QA_PACK, SUMMARY
from test_storyreport import GITHUB, LocalTests, TEAM
from test_taskstate import NOW, REPO, TASK, event, made, result

JIRA = {**PROFILE, "tracker": {**PROFILE["tracker"], "jira_projects": ["SHOP"]}}
FIELD = {"id": "customfield_1234", "name": "Acceptance Criteria"}
FIELDS = {"tracker": "jira", "scope": "SHOP", "complete": True, "fields": [FIELD]}
ACCESS = {"scope": "SHOP", "access": "ok", "search": "ok", "fields_access": "ok", "fields": [FIELD], "complete": True}
CHECK = {"tracker": "jira", "connection": "ok", "scopes": [ACCESS]}
COMMENT = {"id": "comment-456", "updated": "2026-12-10T15:00:00Z", "kind": "decision"}


class FieldTests(unittest.TestCase):
    def test_aliases_schema_and_duplicate_names(self):
        fields = [FIELD, {**FIELD, "id": "customfield_5678"},
                  {"id": "customfield_1", "name": "Cycles", "schema": "example:sprint"},
                  {"id": "customfield_2", "name": "Story point estimate"},
                  {"id": "fixVersions", "name": "Deliveries"}]
        result = trackercheck.discover(JIRA, {**FIELDS, "fields": fields})
        for text in ("Ambiguous: 2", "Sprint: Cycles", "Story points: Story point estimate", "Release: Deliveries",
                     "Configured acceptance field is ambiguous"):
            self.assertIn(text, result)

    def test_id_takes_precedence_over_similar_field_names(self):
        profile = {**JIRA, "tracker": {**JIRA["tracker"], "criteria_source": {"kind": "field", "name": "AC (customfield_1234)"}}}
        self.assertTrue(trackercheck.diagnose(profile, CHECK)[0])
        self.assertFalse(trackercheck.diagnose(profile, {**CHECK, "scopes": [{**ACCESS, "fields": [{**FIELD, "id": "other"}]}]})[0])

    def test_rejects_cross_scope_and_values(self):
        for change in ({"tracker": "github-projects"}, {"scope": "APP"}, {"fields": [FIELD, FIELD]},
                       {"fields": [{**FIELD, "value": "private"}]}, {"complete": "true"}):
            with self.assertRaises(DataError):
                trackercheck.discover(JIRA, {**FIELDS, **change})

    def test_permissions_and_partial_coverage(self):
        for change, message in (({"search": "denied"}, "search: denied"), ({"access": "unknown"}, "issue access: unknown"),
                                ({"fields": []}, "field missing"), ({"complete": False}, "incomplete field metadata")):
            ok, report = trackercheck.diagnose(JIRA, {**CHECK, "scopes": [{**ACCESS, **change}]})
            self.assertFalse(ok)
            self.assertIn(message, report)
        self.assertFalse(trackercheck.diagnose(JIRA, {**CHECK, "scopes": [], "connection": "failed"})[0])
        with self.assertRaises(DataError):
            trackercheck.diagnose(JIRA, {**CHECK, "connection": "failed"})
        with self.assertRaises(DataError):
            trackercheck.diagnose(JIRA, {**CHECK, "scopes": [ACCESS, ACCESS]})

    def test_github_checks_each_configured_repository(self):
        data = {**FIELDS, "tracker": "github-projects", "scope": REPO, "fields": [{"id": "PF_2", "name": "Iteration"}]}
        self.assertIn("Sprint: Iteration", trackercheck.discover(GITHUB, data))
        ok, report = trackercheck.diagnose(GITHUB, {**CHECK, "tracker": "github-projects", "scopes": [{**ACCESS, "scope": REPO}]})
        self.assertFalse(ok)
        self.assertIn("Partial report", report)
        self.assertIn("acme/shop-android: unverified", report)


class Discussions(LocalTests):
    def read(self, *comments, complete=True):
        return storychanges.discussion(TEAM, JIRA, "SHOP-1", {"key": "SHOP-1", "complete": complete, "comments": list(comments)})

    def test_no_comment_content_or_identity_saved(self):
        self.assertIn("Baseline saved", self.read(COMMENT))
        path, = self.root.rglob("*.json")
        text = path.read_text()
        self.assertEqual(set(json.loads(text)), {"at", "comments"})
        for value in COMMENT.values():
            self.assertNotIn(value, text)
        self.assertIn("No new", self.read({**COMMENT, "updated": "2026-12-10T16:00:00+01:00", "kind": "comment"}))

    def test_partial_page_never_advances_or_clears_baseline(self):
        self.read(COMMENT, complete=False)
        self.assertFalse(list(self.root.rglob("*.json")))
        self.read(COMMENT)
        new = {**COMMENT, "id": "47", "kind": "clarification"}
        edited = {**COMMENT, "updated": "2026-12-11T08:00:00Z"}
        for complete in (False, True):
            result = self.read(edited, new, complete=complete)
            self.assertIn("Edited decision", result)
            self.assertIn("New clarification", result)
        self.assertIn("No new", self.read(new, edited))
        self.assertIn("no longer visible", self.read(new))

    def test_wrong_story_and_invalid_metadata(self):
        for comments in ((COMMENT, COMMENT), ({**COMMENT, "body": "private"},), ({**COMMENT, "updated": "yesterday"},)):
            with self.assertRaises(DataError):
                self.read(*comments)
        with self.assertRaises(DataError):
            storychanges.discussion(TEAM, JIRA, "SHOP-1", {"key": "SHOP-2", "complete": True, "comments": []})
        self.assertFalse(list(self.root.rglob("*.json")))


class TeamworkTests(LocalTests):
    def records(self, *items, partial=False):
        listing = recordstore.Listing(items, (), partial)
        patch = mock.patch.object(recordverify, "load", return_value=recordverify.Checked(listing, ()))
        patch.start()
        self.addCleanup(patch.stop)

    def test_cross_platform_progress_groups_one_key_and_distinguishes_handoff(self):
        android = {"platform": "android", "repo": "acme/shop-android"}
        self.records(made(CLAIM, 1), event(2, results=[result("unit-tests", "failed")]), made(QA_PACK, 3, commit="a" * 40),
                     made(CLAIM, 4, **android), event(5, **android), made(HANDOVER, 6, **android),
                     made(CLAIM, 7, task={**TASK, "key": REPO + "#42"}, author="someone"), partial=True)
        report = teamwork.progress(TEAM, GITHUB, TASK["key"].upper(), at=NOW)
        for part in ("ios — acme/shop-ios: checks-run", "android — acme/shop-android: handed over",
                     "QA result unverified", "Evidence differs", "Partial history", "unit-tests: failed"):
            self.assertIn(part, report)
        self.assertNotIn("someone", report)

    def test_expired_and_out_of_scope_records_never_count(self):
        self.records(made(CLAIM, 1, day="2025-01-01"), made(CLAIM, 2, repo="other/repo"))
        self.assertEqual(teamwork.progress(TEAM, GITHUB, TASK["key"], at=NOW).count("no recent records"), 2)
        with self.assertRaises(DataError):
            teamwork.progress(TEAM, GITHUB, "other/repo#1", at=NOW)

    def overlap(self, *paths, key=REPO + "#42", branch="main", session=None):
        now = brief.Now(REPO, "ios", branch, None, None, CLAIM["machine"], CLAIM["author"])
        with mock.patch.object(brief, "position", return_value=now), mock.patch.object(teamwork.analysis, "candidate_base", return_value=None), \
             mock.patch.object(teamwork, "git", return_value=""):
            return teamwork.overlap(self.root, TEAM, GITHUB, key, list(paths), at=NOW, session=session)

    def test_file_branch_and_story_signals(self):
        self.records(made(CLAIM, 1), event(2), made(SUMMARY, 3))
        self.assertIn("No overlap found", self.overlap())
        self.assertIn("same branch feat/checkout", self.overlap(branch="feat/checkout"))
        self.assertIn("Shop/Checkout/Total.swift", self.overlap("Shop/Checkout/Total.swift"))
        self.assertIn("ShopTests/CheckoutTests.swift", self.overlap("ShopTests/CheckoutTests.swift"))
        self.assertIn("No overlap found", self.overlap("ShopTests/CheckoutTests.swift", key=TASK["key"]))
        with self.assertRaises(DataError):
            self.overlap("../outside")

    def test_sessions_and_machine_claims(self):
        self.records(made(CLAIM, 1), event(2), made(CLAIM, 3, machine="office"))
        path = "Shop/Checkout/Total.swift"
        other = self.overlap(path, key=TASK["key"], session="new-chat")
        self.assertIn("another recorded session", other)
        self.assertIn("office — same story", other)
        self.assertNotIn("another recorded session", self.overlap(path, key=TASK["key"], session=AGENT_SESSION["session"]))

    def test_released_and_previous_claim_files_are_ignored(self):
        self.records(made(CLAIM, 1), event(2), made(HANDOVER, 3), made(CLAIM, 4))
        self.assertIn("No overlap found", self.overlap("Shop/Checkout/Total.swift", branch="feat/checkout"))


class GitOverlapTests(InitCase):
    def test_real_tracked_and_untracked_paths_and_no_checkout_change(self):
        self.git(self.ios, "update-ref", "refs/remotes/origin/main", "HEAD")
        (self.ios / "Shop/App.swift").write_text("// changed")
        self.git(self.ios, "commit", "-am", "Change app")
        (self.ios / "Shop/Another file.swift").write_text("// untracked")
        (self.ios / "Shop/Staged.swift").write_text("// staged")
        self.git(self.ios, "add", "Shop/Staged.swift")
        (self.ios / "Shop.xcodeproj/project.pbxproj").write_text("// unstaged")
        before = self.git(self.ios, "status", "--porcelain")
        paths, notes = teamwork._paths(self.ios, None, "main", ["Shop/Planned.swift"])
        self.assertEqual(notes, [])
        self.assertEqual(paths, {"Shop/App.swift", "Shop/Another file.swift", "Shop/Staged.swift",
                                 "Shop.xcodeproj/project.pbxproj", "Shop/Planned.swift"})
        self.assertEqual(before, self.git(self.ios, "status", "--porcelain"))
