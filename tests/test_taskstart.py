import json
import os
import unittest
from unittest import mock

from tugboat import brief, paths, publish, recordstore, signing, stories, taskstart, taskstate

from test_init import TEAM
from test_publish import PublishCase
from test_records import CLAIM
from test_recordstore import at
from test_signing import make_key
from test_verify_helpers import push_signed

KEY = "acme/shop-ios#311"
LISTED = {
    "tracker": "github-projects",
    "user": "pat-dev",
    "stories": [{"key": KEY, "title": "Show the delivery fee", "url": "https://github.com/acme/shop-ios/issues/311", "epic": "Checkout", "milestone": "2.9", "status": "open"}],
}


class StartCase(PublishCase):
    """An iOS repo that is set up, a machine whose key the team repo lists for pat-dev, and a kept list with one story."""

    def setUp(self):
        super().setUp()
        machine = mock.patch.dict(os.environ, {"TUG_MACHINE": "pats-macbook"})
        machine.start()
        self.addCleanup(machine.stop)
        self.ok(self.ios, "--yes", "--team-repo", TEAM, "--tracker", "github-projects", "--approval", "owner")
        self.merge()
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        stories.save(self.address, stories.check(LISTED, "github-projects", ["acme/shop-ios"]))

    def start_cli(self, *argv, answers=None):
        return self.tug(self.ios, "task", "start", *argv, answers=answers)

    def mine(self):
        return [item.record for item in recordstore.read_all(self.address).records]


class ContractTwoStartTests(StartCase):
    def test_a_version_2_team_repo_gets_version_2_records_that_name_tugboat(self):
        from test_init import to_contract_2

        to_contract_2(self)
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        code, out, err = self.start_cli(KEY)
        self.assertEqual((code, err), (0, ""), out)
        claim, event = sorted(self.mine(), key=lambda record: record["schema"])
        self.assertEqual((claim["schema"], claim["tool"], event["schema"], event["tool"]), ("tug.claim/2", "tugboat", "tug.task-event/2", "tugboat"))
        self.assertIn("Held by: pat-dev on pats-macbook (this machine)", brief.build(self.ios, self.address))

    def test_a_version_1_team_repo_keeps_getting_version_1_records(self):
        self.assertEqual(self.start_cli(KEY)[0], 0)
        self.assertEqual(sorted(record["schema"] for record in self.mine()), ["tug.claim/1", "tug.task-event/1"])
        self.assertTrue(all("tool" not in record for record in self.mine()))


class StartTests(StartCase):
    def test_starting_writes_a_claim_and_the_first_event_and_changes_nothing_else(self):
        status_before = self.git(self.ios, "status", "--porcelain")
        code, out, err = self.start_cli(KEY)
        self.assertEqual((code, err), (0, ""), out)
        head = self.git(self.ios, "rev-parse", "HEAD")
        self.assertIn(f"Started {KEY} in this checkout, on work at {head[:12]}.", out)
        self.assertIn("Written on this machine: a claim and the task's first event (2 records). The tracker was not changed.", out)
        self.assertIn("Other machines see the claim once it is published: `tug records publish`.", out)  # an agent's shell is no terminal: nothing is published
        claim, event = sorted(self.mine(), key=lambda record: record["schema"])
        self.assertEqual((claim["schema"], claim["author"], claim["machine"], claim["task"]), ("tug.claim/1", "pat-dev", "pats-macbook", {"tracker": "github-projects", "key": KEY}))
        self.assertEqual((event["step"], event["branch"], event["commit"], event["next_action"]), ("started", "work", head, "Plan the work with the developer."))
        self.assertEqual(event["story"], stories.find(stories.load(self.address), KEY).story)  # the task record the picker gave
        self.assertEqual(self.git(self.ios, "status", "--porcelain"), status_before)
        self.assertEqual(self.git(self.remote, "branch", "--list", "records"), "")  # not published
        text = brief.build(self.ios, self.address)
        self.assertIn("Task: acme/shop-ios#311 - Show the delivery fee", text)
        self.assertIn("Held by: pat-dev on pats-macbook (this machine)", text)

    def test_a_new_branch_carries_uncommitted_changes_and_nothing_is_reset(self):
        (self.ios / "Shop/App.swift").write_text("// my work in progress\n", encoding="utf-8")
        code, out, err = self.start_cli(KEY, "--branch", "feat/fee")
        self.assertEqual((code, err), (0, ""), out)
        self.assertEqual(self.git(self.ios, "symbolic-ref", "--short", "HEAD"), "feat/fee")
        self.assertEqual((self.ios / "Shop/App.swift").read_text(encoding="utf-8"), "// my work in progress\n")
        self.assertEqual([record["branch"] for record in self.mine() if record["schema"] == "tug.task-event/1"], ["feat/fee"])
        code, _, err = self.start_cli(KEY, "--branch", "feat/fee")  # the branch exists now
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(len(self.mine()), 2)

    def test_a_worktree_gets_the_branch_and_tugboat_s_files(self):
        folder = self.tmp / "ios-fee"
        code, out, err = self.start_cli(KEY, "--branch", "feat/fee", "--worktree", os.fspath(folder))
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn(f"Started {KEY} in the new worktree {folder.resolve()}, on feat/fee at", out)
        self.assertEqual(self.git(folder, "symbolic-ref", "--short", "HEAD"), "feat/fee")
        self.assertEqual(self.git(self.ios, "symbolic-ref", "--short", "HEAD"), "work")  # the main checkout is where it was
        self.assertTrue((folder / ".tugboat/state.json").is_file())
        self.assertTrue((folder / ".claude/rules/tugboat.md").is_file())
        self.assertTrue((folder / ".claude/settings.local.json").is_file())
        self.assertEqual(self.git(folder, "status", "--porcelain"), "")  # Git sees none of Tugboat's files there either
        self.assertIn(f"Open the new worktree in your agent tool to work there: {folder.resolve()}", out)
        code, _, err = self.start_cli(KEY, "--worktree", os.fspath(self.tmp / "other"))
        self.assertIn("a worktree needs a branch of its own", err)

    def test_repeated_worktree_start_and_new_chat_resume(self):
        folder = self.tmp / "handover"
        args = (KEY, "--branch", "feat/fee", "--worktree", str(folder), "--session", "first", "--surface", "claude-code")
        for _ in range(2):
            code, out, err = self.start_cli(*args)
            self.assertEqual((code, err), (0, ""), out)
        self.assertEqual(len(self.mine()), 2)
        for _ in range(2):
            code, out, err = self.tug(folder, "task", "resume", KEY, "--session", "second", "--surface", "claude-code")
            self.assertEqual((code, err), (0, ""), out)
        self.assertEqual(sorted(r["session"] for r in self.mine() if "session" in r), ["first", "second"])
        self.assertEqual(len(self.mine()), 3)

    def test_interrupted_start_reuses_claim_and_rejects_unrelated_branch(self):
        self.git(self.ios, "branch", "unrelated")
        write = recordstore.write

        def interrupt_event(address, record):
            if record.get("step") == "started":
                raise InterruptedError
            return write(address, record)

        with mock.patch.object(recordstore, "write", side_effect=interrupt_event):
            with self.assertRaises(InterruptedError):
                taskstart.start(self.ios, self.address, KEY)
        self.assertEqual(len(self.mine()), 1)
        code, out, err = self.start_cli(KEY)
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("Reused the existing claim", out)
        self.assertEqual(len(self.mine()), 2)
        code, _, err = self.start_cli(KEY, "--branch", "unrelated")
        self.assertEqual(code, 1)
        self.assertIn("exists already", err)
        self.assertEqual(len(self.mine()), 2)

    def retry_after_claim(self, folder=None):
        write = recordstore.write

        def interrupt(address, record):
            if record.get("step") == "started":
                raise InterruptedError
            return write(address, record)

        with mock.patch.object(recordstore, "write", side_effect=interrupt):
            with self.assertRaises(InterruptedError):
                taskstart.start(self.ios, self.address, KEY, branch="feat/retry", worktree=folder)
        with mock.patch.object(taskstart, "prepare_workspace", wraps=taskstart.prepare_workspace) as create:
            for _ in range(2):
                taskstart.start(self.ios, self.address, KEY, branch="feat/retry", worktree=folder)
            create.assert_not_called()
        self.assertEqual(len(self.mine()), 2)

    def test_interruption_immediately_after_git_switch(self):
        prepare = taskstart.prepare_workspace

        def after_switch(*args, **kwargs):
            prepare(*args, **kwargs)
            raise InterruptedError

        with mock.patch.object(taskstart, "prepare_workspace", side_effect=after_switch):
            with self.assertRaises(InterruptedError):
                taskstart.start(self.ios, self.address, KEY, branch="feat/early")
        self.assertEqual(self.mine(), [])
        self.assertEqual(self.start_cli(KEY, "--branch", "feat/early")[0], 0)
        self.assertEqual(len(self.mine()), 2)

    def test_retry_on_branch_after_interruption(self):
        self.retry_after_claim()

    def test_retry_in_separate_worktree_after_interruption(self):
        self.retry_after_claim(str(self.tmp / "retry"))

    def test_starting_again_writes_nothing_new(self):
        self.start_cli(KEY)
        code, out, _ = self.start_cli(KEY)
        self.assertEqual(code, 0)
        self.assertIn(f"This machine started {KEY} before; its last step was started", out)
        self.assertEqual(len(self.mine()), 2)

    def test_a_second_machine_is_warned_and_goes_on(self):
        sam = make_key(self.tmp, "sam")
        self.list_key("sam-dev", signing.parse_public_key((self.tmp / "sam.pub").read_text(encoding="utf-8")))
        push_signed(self, at(CLAIM, "2026-12-03T09:00:00Z", "e") | {"task": {"tracker": "github-projects", "key": KEY}, "author": "sam-dev", "machine": "sams-mac"}, sam)
        code, out, err = self.start_cli(KEY)
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("Warning: sam-dev on sams-mac holds this story too, since 3 December 2026, 09:00 UTC. A claim locks nothing: you can go on.", out)
        self.assertIn("Written on this machine: a claim and the task's first event (2 records).", out)
        state = taskstate.load(self.address, {"tracker": "github-projects", "key": KEY}, "acme/shop-ios").state
        self.assertEqual(sorted(claim.author for claim in state.claims), ["pat-dev", "sam-dev"])

    def test_the_developer_at_a_terminal_can_publish_the_claim_at_once(self):
        code, out, err = self.start_cli(KEY, answers=["y"])
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("Published 2 records in the signed commit", out)
        self.assertEqual(len(self.git(self.remote, "ls-tree", "-r", "--name-only", "records").splitlines()), 2)

    def test_what_cannot_be_started_is_refused_and_nothing_is_written(self):
        code, _, err = self.start_cli("acme/shop-ios#999")
        self.assertIn("is not among the kept stories", err)
        self.git(self.clone, "config", "--unset", "user.signingkey")
        code, _, err = self.start_cli(KEY)
        self.assertIn("this machine has no signing key that the team repo lists", err)
        self.assertIn("pass --login ACCOUNT", err)
        self.assertEqual(self.mine(), [])
        code, out, err = self.start_cli(KEY, "--login", "pat-dev")
        self.assertEqual((code, err), (0, ""), out)
        code, _, err = self.start_cli(KEY, "--session", "abc")
        self.assertIn("give --session and --surface together", err)


if __name__ == "__main__":
    unittest.main()
