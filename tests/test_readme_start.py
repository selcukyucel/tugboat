"""Exercise the README routes and the links used by the generated browser guide."""

import contextlib
import os
import re
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import unquote, urlsplit

from test_cli import run
from tugboat import apprepo, onboarding, team_repo
from tugboat.gitrun import git

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "README.md"
REPOSITORY = "https://github.com/selcukyucel/tugboat"


def markdown(path):
    # Ignore headings and example links inside fenced code blocks.
    return re.sub(r"^```[^\n]*\n.*?^```[ \t]*$", "", path.read_text(encoding="utf-8"), flags=re.M | re.S)


def anchors(path):
    headings = re.findall(r"^#{1,6} +(.+)$", markdown(path), re.M)
    return {re.sub(r"[^\w -]", "", heading.lower()).replace(" ", "-") for heading in headings}


class ReadmeStartTests(unittest.TestCase):
    def test_local_links_and_generated_onboarding_anchors(self):
        with tempfile.TemporaryDirectory() as folder:
            team = Path(folder) / "team"
            team_repo.new_team_repo(team)
            guide = team / team_repo.GUIDE
            self.assertIn(f"{REPOSITORY}#set-up", markdown(guide))
            self.assertLessEqual(set(onboarding.ACTIVITIES), anchors(guide))
            for page in (README, ROOT / "docs/layered-setup.md", team / "README.md", guide):
                for link in re.findall(r"\]\(([^)]+)\)", markdown(page)):
                    with self.subTest(page=page.name, link=link):
                        if link.startswith(REPOSITORY + "#"):
                            link = link.removeprefix(REPOSITORY)
                            target = README
                        else:
                            url = urlsplit(link)
                            if url.scheme or url.netloc:
                                continue
                            target = page.parent / unquote(url.path) if url.path else page
                        self.assertTrue(target.exists(), target)
                        fragment = unquote(urlsplit(link).fragment)
                        if fragment:
                            self.assertIn(fragment, anchors(target))

    def test_chooser_precedes_team_setup(self):
        text = README.read_text(encoding="utf-8")
        opening = text.split("## Status")[0]
        self.assertIn("## Choose a starting point", opening)
        rows = [line for line in opening.splitlines() if line.startswith("| ") and "](" in line]
        self.assertEqual(len(rows), 6)
        for row in rows:
            _, route, count, local, link, _ = row.split("|")
            self.assertTrue(route.strip() and local.strip())
            self.assertRegex(count, r"[0-2]")
            self.assertIn("](", link)
        self.assertIn("`tug init`", opening)
        self.assertIn(f"**{onboarding.ACTIVITIES['developer']}**", opening)
        self.assertIn("Ready. Configuration", opening)

    def test_offline_commands_in_clean_checkouts(self):
        text = README.read_text(encoding="utf-8")
        start = text.split("## Status")[0]
        quick = re.search(r"```sh\n(.*?)\n```", start, re.S)[1].splitlines()
        self.assertEqual(quick, ["tug init --solo --yes", "tug init --check"])
        project = "tug init --solo --project shop --yes"
        self.assertIn(f"`{project}`", text.split("## Join a team")[0])
        execute = subprocess.run

        def offline(argv, **kwargs):
            self.assertEqual(argv[0], "git")
            self.assertEqual(kwargs["env"]["GIT_ALLOW_PROTOCOL"], "")
            self.assertFalse({"fetch", "pull", "push", "clone", "ls-remote"} & set(argv))
            return execute(argv, **kwargs)

        for command in (quick[0], project):
            with self.subTest(command=command), tempfile.TemporaryDirectory() as folder:
                root = Path(folder).resolve()
                env = dict(HOME=str(root), PATH=os.environ["PATH"], TUG_HOME=str(root / "home"),
                           TUG_COMMAND="/opt/tools/tug", GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="")
                with patch.dict(os.environ, env, clear=True), patch("subprocess.run", side_effect=offline), \
                        patch("socket.socket.connect", side_effect=AssertionError("network access")):
                    git("init", "-q", "app", cwd=root)
                    app = root / "app"
                    self.assertFalse(git("remote", cwd=app))
                    with contextlib.chdir(app):
                        self.check_activity_menu(start, configured=False)
                        for line in (command, quick[1]):
                            code, out, err = run(*shlex.split(line)[1:])
                            self.assertEqual(code, 0, out + err)
                        self.check_activity_menu(start, configured=True)
                    self.assertIn("Ready. Configuration", out)
                    self.assertIn("Host files verified", out)
                    visible = git("ls-files", "--others", "--exclude-standard", cwd=app)
                    expected = {apprepo.LOCK, apprepo.CONFIG} if command == project else {apprepo.LOCK}
                    self.assertEqual(set(visible.splitlines()), expected)

    def check_activity_menu(self, opening, *, configured):
        question = "What do you want to do first?"
        answers = [] if configured else ["developer", "cancel"]
        with patch("tugboat.prompts.interactive", return_value=True), \
                patch("builtins.input", side_effect=answers) as ask:
            code, out, err = run("init")
        self.assertEqual(code, 0, out + err)
        if configured:
            ask.assert_not_called()
            self.assertNotIn(question, out)
            self.assertIn("Local inputs match the lock", out)
            self.assertIn("tug init --check", out)
            self.assertIn("On `main`, it reports the existing configuration", opening)
        else:
            self.assertIn(question, out)
            self.assertRegex(opening, rf"fresh checkout, run `tug init`[^\n]+{re.escape(question)}")
            for activity in ("developer", "explore"):
                self.assertIn(onboarding.ACTIVITIES[activity], out)
                self.assertIn(onboarding.ACTIVITIES[activity], opening)
