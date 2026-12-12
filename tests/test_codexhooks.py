import json
import os
import re
import shlex
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

import tugboat
from tugboat import codexhooks, doctor, remove

from test_questions import Commands
from test_taskstart import StartCase

OTHER = {"hooks": [{"type": "command", "command": "echo existing"}]}


class CodexHooks(Commands, StartCase):
    def setUp(self):
        super().setUp()
        self.file = self.ios / codexhooks.FILE
        self.program = self.tmp / "Pat's Mac $(false)" / "tug"
        self.program.parent.mkdir()
        self.program.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -m tugboat "$@"\n')
        self.program.chmod(0o755)
        env = mock.patch.dict(os.environ, {"TUG_COMMAND": str(self.program),
                                          "PYTHONPATH": str(Path(tugboat.__file__).resolve().parents[1])})
        env.start()
        self.addCleanup(env.stop)

    def cli(self, action):
        code, out, err = self.tug(self.ios, "codex", action)
        self.assertEqual((code, err), (0, ""), out)
        return out

    def test_session_from_subfolder_syncs_and_reports_open_work(self):
        identifier = self.open_question()
        self.assertIn("/hooks", self.cli("install"))
        self.assertIn(str(self.program), self.cli("status"))
        self.assertTrue(any("Codex SessionStart" in check.text for check in doctor.run(self.ios).checks))
        entry, = json.loads(self.file.read_text())["hooks"]["SessionStart"]
        for event in ("startup", "resume", "clear", "fork"):
            self.assertRegex(event, entry["matcher"])
        self.assertIsNone(re.fullmatch(entry["matcher"], "compact"))
        before = self.file.read_bytes()
        old = self.ios / ".tugboat/state.json"
        old.write_text(json.dumps({**json.loads(old.read_text()), "tool_version": "0.58.0"}))
        hook, = entry["hooks"]
        run = subprocess.run(["/bin/sh", "-c", hook["command"]], cwd=self.ios / "Shop", text=True,
                             input=json.dumps({"source": "startup", "cwd": str(self.ios / "Shop")}),
                             capture_output=True, timeout=hook["timeout"])
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("Tugboat sync report for Codex", run.stdout)
        self.assertIn(identifier, run.stdout)
        self.assertEqual(json.loads(old.read_text())["tool_version"], tugboat.__version__)
        self.assertEqual(before, self.file.read_bytes())
        self.assertEqual(self.git(self.ios, "status", "--porcelain"), "")

    def test_ownership_and_idempotence(self):
        self.file.parent.mkdir()
        existing = {"description": "My settings", "hooks": {"SessionStart": [OTHER], "Stop": [OTHER]}}
        self.file.write_text(json.dumps(existing))
        self.cli("install")
        before = self.file.stat().st_mtime_ns
        self.assertIn("already", self.cli("install"))
        self.assertEqual(before, self.file.stat().st_mtime_ns)
        self.assertEqual(json.loads(self.file.read_text())["hooks"]["SessionStart"][0], OTHER)
        self.cli("remove")
        self.assertEqual(json.loads(self.file.read_text()), existing)
        self.assertIn("not configured", self.cli("status"))
        self.assertIn("No Tugboat", self.cli("remove"))

    def test_repair_keeps_hook_order_and_does_not_overwrite_edits(self):
        self.cli("install")
        config = json.loads(self.file.read_text())
        config["hooks"]["SessionStart"].append(OTHER)
        self.file.write_text(json.dumps(config))
        replacement = self.tmp / "tug"
        self.program.rename(replacement)
        self.assertEqual(self.tug(self.ios, "codex", "status")[0], 1)
        with mock.patch.dict(os.environ, {"TUG_COMMAND": str(replacement)}):
            self.cli("install")
        groups = json.loads(self.file.read_text())["hooks"]["SessionStart"]
        self.assertEqual(groups, [codexhooks.group(str(replacement)), OTHER])
        groups[0]["hooks"][0]["timeout"] = 77
        changed = json.dumps({"hooks": {"SessionStart": groups}})
        self.file.write_text(changed)
        for action in ("install", "remove"):
            self.assertEqual(self.tug(self.ios, "codex", action)[0], 1)
            self.assertEqual(self.file.read_text(), changed)

    def test_remove_app_also_removes_our_hook(self):
        self.cli("install")
        plan = remove.read_plan(self.ios)
        self.assertTrue(plan.codex)
        self.assertIn(codexhooks.FILE, remove.render_plan(plan))
        remove.execute(plan)
        self.assertFalse(self.file.exists())
        self.assertNotIn(codexhooks.FILE, (self.ios / ".git/info/exclude").read_text())

    def test_damaged_tracked_or_redirected_config_stays_untouched(self):
        self.file.parent.mkdir()
        for raw in ("{", '{"hooks":null}', '{"hooks":{"SessionStart":false}}'):
            self.file.write_text(raw)
            self.assertEqual(self.tug(self.ios, "codex", "install")[0], 1)
            self.assertEqual(self.file.read_text(), raw)
        self.file.unlink()
        outside = self.tmp / "foreign"
        outside.write_text("{}")
        self.file.symlink_to(outside)
        self.assertEqual(self.tug(self.ios, "codex", "install")[0], 1)
        self.assertEqual(outside.read_text(), "{}")
        self.file.unlink()
        self.file.write_text("{}")
        self.git(self.ios, "add", "-f", codexhooks.FILE)
        self.assertEqual(self.tug(self.ios, "codex", "install")[0], 1)
        self.assertEqual(self.file.read_text(), "{}")


class CodexFailure(unittest.TestCase):
    def test_failed_sync_does_not_announce_a_current_brief(self):
        entry = codexhooks.group("/usr/bin/false")["hooks"][0]
        run = subprocess.run(["/bin/sh", "-c", entry["command"]], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0)
        self.assertIn("could not finish", run.stdout)
