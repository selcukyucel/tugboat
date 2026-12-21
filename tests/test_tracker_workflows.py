"""Run the same local workflow with each tracker. No live tracker or GitHub calls."""

import json
import os
import time
import unittest
from datetime import date, timedelta
from unittest import mock

from tugboat import analysis, checkrun, hook, recordstore, stories, taskreport

from test_init import TEAM
from test_inversion import DRAFT
from test_publish import PublishCase
from test_pullrequest import PR
from test_qapack import JUDGED, PACK
from test_stories import GITHUB, JIRA


class TrackerWorkflows(PublishCase):
    def setUp(self):
        super().setUp()
        machine = mock.patch.dict(os.environ, {"TUG_MACHINE": "pats-macbook"})
        machine.start()
        self.addCleanup(machine.stop)

    def command(self, *argv, data=None):
        if data is not None:
            path = self.tmp / "input"
            path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
            argv = (*argv, "--file", str(path))
        code, out, err = self.tug(self.ios, *argv)
        self.assertEqual((code, err), (0, ""), (argv, out, err))
        return out

    def setup_tracker(self, tracker, *options):
        self.ok(self.ios, "--yes", "--team-repo", TEAM, "--tracker", tracker, "--approval", "owner", *options)
        self.merge()
        self.command("sync")

    def workflow(self, given, criteria, *options):
        tracker = given["tracker"]
        key = given["stories"][0]["key"]
        self.setup_tracker(tracker, *options)
        preview = self.command("stories", "comment-draft", key, *(["--adf"] if tracker == "jira" else []), data="## QA check")
        self.assertIn(f"Manual draft for {key}. Nothing posted.", preview)
        self.assertIn("QA check", preview)
        self.command("profile", "set-criteria", "--kind", "field", "--name", "Acceptance Criteria", "--yes")
        self.merge()
        self.command("sync")
        if tracker == "jira":
            self.assertIn("Jira projects: SHOP", self.command("profile", "show"))
        scope = "SHOP" if tracker == "jira" else "acme/shop-ios"
        metadata = {"scope": scope, "fields": [{"id": "customfield_1234", "name": "Acceptance Criteria"}], "complete": True}
        with mock.patch("tugboat.trackercheck.diagnose", side_effect=AssertionError("unexpected tracker diagnostic")), \
             mock.patch("tugboat.cli._doctor", side_effect=AssertionError("unexpected host diagnostic")):
            discovered = self.command("stories", "fields", data={**metadata, "tracker": tracker})
        self.assertIn("Configured acceptance field found", discovered)
        check = {**metadata, "access": "ok", "search": "ok", "fields_access": "ok"}
        diagnostics = {"tracker": tracker, "connection": "ok", "scopes": [check]}
        self.assertIn("All supplied read checks passed", self.command("doctor", "tracker", data=diagnostics))
        check["search"] = "denied"
        path = self.tmp / "denied.json"
        path.write_text(json.dumps(diagnostics))
        code, out, _ = self.tug(self.ios, "doctor", "tracker", "--file", str(path))
        self.assertEqual(code, 1)
        self.assertIn("search: denied", out)
        discussion = {"key": key, "complete": True, "comments": []}
        self.assertIn("Baseline saved", self.command("stories", "discussion", key, data=discussion))
        discussion["comments"].append({"id": "42", "kind": "decision", "updated": "2026-12-10T15:00:00Z"})
        self.assertIn("New decision 42", self.command("stories", "discussion", key, data=discussion))
        item = {**given["stories"][0], "issue_type": "Bug", "priority": "High", "category": "in-progress", "phase": "review", "points": 3.5}
        filters = ["--issue-type", "bug", "--priority", "HIGH", "--status", item["status"]]
        if tracker == "jira":
            item.update(components=["Checkout", "Android"], fix_versions=["2.9", "3.2"],
                        sprints=[{"name": "Previous", "state": "closed"}, {"name": "Current", "state": "active"}])
            filters += ["--active-sprint", "--sprint", "Current", "--component", "Android", "--release", "3.2"]
            query = self.command("stories", "jql", *filters)
            self.assertIn('project in ("SHOP") AND assignee = currentUser()', query)
            self.assertIn('sprint in openSprints() AND sprint = "Current"', query)
            self.assertIn('fixVersion = "3.2"', query)
        self.command("stories", "save", data={**given, "stories": [item, *given["stories"][1:]]})
        listed = self.command("stories", "list", "--epic", "Checkout", "--phase", "review", *filters)
        self.assertIn("[phase: review]", listed)
        self.assertIn("[points: 3.5]", listed)
        self.assertNotIn(key, self.command("stories", "list", "--phase", "qa"))
        self.assertIn(key, listed)
        self.assertIn("[type: Bug] [priority: High]", listed)
        if tracker == "jira":
            self.assertIn("[fix versions: 2.9, 3.2]", listed)
            self.assertIn("No story matches.", self.command("stories", "list", "--active-sprint", "--sprint", "Previous"))
        else:
            self.assertEqual(self.tug(self.ios, "stories", "list", "--active-sprint")[0], 1)
        self.assertEqual(json.loads(self.command("stories", "show", key))["story"],
                         {field: item[field] for field in ("title", "url", "epic", "milestone")})
        task = {"tracker": tracker, "key": key}
        self.assertEqual(json.loads(self.command("stories", "show", key))["task"], task)
        self.assertIn(key, self.command("inversion", key, data=DRAFT))
        jira = tracker == "jira"
        other = "SHOP-124" if jira else "acme/shop-ios#312"
        evidence = {"key": key, "links": [{"kind": "blocked-by", "key": other, "state": "open"}], "platforms": ["iOS"]}
        review = self.command("stories", "inspect", key, data=evidence)
        self.assertIn("Open prerequisites: " + other, review)
        self.assertIn("Candidates for ios: acme/shop-ios", review)
        planning = {**evidence, "title": item["title"], "description": "Load the fee quickly. TBD",
                    "platforms": ["iOS", "Android"], "criteria": criteria}
        refined = self.command("stories", "refine", key, data=planning)
        self.assertIn("Resolve the unfinished wording", refined)
        self.assertIn("1. Show fee.", refined)
        split = self.command("stories", "split", key, data=planning)
        self.assertIn("Proposed subtasks", split)
        for platform in ("iOS", "Android"):
            self.assertIn(f"- {platform} — ", split)
        related = self.command("stories", "related-bugs", key, data={
            "key": key, "title": item["title"], "links": evidence["links"], "complete": True,
            "bugs": [{"key": other, "title": "Delivery fee rounding", "issue_type": "Bug", "state": "done"}]})
        self.assertIn(other + " (done)", related)
        self.assertIn("direct issue link", related)
        baseline = {**evidence, "description": "Original", "assignees": [given["user"]], "priority": "High", "status": item["status"]}
        del baseline["platforms"]
        self.assertIn("Baseline saved", self.command("stories", "changes", key, data=baseline))
        self.assertIn("Changed: description, assignees", self.command("stories", "changes", key, data={**baseline, "description": "New", "assignees": []}))
        assigned = {"key": key, "status": item["status"], "category": "in-progress", "links": evidence["links"], "assignees": [given["user"]]}
        report = {"tracker": tracker, "user": given["user"], "board": "Mobile", "complete": True}
        active = {**assigned, "points": 3.5, "sprints": [{"name": "Current", "state": "active"}]}
        summary = self.command("stories", "sprint", "--sprint", "Current", "--date", "2026-12-10",
                               data={**report, "stories": [active], "capacity": 3, "end": "2026-12-11"})
        self.assertIn("exceeds capacity by 0.5 points", summary)
        self.assertIn("two calendar days or less", summary)
        self.assertIn("Assigned 1 | Completed 0 | Remaining 1 | Blocked among remaining 1", summary)
        if jira:
            self.assertEqual(self.command("stories", "jql", "--report", "sprint"),
                             'project in ("SHOP") AND assignee = currentUser() AND sprint in openSprints() ORDER BY updated DESC\n')
            self.assertEqual(self.command("stories", "jql", "--report", "release", "--fix-version", "3.2"),
                             'project in ("SHOP") AND fixVersion = "3.2" ORDER BY updated DESC\n')
        branch = "feature/shop-123-fee" if jira else "feature/issue-311-fee"
        self.command("task", "start", key, "--branch", branch, "--session", "work", "--surface", "claude-code")
        baseline = self.command("acceptance", "compare", "--key", key, data=criteria)
        self.assertIn("Saved the baseline", baseline)
        self.git(self.ios, "commit", "--quiet", "--allow-empty", "-m", "Fix fee", "-m", key)
        commit = self.git(self.ios, "rev-parse", "HEAD").strip()
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        standup = self.command("stories", "standup", "--date", tomorrow, data={**report, "stories": [assigned]})
        self.assertIn(f"Commit {commit[:12]} — {key}", standup)
        self.assertIn("Blockers\n" + key + " — " + other, standup)
        self.git(self.ios, "commit", "--quiet", "--allow-empty", "-m", "Missing reference")
        trace = self.command("task", "trace", "--key", key)
        self.assertIn("Branch: matches", trace)
        self.assertRegex(trace, r"Commit [a-f0-9]+: matches")
        self.assertRegex(trace, r"Commit [a-f0-9]+: missing reference")
        self.assertIn("no recorded pull request", trace)
        payload = {"cwd": str(self.ios), "transcript_path": "/tmp/t.jsonl", "session_id": "other"}
        self.assertIsNone(hook.pre_compact(json.dumps(payload)))
        self.assertIsNotNone(hook.pre_compact(json.dumps({**payload, "session_id": "work"})))
        self.command("task", "resume", key, "--session", "new", "--surface", "claude-code")
        time.sleep(0.01)
        checkrun.record(self.ios, self.address, [checkrun.Outcome("build", "passed", None, 3, None)])
        time.sleep(0.01)
        analysis.record(self.ios, self.address, analysis.Verdict("passed", None, []))
        time.sleep(0.01)
        result = self.command("acceptance", "criteria", data=criteria)
        self.assertIn("1. Show fee.\n  2. Use bold.", result)
        self.assertIn("No change since the previous read", result)
        self.command("acceptance", "record", data=JUDGED)
        self.command("acceptance", "compare", "--key", key, data=criteria)
        self.command("qa-pack", "record", data=PACK)
        self.assertIn(key, self.command("pr", "record", data=PR))
        progress = self.command("stories", "progress", key)
        for text in ("ios — acme/shop-ios", "QA handoff at", "Pull request #", "Evidence differs"):
            self.assertIn(text, progress)
        with mock.patch.object(stories, "jql", side_effect=AssertionError("unexpected tracker query")), \
             mock.patch.object(stories, "load", side_effect=AssertionError("unexpected assignment read")), \
             mock.patch("socket.socket.connect", side_effect=AssertionError("unexpected connection")):
            self.assertIn("No overlap found", self.command("task", "overlap", key, "--path", "Checkout.swift"))
        head = self.git(self.ios, "rev-parse", "HEAD").strip()
        version = {"fix_versions": ["2.9", "3.2"]} if jira else {"milestone": "3.2"}
        candidate = {"repo": "acme/shop-ios", "commit": head, "approved_commit": head, "review": "approved", "checks_commit": head, "checks": "passed"}
        finished = {**version, "key": key, "status": "Shipped" if jira else "closed", "category": "done", "links": [], "repos": ["acme/shop-ios"], "assignees": [], "evidence": [candidate]}
        release = {"tracker": tracker, "complete": True, "stories": [finished]}
        result = self.command("stories", "release", "3.2", data=release)
        self.assertIn("QA handoff recorded, result unverified", result)
        self.assertIn("0/1", result)
        candidate.update(qa="passed", qa_commit=head)
        self.assertIn("candidate differs from the recorded PR head", self.command("stories", "release", "3.2", data=release))
        self.assertEqual(self.command("stories", "list", "--phase", "review", "--epic", "Checkout", *filters), listed)
        self.assertIn("title only): missing reference", self.command("task", "trace"))
        path = self.tmp / "body.json"
        body = {"url": PR["url"], "head_sha": PR["head_sha"], "body": "References " + key}
        path.write_text(json.dumps(body))
        trace = self.command("task", "trace", "--key", key, "--pr-file", str(path))
        self.assertIn("title and body): matches", trace)
        self.assertIn("head differs", trace)
        path.write_text(json.dumps({**body, "url": PR["url"] + "3"}))
        self.assertEqual(self.tug(self.ios, "task", "trace", "--pr-file", str(path))[0], 1)
        # Reconcile both the head and the latest rerun before accepting release evidence.
        green = {**PR["checks"][0], "head_sha": head}
        current = {**PR, "head_sha": head}
        self.command("pr", "record", data={**current, "checks": [green]})
        self.assertIn("1/1", self.command("stories", "release", "3.2", data=release))
        pending = {**green, "attempt": 2, "status": "queued", "conclusion": None}
        self.command("pr", "record", data={**current, "checks": [pending]})
        result = self.command("stories", "release", "3.2", data=release)
        self.assertIn("recorded PR checks untested", result)
        self.assertIn("Release readiness unverified", result)
        candidate.update(qa=None, qa_commit=None)
        self.assertIn("QA handoff recorded, result unverified", self.command("stories", "release", "3.2", data=release))
        same = self.command("acceptance", "compare", "--key", key, data="- [x] USE BOLD\n- Show fee")
        self.assertIn("acceptance criteria changed", same)
        self.assertIn("acceptance report is stale", same)
        changed = self.command("acceptance", "compare", "--key", key, data="- New requirement.")
        self.assertIn("acceptance criteria changed", changed)
        self.assertIn("acceptance report is stale", changed)
        self.assertIn("acceptance: stale", self.command("status"))
        self.assertIn("qa-pack: stale", self.command("status"))
        self.assertIn("Acceptance report: stale", self.command("checkpoint", "show", "--key", key))
        code, _, err = self.tug(self.ios, "qa-pack", "prepare")
        self.assertEqual(code, 1)
        self.assertIn("an acceptance criterion changed", err)
        snapshot, = (self.ios / ".tugboat/acceptance/observations").glob("*.json")
        observation = json.loads(snapshot.read_text())
        self.assertEqual(set(observation), {"at", "digest", "exact", "items", "source"})
        self.assertEqual(observation["exact"], taskreport.identity([observation["source"], ["New requirement."]]))
        self.assertEqual(observation["items"], [observation["digest"]])
        self.assertRegex(observation["digest"], "^[0-9a-f]{64}$")
        self.command("acceptance", "criteria", data="- New requirement.")
        self.command("acceptance", "compare", "--key", key, data="- Different again.")
        path.write_text(json.dumps({"criteria": []}))
        code, _, err = self.tug(self.ios, "acceptance", "record", "--file", str(path))
        self.assertEqual(code, 1)
        self.assertIn("changed during review", err)
        # A new review restores acceptance. The old QA handoff still uses the previous criteria.
        self.command("acceptance", "criteria", "--key", key, data="- Different again.")
        self.command("acceptance", "record", "--key", key, data={"criteria": []})
        self.assertNotIn("acceptance: stale", self.command("status"))
        self.assertIn("qa-pack: stale", self.command("status"))
        self.command("acceptance", "compare", "--key", key, data="- Different again.")
        self.command("qa-pack", "record", data=PACK)
        self.assertNotIn("qa-pack: stale", self.command("status"))
        records = [item.record for item in recordstore.read_all(self.address).records]
        self.assertTrue(all(record["task"] == task for record in records))
        started = next(record for record in records if record.get("step") == "started")
        self.assertEqual(set(started["story"]), {"title", "url", "epic", "milestone"})
        self.assertEqual({r["report"] for r in records if "report" in r},
                         {"checks", "analysis", "acceptance", "qa-pack", "pull-request"})
        self.assertEqual(self.git(self.remote, "branch", "--list", "records"), "")

    def test_github(self):
        self.workflow(GITHUB, "- Show fee.\n- Use bold.")

    def test_jira(self):
        doc = {"version": 1, "type": "doc", "content": [
            {"type": "paragraph", "content": [{"type": "text", "text": words}]}
            for words in ("Show fee.", "Use bold.")
        ]}
        self.workflow(JIRA, doc, "--jira-projects", "shop")

    def test_project_scope_filters_queries_and_saved_results(self):
        self.setup_tracker("jira", "--jira-projects", "shop, APP")
        query = self.command("stories", "jql")
        self.assertEqual(query, 'project in ("APP", "SHOP") AND assignee = currentUser() AND statusCategory != Done ORDER BY updated DESC\n')
        self.assertEqual(self.command("stories", "jql", "--project", "shop"),
                         'project in ("SHOP") AND assignee = currentUser() AND statusCategory != Done ORDER BY updated DESC\n')
        self.assertEqual(self.tug(self.ios, "stories", "jql", "--project", "OTHER")[0], 1)
        items = [{**JIRA["stories"][0], "key": key} for key in ("SHOP-1", "SHOPX-2", "APP-1")]
        self.assertIn("1 more", self.command("stories", "save", data={**JIRA, "stories": items}))
        listed = self.command("stories", "list", "--project", "shop")
        self.assertIn("SHOP-1", listed)
        self.assertNotIn("APP-1", listed)
        self.assertNotIn("SHOPX", stories.file(self.address).read_text())
        self.assertEqual(self.tug(self.ios, "stories", "list", "--repo", "shop")[0], 1)
        self.ok(self.ios, "--yes", "--jira-projects", "all")
        self.assertFalse(stories.file(self.address).exists())
        self.assertNotIn("project in", self.command("stories", "jql"))

    def test_switching_trackers_clears_assignments_and_preserves_history(self):
        self.setup_tracker("github-projects")
        self.command("stories", "save", data=GITHUB)
        key = GITHUB["stories"][0]["key"]
        self.command("task", "start", key)
        before = recordstore.read_all(self.address).records
        self.ok(self.ios, "--yes", "--tracker", "jira")
        self.assertFalse(stories.file(self.address).exists())
        self.merge()
        self.command("sync")
        for args in (("stories", "list"), ("stories", "show", key), ("task", "start", key), ("inversion", key)):
            # Simulate restoring an old cache after the switch.
            stories.save(self.address, stories.check(GITHUB, "github-projects"))
            self.assertEqual(self.tug(self.ios, *args)[0], 1, args)
            self.assertFalse(stories.file(self.address).exists())
        self.assertEqual(recordstore.read_all(self.address).records, before)
        self.command("stories", "save", data=JIRA)
        self.assertIn("SHOP-123", self.command("stories", "list"))
        # Another machine changes the tracker on main.
        path = self.work / "profile.json"
        data = json.loads(path.read_text())
        data["tracker"] = {"kind": "github-projects", "criteria_source": None}
        path.write_text(json.dumps(data))
        self.git(self.work, "commit", "--quiet", "-am", "Change tracker")
        self.git(self.work, "push", "--quiet", "origin", "HEAD:main")
        self.command("sync")
        self.assertFalse(stories.file(self.address).exists())


if __name__ == "__main__":
    unittest.main()
