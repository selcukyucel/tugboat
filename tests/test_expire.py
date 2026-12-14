import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from tugboat import appsync, expire, paths, publish, recordstore, recordverify, retention, sync, taskstate
from tugboat.errors import TugError
from tugboat.strict_json import pretty_json

from test_init import TEAM
from test_publish import PublishCase
from test_records import CLAIM, EVENT
from test_recordstore import at


def days_ago(days, second=0):
    moment = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(days=days)
    return moment.replace(second=second).strftime("%Y-%m-%dT%H:%M:%SZ")


class ExpireCase(PublishCase):
    """A team repo whose `records` branch holds three records older than six months and two recent ones."""

    def setUp(self):
        super().setUp()
        self.old = self.write(
            at(CLAIM, days_ago(400), "a"),
            at(EVENT, days_ago(400, 1), "b"),
            at(EVENT, days_ago(200), "c") | {"task": {"tracker": "jira", "key": "SHOP-7"}},
        )
        self.recent = self.write(at(CLAIM, days_ago(30), "d"), at(EVENT, days_ago(2), "e"))
        publish.publish(self.address, publish.plan(self.address))
        self.old_paths = sorted(item.path for item in self.old)
        self.recent_paths = sorted(item.path for item in self.recent)

    def in_history(self, path):
        return bool(self.git(self.remote, "log", "--format=%H", "records", "--", path))

    def expire_cli(self, answers=None):
        return self.tug(self.ios, "expire", "--team-repo", TEAM, answers=answers)


class FindTests(ExpireCase):
    def test_only_published_records_older_than_six_months_are_found(self):
        (local,) = self.write(at(EVENT, days_ago(300), "f"))  # old, and never published: not on the branch
        found = expire.plan(self.address)
        self.assertEqual(sorted(item.path for item in found.expired), self.old_paths)
        self.assertNotIn(local.path, [item.path for item in found.expired])
        self.assertEqual((found.stop, found.login), (None, "pat-dev"))
        text = expire.render_plan(self.address, found)
        self.assertIn("that are older than six months (dated before ", text)
        self.assertIn(f"{CLAIM['task']['key']}: 2 records", text)
        self.assertIn("SHOP-7: 1 record, ", text)
        self.assertIn("They stay in the branch's Git history.", text)

    def test_the_line_is_the_one_every_read_uses(self):
        now = datetime.now(timezone.utc)
        expired = {item.path for item in expire.find(self.address, now=now)}
        listing = recordstore.read_all(self.address)
        from tugboat import taskstate

        kept, count = taskstate.within_window(listing.records, now)
        self.assertEqual(count, len(expired))
        self.assertFalse(expired & {item.path for item in kept})

    def test_team_can_keep_published_files_longer_than_the_active_window(self):
        self.push(retention.FILE, pretty_json({"schema": retention.SCHEMA, "months": 12}))
        self.assertTrue(sync.sync_team_repo(self.address).ok)
        found = expire.plan(self.address)
        self.assertEqual({item.path for item in found.expired}, {item.path for item in self.old[:2]})
        self.assertIn("older than 12 months", expire.render_plan(self.address, found))
        kept, expired = taskstate.within_window(recordstore.read_all(self.address).records)
        self.assertEqual({item.path for item in kept}, set(self.recent_paths))
        self.assertEqual(expired, 3)
        self.push(retention.FILE, pretty_json({"schema": retention.SCHEMA, "months": None}))
        self.assertTrue(sync.sync_team_repo(self.address).ok)
        self.assertEqual(expire.plan(self.address).expired, ())
        self.assertEqual(expire.find(self.address), ())

    def test_invalid_or_changed_retention_cannot_remove_selected_records(self):
        found = expire.plan(self.address)
        self.push(retention.FILE, pretty_json({"schema": retention.SCHEMA, "months": 3}))
        self.assertTrue(sync.sync_team_repo(self.address).ok)
        rejected = expire.plan(self.address)
        self.assertIn("retention policy is invalid", rejected.stop)
        self.assertIn("cleanup is unavailable", expire.notice(self.address, recordstore.read_all(self.address)))
        self.push(retention.FILE, pretty_json({"schema": retention.SCHEMA, "months": 12}))
        with self.assertRaisesRegex(TugError, "reviewed retention policy"):
            expire.expire(self.address, found)
        self.assertEqual(self.on_branch(), sorted(self.old_paths + self.recent_paths))

    def test_a_tool_below_the_minimum_or_with_unpushed_records_removes_nothing(self):
        with mock.patch.object(publish, "_approved_minimum", return_value="9.9.9"):
            found = expire.plan(self.address)
        self.assertIn("this project needs tug 9.9.9 or newer", found.stop)
        with self.assertRaisesRegex(TugError, "nothing was removed, because this project needs tug 9.9.9"):
            expire.expire(self.address, found)
        # A publish whose push did not go through.
        self.write(at(EVENT, days_ago(1), "f"))
        self.git(self.store, "add", "-A")
        self.git(self.store, "commit", "--quiet", "-S", "-m", "not pushed")
        self.assertIn("`tug records publish` pushes them first", expire.plan(self.address).stop)
        self.assertEqual(sorted(self.on_branch()), sorted(self.old_paths + self.recent_paths))


class ExpireTests(ExpireCase):
    def test_expiring_removes_the_old_records_in_one_signed_commit_and_they_stay_in_history(self):
        (local,) = self.write(at(EVENT, days_ago(1), "f"))  # new and unpublished: never touched
        done = expire.expire(self.address, expire.plan(self.address))
        self.assertEqual((sorted(done.files), done.tries), (self.old_paths, 1))
        self.assertEqual(self.on_branch(), self.recent_paths)
        self.assertTrue(all(self.in_history(path) for path in self.old_paths))
        self.assertEqual(self.signatures()[0][:2], ["G", "pat-dev"])
        self.assertTrue(self.git(self.remote, "log", "-1", "--format=%s", "records").startswith("Remove 3 task records older than six months"))
        self.assertEqual(recordstore.unpublished(self.address), (local.path,))
        self.assertFalse((self.store / "jira" / "SHOP-7").exists())  # its only record went, and so did its empty folder
        self.assertEqual(publish.plan(self.address).stop, None)  # the removal leaves nothing that stops a publish
        self.assertEqual(expire.plan(self.address).expired, ())
        checked = recordverify.load(self.address)
        self.assertEqual(checked.unverified, ())  # a commit that only deletes changes no verdict

    def test_records_another_machine_removed_first_are_not_removed_again(self):
        found = expire.plan(self.address)
        other = self.tmp / "other-machine"
        self.git(self.tmp, "clone", "--quiet", "--branch", "records", os.fspath(self.remote), os.fspath(other))
        real_push = publish._push
        calls = []

        def push_after_them(store):
            if not calls:  # the other teammate expires one of them between this machine's fetch and its push
                self.git(other, "rm", "--quiet", self.old_paths[0])
                self.git(other, "commit", "--quiet", "-m", "theirs")
                self.git(other, "push", "--quiet", "origin", "records")
            calls.append(store)
            return real_push(store)

        naps = []
        with mock.patch.object(publish, "_push", push_after_them):
            done = expire.expire(self.address, found, sleep=naps.append)
        self.assertEqual((done.tries, len(naps)), (2, 1))
        self.assertEqual(self.on_branch(), self.recent_paths)
        self.assertEqual(self.signatures()[0][:2], ["G", "pat-dev"])  # put on top of theirs and signed again

    def test_when_every_record_was_removed_elsewhere_nothing_is_committed(self):
        found = expire.plan(self.address)
        other = self.tmp / "other-machine"
        self.git(self.tmp, "clone", "--quiet", "--branch", "records", os.fspath(self.remote), os.fspath(other))
        self.git(other, "rm", "--quiet", *self.old_paths)
        self.git(other, "commit", "--quiet", "-m", "theirs")
        self.git(other, "push", "--quiet", "origin", "records")
        head = self.git(self.remote, "rev-parse", "records")
        done = expire.expire(self.address, found)
        self.assertEqual((done.commit, done.files), (None, ()))
        self.assertEqual(self.git(self.remote, "rev-parse", "records"), head)

    def test_a_push_that_github_refuses_removes_nothing_and_leaves_the_machine_as_it_was(self):
        hook = self.remote / "hooks" / "pre-receive"
        hook.write_text('#!/bin/sh\necho "error: GH006: Protected branch update failed for refs/heads/records." >&2\nexit 1\n', encoding="utf-8")
        hook.chmod(0o755)
        head = self.git(self.store, "rev-parse", "HEAD")
        with self.assertRaises(TugError) as raised:
            expire.expire(self.address, expire.plan(self.address), sleep=lambda _: None)
        self.assertIn("GitHub refused the push: error: GH006", str(raised.exception))
        self.assertIn("Nothing was removed.", str(raised.exception))
        self.assertEqual(self.git(self.store, "rev-parse", "HEAD"), head)
        self.assertEqual(self.git(self.store, "status", "--porcelain"), "")
        self.assertTrue(all((self.store / path).is_file() for path in self.old_paths))
        self.assertEqual(sorted(self.on_branch()), sorted(self.old_paths + self.recent_paths))
        hook.unlink()
        expire.expire(self.address, expire.plan(self.address))  # it can run again
        self.assertEqual(self.on_branch(), self.recent_paths)

    def test_a_commit_that_cannot_be_signed_puts_the_files_back(self):
        self.git(paths.team_repo_clone(self.address), "config", "gpg.ssh.program", "false")
        with self.assertRaisesRegex(TugError, r"could not be committed and signed .*Nothing was removed$"):
            expire.expire(self.address, expire.plan(self.address))
        self.assertEqual(self.git(self.store, "status", "--porcelain"), "")
        self.assertTrue(all((self.store / path).is_file() for path in self.old_paths))
        self.assertEqual(sorted(self.on_branch()), sorted(self.old_paths + self.recent_paths))


class CommandTests(ExpireCase):
    def test_nothing_is_removed_without_a_teammate_who_confirms_in_a_terminal(self):
        code, out, err = self.expire_cli()  # no terminal
        self.assertEqual(code, 1)
        self.assertIn("older than six months", out)
        self.assertIn("needs a teammate to confirm it in a terminal. Nothing was removed.", err)
        code, _, err = self.expire_cli(answers=["n"])
        self.assertEqual(code, 1)
        self.assertIn("stopped. Nothing was removed.", err)
        self.assertEqual(sorted(self.on_branch()), sorted(self.old_paths + self.recent_paths))
        code, out, err = self.expire_cli(answers=["y"])
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Removed 3 records from the `records` branch of acme/team, in the signed commit", out)
        self.assertEqual(self.on_branch(), self.recent_paths)
        code, out, _ = self.expire_cli()  # nothing left: no question
        self.assertEqual(code, 0)
        self.assertIn("No task record on the `records` branch of acme/team is older than six months", out)

    def test_sync_and_records_status_say_when_expired_records_are_on_the_branch(self):
        lines = appsync._records(self.address, quick=True, reached=True)
        self.assertIn(expire.note(tuple(self.old)), lines)
        self.assertIn("Task records: 3 on the `records` branch are older than six months.", expire.note(tuple(self.old)))
        _, out, _ = self.records_cli("status")
        self.assertIn("`tug expire` removes them from the branch after a teammate confirms", out)
        expire.expire(self.address, expire.plan(self.address))
        self.assertFalse(any("older than six months" in line for line in appsync._records(self.address, quick=True, reached=True)))

    def decide(self, command, surface="claude"):
        from tugboat import pretool

        payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": "/tmp"}
        if surface == "claude":
            payload["transcript_path"] = "/tmp/t.jsonl"
        return pretool.decide(payload, mock.Mock(), mock.Mock(), lambda folder: None)

    def test_an_agent_may_not_run_it_on_any_surface(self):
        from tugboat import pretool

        for surface in ("claude", "copilot"):
            for command in ("tug expire", "cd app && ~/.local/bin/tug expire --team-repo x"):
                with self.subTest(surface=surface, command=command):
                    decision = self.decide(command, surface)
                    self.assertEqual(decision.action, pretool.DENY)
                    self.assertIn("A teammate runs it in a terminal", decision.reason)
        self.assertEqual(self.decide("echo 'tug expire'").action, pretool.ALLOW)


if __name__ == "__main__":
    unittest.main()
