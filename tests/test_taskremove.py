import hashlib
import json
import os
import unittest
from unittest import mock

from tugboat import brief, publish, recordstore, stories, taskremove
from tugboat.errors import TugError
from tugboat.strict_json import canonical_json, pretty_json

from test_init import TEAM
from test_records import CLAIM, EVENT
from test_recordstore import at
from test_taskstart import KEY, StartCase

TASK = {"tracker": "github-projects", "key": KEY}
OTHER = {"tracker": "jira", "key": "SHOP-7"}


class RemoveCase(StartCase):
    """Task 311 is started and published, with one more record on this machine only. SHOP-7 has records of its own."""

    def setUp(self):
        super().setUp()
        code, out, err = self.start_cli(KEY)
        self.assertEqual((code, err), (0, ""), out)
        self.other = self.write(at(CLAIM, "2026-12-01T09:00:00Z", "0") | {"task": OTHER})
        publish.publish(self.address, publish.plan(self.address))
        self.published = sorted(item.path for item in recordstore.read_all(self.address, TASK).records)
        (self.local_record,) = self.write(at(EVENT, "2026-12-02T09:00:00Z", "1"))

    def remove_cli(self, *argv, answers=None):
        return self.tug(self.ios, "task", "remove", KEY, *argv, answers=answers)

    def local_files(self):
        """Task files that Tugboat writes in the app repo for this task, and one for another task."""
        local = self.ios / ".tugboat"
        (local / "analysis").mkdir(parents=True, exist_ok=True)
        (local / "analysis" / "pending.json").write_text(pretty_json({"schema": "x", "task": TASK}), encoding="utf-8")
        (local / "analysis" / "candidate.diff").write_text("diff\n", encoding="utf-8")
        (local / "acceptance").mkdir(parents=True, exist_ok=True)
        (local / "acceptance" / "pending.json").write_text(pretty_json({"schema": "x", "task": OTHER}), encoding="utf-8")
        observations = local / "acceptance" / "observations"
        observations.mkdir(parents=True, exist_ok=True)
        mine = observations / f"{hashlib.sha256(canonical_json(TASK).encode()).hexdigest()}.json"
        mine.write_text("{}", encoding="utf-8")
        inversion = local / "reports" / "inversion" / "github-projects" / "acme" / "shop-ios" / "311"
        inversion.mkdir(parents=True)
        (inversion / "report.html").write_text("<p>report</p>", encoding="utf-8")
        visual = local / "visual" / hashlib.sha256(json.dumps(["acme/shop-ios", TASK], sort_keys=True).encode()).hexdigest()
        visual.mkdir(parents=True)
        (visual / "index.html").write_text("<p>visual</p>", encoding="utf-8")
        return {
            "removed": [local / "analysis" / "pending.json", local / "analysis" / "candidate.diff", mine, inversion / "report.html", visual / "index.html"],
            "kept": [local / "acceptance" / "pending.json"],
        }


class PlanTests(RemoveCase):
    def test_the_review_names_every_record_of_the_task_and_nothing_of_another(self):
        found = taskremove.plan(self.address, KEY, repo=self.ios)
        self.assertEqual(sorted(item.path for item in found.published), self.published)
        self.assertEqual([item.path for item in found.unpublished], [self.local_record.path])
        self.assertTrue(found.listed)
        self.assertEqual((found.stop, found.login), (None, "pat-dev"))
        text = taskremove.render_plan(self.address, found)
        self.assertIn(f"Removing {KEY} takes it out of every Tugboat record", text)
        self.assertIn("2 published records on the `records` branch of acme/team, for the whole team:", text)
        self.assertIn("1 unpublished record on this machine:", text)
        self.assertIn("event (checks-run), acme/shop-ios, by pat-dev on pats-macbook", text)
        self.assertIn("saved list of assigned stories", text)
        self.assertIn("They stay in the branch's Git history.", text)
        self.assertNotIn("SHOP-7", text)

    def test_local_task_files_of_this_task_are_listed_and_those_of_another_are_not(self):
        files = self.local_files()
        found = taskremove.plan(self.address, KEY, repo=self.ios)
        listed = sorted(os.fspath(item.repo / item.path) for item in found.local)
        self.assertEqual(listed, sorted(os.fspath(path) for path in files["removed"]))
        self.assertIn("(inversion report)", taskremove.render_plan(self.address, found))

    def test_a_task_with_nothing_says_so(self):
        found = taskremove.plan(self.address, "acme/shop-ios#999", repo=self.ios)
        self.assertFalse(found.anything)
        self.assertIn("Tugboat has nothing of acme/shop-ios#999", taskremove.render_plan(self.address, found))

    def test_published_records_need_a_key_the_team_repo_lists(self):
        with mock.patch.object(publish, "_approved_minimum", return_value="9.9.9"):
            found = taskremove.plan(self.address, KEY, repo=self.ios)
        self.assertIn("this project needs tug 9.9.9 or newer", found.stop)
        with self.assertRaisesRegex(TugError, "nothing was removed, because this project needs tug 9.9.9"):
            taskremove.remove(self.address, found)
        self.assertEqual(sorted(self.on_branch()), sorted([*self.published, self.other[0].path]))


class KeyTests(RemoveCase):
    def test_an_issue_number_alone_is_this_app_repos_issue(self):
        from tugboat import taskstart

        for typed in ("311", "#311", " 311 ", KEY):
            with self.subTest(typed=typed):
                self.assertEqual(taskstart.full_key(typed, self.address, self.ios), KEY)
                found = taskremove.plan(self.address, typed, repo=self.ios)
                self.assertEqual(found.task, TASK)
                self.assertEqual(sorted(item.path for item in found.published), self.published)
        code, out, err = self.remove_cli_key("311", "--check")
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn(f"Removing {KEY} takes it out of every Tugboat record", out)
        self.assertIn(f"A person runs `tug task remove '{KEY}'` in a terminal", out)

    def test_a_repository_alone_names_no_task_and_says_which_form_does(self):
        code, _, err = self.remove_cli_key("acme/shop-ios", "--check")
        self.assertEqual(code, 1)
        self.assertIn("acme/shop-ios names a repository, not a task. Add the issue number, such as 'acme/shop-ios#311'.", err)

    def test_a_number_needs_a_github_app_repo_and_a_github_tracker(self):
        from tugboat import taskstart

        with self.assertRaisesRegex(TugError, r"no app repo on GitHub .* such as 'owner/repo#311'"):
            taskstart.full_key("311", self.address)
        with mock.patch.object(taskstart, "_tracker_kind", return_value="jira"):
            with self.assertRaisesRegex(TugError, "A Jira story key names its project too, such as SHOP-311"):
                taskstart.full_key("311", self.address, self.ios)
        self.assertEqual(taskstart.full_key("SHOP-7", self.address, self.ios), "SHOP-7")
        minted = "acme/shop-api/20261201T090000Z-0a1b2c3d4e5f"
        self.assertEqual(taskstart.full_key(minted, self.address, self.ios), minted)

    def test_the_other_task_commands_take_the_number_too(self):
        code, out, err = self.tug(self.ios, "task", "release", "311", "--reason", "Wrong story", "--next", "Nothing")
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn(f"Released your claim on {KEY}", out)

    def remove_cli_key(self, key, *argv):
        return self.tug(self.ios, "task", "remove", key, *argv)


class RemoveTests(RemoveCase):
    def test_removing_takes_the_task_out_of_every_record_and_leaves_other_tasks(self):
        self.assertIn(KEY, brief.build(self.ios, self.address) or "")
        files = self.local_files()
        found = taskremove.plan(self.address, KEY, repo=self.ios)
        done = taskremove.remove(self.address, found)
        self.assertEqual(sorted(done.published), self.published)
        self.assertEqual(done.unpublished, (self.local_record.path,))
        self.assertTrue(done.unlisted)
        self.assertEqual(self.on_branch(), [self.other[0].path])
        self.assertEqual(self.signatures()[0][:2], ["G", "pat-dev"])
        self.assertTrue(self.git(self.remote, "log", "-1", "--format=%s", "records").startswith(f"Remove the task {KEY}: 2 task records"))
        self.assertTrue(all(self.git(self.remote, "log", "--format=%H", "records", "--", path) for path in self.published))  # still in history
        self.assertEqual(recordstore.read_all(self.address, TASK).records, ())
        self.assertFalse((self.store / "github-projects" / "acme" / "shop-ios" / "311").exists())
        self.assertTrue(all(not path.exists() for path in files["removed"]))
        self.assertTrue(all(path.exists() for path in files["kept"]))
        self.assertIsNone(stories.find(stories.load(self.address), KEY))
        self.assertNotIn(KEY, brief.build(self.ios, self.address) or "")
        self.assertEqual(publish.plan(self.address).stop, None)  # nothing left that stops a publish
        self.assertFalse(taskremove.plan(self.address, KEY, repo=self.ios).anything)

    def test_a_record_published_after_the_review_stays_and_is_named(self):
        found = taskremove.plan(self.address, KEY, repo=self.ios)
        other = self.tmp / "other-machine"
        self.git(self.tmp, "clone", "--quiet", "--branch", "records", os.fspath(self.remote), os.fspath(other))
        late = at(EVENT, "2026-12-03T09:00:00Z", "2")
        path = recordstore.record_path(late)
        (other / path).parent.mkdir(parents=True, exist_ok=True)
        (other / path).write_text(pretty_json(late), encoding="utf-8")
        self.git(other, "add", path)
        self.git(other, "commit", "--quiet", "-m", "theirs")
        self.git(other, "push", "--quiet", "origin", "records")
        done = taskremove.remove(self.address, found)
        self.assertEqual(done.arrived, (path,))
        self.assertEqual(sorted(self.on_branch()), sorted([path, self.other[0].path]))
        self.assertIn("reached the branch after the review and stayed", "\n".join(taskremove.render_removed(self.address, KEY, done, found)))

    def test_a_push_that_github_refuses_removes_nothing_anywhere(self):
        files = self.local_files()
        hook = self.remote / "hooks" / "pre-receive"
        hook.write_text('#!/bin/sh\necho "error: GH006: Protected branch update failed for refs/heads/records." >&2\nexit 1\n', encoding="utf-8")
        hook.chmod(0o755)
        head = self.git(self.store, "rev-parse", "HEAD")
        with self.assertRaises(TugError) as raised:
            taskremove.remove(self.address, taskremove.plan(self.address, KEY, repo=self.ios), sleep=lambda _: None)
        self.assertIn("GitHub refused the push: error: GH006", str(raised.exception))
        self.assertIn("Nothing was removed.", str(raised.exception))
        self.assertEqual(self.git(self.store, "rev-parse", "HEAD"), head)
        self.assertTrue(all((self.store / path).is_file() for path in [*self.published, self.local_record.path]))
        self.assertTrue(all(path.exists() for path in files["removed"]))
        self.assertIsNotNone(stories.find(stories.load(self.address), KEY))

    def test_a_task_that_was_never_published_needs_no_signing_key(self):
        (only,) = self.write(at(CLAIM, "2026-12-04T09:00:00Z", "3") | {"task": {"tracker": "jira", "key": "SHOP-9"}})
        with mock.patch.object(publish, "_approved_minimum", return_value="9.9.9"):
            found = taskremove.plan(self.address, "SHOP-9", repo=self.ios)
            self.assertIsNone(found.stop)
            done = taskremove.remove(self.address, found)
        self.assertEqual((done.commit, done.unpublished), (None, (only.path,)))
        self.assertFalse((self.store / only.path).exists())


class CommandTests(RemoveCase):
    def test_nothing_is_removed_without_a_person_who_confirms_in_a_terminal(self):
        code, out, err = self.remove_cli("--check")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("2 published records", out)
        self.assertIn(f"Nothing was removed. A person runs `tug task remove '{KEY}'` in a terminal", out)
        code, out, err = self.remove_cli()  # no terminal
        self.assertEqual(code, 1)
        self.assertIn("needs a person to confirm it in a terminal. Nothing was removed.", err)
        code, _, err = self.remove_cli(answers=["n"])
        self.assertEqual(code, 1)
        self.assertIn("stopped. Nothing was removed.", err)
        self.assertEqual(sorted(self.on_branch()), sorted([*self.published, self.other[0].path]))
        code, out, err = self.remove_cli(answers=["y"])
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn(f"Remove {KEY} everywhere: 2 published records for the whole team, 1 unpublished record, the saved story?", self.questions[0])
        self.assertIn(f"Removed 2 published records of {KEY} from the `records` branch of acme/team, in the signed commit", out)
        self.assertIn("Deleted 1 unpublished record on this machine.", out)
        self.assertEqual(self.on_branch(), [self.other[0].path])
        code, out, _ = self.tug(self.ios, "task", "remove", KEY, "--team-repo", TEAM)
        self.assertEqual(code, 0)
        self.assertIn(f"Tugboat has nothing of {KEY}", out)

    def decide(self, command, surface="claude"):
        from tugboat import pretool

        payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": "/tmp"}
        if surface == "claude":
            payload["transcript_path"] = "/tmp/t.jsonl"
        return pretool.decide(payload, mock.Mock(), mock.Mock(), lambda folder: None)

    def test_an_agent_may_review_but_not_remove(self):
        from tugboat import pretool

        for surface in ("claude", "copilot"):
            for command in (f"tug task remove {KEY}", "cd app && ~/.local/bin/tug task remove SHOP-7 --team-repo x"):
                with self.subTest(surface=surface, command=command):
                    decision = self.decide(command, surface)
                    self.assertEqual(decision.action, pretool.DENY)
                    self.assertIn("A person reviews and confirms it in a terminal", decision.reason)
            self.assertEqual(self.decide(f"tug task remove --check {KEY}", surface).action, pretool.ALLOW)
            self.assertEqual(self.decide("tug task remove SHOP-7 --check", surface).action, pretool.ALLOW)
        self.assertEqual(self.decide("tug remove --yes", "copilot").action, pretool.DENY)  # Tugboat's own removal keeps its rule


if __name__ == "__main__":
    unittest.main()
