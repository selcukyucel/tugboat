import json
import unittest
from pathlib import Path
from unittest.mock import patch

from test_formats import PROFILE
from test_layerinit import InitFixture
from tugboat import apprepo, layerauthor, layers, team_repo, teamcopy
from tugboat.gitrun import GitError, git


def snapshot(folder):
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in sorted(Path(folder).rglob("*"))
            if path.is_file() and ".git" not in path.relative_to(folder).parts}


class AuthorTests(InitFixture):
    def new(self, command, success=True):
        return self.cmd("layer new " + command, success)

    def manifest(self, folder):
        return json.loads((folder / layers.MANIFEST).read_text())

    def test_each_source_validates_and_a_second_run_changes_nothing(self):
        cases = {
            "org": "organisation {} --id standards",
            "team": "team {} --id product --format layered",
            "child": "team {} --id product --format layered --parent https://github.com/acme/standards",
            "old": "team {} --format traditional",
        }
        for name, command in cases.items():
            with self.subTest(name):
                folder = self.base / name
                command = command.format(folder)
                self.assertIn("Create", self.new(command + " --preview"))
                self.assertFalse(folder.exists())
                self.assertIn("Repeat with --yes", self.new(command, False))
                self.assertFalse(folder.exists())
                self.new(command + " --yes")
                before = snapshot(folder)
                self.assertIn("Nothing to change", self.new(command + " --yes"))
                self.assertEqual(snapshot(folder), before)
        self.assertEqual(team_repo.check_team_repo(self.base / "old").errors, [])
        self.assertEqual(self.manifest(self.base / "child")["organisation"], "https://github.com/acme/standards.git")

    def test_full_setup_stays_inactive_until_approved_and_connected(self):
        org, team = self.repo("standards"), self.repo("product")
        self.new(f"organisation {org} --id standards --yes")
        self.new(f"team {team} --id product --format layered --parent https://github.com/acme/standards --yes")
        self.new("project --id shop --yes")
        self.assertFalse(self.lock.exists())
        self.assertFalse(self.trust.exists())
        before = self.config.read_bytes()
        self.assertIn("Nothing to change", self.new("project --id shop --yes"))
        self.assertEqual(self.config.read_bytes(), before)
        for source in (org, team):
            git("add", "-A", cwd=source)
            git("commit", "-qm", "layer", cwd=source)
        connect = "init --layered --team-repo https://github.com/acme/product --yes"
        self.cmd(connect, False)
        self.approve(organisation=org, team=team)
        self.cmd(connect)
        self.assertEqual(set(json.loads(self.lock.read_text())["sources"]), {"organisation", "team"})
        self.cmd("doctor")

    def test_project_alone_installs_offline(self):
        self.new("project --id shop --yes")
        self.assertIn(".tugboat/project/README.md", snapshot(self.app))
        self.cmd("init --layered --yes")
        self.cmd("doctor")

    def test_fresh_clone_keeps_its_files(self):
        folder = self.repo("standards")
        (folder / "README.md").write_text("mine\n")
        (folder / "LICENSE").write_text("terms\n")
        self.assertIn("Keep existing README.md", self.new(f"organisation {folder} --id standards --yes"))
        self.assertEqual((folder / "README.md").read_text(), "mine\n")

    def test_existing_configuration_shows_a_diff_and_is_not_replaced(self):
        folder = self.base / "team"
        self.new(f"team {folder} --id product --format layered --parent https://github.com/acme/standards --yes")
        before = snapshot(folder)
        for change in ("--id other", "--version 2.0.0", "--parent https://github.com/acme/elsewhere"):
            with self.subTest(change):
                output = self.new(f"team {folder} {change} --yes", False)
                self.assertIn("+++ proposed/tugboat-layer.json", output)
                self.assertEqual(snapshot(folder), before)
        self.new("project --id shop --yes")
        self.assertIn("proposed/.tugboat/config.yaml", self.new("project --id other --yes", False))
        self.assertEqual(json.loads(self.config.read_text())["project"]["id"], "shop")

    def test_rejections_write_nothing(self):
        org, old = self.base / "org", self.base / "old"
        self.new(f"organisation {org} --id standards --yes")
        self.new(f"team {old} --format traditional --yes")
        target = self.base / "new"
        own = self.repo("product")
        (self.app / "main.swift").write_text("")
        busy = self.base / "busy"
        busy.mkdir()
        (busy / "notes.txt").write_text("x")
        (self.base / "link").symlink_to(self.base / "elsewhere", target_is_directory=True)
        trap = self.base / "trap"
        trap.mkdir()
        (trap / "rules").symlink_to(self.base, target_is_directory=True)
        before = snapshot(self.base)
        cases = [
            f"organisation {target} --id ../escape",
            f"organisation {target} --id core",
            f"organisation {target} --id standards --version one",
            f"organisation {target} --id standards --parent https://github.com/acme/other",
            f"organisation {target} --id standards --format traditional",
            f"team {target} --id product",
            f"team {target} --format traditional --id product",
            f"team {target} --id product --format layered --parent ../standards",
            f"team {own} --id product --format layered --parent https://github.com/acme/product",
            f"team {org} --id product",
            f"organisation {old} --id standards",
            f"team {old} --format layered --id product",
            f"organisation {self.app} --id standards",
            f"organisation {self.app / 'inside'} --id standards",
            f"organisation {busy} --id standards",
            f"organisation {self.base / 'link'} --id standards",
            f"organisation {trap} --id standards",
            f"project {org} --id shop",
        ]
        for command in cases:
            with self.subTest(command):
                self.new(command + " --yes", False)
                self.assertEqual(snapshot(self.base), before)
                self.assertFalse(target.exists())

    def test_existing_team_installation_is_left_alone(self):
        with patch.object(teamcopy, "read_state", return_value={"team_repo": "x"}):
            self.assertIn("migrate", self.new("project --id shop --yes", False))
        self.assertFalse(self.config.exists())

    def test_team_application_without_local_state_is_left_alone(self):
        workflow = self.app / ".github/workflows/tugboat-secret-scan.yml"
        workflow.parent.mkdir(parents=True)
        workflow.write_text("on: pull_request\n")
        self.assertIn("CI workflow", self.new("project --id shop --yes", False))
        workflow.unlink()
        clone = self.base / "home/team-repos/github.com/acme/product"
        clone.mkdir(parents=True)
        listed = {**PROFILE, "app_repos": [{"github": "acme/shop-ios", "platform": "ios", "default_branch": "main"}]}
        (clone / "profile.json").write_text(json.dumps(listed))
        self.assertIn("acme/product lists", self.new("project --id shop --yes", False))
        self.assertFalse(self.config.exists())

    def test_unknown_team_use_is_warned_and_asked(self):
        self.assertIn("No Team setup was found", self.new("project --id shop --preview"))
        with patch("tugboat.prompts.interactive", return_value=True), patch(
                "tugboat.prompts.confirm", return_value=False) as ask:
            self.new("project --id shop --version 1.0.0")
        self.assertIn("no Team repository", ask.call_args.args[0])
        self.assertFalse(self.config.exists())

    def test_project_joins_an_installed_application(self):
        self.cmd("init --solo --yes")
        self.assertNotIn("No Team setup", self.new("project --id shop --yes"))
        self.cmd("init --layered --yes")
        self.cmd("doctor")

    def test_parent_clone_is_checked(self):
        org, other = self.repo("standards"), self.repo("product")
        self.new(f"organisation {org} --id standards --yes")
        self.new(f"team {other} --id product --format layered --yes")
        target = self.base / "child"
        command = f"team {target} --id child --format layered --yes --parent "
        self.assertIn("expected role organisation", self.new(command + str(other), False))
        target.mkdir()
        self.assertIn("own parent", self.new(command + str(target), False))
        self.new(command + str(org))
        self.assertEqual(self.manifest(target)["organisation"], "https://github.com/acme/standards.git")

    def test_leftover_temporary_files_do_not_block_a_retry(self):
        folder = self.base / "org"
        command = f"organisation {folder} --id standards --yes"
        self.new(command)
        complete = snapshot(folder)
        for unfinished in (True, False):
            if unfinished:
                (folder / layers.MANIFEST).unlink()
                (folder / "rules/.tug-new-def").write_text("# R")
            (folder / ".tug-new-abc").write_text("{")
            self.assertIn("Remove leftover", self.new(command))
            self.assertEqual(snapshot(folder), complete)

    def test_failed_and_interrupted_writes_recover(self):
        folder = self.base / "org"
        command = f"organisation {folder} --id standards --yes"
        real, calls = layerauthor.os.link, []

        def fail(source, destination, error):
            calls.append(destination)
            if len(calls) == 3:
                raise error
            real(source, destination)

        for error in (OSError("disk full"), KeyboardInterrupt()):
            calls.clear()
            with patch.object(layerauthor.os, "link", lambda s, d: fail(s, d, error)):
                self.new(command, False)
            self.assertFalse(folder.exists())
        # A killed process leaves some files. The manifest is last, so a second run finishes.
        self.new(command)
        complete = snapshot(folder)
        (folder / layers.MANIFEST).unlink()
        (folder / "skills/README.md").unlink()
        self.new(command)
        self.assertEqual(snapshot(folder), complete)

    def test_change_during_confirmation_writes_nothing(self):
        folder = self.base / "org"

        def intrude(_):
            folder.mkdir()
            (folder / "other").write_text("x")
            return True

        with patch("tugboat.prompts.interactive", return_value=True), patch("tugboat.prompts.confirm", intrude):
            self.new(f"organisation {folder} --id standards --version 1.0.0", False)
        self.assertEqual(snapshot(folder), {"other": b"x"})

    def test_guided_questions_and_cancel(self):
        folder = self.base / "team"
        answers = ["2", str(folder), "1", "product", "", "none", "n"]
        with patch("tugboat.prompts.interactive", return_value=True), patch("builtins.input", side_effect=answers):
            output = self.new("")
        self.assertIn("signed task records", output)
        self.assertIn("Cancelled", output)
        self.assertFalse(folder.exists())


class GitHubTests(InitFixture):
    """A fake gh stands in for GitHub. A clone is a local repository."""

    def setUp(self):
        super().setUp()
        self.folder = self.base / "standards-clone"
        self.remote = None
        self.calls = []
        self.clone_fails = False
        self.enterContext(patch.object(layerauthor, "_gh", self.gh))

    def gh(self, *args, timeout=None):
        self.calls.append(args)
        if args[0] == "api":
            if not self.remote:
                raise GitError("gh", "Not Found (HTTP 404)")
            return self.remote + "\n"
        if args[1] == "create":
            self.remote = args[3].removeprefix("--")
        elif self.clone_fails:
            raise GitError("gh", "network")
        else:
            git("init", "-q", "-b", "main", args[3], cwd=self.base)
            git("remote", "add", "origin", f"https://github.com/{args[2]}", cwd=Path(args[3]))
        return ""

    def run_new(self, *answers, extra="", success=True):
        with patch("tugboat.prompts.interactive", return_value=True), patch("builtins.input", side_effect=answers):
            return self.cmd(f"layer new organisation {self.folder} --id standards --version 1.0.0 "
                            f"--github acme/standards {extra}", success)

    def test_terminal_and_explicit_answer_required(self):
        command = f"layer new organisation {self.folder} --id standards --github acme/standards"
        self.cmd(command + " --preview")
        self.assertIn("terminal", self.cmd(command + " --yes", False))
        self.assertEqual(self.calls, [])
        self.run_new("", "n")
        self.assertEqual([call[0] for call in self.calls], ["api"])
        self.assertFalse(self.folder.exists())

    def test_create_recover_and_reuse(self):
        self.clone_fails = True
        self.assertIn("Run the same command again", self.run_new("", "y", success=False))
        self.clone_fails = False
        self.calls.clear()
        self.run_new("y")
        self.assertNotIn("create", [call[1] for call in self.calls])
        self.assertTrue((self.folder / layers.MANIFEST).is_file())
        self.assertIn("Nothing to change", self.run_new("y"))

    def test_differing_clone_makes_no_github_request(self):
        self.run_new("", "y")
        self.remote = None
        self.calls.clear()
        with patch("tugboat.prompts.interactive", return_value=True):
            output = self.cmd(f"layer new organisation {self.folder} --id other --github acme/standards", False)
        self.assertIn("+++ proposed/", output)
        self.assertEqual(self.calls, [])

    def test_mismatches_stop_before_github_changes(self):
        self.remote = "public"
        self.assertIn("does not change", self.run_new(extra="--visibility private", success=False))
        other = self.repo("other")
        self.folder = other
        self.calls.clear()
        self.assertIn("not a clone", self.run_new(success=False))
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
