from datetime import datetime, timezone
from unittest import mock

from tugboat import expire, pretool, recordstore, recordverify, taskstate

from test_expire import ExpireCase, days_ago
from test_knowledge import GITHUB_TOKEN
from test_records import CLAIM, SUMMARY
from test_recordstore import at


class PublishedHistoryTests(ExpireCase):
    def test_old_record_is_searchable_after_cleanup_but_stays_out_of_active_state(self):
        task = CLAIM["task"]
        old = self.old[0]
        fresh = self.recent[0]
        local, = self.write(at(SUMMARY, days_ago(4), "f"))
        code, out, err = self.records_cli("history", task["key"])
        self.assertEqual((code, err), (0, ""))
        self.assertIn(old.record["id"], out)
        self.assertIn("on branch tip · outside active window", out)
        self.assertIn(fresh.record["id"], out)
        self.assertNotIn(local.record["id"], out)

        expire.expire(self.address, expire.plan(self.address))
        code, out, err = self.records_cli("history", task["key"], "--show", old.record["id"])
        self.assertEqual((code, err), (0, ""))
        self.assertIn("removed from branch tip · outside active window", out)
        self.assertIn("Signed record commit", out)
        self.assertIn(old.record["id"], out)
        state = taskstate.load(self.address, task, fresh.record["repo"]).state
        self.assertFalse(any(item.path == old.path for item in state.history))

    def test_history_refuses_unsigned_records_and_screens_signed_content(self):
        task = CLAIM["task"]
        secret, = self.write(at(SUMMARY, days_ago(35), "8") | {"summary": f"The key is {GITHUB_TOKEN}."})
        self.git(self.store, "add", secret.path)
        self.git(self.store, "commit", "--quiet", "-S", "-m", "signed fixture")
        unsigned, = self.write(at(SUMMARY, days_ago(36), "9"))
        self.git(self.store, "add", unsigned.path)
        self.git(self.store, "commit", "--quiet", "--no-gpg-sign", "-m", "unsigned fixture")
        self.git(self.store, "push", "--quiet", "origin", "HEAD:records")
        recordverify.fetch(self.address)
        code, out, err = self.records_cli("history", task["key"])
        self.assertEqual((code, err), (0, ""))
        self.assertIn("could not be verified: 2", out)
        for hidden in (GITHUB_TOKEN, secret.record["id"], unsigned.record["id"]):
            self.assertNotIn(hidden, out)
        for item in (secret, unsigned):
            self.assertEqual(self.records_cli("history", task["key"], "--show", item.record["id"])[0], 1)

    def test_history_filters_by_date_and_app_without_showing_unverified_rows(self):
        task = CLAIM["task"]
        date = self.recent[0].record["at"][:10]
        code, out, err = self.records_cli("history", task["key"], "--before", date, "--limit", "1",
                                          "--app-repo", self.old[0].record["repo"])
        self.assertEqual((code, err), (0, ""))
        self.assertIn(self.old[1].record["id"], out)
        self.assertNotIn(self.recent[0].record["id"], out)
        self.assertIn("This is a limited view", out)
        decision = pretool.decide({"tool_name": "Bash", "tool_input": {"command": f"tug records history {task['key']}"},
                                   "cwd": "/tmp"}, mock.Mock(), mock.Mock(), lambda folder: None)
        self.assertEqual(decision.action, pretool.DENY)

    def test_note_watch_can_use_a_verified_published_check_without_a_decision_record(self):
        from tugboat import note_watches
        from test_init import TEAM
        from test_records import CHECKS_REPORT

        self.ok(self.ios, "--yes", "--team-repo", TEAM, "--tracker", "github-projects", "--approval", "owner")
        self.merge()
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        commit = self.git(self.ios, "rev-parse", "HEAD")
        moment = datetime.now(timezone.utc).isoformat()
        checked, = self.write(at(CHECKS_REPORT, moment, "b") | {"commit": commit})
        from tugboat import publish

        publish.publish(self.address, publish.plan(self.address))
        result = note_watches.Review(self.ios, checked.record["repo"], commit).tracker(checked.record["task"], False, ["build"])
        self.assertTrue(result["checks"]["build"].startswith("passed:"))
