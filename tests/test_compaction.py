import json
import os
import subprocess
import sys
import time
import unittest

from tugboat import brief, checkrun, hook, hostfiles, publish, recordstore, settingsmerge, taskstate

from test_taskstart import KEY, StartCase

TASK = {"tracker": "github-projects", "key": KEY}


class CompactionTests(StartCase):
    def payload(self, **fields):
        return json.dumps({"cwd": os.fspath(self.ios), "session_id": "s-42", "transcript_path": "/tmp/t.jsonl", **fields})

    def checks_ran(self):
        self.start_cli(KEY)
        time.sleep(0.01)
        checkrun.record(self.ios, self.address, [checkrun.Outcome("build", "passed", None, 3, None), checkrun.Outcome("test", "failed", "1 of 9 failed", 20, None)])

    def checkpoints(self):
        return [item.record for item in recordstore.read_all(self.address).records if item.record["schema"] == "tug.task-event/1" and item.record["step"] == "checkpoint"]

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
        self.start_cli(KEY)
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
        self.assertIn("When the conversation was compacted and no task brief followed, run `tug status`", (self.ios / ".claude/rules/tugboat.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
