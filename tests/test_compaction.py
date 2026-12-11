import json
import os
import subprocess
import sys
import time
import unittest

from tugboat import checkrun, hook, hostfiles, records, recordstore, settingsmerge, stories

from test_taskstart import KEY, LISTED, StartCase

TASK = {"tracker": "github-projects", "key": KEY}


class CompactionTests(StartCase):
    def payload(self, **fields):
        return json.dumps({"cwd": os.fspath(self.ios), "session_id": "s-42", "transcript_path": "/tmp/t.jsonl", **fields})

    def checks_ran(self):
        self.start_chat()
        time.sleep(0.01)
        checkrun.record(self.ios, self.address, [checkrun.Outcome("build", "passed", None, 3, None), checkrun.Outcome("test", "failed", "1 of 9 failed", 20, None)])

    def checkpoints(self):
        return [item.record for item in recordstore.read_all(self.address).records if records.kind_of(item.record) == records.EVENT and item.record["step"] == "checkpoint"]

    def start_chat(self, key=KEY, session="s-42", surface="claude-code"):
        code, out, err = self.start_cli(key, "--session", session, "--surface", surface)
        self.assertEqual((code, err), (0, ""), out)

    def resume_chat(self, key=KEY, session="s-42"):
        code, out, err = self.tug(self.ios, "task", "resume", key, "--session", session, "--surface", "claude-code")
        self.assertEqual((code, err), (0, ""), out)

    def add_story(self):
        other = {**LISTED["stories"][0], "key": "acme/shop-ios#312", "title": "Explain the basket"}
        stories.save(self.address, stories.check({**LISTED, "stories": [*LISTED["stories"], other]}, "github-projects", ["acme/shop-ios"]))
        return other["key"]

    def test_the_hook_saves_a_checkpoint_with_the_full_state_on_the_machine_only(self):
        self.checks_ran()
        path = hook.pre_compact(self.payload(hook_event_name="PreCompact", trigger="auto"))
        (checkpoint,) = self.checkpoints()
        self.assertEqual(path, recordstore.record_path(checkpoint))
        self.assertEqual((checkpoint["state"]["step"], checkpoint["surface"], checkpoint["session"]), ("checks-run", "claude-code", "s-42"))
        self.assertEqual([(item["name"], item["status"]) for item in checkpoint["state"]["results"]], [("build", "passed"), ("test", "failed")])
        self.assertEqual(checkpoint["state"]["story"]["title"], "Show the delivery fee")
        self.assertEqual(checkpoint["next_action"], "Fix what failed, then run the checks again.")
        self.assertIn(path, recordstore.unpublished(self.address))  # saved locally, published only at the next confirmed publish
        self.assertEqual(self.git(self.remote, "branch", "--list", "records"), "")

    def test_a_compacted_session_continues_at_the_right_step(self):
        self.checks_ran()
        hook.pre_compact(self.payload(hook_event_name="PreCompact"))
        output = json.loads(hook.session_start(self.payload(hook_event_name="SessionStart", source="compact")))
        text = output["additionalContext"]
        self.assertEqual(output["hookSpecificOutput"]["additionalContext"], text)
        self.assertTrue(text.startswith("The conversation was compacted. Tugboat gives the task brief again."))
        self.assertIn("Step reached: checks-run", text)
        self.assertIn("- test: failed. 1 of 9 failed", text)
        self.assertIn("Next action: Fix what failed, then run the checks again.", text)
        self.assertNotIn("Tugboat sync report", text)  # no sync after a compaction: it costs time and was done at the start

    def test_with_the_hook_off_the_task_resumes_from_its_last_records(self):
        self.checks_ran()
        text = json.loads(hook.session_start(self.payload(source="compact")))["additionalContext"]
        self.assertIn("Step reached: checks-run", text)
        self.assertEqual(self.checkpoints(), [])

    def test_nothing_is_saved_without_a_task_and_the_hook_never_blocks(self):
        self.assertIsNone(hook.pre_compact(self.payload()))
        self.assertIsNone(hook.pre_compact(json.dumps({"cwd": os.fspath(self.tmp)})))  # not a Tugboat repo
        self.assertIsNone(hook.pre_compact("not json"))
        self.start_chat()
        self.assertIsNotNone(hook.pre_compact(self.payload()))  # a started task has a step to save
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
        done = subprocess.run([sys.executable, "-m", "tugboat", "hook", "pre-compact"], input="{broken", capture_output=True, text=True, env=env, cwd=self.ios, timeout=60, check=False)
        self.assertEqual((done.returncode, done.stdout), (0, ""))

    def test_the_hook_is_installed_and_does_not_block_on_failure(self):
        settings = json.loads((self.ios / settingsmerge.SETTINGS_FILE).read_text(encoding="utf-8"))
        entries = settings["hooks"]["PreCompact"]
        self.assertEqual(len(entries), 1)
        (command,) = entries[0]["hooks"]
        self.assertTrue(command["command"].endswith("tug hook pre-compact"))
        self.assertEqual(command["timeout"], 10)
        self.assertNotIn("onFailure", command)
        self.assertIn("PreCompact", [spec.event for spec in hostfiles.HOOKS])
        self.assertIn("For an authorized development task, run `tug status` if no task brief followed compaction.", (self.ios / ".claude/rules/tugboat.md").read_text(encoding="utf-8"))

    def test_an_unrelated_chat_does_not_checkpoint_an_existing_task(self):
        self.checks_ran()
        before = self.mine()
        self.assertIsNone(hook.pre_compact(self.payload(session_id="design-discussion")))
        hook.session_start(self.payload(session_id="design-discussion", source="compact"))
        self.assertEqual(self.mine(), before)

    def test_missing_invalid_or_other_surface_identities_do_not_checkpoint(self):
        self.checks_ran()
        for session in (None, "", " ", "unknown", 42, "s-42\n", "x" * 201):
            with self.subTest(session=session):
                self.assertIsNone(hook.pre_compact(self.payload(session_id=session)))
        self.assertIsNone(hook.pre_compact(self.payload(transcript_path=None)))
        self.assertEqual(self.checkpoints(), [])

    def test_a_terminal_start_or_check_report_does_not_bind_a_chat(self):
        self.start_cli(KEY)
        checkrun.record(self.ios, self.address, [checkrun.Outcome("build", "passed", None, 1, None)], session="s-42", surface="claude-code")
        self.assertIsNone(hook.pre_compact(self.payload()))
        self.assertEqual(self.checkpoints(), [])

    def test_resuming_a_held_task_links_the_new_chat_and_keeps_the_step(self):
        self.checks_ran()
        self.assertIsNone(hook.pre_compact(self.payload(session_id="new-chat")))
        before = len(self.mine())
        self.resume_chat(session="new-chat")
        self.assertEqual(len(self.mine()), before + 1)
        self.assertIsNotNone(hook.pre_compact(self.payload(session_id="new-chat")))
        (checkpoint,) = self.checkpoints()
        self.assertEqual(checkpoint["state"]["step"], "checks-run")
        self.assertEqual(checkpoint["session"], "new-chat")

    def test_starting_an_existing_task_links_the_new_chat(self):
        self.checks_ran()
        before = len(self.mine())
        self.start_chat(session="new-chat")
        self.assertEqual(len(self.mine()), before + 1)
        self.assertIsNotNone(hook.pre_compact(self.payload(session_id="new-chat")))
        self.assertEqual(self.checkpoints()[0]["state"]["step"], "checks-run")

    def test_other_chats_tasks_cannot_replace_this_chats_task(self):
        self.start_chat()
        other = self.add_story()
        self.start_chat(other, "other-chat")
        self.assertIsNotNone(hook.pre_compact(self.payload()))
        self.assertEqual(self.checkpoints()[0]["task"]["key"], KEY)

    def test_switching_tasks_in_one_chat_uses_the_latest_explicit_task(self):
        self.start_chat()
        other = self.add_story()
        self.start_chat(other)
        self.resume_chat(KEY)
        self.assertIsNotNone(hook.pre_compact(self.payload()))
        self.assertEqual(self.checkpoints()[0]["task"]["key"], KEY)

    def test_releasing_the_latest_task_does_not_fall_back_to_an_older_task(self):
        self.start_chat()
        other = self.add_story()
        self.start_chat(other)
        code, out, err = self.tug(self.ios, "task", "release", other, "--reason", "Finished.", "--next", "Review it.")
        self.assertEqual((code, err), (0, ""), out)
        self.assertIsNone(hook.pre_compact(self.payload()))
        self.start_chat(other, "other-chat")
        self.assertIsNone(hook.pre_compact(self.payload()))

    def test_switching_branches_does_not_checkpoint_the_previous_branch(self):
        self.start_chat()
        self.git(self.ios, "switch", "--quiet", "-c", "discussion")
        self.assertIsNone(hook.pre_compact(self.payload()))

    def test_contract_two_records_bind_the_chat_too(self):
        from test_init import to_contract_2

        to_contract_2(self)
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        self.start_chat()
        self.assertIsNotNone(hook.pre_compact(self.payload()))
        self.assertEqual(self.checkpoints()[0]["schema"], "tug.task-event/2")


if __name__ == "__main__":
    unittest.main()
