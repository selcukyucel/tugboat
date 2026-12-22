"""The release command must ignore shell opt-ins for installed coding hosts."""

import importlib.util
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "release.py"


class ReleaseTests(unittest.TestCase):
    def test_check_and_tag_force_offline_tests(self):
        spec = importlib.util.spec_from_file_location("release", SCRIPT)
        release = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(release)
        flags = ("TUG_TEST_HOST_DISCOVERY", "TUG_TEST_COPILOT_SESSION",
                 "TUG_TEST_VSCODE", "TUG_TEST_VSCODE_WORKER")
        for args in (["--check"], []):
            with self.subTest(args=args), patch.object(sys, "argv", [str(SCRIPT), *args]), \
                    patch.dict(os.environ, dict.fromkeys(flags, "1")), \
                    patch.object(release, "git", side_effect=["", "main", "", ""]), \
                    patch.object(release.subprocess, "run") as run, patch("builtins.print"):
                run.return_value.returncode = 0
                self.assertEqual(release.main(), 0)
                run.assert_called_once()
                env = run.call_args.kwargs["env"]
                for flag in flags:
                    self.assertEqual(env[flag], "0")
                    self.assertEqual(os.environ[flag], "1")
                self.assertEqual(env["GIT_TERMINAL_PROMPT"], "0")
                self.assertEqual(env["GIT_ALLOW_PROTOCOL"], "file")
