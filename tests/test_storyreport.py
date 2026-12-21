import json
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from tugboat import records, recordstore, stories, storychanges, storyreport
from tugboat.address import parse_team_repo_address
from tugboat.errors import DataError
from tugboat.gitrun import GitError

from test_formats import PROFILE
from test_stories import JIRA

TEAM = parse_team_repo_address("https://github.com/acme/team")
GITHUB = {**PROFILE, "tracker": {"kind": "github-projects"}}
ISSUE = {"key": "SHOP-1", "status": "In Review", "category": "in-progress", "assignees": ["pat"], "links": []}
ACTIVE = {"name": "Next", "state": "active"}
SPRINT = {**ISSUE, "sprints": [ACTIVE]}
SHA = "a" * 40
EVIDENCE = {"repo": "acme/shop-ios", "commit": SHA, "approved_commit": SHA, "review": "approved", "checks": "passed", "checks_commit": SHA, "qa_commit": SHA, "qa": "passed"}
RELEASE = {"key": "SHOP-1", "status": "Delivered", "category": "done", "fix_versions": ["3.1", "3.2"],
           "links": [], "assignees": [], "repos": ["acme/shop-ios"], "evidence": [EVIDENCE]}
LINK = {"kind": "depends-on", "key": "SHOP-2", "state": "open"}


class WorkflowTests(unittest.TestCase):
    def test_standard_and_custom_phases(self):
        for label, phase in (("Ready for Development", "ready"), ("In Review", "review"), ("ready for QA", "qa"),
                             ("On hold", "blocked"), ("Almost done", "unknown"), ("Done", "unknown")):
            self.assertEqual(stories.workflow(label, {}, "jira"), phase)
        self.assertEqual(stories.workflow("Ready for QA", {"category": "done"}, "jira"), "done")
        self.assertEqual(stories.workflow("Engineering", {"category": "in-progress"}, "jira"), "development")
        self.assertEqual(stories.workflow("Closed", {}, "github-projects"), "done")
        with self.assertRaises(DataError):
            stories.workflow(None, {"category": "done"}, "github-projects")
        for details in ({"phase": "done"}, {"category": "done", "phase": "ready"}):
            with self.assertRaises(DataError):
                stories.workflow("In Review", details, "jira")

    def test_custom_phase_round_trips_without_changing_shared_story(self):
        item = {**JIRA["stories"][0], "status": "Peer sign-off", "phase": "review", "category": "in-progress"}
        saved = stories.check({**JIRA, "stories": [item]}, "jira")
        restored = stories._from_json(stories._to_json(saved))
        self.assertEqual(stories.choose(restored, phase="review"), list(saved.stories))
        self.assertEqual(stories.choose(restored, phase="development"), [])
        self.assertEqual(restored.stories[0].record, stories.check(JIRA, "jira").stories[0].record)
        with self.assertRaises(DataError):
            stories.check({**JIRA, "stories": [{**item, "phase": "maybe"}]}, "jira")

    def test_query_scope(self):
        tracker = PROFILE["tracker"]
        self.assertEqual(stories.jql(tracker, report="standup"), "assignee = currentUser() ORDER BY updated DESC")
        self.assertIn("statusCategory != Done", stories.jql(tracker))
        self.assertNotIn("statusCategory", stories.jql(tracker, report="sprint"))
        with self.assertRaises(DataError):
            stories.jql(tracker, report="release")
        query = stories.jql(tracker, stories.Filters(fix_version='v1" OR "'), report="release")
        self.assertEqual(query, 'fixVersion = "v1\\" OR \\"" ORDER BY updated DESC')


class LocalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = mock.patch.dict(os.environ, {"TUG_HOME": str(self.root)})
        env.start()
        self.addCleanup(env.stop)


class ChangeTests(LocalTests):
    def compare(self, **fields):
        return storychanges.compare(TEAM, PROFILE, "SHOP-1", {"key": "SHOP-1", **fields})

    def test_partial_reads_and_known_removals(self):
        self.assertIn("Baseline saved", self.compare(description="Private text", priority="urgent", assignees=["alex"], links=[LINK]))
        self.assertIn("Unverified", self.compare(links=[{**LINK, "state": "unknown"}], assignees=None))
        self.assertIn("Changed: description, priority, assignees, links",
                      self.compare(description="", priority="", assignees=[], links=[{**LINK, "state": "done"}]))
        self.assertIn("No changes", self.compare(assignees=[], description=""))

    def test_description_format_and_local_storage(self):
        doc = {"type": "doc", "version": 1, "content": [
            {"type": "paragraph", "content": [{"type": "text", "text": "Private text"}]}]}
        links = [LINK, {**LINK, "kind": "blocks", "key": "SHOP-3"}]
        self.compare(description=doc, assignees=["alex", "pat"], links=links)
        result = self.compare(description="Private text", assignees=["pat", "alex"], links=links[::-1])
        self.assertIn("No changes", result)
        path, = self.root.rglob("*.json")
        stored = path.read_text()
        self.assertEqual(set(json.loads(stored)), {"at", "digests"})
        for text in ("Private text", "alex", "SHOP-2"):
            self.assertNotIn(text, stored)

    def test_unverified_state_does_not_hide_another_dependency_change(self):
        unknown = {**LINK, "key": "SHOP-3", "state": "unknown"}
        self.compare(links=[LINK])
        self.assertIn("Changed: links", self.compare(links=[LINK, unknown]))
        result = self.compare(links=[{**LINK, "state": "done"}, unknown])
        self.assertIn("Changed: links", result)
        self.assertIn("some linked issue states", result)
        result = self.compare(links=[{**LINK, "state": "unknown"}, {**unknown, "state": "done"}])
        self.assertNotIn("Changed:", result)
        self.assertIn("Changed: links", self.compare(links=[LINK, {**unknown, "state": "done"}]))
        self.assertIn("Changed: links", self.compare(links=[unknown]))

    def test_old_link_hash_upgrades_only_on_a_verified_read(self):
        self.compare(links=[LINK])
        path, = self.root.rglob("*.json")
        old = storychanges._digest([("depends-on", "shop-2", "open")])
        path.write_text(json.dumps({"digests": {"links": old}}))
        self.compare(links=[{**LINK, "state": "unknown"}])
        self.assertEqual(json.loads(path.read_text())["digests"]["links"], old)
        self.assertIn("No changes", self.compare(links=[LINK]))
        self.assertIsInstance(json.loads(path.read_text())["digests"]["links"], dict)

    def test_invalid_or_missing_data_cannot_install_a_baseline(self):
        for data in ({"key": "SHOP-9"}, {"description": 4}, {"links": [{**LINK, "key": "SHOP-1"}]}):
            with self.assertRaises(DataError):
                self.compare(**data)
        self.assertIn("Unverified", self.compare())
        self.assertFalse(list(self.root.rglob("*.json")))


class ReportTests(LocalTests):
    def report(self, kind, *items, profile=PROFILE, complete=True, **options):
        payload = {"tracker": profile["tracker"]["kind"], "complete": complete, "stories": list(items)}
        if kind != "release":
            payload["user"] = "pat"
        else:
            options["version"] = "3.2"
        return storyreport.render(TEAM, profile, kind, payload, **options)

    def test_scope_and_untrusted_inputs(self):
        scoped = {**PROFILE, "tracker": {"kind": "jira", "jira_projects": ["APP"]}}
        with self.assertRaises(DataError):
            self.report("sprint", SPRINT, profile=scoped)
        with self.assertRaises(DataError):
            self.report("sprint", SPRINT, SPRINT)
        for extra in ({"status": "Bad\nstatus"}, {"blocked": 1}, {"sprints": [True]}, {"unknown": "oops"}):
            with self.assertRaises(DataError):
                self.report("sprint", {**SPRINT, **extra})
        with self.assertRaises(DataError):
            self.report("sprint", SPRINT, complete="yes")

    def test_active_membership_and_blockers(self):
        other = {"name": "Other", "state": "active"}
        report = self.report("sprint", {**SPRINT, "sprints": [ACTIVE, other], "links": [LINK]},
                             {**SPRINT, "key": "SHOP-3", "category": "done"},
                             {**SPRINT, "key": "SHOP-4", "assignees": ["alex"]},
                             {**SPRINT, "key": "SHOP-5", "sprints": [other, {**ACTIVE, "state": "closed"}]},
                             {**SPRINT, "key": "SHOP-6", "links": [{**LINK, "kind": "blocks"}]}, sprint="next")
        self.assertIn("Assigned 3 | Completed 1 | Remaining 2 | Blocked among remaining 1", report)
        self.assertIn("blocked by SHOP-2", report)
        self.assertNotIn("SHOP-4", report)
        self.assertNotIn("SHOP-5", report)

    def test_unmatched_sprint_name_does_not_confirm_its_state(self):
        report = self.report("sprint", SPRINT, sprint="Previous")
        self.assertNotIn("Active sprint: Previous", report)
        self.assertIn("No verified active sprint matches", report)

    def test_unknown_membership_and_status(self):
        report = self.report("sprint", ISSUE, {**SPRINT, "key": "SHOP-3", "category": None, "links": None},
                             {**SPRINT, "key": "SHOP-4", "sprints": [{**ACTIVE, "state": None}]})
        self.assertIn("Partial report", report)
        self.assertIn("Membership unverified: SHOP-1, SHOP-4", report)
        self.assertIn("Status unverified 1", report)
        self.assertIn("dependencies unverified", report)

    def test_github_iteration_and_exact_milestone(self):
        gh = {**SPRINT, "key": "acme/shop-ios#1", "status": "closed", "category": None, "assignees": ["Pat"]}
        self.assertIn("Assigned 1 | Completed 1", self.report("sprint", gh, profile=GITHUB))
        given = {"key": gh["key"], "status": "closed", "links": [], "milestone": "3.2", "assignees": ["pat"], "repos": ["acme/shop-ios"], "evidence": [EVIDENCE]}
        self.assertIn("1/1", self.report("release", given, profile=GITHUB))
        self.assertIn("0/0", self.report("release", {**given, "milestone": "3.20"}, profile=GITHUB))

    def test_release_requires_matching_approval_and_qa_for_every_repo(self):
        self.assertIn("1/1", self.report("release", RELEASE))
        for extra, expected in (({"approved_commit": "b" * 40}, "review for another commit"),
                                ({"qa_commit": "b" * 40}, "QA for another commit"),
                                ({"qa": "failed"}, "QA failed"), ({"commit": None}, "commit, review and QA unverified")):
            second = {**EVIDENCE, "repo": "acme/shop-android", **extra}
            report = self.report("release", {**RELEASE, "evidence": [EVIDENCE, second]})
            self.assertIn(expected, report)
            self.assertIn("0/1", report)
        for extra in ({"repo": "other/app"}, {"commit": "bad"}, {"qa": "probably"}):
            with self.assertRaises(DataError):
                self.report("release", {**RELEASE, "evidence": [{**EVIDENCE, **extra}]})

    def test_missing_repository_evidence_from_tracker_or_record_history(self):
        repos = ["acme/shop-ios", "acme/shop-android"]
        missing = "acme/shop-android missing commit, review and QA evidence"
        self.assertIn(missing, self.report("release", {**RELEASE, "repos": repos}))
        record = {"task": {"key": "SHOP-1", "tracker": "jira"}, "repo": repos[1], "report": records.PULL_REQUEST, "commit": SHA}
        listing = recordstore.Listing((recordstore.Stored("pr", record),), ())
        with mock.patch.object(recordstore, "read_all", return_value=listing):
            self.assertIn(missing, self.report("release", {**RELEASE, "repos": None}))
            self.assertIn("1/1", self.report("release", {**RELEASE, "repos": repos[:1]}))
        with mock.patch.object(recordstore, "read_all", return_value=recordstore.Listing((), (), True)):
            self.assertIn("Release readiness unverified", self.report("release", RELEASE))

    def test_recorded_pr_conflicts_take_precedence_over_supplied_success(self):
        pr = {"task": {"key": "SHOP-1", "tracker": "jira"}, "repo": EVIDENCE["repo"],
              "report": records.PULL_REQUEST, "commit": SHA, "ci_checks": [{"status": "passed"}]}

        def release(*observations):
            stored = tuple(recordstore.Stored(str(i), item) for i, item in enumerate(observations))
            with mock.patch.object(recordstore, "read_all", return_value=recordstore.Listing(stored, ())):
                return self.report("release", RELEASE)

        for change in ({"commit": "b" * 40}, {"ci_checks": []}, {"checks_error": "403", "ci_checks": []},
                       {"ci_checks": [{"status": "passed"}, {"status": "untested"}]},
                       {"ci_checks": [{"status": "blocked"}]}, {"ci_checks": [{"status": "failed"}]}):
            conflict = {**pr, **change}
            with self.subTest(change=change):
                result = release(pr, conflict)
                self.assertIn("Release readiness unverified", result)
                self.assertIn("0/1", result)
                self.assertNotIn("checks passed", result)
                self.assertIn("1/1", release(conflict, pr))
                self.assertIn("1/1", release(pr, {**conflict, "task": {"key": "SHOP-2", "tracker": "jira"}}))

    def test_unknown_release_scope_and_dependencies(self):
        for report in (self.report("release"), self.report("release", RELEASE, complete=False),
                       self.report("release", {**RELEASE, "fix_versions": None})):
            self.assertIn("Release readiness unverified", report)
            self.assertNotIn("All supplied checks passed", report)
        for extra in ({"links": None}, {"links": [LINK]}, {"category": None}, {"evidence": None}):
            self.assertIn("0/1", self.report("release", {**RELEASE, **extra}))

    def test_local_midnight_and_actor_in_one_board(self):
        events = [{"actor": "pat", "at": "2026-07-09T23:00:00Z", "action": "started"},
                  {"actor": "pat", "at": "2026-07-10T23:00:00Z", "action": "completed"},
                  {"actor": "alex", "at": "2026-07-10T12:00:00Z", "action": "reviewed"}]
        data = {"tracker": "jira", "user": "pat", "board": "Mobile", "timezone": "Europe/London",
                "stories": [{**ISSUE, "activity": events}], "complete": True}
        report = storyreport.render(TEAM, PROFILE, "standup", data, day="2026-07-11", repo=self.root)
        self.assertIn("Board: Mobile", report)
        self.assertIn("started", report)
        self.assertNotIn("completed", report)
        self.assertNotIn("reviewed", report)
        with self.assertRaises(DataError):
            storyreport.render(TEAM, PROFILE, "standup", {**data, "timezone": "City/Missing"}, repo=self.root)

    def test_unassigned_release_retains_review_and_missing_qa(self):
        pending = {**EVIDENCE, "review": "changes-requested", "checks": "untested", "qa": None, "qa_commit": None}
        result = self.report("release", {**RELEASE, "evidence": [pending]},
                             {**RELEASE, "key": "SHOP-2", "assignees": ["alex", "pat"]})
        for text in ("unassigned", "alex, pat", "review changes-requested", "checks untested",
                     "QA unverified", "Release readiness unverified", "1/2"):
            self.assertIn(text, result)
        for change in ({"checks_commit": "b" * 40}, {"review": None}, {"checks": "blocked"}):
            self.assertIn("0/1", self.report("release", {**RELEASE, "evidence": [{**EVIDENCE, **change}]}))

    def test_standup_filters_activity_and_history(self):
        at = datetime(2026, 12, 10, 12).astimezone().isoformat()
        event = {"actor": "pat", "at": at, "action": "started"}
        activity = [event, {**event, "actor": "alex", "action": "completed"},
                    {**event, "at": "2026-12-06T12:00:00Z", "action": "reviewed"}]
        log = "\0".join([SHA, "pat@example.org", "Fix SHOP-1", "b" * 40, "other@example.org", "SHOP-1", ""])
        with mock.patch.object(storyreport.detect, "remote_address", return_value=parse_team_repo_address("https://github.com/acme/shop-ios")), \
             mock.patch.object(storyreport, "git", side_effect=["Pat <pat@example.org> 1 +0000", log]):
            result = self.report("standup", {**ISSUE, "activity": activity, "title": "Fix fee"}, {**ISSUE, "key": "SHOP-3", "blocked": True},
                                 repo=self.root, day="2026-12-11")
        for value in ("SHOP-1 Fix fee — started", "Commit aaaaaaaaaaaa — SHOP-1 Fix fee", "SHOP-1 Fix fee [In Review / review]", "SHOP-3 — tracker flag"):
            self.assertIn(value, result)
        for value in ("completed", "reviewed", "bbbbbbbb", "SHOP-3 [In Review"):
            self.assertNotIn(value, result)

    def test_standup_unavailable_git_is_explicit(self):
        with mock.patch.object(storyreport.detect, "remote_address", return_value=parse_team_repo_address("https://github.com/acme/shop-ios")), \
             mock.patch.object(storyreport, "git", side_effect=GitError("log", "missing")):
            result = self.report("standup", {**ISSUE, "links": None}, repo=self.root)
        self.assertIn("Git activity unverified", result)
        self.assertIn("No verified active or ready work", result)
        self.assertIn("SHOP-1 activity", result)
