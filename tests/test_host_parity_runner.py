"""Local checks must never inherit live-host opt-ins or start hosted CI."""
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "tools/host_parity.py"


class RunnerTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("local_host_parity", SCRIPT)
        self.runner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.runner)

    def test_selected_group_forces_offline_environment(self):
        runner = self.runner
        with patch.dict(os.environ, dict.fromkeys(runner.HOST_FLAGS, "1")), \
                patch.object(runner.subprocess, "run") as run, patch("builtins.print"):
            run.return_value.returncode = 0
            self.assertEqual(runner.main(["--group", "contracts"]), 0)
            run.assert_called_once()
            args, kwargs = run.call_args
            self.assertEqual(args[0][1:3], ["-m", "unittest"])
            self.assertIn("test_promptcontracts", args[0])
            self.assertEqual(kwargs["cwd"], runner.ROOT / "tests")
            for name in runner.HOST_FLAGS:
                self.assertEqual(kwargs["env"][name], "0")
                self.assertEqual(os.environ[name], "1")
            self.assertEqual(kwargs["env"]["GIT_ALLOW_PROTOCOL"], "file")
            self.assertEqual(kwargs["env"]["GIT_TERMINAL_PROMPT"], "0")

    def test_failure_stops_remaining_groups(self):
        runner = self.runner
        with patch.object(runner.subprocess, "run") as run, patch("builtins.print"):
            run.return_value.returncode = 1
            self.assertEqual(runner.main(["--group", "contracts", "--group", "files"]), 1)
            run.assert_called_once()

    def test_list_does_not_run_tests_or_require_node(self):
        runner = self.runner
        with patch.object(runner.subprocess, "run") as run, patch.object(runner.shutil, "which") as node, \
                patch("builtins.print"):
            self.assertEqual(runner.main(["--list"]), 0)
            run.assert_not_called()
            node.assert_not_called()

    def test_reviews_require_node_without_launching_a_host(self):
        runner = self.runner
        with patch.object(runner.shutil, "which", return_value=None), \
                patch.object(runner.subprocess, "run") as run, patch("builtins.print"):
            self.assertEqual(runner.main(["--group", "reviews"]), 2)
            run.assert_not_called()

    def test_evaluation_writes_reports_and_compares_only_explicit_baseline(self):
        runner = self.runner
        with tempfile.TemporaryDirectory() as tmp:
            for baseline in (False, True):
                args = ["--group", "evaluation", "--output", tmp]
                if baseline:
                    args.extend(["--baseline", str(Path(tmp) / "baseline.json")])
                with patch.object(runner.shutil, "which", return_value="node"), \
                        patch.object(runner.subprocess, "run") as run, patch("builtins.print"):
                    run.return_value.returncode = 0
                    self.assertEqual(runner.main(args), 0)
                    self.assertEqual(run.call_count, 3)
                    command = run.call_args_list[-1].args[0]
                    self.assertIn("--workers", command)
                    self.assertEqual("--previous" in command, baseline)
                    self.assertTrue((Path(tmp) / "context-evaluation.json").is_file())
                    self.assertTrue((Path(tmp) / "prompt-evaluation.json").is_file())

    def test_failed_evaluation_is_not_reported_as_passed(self):
        runner = self.runner
        with tempfile.TemporaryDirectory() as tmp, patch.object(runner.shutil, "which", return_value="node"), \
                patch.object(runner.subprocess, "run") as run, patch("builtins.print"):
            run.return_value.returncode = 0
            run.side_effect = [type("Result", (), {"returncode": code})() for code in (0, 1)]
            self.assertEqual(runner.main(["--group", "evaluation", "--output", tmp]), 1)
            self.assertEqual(run.call_count, 2)
            self.assertFalse((Path(tmp) / "prompt-evaluation.json").exists())
