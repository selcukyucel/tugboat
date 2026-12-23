import json
import unittest
from pathlib import Path
from unittest.mock import patch

from test_cli import run
from test_layerinit import InitFixture, commit
from tugboat import authoring, hostfiles, observed, prompts
from tugboat.gitrun import git


def tree(folder):
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in sorted(Path(folder).rglob("*"))
            if path.is_file() and ".git" not in path.relative_to(folder).parts}


class AuthoringFixture(InitFixture):
    def setUp(self):
        super().setUp()
        (self.app / "Cart.swift").write_text("struct Cart {}\n")
        commit(self.app)

    def plan(self, options, success=True):
        return self.cmd("author plan " + options, success)

    def saved(self):
        return authoring.store(authoring.place(".")).is_file()

    def answer(self, *answers, command="author"):
        with patch.object(prompts, "interactive", return_value=True), patch("builtins.input", side_effect=answers):
            return self.cmd(command)


class PlanTests(AuthoringFixture):
    def test_fresh_checkout_previews_before_saving(self):
        before = tree(self.app)
        out = self.plan("--goal application --material code --material templates --preview")
        for text in ("Project — ", "Reading — Committed files", "Exclusions — ", "Network and model — ",
                     "Stored on this machine — ", "Writes now — ", "tug bootstrap plan --path MODULE --preview",
                     "tug layer new project --preview", "Nothing was saved"):
            self.assertIn(text, out)
        self.assertFalse(self.saved())
        self.assertIn("No authoring plan", self.cmd("author status"))
        # Without a terminal and --yes, nothing is stored.
        self.assertIn("Repeat with --yes", self.plan("--goal application"))
        self.assertFalse(self.saved())
        self.plan("--goal application --yes")
        self.assertTrue(self.saved())
        self.assertEqual(tree(self.app), before)

    def test_returning_owner_sees_progress_from_the_files(self):
        self.plan("--goal application --yes")
        self.assertIn("[to do] Create the Project files", self.cmd("author status"))
        self.cmd("layer new project --id shop --yes")
        out = self.cmd("author status")
        self.assertIn("[done] Create the Project files", out)
        # The new configuration withdraws only the confirmation of later connections.
        self.assertIn("Changed since you confirmed this plan: configuration.", out)
        self.assertIn("[review again] Connect Project", out)
        self.assertIn("Repeat with --yes", self.cmd("author resume", False))
        self.cmd("author resume --yes")
        self.assertNotIn("review again", self.cmd("author status"))
        self.cmd("init --layered --yes")
        self.assertIn("[done] Connect Project", self.cmd("author status"))

    def test_shared_source_maintainer_outside_the_application(self):
        folder = self.base / "standards"
        folder.mkdir()
        git("init", "-q", cwd=folder)
        with patch.object(Path, "cwd", return_value=folder), _inside(folder):
            out = self.plan(f"--goal organisation --folder organisation={folder} --yes")
            self.assertIn("tug layer new organisation", out)
            self.assertIn("Open the application repository", out)
            self.assertIn("not available yet", self.plan("--goal organisation --material code", False))
            self.cmd(f"layer new organisation {folder} --id standards --yes")
            self.assertIn("[done] Create the Organisation files", self.cmd("author status"))
            # The source is found from inside its own folder on a later visit.
            self.assertIn("tug layer new organisation", self.plan("--goal organisation --intent inspect --preview"))
        self.assertNotIn("tugboat.lock", " ".join(tree(folder)))

    def test_a_user_who_chooses_no_extra_repositories(self):
        out = self.plan("--goal environment --source project --yes")
        self.assertIn("Organisation — you removed this source.", out)
        self.assertNotIn("Create the Team files", out)
        out = self.plan("--goal product --source none --yes")
        self.assertIn("tug init --solo --preview", out)
        self.assertIn("Use --source none alone", self.plan("--goal product --source none --source team", False))

    def test_every_intent_and_goal_offers_a_next_step(self):
        for goal in ("application", "product", "organisation", "environment"):
            for intent in authoring.INTENTS:
                with self.subTest(goal=goal, intent=intent):
                    out = self.plan(f"--goal {goal} --intent {intent} --preview")
                    self.assertTrue("Command: " in out or "Needs: " in out, out)
        self.assertIn("Choose the goal that fits", self.plan("--goal undecided"))
        self.assertIn("no Team installation to migrate", self.plan("--goal application --intent migrate --preview"))
        self.assertIn("Only --intent create", self.plan("--goal application --intent inspect --material code", False))

    def test_each_goal_is_led_to_its_bootstrap_command(self):
        cases = {
            "application": ("tug bootstrap plan --path MODULE --preview", "tug bootstrap interview --scope app",
                            "tug bootstrap import --path PATH"),
            "product": ("tug bootstrap plan --path MODULE --preview", "compare them with tug bootstrap team FILE",
                        "tug bootstrap interview --scope product", "tug bootstrap import --path PATH"),
            "organisation": ("run tug bootstrap organisation FILE", "tug bootstrap interview --scope organisation"),
        }
        for goal, commands in cases.items():
            with self.subTest(goal):
                out = self.plan(f"--goal {goal} --material code --material documents --material interview --preview")
                for command in commands:
                    self.assertIn(command, out)
                if goal == "organisation":
                    self.assertNotIn("tug bootstrap plan", out)
                    self.assertNotIn("tug bootstrap import", out)

    def test_the_plan_offers_no_comparison_to_an_application_with_a_team(self):
        team = self.repo("product", "team")
        self.approve(team=team)
        self.cmd("init --layered --project shop --team-repo https://github.com/acme/product --yes")
        out = self.plan("--goal product --material code --preview")
        self.assertIn("Ask your coding tool to bootstrap the module.", out)
        self.assertNotIn("tug bootstrap team", out)

    def test_the_interview_command_does_not_clash_with_an_earlier_interview(self):
        self.cmd("bootstrap interview --scope app --answer platforms=ios")
        out = self.plan("--goal product --material interview --preview")
        command = "tug bootstrap interview --name product --scope product"
        self.assertIn(command, out)
        self.cmd(command.removeprefix("tug ") + " --answer platforms=ios")
        self.assertIn(command, self.plan("--goal product --material interview --preview"))
        self.assertIn("tug bootstrap interview --scope app", self.plan("--goal application --material interview --preview"))

    def test_changed_identity_commit_and_trust_withdraw_confirmation(self):
        self.plan("--goal product --material code --yes")
        (self.app / "Cart.swift").write_text("struct Cart { let id: Int }\n")
        commit(self.app)
        out = self.cmd("author status")
        self.assertIn("plan: commit.", out)
        self.assertIn("[review again] Collect from code", out)
        self.assertIn("[to do] Create the Team files", out)
        self.cmd("author resume --yes")
        self.approve()
        out = self.cmd("author status")
        self.assertIn("plan: trust.", out)
        self.assertIn("[review again] Connect Team", out)
        self.assertIn("[to do] Create the Team files", out)
        self.cmd("author resume --yes")
        git("remote", "set-url", "origin", "https://github.com/acme/other", cwd=self.app)
        out = self.cmd("author status")
        self.assertIn("plan: identity.", out)
        self.assertNotIn("[to do]", out)

    def test_cancel_and_damaged_plans_keep_created_files(self):
        self.plan("--goal application --yes")
        self.cmd("layer new project --id shop --yes")
        before = tree(self.app)
        path = authoring.store(authoring.place("."))
        path.write_text("{")
        self.assertIn("Run tug author cancel", self.cmd("author status", False))
        self.assertIn("Files you created stay", self.cmd("author cancel"))
        self.assertFalse(path.exists())
        self.assertEqual(tree(self.app), before)

    def test_existing_flags_and_reading_activities_stay(self):
        self.cmd("init --solo --preview")
        out = self.answer("9999", "explore", "none", command="init")
        self.assertIn("Create engineering guidance", out)
        self.assertIn("Explore the project", out)


class GuidedTests(AuthoringFixture):
    def test_create_with_back_change_and_cancel(self):
        before = tree(self.app)
        # Goal, intent, back to goal, goal again, intent, remove Project, add it, continue, materials, cancel.
        out = self.answer("application", "back", "application", "create", "project", "project",
                          "continue", "4", "next", "cancel")
        self.assertIn("Cancelled. No plan was changed.", out)
        self.assertFalse(self.saved())
        out = self.answer("environment", "create", "continue", "1,4", "next", "back", "", "next", "save")
        self.assertIn("Plan saved.", out)
        self.assertEqual(authoring.load(authoring.place("."))[0].materials, ("code", "templates"))
        self.assertIn("Resume it", self.answer("leave"))
        self.assertIn("Plan — create new guidance", self.answer("resume"))
        self.assertIn("Removed the plan", self.answer("discard"))
        self.assertEqual(tree(self.app), before)

    def test_help_deciding_and_menu_entries(self):
        out = self.answer("review-guidance", "undecided", "application", "inspect", "continue", "save",
                          command="init")
        self.assertIn("Inspect Project guidance", out)
        self.assertNotIn("Create new guidance", out)
        self.cmd("author cancel")
        out = self.answer("create-guidance", "cancel", command="init")
        self.assertIn("No plan was changed", out)

    def test_an_empty_repository_never_offers_code(self):
        empty = self.repo("fresh")
        with _inside(empty):
            out = self.answer("application", "create", "continue", "3", "next", "save")
        self.assertIn("Not available yet — Code in this application. Commit", out)


class PromptTests(AuthoringFixture):
    def skills(self):
        self.cmd("layer new project --id shop --yes")
        self.cmd("init --layered --yes")
        for host in observed.SURFACES:
            root = hostfiles.CODEX_SKILLS if host == observed.CODEX else hostfiles.SKILLS_FOLDER
            yield host, self.app / root / "tug-bootstrap"

    def test_explicit_authoring_reaches_a_reviewable_plan(self):
        for host, folder in self.skills():
            with self.subTest(host=host):
                self.assertIn("[authoring](authoring.md)", (folder / "SKILL.md").read_text())
                procedure = (folder / "authoring.md").read_text()
                self.assertIn("tug author plan --goal GOAL --intent INTENT --preview", procedure)
                for name in authoring.PROCEDURES.values():
                    self.assertIn(f"]({name})", procedure)
                    self.assertTrue((folder / name).is_file())
                before = tree(self.app)
                code, out, err = run("author", "plan", "--goal", "application", "--preview")
                self.assertEqual((code, err), (0, ""), out)
                self.assertIn("Nothing was saved", out)
                self.assertEqual(tree(self.app), before)

    def test_help_and_guide_requests_save_no_plan(self):
        for host, folder in self.skills():
            with self.subTest(host=host):
                text = (folder / "SKILL.md").read_text()
                self.assertIn("A bare “Bootstrap the project” produces a private guide only.", text)
                self.assertIn("Stop without scanning or writing files", text)
                self.assertNotIn("tug author plan", text)
                self.assertEqual(run("author", "--help")[0], 0)
                self.assertFalse(self.saved())


def _inside(folder):
    import contextlib
    return contextlib.chdir(folder)


if __name__ == "__main__":
    unittest.main()
