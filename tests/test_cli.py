import ast
import contextlib
import io
import os
import subprocess
import sys
import tomllib
import unittest
from pathlib import Path
from unittest import mock

import tugboat
from tugboat import cli
from tugboat.errors import EXIT_ERROR, EXIT_NOT_BUILT, EXIT_OK, DataError

SRC = Path(tugboat.__file__).resolve().parents[1]


def run(*argv):
    """Run the command in this process. Return (exit code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = cli.main(list(argv))
        except SystemExit as stop:  # argparse exits by itself for --version and usage errors
            code = stop.code
    return code, out.getvalue(), err.getvalue()


class VersionCommandTests(unittest.TestCase):
    def test_version_prints_only_the_version(self):
        code, out, err = run("version")
        self.assertEqual((code, out, err), (EXIT_OK, tugboat.__version__ + "\n", ""))

    def test_version_flag_names_the_command(self):
        code, out, _ = run("--version")
        self.assertEqual((code, out), (0, f"tug {tugboat.__version__}\n"))

    def test_runs_as_a_module_in_a_new_process(self):
        env = {**os.environ, "PYTHONPATH": os.fspath(SRC)}
        done = subprocess.run(
            [sys.executable, "-m", "tugboat", "version"], capture_output=True, text=True, env=env, check=False
        )
        self.assertEqual((done.returncode, done.stdout.strip()), (0, tugboat.__version__))


class FeedbackCommandTests(unittest.TestCase):
    def test_feedback_links_open_the_matching_repository_forms_even_if_the_browser_fails(self):
        skill = (SRC / "tugboat/skills/tug-feedback/SKILL.md").read_text()
        for kind, template in (("bug", "bug_report.yml"), ("improvement", "improvement_request.yml"),
                               ("general", "general_feedback.yml")):
            with self.subTest(kind=kind), mock.patch("tugboat.feedback.webbrowser.open", return_value=False) as opened:
                code, out, err = run("feedback", kind)
                url = f"https://github.com/selcukyucel/tugboat/issues/new?template={template}"
                self.assertEqual((code, err), (EXIT_OK, ""))
                opened.assert_called_once_with(url)
                self.assertIn(url, out)
                self.assertTrue((SRC.parent / ".github/ISSUE_TEMPLATE" / template).is_file())
                self.assertIn(url, skill)

    def test_feedback_rejects_arbitrary_destinations_and_draft_text(self):
        with mock.patch("tugboat.feedback.webbrowser.open") as opened:
            self.assertEqual(run("feedback", "https://example.com")[0], 2)
            self.assertEqual(run("feedback", "bug", "draft text")[0], 2)
            opened.assert_not_called()

    def test_feedback_opens_the_public_forms(self):
        with mock.patch("tugboat.feedback.webbrowser.open", return_value=True):
            code, out, err = run("feedback")

        self.assertEqual((code, err), (EXIT_OK, ""))
        self.assertIn("Opened the Tugboat feedback forms", out)


class DispatchTests(unittest.TestCase):
    def test_no_command_prints_help_that_lists_every_command(self):
        code, out, _ = run()
        self.assertEqual(code, EXIT_OK)
        for command in cli.COMMANDS:
            self.assertIn(command.name, out)

    def test_an_unknown_command_is_a_usage_error_with_the_deny_code(self):
        code, _, err = run("launch")
        self.assertEqual(code, 2)
        self.assertIn("invalid choice", err)

    def test_a_planned_command_says_it_is_not_built_and_does_nothing(self):
        planned = [command.name for command in cli.COMMANDS if command.handler is None]
        self.assertEqual(planned, [])  # every command in the README is built
        commands = (*cli.COMMANDS, cli.Command("later", "A command still to come"))
        with mock.patch.object(cli, "COMMANDS", commands):
            for name in ["later"]:
                with self.subTest(name=name):
                    code, out, err = run(name, "--anything", "extra")
                    self.assertEqual((code, out), (EXIT_NOT_BUILT, ""))
                    self.assertIn(f"'{name}' is not built yet", err)

    def test_command_names_are_unique(self):
        names = [command.name for command in cli.COMMANDS]
        self.assertEqual(len(names), len(set(names)))


class ErrorHandlingTests(unittest.TestCase):
    def patched(self, handler):
        commands = (cli.Command("version", "Print the installed version", handler),)
        return mock.patch.object(cli, "COMMANDS", commands)

    def test_a_known_error_is_one_line_with_no_trace(self):
        def fail(_args):
            raise DataError("profile is missing fields: tracker")

        with self.patched(fail):
            code, out, err = run("version")
        self.assertEqual((code, out, err), (EXIT_ERROR, "", "tug: profile is missing fields: tracker\n"))

    def test_an_unexpected_error_is_reported_without_a_trace(self):
        def crash(_args):
            raise RuntimeError("boom")

        with self.patched(crash), mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TUG_DEBUG", None)
            code, _, err = run("version")
        self.assertEqual(code, EXIT_ERROR)
        self.assertIn("tug: internal error: RuntimeError: boom", err)
        self.assertNotIn("Traceback", err)

    def test_debug_mode_shows_the_trace(self):
        def crash(_args):
            raise RuntimeError("boom")

        with self.patched(crash), mock.patch.dict(os.environ, {"TUG_DEBUG": "1"}):
            _, _, err = run("version")
        self.assertIn("Traceback", err)


class PackagingTests(unittest.TestCase):
    def test_package_data_covers_the_starter_and_skills(self):
        root = Path(__file__).resolve().parents[1]
        metadata = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
        patterns = metadata["tool"]["setuptools"]["package-data"]["tugboat"]
        package = root / "src" / "tugboat"
        included = {path for pattern in patterns for path in package.glob(pattern)}
        for folder in ("starter", "skills"):
            for path in (package / folder).rglob("*"):
                if path.is_file() and not path.name.startswith(".") and "__pycache__" not in path.parts:
                    self.assertIn(path, included, path.relative_to(package))

    def test_the_package_imports_nothing_outside_the_standard_library(self):
        allowed = set(sys.stdlib_module_names) | {"tugboat"}
        files = sorted((SRC / "tugboat").rglob("*.py"))
        self.assertTrue(files)
        for file in files:
            for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    modules = [node.module or ""]
                else:
                    continue
                for module in modules:
                    with self.subTest(file=file.name, module=module):
                        self.assertIn(module.split(".")[0], allowed)


if __name__ == "__main__":
    unittest.main()
