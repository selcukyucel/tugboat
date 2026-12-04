import json
import os
import unittest

from tugboat import agentlines, checkrun, hook, recordstore

from test_taskstart import KEY, StartCase


class CountTests(unittest.TestCase):
    def test_each_tool_s_write_is_counted_by_file(self):
        for name, tool_input, expected in (
            ("a new file (Claude Code)", {"file_path": "/r/Shop/Fee.swift", "content": "let a = 1\n\nlet b = 2\nlet c = 3\n"}, {"/r/Shop/Fee.swift": 3}),
            ("an edit counts only its new lines", {"file_path": "Shop/Fee.swift", "old_string": "let a = 1\nlet b = 2", "new_string": "let a = 1\nlet b = 3\nlet c = 4"}, {"Shop/Fee.swift": 2}),
            ("several edits in one call", {"file_path": "A.swift", "edits": [{"old_string": "x", "new_string": "x\ny"}, {"old_string": "", "new_string": "z"}]}, {"A.swift": 2}),
            ("a new file (VS Code)", {"path": "/r/A.swift", "file_text": "one\ntwo\n"}, {"/r/A.swift": 2}),
            ("a patch (Copilot)", "*** Begin Patch\n*** Update File: A.swift\n@@\n-old\n+new\n+newer\n*** Add File: B.swift\n+b\n*** End Patch", {"A.swift": 2, "B.swift": 1}),
            ("a patch inside a field", {"input": "*** Begin Patch\n*** Add File: C.swift\n+c1\n+c2\n*** End Patch"}, {"C.swift": 2}),
            ("an edit that only removes", {"file_path": "A.swift", "old_string": "a\nb", "new_string": "a"}, {}),
            ("a read", {"file_path": "A.swift"}, {}),
        ):
            with self.subTest(name=name):
                self.assertEqual(agentlines.counts(tool_input), expected)


class HookTests(StartCase):
    def call(self, tool_name, tool_input, *, claude=True, session="session-1"):
        payload = {"tool_name": tool_name, "tool_input": tool_input, "cwd": os.fspath(self.ios), "session_id": session, "hook_event_name": "PreToolUse"}
        if claude:
            payload["transcript_path"] = "/tmp/transcript.jsonl"
        return hook.pre_tool_use(json.dumps(payload))

    def kept(self):
        return agentlines._read(self.ios)

    def test_an_allowed_write_is_counted_with_its_tool_and_session(self):
        self.assertEqual(self.call("Write", {"file_path": os.fspath(self.ios / "Shop/Fee.swift"), "content": "let fee = 1\nlet total = 2\n"}), "")
        self.assertEqual(self.call("Edit", {"file_path": "Shop/Fee.swift", "old_string": "let fee = 1", "new_string": "let fee = 2\nlet tax = 3"}), "")
        self.assertEqual(self.kept(), {"claude-code": {"session": "session-1", "files": {"Shop/Fee.swift": 4}}})
        self.call("Edit", {"filePath": os.fspath(self.ios / "Shop/App.swift"), "newString": "x"}, claude=False, session="copilot-9")
        self.assertEqual(self.kept()["copilot-cli"], {"session": "copilot-9", "files": {"Shop/App.swift": 1}})

    def test_what_is_denied_asked_about_or_done_in_a_shell_is_not_counted(self):
        from test_knowledge import GITHUB_TOKEN

        denied = self.call("Write", {"file_path": os.fspath(self.ios / "Shop/Key.swift"), "content": f"let key = \"{GITHUB_TOKEN}\"\n"})
        self.assertIn("deny", denied)
        asked = self.call("Edit", {"file_path": os.fspath(self.ios / ".tugboat/team/policies/README.md"), "old_string": "a", "new_string": "b"})
        self.assertIn('"ask"', asked)
        self.call("Bash", {"command": "printf 'a\\nb\\n' > Shop/Gen.swift"})
        self.call("Write", {"file_path": os.fspath(self.ios / ".tugboat/capture/knowledge/note.md"), "content": "a draft\n"})  # Tugboat's own folder
        self.assertEqual(self.kept(), {})


class EventTests(StartCase):
    def write_as_agent(self, path, text):
        (self.ios / path).parent.mkdir(parents=True, exist_ok=True)
        payload = {"tool_name": "Write", "tool_input": {"file_path": os.fspath(self.ios / path), "content": text}, "cwd": os.fspath(self.ios), "session_id": "s-7", "transcript_path": "/tmp/t.jsonl"}
        self.assertEqual(hook.pre_tool_use(json.dumps(payload)), "")
        (self.ios / path).write_text(text, encoding="utf-8")

    def event(self):
        events = [item.record for item in recordstore.read_all(self.address).records if item.record["schema"] == "tug.task-event/1" and item.record["step"] == "checks-run"]
        return events[-1]

    def record(self):
        outcomes = [checkrun.Outcome("build", "passed", None, 3, None)]
        return checkrun.record(self.ios, self.address, outcomes)

    def test_an_event_for_an_agent_edit_holds_the_surface_and_a_line_count_per_file(self):
        self.write_as_agent("Shop/Fee.swift", "let fee = 1\nlet total = 2\n")  # before the task: not the task's
        self.start_cli(KEY)
        self.write_as_agent("Shop/Fee.swift", "let fee = 1\nlet total = 2\nlet tax = 3\n")
        self.write_as_agent("Shop/Tax.swift", "let rate = 20\n")
        (self.ios / ".gitignore").write_text("build/\n", encoding="utf-8")
        self.write_as_agent("build/out.txt", "generated\n")  # Git ignores it
        self.git(self.ios, "add", "-A")
        self.git(self.ios, "commit", "--quiet", "-m", "Add the fee and the tax")
        self.assertTrue(self.record().startswith("Recorded for"))
        event = self.event()
        self.assertEqual(event["agent"], {"produced": True, "files": [{"path": "Shop/Fee.swift", "lines": 3}, {"path": "Shop/Tax.swift", "lines": 1}]})
        self.assertEqual((event["surface"], event["session"]), ("claude-code", "s-7"))
        self.assertEqual(agentlines._read(self.ios), {})  # the next event counts from here

    def test_a_hand_edit_is_not_counted_as_the_agent_s(self):
        self.start_cli(KEY)
        (self.ios / "Shop/App.swift").write_text("// written by the developer in Xcode\nlet a = 1\n", encoding="utf-8")
        self.git(self.ios, "commit", "--quiet", "-am", "By hand")
        self.record()
        event = self.event()
        self.assertEqual(event["agent"], {"produced": False, "files": []})
        self.assertEqual((event["surface"], event["session"]), (None, None))


if __name__ == "__main__":
    unittest.main()
