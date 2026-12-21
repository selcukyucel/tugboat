import os
import time
import unittest
from unittest import mock

from tugboat import brief, paths, publish, recordstore, recordverify, signing, stories, sync, taskstart, taskstate

from test_init import IOS_FILES, TEAM
from test_records import CHECKS_REPORT
from test_recordstore import at
from test_signing import make_key
from test_taskstart import KEY, StartCase

TASK = {"tracker": "github-projects", "key": KEY}


class HandoverCase(StartCase):
    """Machine A (pat-dev) starts the task on a branch that is on GitHub, records a result, and publishes. Machine B (sam-dev) has its own clone of the app repo."""

    def setUp(self):
        super().setUp()
        self.app_remote = self.tmp / "shop-ios.git"
        self.git(self.tmp, "init", "--quiet", "--bare", "-b", "main", os.fspath(self.app_remote))
        self.redirect("git@github.com:acme/shop-ios.git", self.app_remote)
        self.git(self.ios, "push", "--quiet", "origin", "HEAD:refs/heads/main")
        code, out, err = self.start_cli(KEY, "--branch", "feat/fee", "--from", "HEAD")
        self.assertEqual((code, err), (0, ""), out)
        (self.ios / "Shop/Fee.swift").write_text("let fee = 1\n", encoding="utf-8")
        self.git(self.ios, "add", "-A")
        self.git(self.ios, "commit", "--quiet", "-m", "Add the fee")
        self.git(self.ios, "push", "--quiet", "-u", "origin", "feat/fee")
        self.commit_a = self.git(self.ios, "rev-parse", "HEAD")
        # The checks ran after the start, and the release comes after them: records are ordered by their own second.
        time.sleep(1.1)
        later = taskstart.datetime.now(taskstart.timezone.utc)
        stamp = later.strftime("%Y-%m-%dT%H:%M:%SZ")
        report = recordstore.write(self.address, at(CHECKS_REPORT, stamp, "c") | {"task": TASK, "commit": self.commit_a, "branch": "feat/fee"})
        event = taskstart._base_record("task-event", TASK, "acme/shop-ios", "ios", "pat-dev", "pats-macbook", later, contract=1)
        recordstore.write(self.address, {**event, "branch": "feat/fee", "commit": self.commit_a, "session": None, "surface": None, "team_repo_revision": self.revision(), "step": "checks-run", "results": [{"name": "unit-tests", "status": "failed", "summary": "1 of 9 failed", "report": report.record["id"]}], "next_action": "Fix the rounding test.", "agent": {"produced": False, "files": []}})
        time.sleep(1.1)

    def revision(self):
        return self.git(paths.team_repo_clone(self.address), "rev-parse", "refs/remotes/origin/main")

    def to_machine_b(self):
        """Stand at sam-dev's machine, with a clone of the app repo and the team repo set up."""
        self.use_home("machine-b", TUG_MACHINE="sams-mac")
        self.assertTrue(sync.sync_team_repo(self.address).ok)
        key = make_key(self.tmp, "sam")
        public = signing.use_key(paths.team_repo_clone(self.address), os.fspath(key))
        self.list_key("sam-dev", public)
        self.b = self.tmp / "b-ios"
        self.git(self.tmp, "clone", "--quiet", "git@github.com:acme/shop-ios.git", os.fspath(self.b))
        self.assertEqual(self.tug(self.b, "init", "--yes", "--team-repo", TEAM)[0], 0)

    def task_cli(self, root, *argv, answers=None):
        return self.tug(root, "task", *argv, answers=answers)


class HandoverTests(HandoverCase):
    def test_a_task_paused_on_machine_a_resumes_on_machine_b_at_the_right_step(self):
        code, out, err = self.task_cli(self.ios, "release", KEY, "--reason", "I am away from Monday.", "--next", "Fix the rounding test, then run the checks.")
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn(f"Released your claim on {KEY} with a handover note.", out)
        self.assertNotIn("Warning", out)  # everything is committed and pushed
        publish.publish(self.address, publish.plan(self.address))

        self.to_machine_b()
        (self.b / "Shop/App.swift").write_text("// sam's own unfinished work\n", encoding="utf-8")  # local changes on B
        before = self.git(self.b, "status", "--porcelain")
        code, out, err = self.task_cli(self.b, "resume", KEY)
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn(f"{KEY} was released by pat-dev on", out)
        self.assertIn("Reason: I am away from Monday.", out)
        self.assertIn("Their next steps: Fix the rounding test, then run the checks.", out)
        self.assertIn(f"Resumed {KEY} at the step checks-run.", out)
        self.assertIn("The task's work is on feat/fee, and main is checked out here. Nothing was switched.", out)
        self.assertEqual(self.git(self.b, "status", "--porcelain"), before)  # local changes on B are untouched
        self.assertEqual(self.git(self.b, "symbolic-ref", "--short", "HEAD"), "main")

        state = taskstate.load(self.address, TASK, "acme/shop-ios").state
        self.assertEqual((state.step, state.next_action), ("checks-run", "Fix the rounding test, then run the checks."))
        self.assertEqual([claim.author for claim in state.claims], ["sam-dev"])  # pat-dev's claim was released
        self.assertIsNone(state.handover)

    def test_checkout_switches_only_when_no_change_would_be_touched(self):
        self.task_cli(self.ios, "release", KEY, "--reason", "Away.", "--next", "Fix the test.")
        publish.publish(self.address, publish.plan(self.address))
        self.to_machine_b()
        (self.b / "Shop/App.swift").write_text("// changed\n", encoding="utf-8")
        code, _, err = self.task_cli(self.b, "resume", KEY, "--checkout")
        self.assertEqual(code, 1)
        self.assertIn("this checkout has changes that are not committed, so it is not switched to feat/fee. Nothing was resumed.", err)
        self.assertEqual((self.b / "Shop/App.swift").read_text(encoding="utf-8"), "// changed\n")
        self.git(self.b, "checkout", "--quiet", "--", "Shop/App.swift")  # the developer puts it back themselves
        code, out, err = self.task_cli(self.b, "resume", KEY, "--checkout")
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("Done in the checkout: switched to feat/fee, as fetched from GitHub.", out)
        self.assertEqual(self.git(self.b, "rev-parse", "HEAD"), self.commit_a)
        # The same commit: the old result still counts.
        text = brief.build(self.b, self.address)
        self.assertIn("- unit-tests: failed. 1 of 9 failed", text)

    def test_resume_interrupted_between_worktree_claim_and_event(self):
        self.task_cli(self.ios, "release", KEY, "--reason", "Away.", "--next", "Fix the test.")
        publish.publish(self.address, publish.plan(self.address))
        self.to_machine_b()
        worktree = str(self.tmp / "handover")
        write = recordstore.write

        def interrupt(address, record):
            if record.get("step") == "resumed":
                raise InterruptedError
            return write(address, record)

        with mock.patch.object(recordstore, "write", side_effect=interrupt):
            with self.assertRaises(InterruptedError):
                taskstart.resume(self.b, self.address, KEY, worktree=worktree)
        result = taskstart.resume(self.b, self.address, KEY, worktree=worktree)
        self.assertEqual([saved.record.get("step") for saved in result.written], ["resumed"])
        self.assertEqual(taskstart.resume(self.b, self.address, KEY, worktree=worktree).written, ())
        self.assertEqual(len(taskstate.load(self.address, TASK, "acme/shop-ios").state.claims), 1)

    def test_old_results_show_as_stale_after_a_new_commit(self):
        self.task_cli(self.ios, "release", KEY, "--reason", "Away.", "--next", "Fix the test.")
        publish.publish(self.address, publish.plan(self.address))
        self.to_machine_b()
        code, out, err = self.task_cli(self.b, "resume", KEY, "--worktree", os.fspath(self.tmp / "b-fee"))
        self.assertEqual((code, err), (0, ""), out)
        worktree = (self.tmp / "b-fee").resolve()
        self.assertIn(f"Done in the checkout: made the worktree {worktree} on feat/fee.", out)
        self.assertTrue((worktree / ".claude/rules/tugboat.md").is_file())
        (worktree / "Shop/Fee.swift").write_text("let fee = 2\n", encoding="utf-8")
        self.git(worktree, "commit", "--quiet", "-am", "Fix the rounding")
        text = brief.build(worktree, self.address)
        self.assertIn('- unit-tests: stale, because the commit changed. It was "failed" for commit', text)  # not applied to the changed candidate

    def test_release_says_what_the_next_holder_cannot_get(self):
        (self.ios / "Shop/Fee.swift").write_text("let fee = 3\n", encoding="utf-8")
        (self.ios / "Shop/Extra.swift").write_text("// new, committed, not pushed\n", encoding="utf-8")
        self.git(self.ios, "add", "Shop/Extra.swift")
        self.git(self.ios, "commit", "--quiet", "-m", "Extra", "--", "Shop/Extra.swift")
        code, out, err = self.task_cli(self.ios, "release", KEY, "--reason", "Away.", "--next", "Fix the test.")
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("Warning: 1 changed file are not committed. They stay on this machine.", out)
        self.assertIn("Warning: 1 commit on feat/fee is not pushed.", out)

    def test_only_a_holder_can_release_and_a_secret_is_refused(self):
        code, _, err = self.task_cli(self.ios, "release", KEY, "--reason", "Away.", "--next", "Use the token ghp_" + "a1B2c3D4e5F6g7H8i9J0" * 2 + ".")
        self.assertEqual(code, 1)
        self.assertIn("the record was not written: its field `next_steps` holds what looks like a secret (GitHub token)", err)
        self.task_cli(self.ios, "release", KEY, "--reason", "Away.", "--next", "Fix the test.")
        code, _, err = self.task_cli(self.ios, "release", KEY, "--reason", "Again.", "--next", "Nothing.")
        self.assertIn(f"pat-dev holds no claim on {KEY} in acme/shop-ios, so there is nothing to release.", err)

    def test_the_other_agent_tool_on_the_same_machine_gets_the_same_task_without_a_resume(self):
        code, out, err = self.task_cli(self.ios, "resume", KEY)
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn(f"This machine holds {KEY} already, at the step checks-run. Nothing new was written.", out)

    def test_a_task_with_no_published_record_cannot_be_resumed_elsewhere(self):
        self.to_machine_b()
        code, _, err = self.task_cli(self.b, "resume", KEY)
        self.assertEqual(code, 1)
        self.assertIn(f"no verified record of {KEY} in acme/shop-ios is on this machine", err)


if __name__ == "__main__":
    unittest.main()
