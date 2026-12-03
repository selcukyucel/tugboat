import os
import subprocess
import sys
import unittest
from unittest import mock

from tugboat import paths, pretool, publish, recordcheck, recordstore, signing, sync
from tugboat.errors import TugError

from test_init import TEAM, InitCase
from test_knowledge import GITHUB_TOKEN
from test_records import CHECKS_REPORT, CLAIM, EVENT, SUMMARY
from test_recordstore import at
from test_signing import make_key


class PublishCase(InitCase):
    """A machine that has synced the team repo, with a signing key that the team repo lists for pat-dev."""

    def setUp(self):
        super().setUp()
        self.assertTrue(sync.sync_team_repo(self.address).ok)
        self.clone = paths.team_repo_clone(self.address)
        self.store = recordstore.folder(self.address)
        self.key = make_key(self.tmp, "pat")
        self.list_key("pat-dev", signing.use_key(self.clone, os.fspath(self.key)))

    def list_key(self, login, key):
        """A person merges the pull request that adds a key."""
        text = (self.work / "signers").read_text(encoding="utf-8")
        (self.work / "signers").write_text(signing.with_signer(text, login, key), encoding="utf-8")
        self.git(self.work, "commit", "--quiet", "-am", f"Add a signing key of {login}")
        self.git(self.work, "push", "--quiet", "origin", "HEAD:main")
        self.assertTrue(sync.sync_team_repo(self.address).ok)

    def write(self, *records):
        return [recordcheck.write(self.address, record, keep=True) for record in records]

    def on_branch(self):
        """The record files on GitHub's `records` branch."""
        listed = self.git(self.remote, "ls-tree", "-r", "--name-only", "records")
        return sorted(line for line in listed.splitlines() if line)

    def signatures(self):
        """Each commit of GitHub's `records` branch, newest first: whether its signature is good, and the account it is good for."""
        allowed = self.tmp / "allowed"
        allowed.write_text(self.git(self.remote, "show", "main:signers") + "\n", encoding="utf-8")
        shown = self.git(self.remote, "-c", f"gpg.ssh.allowedSignersFile={allowed}", "log", "--format=%G?|%GS|%P", "records")
        return [line.split("|") for line in shown.splitlines()]

    def records_cli(self, *argv, answers=None):
        return self.tug(self.ios, "records", *argv, "--team-repo", TEAM, answers=answers)


class PublishTests(PublishCase):
    def test_the_first_publish_starts_the_branch_with_one_signed_commit_and_holds_back_what_fails(self):
        claim, event = self.write(CLAIM, at(EVENT, "2026-11-15T10:15:31Z", "b"))
        (held,) = self.write(at(SUMMARY, "2026-11-15T10:15:32Z", "c") | {"summary": f"The CI token is {GITHUB_TOKEN}."})
        found = publish.plan(self.address)
        self.assertEqual((found.ready, found.stop, found.login), ((claim, event), None, "pat-dev"))
        self.assertEqual([item.path for item in found.held], [held.path])
        done = publish.publish(self.address, found)
        self.assertEqual((done.files, done.tries), (tuple(sorted((claim.path, event.path))), 1))
        self.assertEqual(self.on_branch(), sorted((claim.path, event.path)))
        self.assertEqual(self.signatures(), [["G", "pat-dev", ""]])  # one commit, signed with the key that signers gives to pat-dev
        self.assertEqual(recordstore.unpublished(self.address), (held.path,))  # the held record stays, new and untracked
        self.assertEqual(self.git(self.remote, "log", "-1", "--format=%s", "records"), "Add 2 task records")
        again = publish.plan(self.address)
        self.assertEqual((again.ready, again.pending), ((), ()))

    def test_a_later_publish_adds_one_commit_on_top(self):
        self.write(CLAIM)
        publish.publish(self.address, publish.plan(self.address))
        (event,) = self.write(at(EVENT, "2026-11-15T10:15:31Z", "b"))
        publish.publish(self.address, publish.plan(self.address))
        self.assertIn(event.path, self.on_branch())
        self.assertEqual([(state, account) for state, account, _ in self.signatures()], [("G", "pat-dev"), ("G", "pat-dev")])

    def test_when_another_machine_pushes_first_this_one_goes_again_on_top_and_signs_again(self):
        self.write(CLAIM)
        publish.publish(self.address, publish.plan(self.address))
        (mine,) = self.write(at(EVENT, "2026-11-15T10:15:31Z", "b"))
        # Another machine pushes between this machine's fetch and its push.
        other = self.tmp / "other-machine"
        self.git(self.tmp, "clone", "--quiet", "--branch", "records", os.fspath(self.remote), os.fspath(other))
        theirs = recordstore.record_path(at(CLAIM, "2026-11-15T10:15:33Z", "d"))
        real_push = publish._push
        calls = []

        def push_after_them(store):
            if not calls:
                (other / theirs).parent.mkdir(parents=True, exist_ok=True)
                (other / theirs).write_text("{}", encoding="utf-8")
                self.git(other, "add", "-A")
                self.git(other, "commit", "--quiet", "-m", "theirs")
                self.git(other, "push", "--quiet", "origin", "records")
            calls.append(store)
            return real_push(store)

        naps = []
        with mock.patch.object(publish, "_push", push_after_them):
            done = publish.publish(self.address, publish.plan(self.address), sleep=naps.append)
        self.assertEqual((done.tries, len(naps)), (2, 1))
        self.assertEqual(set(self.on_branch()), {CLAIM_PATH(), mine.path, theirs})
        states = self.signatures()
        self.assertEqual(states[0][:2], ["G", "pat-dev"])  # put on top of theirs and signed again
        self.assertTrue(all(len(parents.split()) <= 1 for _, _, parents in states))  # no merge commit: one straight line

    def test_two_machines_that_publish_at_the_same_moment_both_succeed(self):
        machines = {}
        for name, login in (("home", "pat-dev"), ("second", "sam-dev")):
            self.use_home(name)
            self.assertTrue(sync.sync_team_repo(self.address).ok)
            key = make_key(self.tmp, f"key-{name}")
            public = signing.use_key(paths.team_repo_clone(self.address), os.fspath(key))
            self.list_key(login, public)
            for index in range(3):
                record = at(EVENT, f"2026-11-15T10:2{index}:0{len(machines)}Z", "ab"[len(machines)]) | {"author": login, "machine": f"{name}-mac"}
                recordcheck.write(self.address, record)
            machines[name] = dict(os.environ)
        self.assertEqual(len(machines["home"]), len(machines["home"]))
        runs = [
            subprocess.Popen([sys.executable, "-m", "tugboat", "records", "publish", "--yes", "--team-repo", TEAM], env=env, cwd=self.tmp, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            for env in machines.values()
        ]
        results = [run.communicate(timeout=120) + (run.returncode,) for run in runs]
        for out, err, code in results:
            self.assertEqual((code, err), (0, ""), out)
            self.assertIn("Published 3 records to the `records` branch of acme/team", out)
        self.assertEqual(len(self.on_branch()), 6)
        states = self.signatures()
        self.assertEqual(sorted(account for _, account, _ in states), ["pat-dev", "sam-dev"])
        self.assertEqual({state for state, _, _ in states}, {"G"})
        self.assertTrue(all(len(parents.split()) <= 1 for _, _, parents in states))

    def test_a_record_whose_author_is_another_account_is_held_back(self):
        (theirs,) = self.write(CLAIM | {"author": "sam-dev"})
        found = publish.plan(self.address)
        self.assertEqual(found.ready, ())
        self.assertEqual([(item.path, item.reasons[0][:64]) for item in found.held], [(theirs.path, "its author is sam-dev, and this machine's key signs for pat-dev.")])

    def test_nothing_is_published_without_a_listed_key_or_from_a_tool_below_the_minimum(self):
        self.write(CLAIM)
        with mock.patch.object(publish, "_approved_minimum", return_value="9.9.9"):
            found = publish.plan(self.address)
        self.assertRegex(found.stop, r"^this project needs tug 9\.9\.9 or newer, and this is .*\. Update it with `tug update`\. The records stay on this machine until then$")
        with self.assertRaisesRegex(TugError, "nothing was published, because this project needs tug 9.9.9"):
            publish.publish(self.address, found)
        self.git(self.clone, "config", "--unset", "user.signingkey")
        self.assertIn("this machine has no signing key for the team repo", publish.plan(self.address).stop)
        signing.use_key(self.clone, os.fspath(make_key(self.tmp, "unlisted")))
        self.assertIn("this machine's signing key is not in the team repo's `signers` yet. `tug signing propose`", publish.plan(self.address).stop)
        self.assertEqual(self.git(self.remote, "branch", "--list", "records"), "")  # GitHub has no records branch

    def test_a_push_that_github_refuses_keeps_the_records_and_the_next_publish_pushes_them(self):
        claim, event = self.write(CLAIM, at(EVENT, "2026-11-15T10:15:31Z", "b"))
        hook = self.remote / "hooks" / "pre-receive"
        hook.write_text(
            "#!/bin/sh\n"
            'echo "error: GH006: Protected branch update failed for refs/heads/records." >&2\n'
            'echo "error: Commits must have verified signatures." >&2\n'
            "exit 1\n",
            encoding="utf-8",
        )
        hook.chmod(0o755)
        with self.assertRaises(TugError) as raised:
            publish.publish(self.address, publish.plan(self.address), sleep=lambda _: None)
        self.assertIn("GitHub refused the push: error: GH006: Protected branch update failed for refs/heads/records. error: Commits must have verified signatures.", str(raised.exception))
        self.assertIn("The records are committed on this machine, and the next `tug records publish` pushes them", str(raised.exception))
        self.assertEqual(recordstore.unpublished(self.address), tuple(sorted((claim.path, event.path))))  # committed here, not on GitHub
        with self.assertRaisesRegex(TugError, "is not an unpublished record"):
            recordcheck.discard(self.address, claim.path)  # a committed record is never discarded
        hook.unlink()
        found = publish.plan(self.address)
        self.assertEqual((found.ready, found.pending), ((), tuple(sorted((claim.path, event.path)))))
        done = publish.publish(self.address, found)
        self.assertEqual(self.on_branch(), sorted((claim.path, event.path)))
        self.assertEqual(done.files, tuple(sorted((claim.path, event.path))))
        self.assertEqual(recordstore.unpublished(self.address), ())

    def test_a_published_record_that_was_changed_here_stops_publishing(self):
        (claim,) = self.write(CLAIM)
        publish.publish(self.address, publish.plan(self.address))
        os.chmod(self.store / claim.path, 0o644)
        (self.store / claim.path).write_text("{}", encoding="utf-8")
        self.write(at(EVENT, "2026-11-15T10:15:31Z", "b"))
        stop = publish.plan(self.address).stop
        self.assertIn(f"published records were changed or deleted on this machine: {claim.path}. A record is never edited.", stop)
        self.assertIn("restore --source=HEAD --staged --worktree -- .", stop)


def CLAIM_PATH():
    return recordstore.record_path(CLAIM)


class CommandTests(PublishCase):
    def test_an_unconfirmed_record_stays_local(self):
        (claim,) = self.write(CLAIM)
        code, out, err = self.records_cli("publish")  # no terminal, no --yes
        self.assertEqual(code, 1)
        self.assertIn("publishing needs the developer to confirm it", err)
        self.assertIn("Ready to publish: 1\n  acme/shop-ios#311: 1 record (1 claim)", out)
        code, out, err = self.records_cli("publish", answers=["n"])
        self.assertIn("stopped. Nothing was published. The records stay on this machine.", err)
        self.assertEqual(self.git(self.remote, "branch", "--list", "records"), "")
        self.assertEqual(recordstore.unpublished(self.address), (claim.path,))
        code, out, err = self.records_cli("publish", answers=["y"])
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("Published 1 record to the `records` branch of acme/team, in the signed commit", out)
        self.assertEqual(self.on_branch(), [claim.path])

    def test_status_lists_what_is_ready_and_what_is_held_back(self):
        self.write(CLAIM, at(CHECKS_REPORT, "2026-11-15T10:15:31Z", "b"))
        (held,) = self.write(at(SUMMARY, "2026-11-15T10:15:32Z", "c") | {"summary": f"The CI token is {GITHUB_TOKEN}."})
        code, out, err = self.records_cli("status")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(
            out,
            "Task records on this machine for acme/team that are not published yet:\n"
            "Ready to publish: 2\n"
            "  acme/shop-ios#311: 2 records (1 checks report, 1 claim)\n"
            "Held back: 1. They stay on this machine.\n"
            f"  {held.path}: its field `summary` holds what looks like a secret (GitHub token)\n"
            "`tug records publish` publishes them after you confirm. They are signed with this machine's key, for the GitHub account pat-dev.\n",
        )
        self.assertNotIn(GITHUB_TOKEN, out)

    def test_discard_needs_the_developer_at_a_terminal(self):
        (held,) = self.write(at(SUMMARY, "2026-11-15T10:15:32Z", "c") | {"summary": f"The CI token is {GITHUB_TOKEN}."})
        code, _, err = self.records_cli("discard", held.path)
        self.assertEqual(code, 1)
        self.assertIn("discarding a record needs the developer to confirm it in a terminal. Nothing was deleted.", err)
        code, out, err = self.records_cli("discard", held.path, answers=["y"])
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("Held back because its field `summary` holds what looks like a secret (GitHub token).", out)
        self.assertFalse((self.store / held.path).exists())


class CheckBeforeActionTests(unittest.TestCase):
    def decide(self, command, surface="claude"):
        payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": "/tmp"}
        if surface == "claude":
            payload["transcript_path"] = "/tmp/t.jsonl"
        compiled = mock.Mock()
        return pretool.decide(payload, mock.Mock(), compiled, lambda folder: None)

    def test_publishing_asks_the_developer_on_claude_code_and_is_refused_on_copilot(self):
        for command in ("tug records publish --yes", "cd app && /Users/pat/.local/bin/tug records publish --yes --team-repo x"):
            with self.subTest(command=command):
                asked = self.decide(command)
                self.assertEqual(asked.action, pretool.ASK)
                self.assertIn("The developer confirms it.", asked.reason)
                refused = self.decide(command, surface="copilot")
                self.assertEqual(refused.action, pretool.DENY)
                self.assertIn("by running it in a terminal", refused.reason)

    def test_discarding_is_refused_everywhere_and_status_is_allowed(self):
        for surface in ("claude", "copilot"):
            self.assertEqual(self.decide("tug records discard jira/SHOP-1/x.json", surface).action, pretool.DENY)
            self.assertEqual(self.decide("tug records status", surface).action, pretool.ALLOW)
        self.assertEqual(self.decide("echo 'tug records publish'").action, pretool.ALLOW)  # words in a string run nothing


if __name__ == "__main__":
    unittest.main()
