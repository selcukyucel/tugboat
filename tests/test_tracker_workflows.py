"""Run the same local workflow with each tracker. No live tracker or GitHub calls."""

import json
import os
import time
import unittest
from unittest import mock

from tugboat import analysis, checkrun, hook, recordstore, stories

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
        self.command("profile", "set-criteria", "--kind", "field", "--name", "Acceptance Criteria", "--yes")
        self.merge()
        self.command("sync")
        if tracker == "jira":
            self.assertIn("Jira projects: SHOP", self.command("profile", "show"))
        self.command("stories", "save", data=given)
        self.assertIn(key, self.command("stories", "list", "--epic", "Checkout"))
        task = {"tracker": tracker, "key": key}
        self.assertEqual(json.loads(self.command("stories", "show", key))["task"], task)
        self.assertIn(key, self.command("inversion", key, data=DRAFT))
        self.command("task", "start", key, "--session", "work", "--surface", "claude-code")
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
        self.command("acceptance", "record", data=JUDGED)
        self.command("qa-pack", "record", data=PACK)
        self.assertIn(key, self.command("pr", "record", data=PR))
        records = [item.record for item in recordstore.read_all(self.address).records]
        self.assertTrue(all(record["task"] == task for record in records))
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
