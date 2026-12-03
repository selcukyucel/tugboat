import json
import os
import unittest
from unittest import mock

from tugboat import appsync, brief, paths, publish, recordcheck, recordstore, recordverify, signing, sync, taskstate
from tugboat.strict_json import pretty_json

from test_init import TEAM
from test_knowledge import GITHUB_TOKEN
from test_publish import PublishCase
from test_records import CLAIM, EVENT, SUMMARY
from test_recordstore import at
from test_signing import make_key
from test_taskstate import NOW, REPO, TASK


class VerifyCase(PublishCase):
    """Machine A (pat-dev) has published. A seed clone stands in for anybody who pushes to the branch by hand."""

    def setUp(self):
        super().setUp()
        self.sam_key = make_key(self.tmp, "sam")
        self.list_key("sam-dev", signing.parse_public_key((self.tmp / "sam.pub").read_text(encoding="utf-8")))
        (self.claim,) = self.write(CLAIM)
        publish.publish(self.address, publish.plan(self.address))
        self.seed = self.tmp / "seed"
        self.git(self.tmp, "clone", "--quiet", "--branch", "records", os.fspath(self.remote), os.fspath(self.seed))

    def push_by_hand(self, record, *, key=None, message="by hand"):
        """Push one record to GitHub's branch, signed with a key or not signed at all."""
        checked = recordcheck.records.validate_record(record)
        path = recordstore.record_path(checked)
        (self.seed / path).parent.mkdir(parents=True, exist_ok=True)
        (self.seed / path).write_text(pretty_json(checked), encoding="utf-8")
        self.git(self.seed, "pull", "--quiet", "--ff-only", "origin", "records")
        self.git(self.seed, "add", "-A")
        signed = ["-c", "gpg.format=ssh", "-c", f"user.signingkey={key}", "commit", "-S"] if key else ["commit"]
        self.git(self.seed, *signed, "--quiet", "-m", message)
        self.git(self.seed, "push", "--quiet", "origin", "records")
        return path

    def other_machine(self):
        """Stand at a second machine that has synced the team repo."""
        self.use_home("second", TUG_MACHINE="second-mac")
        self.assertTrue(sync.sync_team_repo(self.address).ok)

    def reasons(self):
        return {item.path: item.reason for item in recordverify.load(self.address).unverified}

    def used(self):
        return sorted(item.path for item in recordverify.load(self.address).listing.records)


class FetchTests(VerifyCase):
    def test_another_machine_fetches_the_branch_and_uses_what_it_can_verify(self):
        self.other_machine()
        self.assertFalse(recordstore.folder(self.address).exists())
        fetched = recordverify.fetch(self.address)
        self.assertEqual(fetched, recordverify.Fetched(1, None))
        self.assertEqual(self.used(), [self.claim.path])
        self.assertEqual(self.reasons(), {})
        # Later records come with a fast-forward.
        self.use_home("home")
        (event,) = self.write(at(EVENT, "2026-11-15T10:15:31Z", "b"))
        publish.publish(self.address, publish.plan(self.address))
        self.use_home("second", TUG_MACHINE="second-mac")
        self.assertEqual(recordverify.fetch(self.address), recordverify.Fetched(1, None))
        self.assertEqual(self.used(), sorted((self.claim.path, event.path)))
        self.assertEqual(recordverify.fetch(self.address), recordverify.Fetched(0, None))  # nothing new

    def test_a_machine_whose_push_was_refused_is_not_moved_and_says_so(self):
        (mine,) = self.write(at(EVENT, "2026-11-15T10:15:31Z", "b"))
        hook = self.remote / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\necho 'error: GH006: refused' >&2\nexit 1\n", encoding="utf-8")
        hook.chmod(0o755)
        with self.assertRaises(Exception):
            publish.publish(self.address, publish.plan(self.address), sleep=lambda _: None)
        hook.unlink()
        self.push_by_hand(at(CLAIM, "2026-11-15T10:15:40Z", "e") | {"author": "sam-dev"}, key=self.sam_key)
        fetched = recordverify.fetch(self.address)
        self.assertEqual(fetched.new, 0)
        self.assertIn("this machine has published records that GitHub refused", fetched.note)
        self.assertIn(mine.path, self.used())  # its own record still counts here

    def test_a_team_repo_with_no_records_branch_is_no_problem_and_no_network_is_a_note(self):
        self.other_machine()
        self.git(self.remote, "branch", "-D", "records")
        self.assertEqual(recordverify.fetch(self.address), recordverify.Fetched(0, None))
        os.rename(self.remote, self.tmp / "unplugged.git")
        fetched = recordverify.fetch(self.address)
        self.assertIn("the task records could not be fetched", fetched.note)


class VerifyTests(VerifyCase):
    def test_an_unsigned_record_and_a_record_with_a_mismatched_author_are_shown_as_unverified_and_not_used(self):
        unsigned = self.push_by_hand(at(EVENT, "2026-11-15T10:15:31Z", "b"))
        mismatched = self.push_by_hand(at(EVENT, "2026-11-15T10:15:32Z", "c"), key=self.sam_key)  # pat-dev's name, sam-dev's key
        unlisted = self.push_by_hand(at(EVENT, "2026-11-15T10:15:33Z", "d"), key=make_key(self.tmp, "stranger"))
        self.assertEqual(recordverify.fetch(self.address).new, 3)
        self.assertEqual(
            self.reasons(),
            {
                unsigned: "the commit that published it is not signed",
                mismatched: "its author is pat-dev, and the commit that published it is signed for sam-dev",
                unlisted: "the commit that published it is signed with a key that the team repo's `signers` does not list",
            },
        )
        self.assertEqual(self.used(), [self.claim.path])
        # Not used for resume: the state has the claim only, with no step.
        loaded = taskstate.load(self.address, TASK, REPO, now=NOW)
        self.assertEqual((loaded.state.step, len(loaded.unverified)), (None, 3))
        with mock.patch.dict(os.environ, {"TUG_MACHINE": "pats-macbook"}):
            text = brief.render(brief.choose([loaded.state], brief.Now(REPO, "ios", None, None, None, "pats-macbook")), brief.Now(REPO, "ios", None, None, None, "pats-macbook"))
        self.assertIn("Step reached: none yet.", text)

    def test_a_record_changed_later_by_another_account_is_judged_by_that_change(self):
        path = recordstore.record_path(CLAIM)
        os.chmod(self.seed / path, 0o644)
        self.git(self.seed, "pull", "--quiet", "--ff-only", "origin", "records")
        (self.seed / path).write_text(pretty_json({**CLAIM, "machine": "elsewhere"}), encoding="utf-8")
        self.git(self.seed, "-c", "gpg.format=ssh", "-c", f"user.signingkey={self.sam_key}", "commit", "-S", "--quiet", "-am", "changed")
        self.git(self.seed, "push", "--quiet", "origin", "records")
        recordverify.fetch(self.address)
        self.assertEqual(self.reasons(), {path: "its author is pat-dev, and the commit that published it is signed for sam-dev"})

    def test_a_published_record_with_a_secret_is_not_given_to_the_agent(self):
        path = self.push_by_hand(at(SUMMARY, "2026-11-15T10:15:31Z", "b") | {"summary": f"The CI token is {GITHUB_TOKEN}."}, key=self.key)
        recordverify.fetch(self.address)
        reason = self.reasons()[path]
        self.assertTrue(reason.startswith("its field `summary` holds what looks like a secret (GitHub token). It is not shown to the agent."))
        self.assertIn("so it must be replaced where it is used", reason)
        self.assertNotIn(GITHUB_TOKEN, reason)
        self.assertNotIn(path, self.used())

    def test_the_check_runs_offline_and_each_commit_is_checked_once(self):
        self.push_by_hand(at(EVENT, "2026-11-15T10:15:31Z", "b"), key=self.key)
        recordverify.fetch(self.address)
        os.rename(self.remote, self.tmp / "unplugged.git")  # no network from here on
        calls = []
        real = recordverify.git

        def counted(*args, **kwargs):
            if "--no-walk=unsorted" in args:
                calls.append(args)
            return real(*args, **kwargs)

        with mock.patch.object(recordverify, "git", counted):
            self.assertEqual(len(self.used()), 2)
            self.assertEqual(len(calls), 1)
            self.assertEqual(len(self.used()), 2)
            self.assertEqual(len(calls), 1)  # the second read checks nothing again
        # A new signers file means every commit is checked again: a removed key verifies nothing any more.
        os.rename(self.tmp / "unplugged.git", self.remote)
        text = (self.work / "signers").read_text(encoding="utf-8")
        (self.work / "signers").write_text("\n".join(line for line in text.splitlines() if not line.startswith("pat-dev")) + "\n", encoding="utf-8")
        self.git(self.work, "commit", "--quiet", "-am", "Remove a key")
        self.git(self.work, "push", "--quiet", "origin", "HEAD:main")
        self.assertTrue(sync.sync_team_repo(self.address).ok)
        self.assertEqual(self.used(), [])
        self.assertEqual(set(self.reasons().values()), {"the commit that published it is signed with a key that the team repo's `signers` does not list"})

    def test_a_retired_key_still_verifies_what_it_signed_before_its_end_date(self):
        with mock.patch.dict(os.environ, {"GIT_COMMITTER_DATE": "2026-01-10T10:00:00Z", "GIT_AUTHOR_DATE": "2026-01-10T10:00:00Z"}):
            before = self.push_by_hand(at(EVENT, "2026-11-15T10:15:31Z", "b") | {"author": "sam-dev"}, key=self.sam_key)
        after = self.push_by_hand(at(EVENT, "2026-11-15T10:15:32Z", "c") | {"author": "sam-dev"}, key=self.sam_key)
        text = (self.work / "signers").read_text(encoding="utf-8")
        (self.work / "signers").write_text(text.replace('sam-dev namespaces="git"', 'sam-dev namespaces="git",valid-before="20260601"'), encoding="utf-8")
        self.git(self.work, "commit", "--quiet", "-am", "Retire a key")
        self.git(self.work, "push", "--quiet", "origin", "HEAD:main")
        self.assertTrue(sync.sync_team_repo(self.address).ok)
        recordverify.fetch(self.address)
        self.assertIn(before, self.used())  # signed while the key was valid
        self.assertEqual(self.reasons(), {after: "the commit that published it is signed with a key that the team repo's `signers` does not list"})


class BudgetTests(VerifyCase):
    def test_adding_a_key_checks_nothing_again_and_removing_one_checks_only_its_account(self):
        self.push_by_hand(at(EVENT, "2026-11-15T10:15:31Z", "b") | {"author": "sam-dev"}, key=self.sam_key)
        recordverify.fetch(self.address)
        self.assertEqual(len(self.used()), 2)
        checked = []
        real = recordverify.git

        def counted(*args, **kwargs):
            if "--no-walk=unsorted" in args:
                checked.append(len([arg for arg in args if len(arg) == 40]))
            return real(*args, **kwargs)

        new_key = signing.parse_public_key((make_key(self.tmp, "kim").with_suffix(".pub")).read_text(encoding="utf-8"))
        self.list_key("kim-dev", new_key)
        with mock.patch.object(recordverify, "git", counted):
            self.assertEqual(len(self.used()), 2)
        self.assertEqual(checked, [])  # a new teammate's key changes no verdict
        text = (self.work / "signers").read_text(encoding="utf-8")
        (self.work / "signers").write_text("\n".join(line for line in text.splitlines() if not line.startswith("sam-dev")) + "\n", encoding="utf-8")
        self.git(self.work, "commit", "--quiet", "-am", "Remove sam-dev's key")
        self.git(self.work, "push", "--quiet", "origin", "HEAD:main")
        self.assertTrue(sync.sync_team_repo(self.address).ok)
        with mock.patch.object(recordverify, "git", counted):
            self.assertEqual(self.used(), [self.claim.path])
        self.assertEqual(checked, [1])  # only sam-dev's commit was checked again

    def test_a_session_start_checks_a_few_new_commits_and_sync_checks_the_rest(self):
        paths_ = [self.push_by_hand(at(EVENT, f"2026-11-15T10:2{index}:00Z", "bcd"[index]), key=self.key) for index in range(3)]
        recordverify.fetch(self.address)
        recordverify.paths.record_signatures_file(self.address).unlink(missing_ok=True)  # as on a machine that never checked them
        with mock.patch.object(recordverify, "QUICK_BUDGET", 2):
            quick = recordverify.load(self.address, quick=True)
        self.assertEqual(len(quick.listing.records), 2)  # the two newest commits
        self.assertEqual([item.reason for item in quick.unverified], [recordverify.NOT_CHECKED] * 2)
        self.assertEqual(sorted(self.used()), sorted([self.claim.path, *paths_]))  # a full check takes the rest


class ReportTests(VerifyCase):
    def test_sync_and_status_name_the_records_that_are_not_used(self):
        self.ok(self.ios, "--yes", "--team-repo", TEAM, "--tracker", "github-projects", "--approval", "owner")
        self.merge()
        unsigned = self.push_by_hand(at(EVENT, "2026-11-15T10:15:31Z", "b"))
        report = appsync.render(appsync.run(self.ios, self.address))
        self.assertIn("Task records: 1 new from GitHub.", report)
        self.assertIn("Task records: 1 published record is not used, because it is not verified. `tug records status` says why.", report)
        code, out, err = self.records_cli("status")
        self.assertEqual((code, err), (0, ""))
        self.assertIn(f"Published records not used, because they are not verified: 1.\n  {unsigned}: the commit that published it is not signed", out)


if __name__ == "__main__":
    unittest.main()
