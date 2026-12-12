import json
import os
import shlex
import sys
from unittest import mock

from tugboat import codexhooks, hook, observed, settingsmerge, setup

from test_taskstart import KEY, StartCase


class GuidedSetupTests(StartCase):
    def setUp(self):
        super().setUp()
        self.bin = self.tmp / "Test tools"
        self.bin.mkdir()
        self.config_file = self.ios / codexhooks.FILE
        self.log = self.tmp / "opened.txt"
        for host in setup.HOSTS.values():
            executable = self.bin / host.program
            executable.write_text('#!/bin/sh\nprintf "%s\\n" "$0" "$PWD" "$@" > "$OPEN_LOG"\n')
            executable.chmod(0o755)
        tug = self.bin / "tug"
        tug.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -m tugboat "$@"\n')
        tug.chmod(0o755)
        env = mock.patch.dict(os.environ, {"PATH": str(self.bin) + os.pathsep + os.environ["PATH"],
                                         "TUG_COMMAND": str(tug), "OPEN_LOG": str(self.log)})
        env.start()
        self.addCleanup(env.stop)

    def test_one_menu_connects_each_host_without_granting_trust(self):
        for number, (surface, host) in enumerate(setup.HOSTS.items(), 1):
            with self.subTest(surface=surface):
                code, out, err = self.tug(self.ios, "setup", answers=[str(number), "y"])
                self.assertEqual((code, err), (0, ""), out)
                self.assertIn(host.review, out)
                self.assertIn("will not grant trust", out)
                self.assertEqual(self.log.read_text().splitlines(), [str(self.bin / host.program), str(self.ios)] +
                                 ([str(self.ios)] if host.program == "code" else []))
                self.log.unlink()
                self.assertTrue(codexhooks.full(self.ios))
        self.assertFalse((self.ios / ".codex/config.toml").exists())

    def test_cancel_or_no_terminal_changes_nothing(self):
        for answers in (["5"], ["1", ""], None):
            result = self.tug(self.ios, "setup", answers=answers)
            self.assertEqual(result[0], 0, result)
        self.assertEqual(self.tug(self.ios, "setup", "codex", "--check", answers=[])[0], 0)
        self.assertFalse(self.config_file.exists())
        self.assertFalse(self.log.exists())

    def test_missing_tool_never_installs_hooks(self):
        (self.bin / "codex").unlink()
        which = setup.shutil.which
        with mock.patch.object(setup.shutil, "which", side_effect=lambda name: None if name == "codex" else which(name)):
            result = self.tug(self.ios, "setup", "codex", answers=[])
        self.assertIn("Cannot find codex", result[2])
        self.assertFalse(self.config_file.exists())

    def test_only_matching_activity_counts_and_no_command_is_saved(self):
        self.assertEqual(self.tug(self.ios, "setup", "claude-code", answers=["yes"])[0], 0)
        def status():
            return self.tug(self.ios, "setup", "claude-code", "--check")[1]
        def mark(name):
            return json.dumps({"session_id": name, "cwd": str(self.ios), "transcript_path": "/unused",
                               "tool_name": "Bash", "tool_input": {"command": "echo unrecorded-test"}})
        hook.session_start(mark("first"))
        hook.pre_tool_use(mark("other"))
        self.assertIn("No matching command", status())
        hook.pre_tool_use(mark("first"))
        self.assertIn("checked a tool call", status())
        self.assertNotIn("unrecorded-test", json.dumps(observed.read(self.ios)))
        self.assertIsNone(hook.pre_compact(mark("first")))
        self.assertNotIn("saved a checkpoint", status())
        self.assertEqual(self.start_cli(KEY, "--session", "first", "--surface", "claude-code")[0], 0)
        self.assertIsNotNone(hook.pre_compact(mark("first")))
        self.assertIn("saved a checkpoint", status())
        hook.session_start(mark("second"))
        self.assertNotIn("checked a tool call", status())
        self.assertNotIn("saved a checkpoint", status())

    def test_disabled_claude_hooks_stay_disabled(self):
        path = self.ios / settingsmerge.SETTINGS_FILE
        data = json.loads(path.read_text())
        data["disableAllHooks"] = True
        saved = json.dumps(data)
        path.write_text(saved)
        for args in (["--check"], []):
            code, out, err = self.tug(self.ios, "setup", "claude-code", *args, answers=["y"])
            self.assertEqual(code, 0 if args else 1)
            self.assertIn("disableAllHooks", out + err)
            self.assertFalse(self.log.exists())
            self.assertEqual(path.read_text(), saved)

    def test_agent_can_only_check(self):
        def call(command):
            return hook.pre_tool_use(json.dumps({"cwd": str(self.ios), "tool_name": "Bash", "tool_input": {"command": command}}))
        self.assertEqual(call("tug setup --check"), "")
        for command in ("tug setup", "tug setup codex", "tug setup --check && tug setup"):
            self.assertEqual(json.loads(call(command))["permissionDecision"], "deny")

    def test_malformed_codex_hook_file_kept_and_tool_not_opened(self):
        self.config_file.parent.mkdir()
        self.config_file.write_text("{")
        self.assertEqual(self.tug(self.ios, "setup", "codex", answers=["yes"])[0], 1)
        self.assertEqual(self.config_file.read_text(), "{")
        self.assertFalse(self.log.exists())
