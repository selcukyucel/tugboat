import json
import re
import stat
from unittest import mock

from tugboat import decisionpolicy, onboarding, paths, team_repo, teampr
from tugboat.errors import TugError
from test_decisionpolicy import POLICY
from test_init import FIRST, IOS_FILES, TEAM, InitCase


class EnvironmentTests(InitCase):
    question = "How will you use Tugboat?"

    def test_recommendations_without_remote_or_team_setup(self):
        self.git(self.ios, "remote", "remove", "origin")
        cases = [
            ("Core", "--solo --preview"),
            ("Core and Project", "--solo --project NAME --preview"),
            ("Core and Team", "--layered --team-repo URL --preview"),
            ("Core and Organisation", "--organisation URL --preview"),
        ]
        with mock.patch("tugboat.detect.detect", side_effect=AssertionError("Team detection")), \
             mock.patch("tugboat.signing.machine_setup", side_effect=AssertionError("signing")), \
             mock.patch("tugboat.layerinit.run", side_effect=AssertionError("installation")), \
             mock.patch("tugboat.sync.sync_team_repo", side_effect=AssertionError("sync")):
            for number, (name, command) in enumerate(cases, 1):
                with self.subTest(choice=number):
                    out = self.ok(self.ios, answers=["2", str(number), "continue"])
                    self.assertIn(self.question, out)
                    self.assertIn(f"Recommended setup — {name}.", out)
                    self.assertIn(command, out)
                    self.assertEqual(len(self.questions), 3)
                    self.assertNotIn("Which roles", out)
        self.assertTrue(self.untouched(self.ios))
        self.assertFalse(paths.tug_home().exists())

    def test_join_offers_checkout_instructions_before_connection(self):
        with mock.patch("tugboat.detect.detect", side_effect=AssertionError):
            out = self.ok(self.ios, answers=["developer", "5", "2"])
            self.assertIn("application repository and branch", out)
            self.assertIn("Connect to an existing Team repository", out)
            self.assertNotIn("Team repo address", " ".join(self.questions))
        code, out, err = self.init(self.ios, answers=["developer", "5", "1", "n"])
        self.assertEqual(code, 1)
        self.assertIn("Nothing was changed", err)
        self.assertLess(out.index(self.question), out.index("Tugboat found this"))
        self.assertTrue(self.untouched(self.ios))

    def test_join_rereads_configuration_after_activity_selection(self):
        from tugboat import apprepo, prompts

        self.ok(self.ios, "--solo", "--yes")
        clone = self.app("second", IOS_FILES, "acme/second")
        saved = (self.ios / apprepo.LOCK).read_bytes()
        lock = clone / apprepo.LOCK
        original = prompts.one

        def switch(question, choices, **kwargs):
            if question == self.question:
                lock.parent.mkdir(exist_ok=True)
                lock.write_bytes(saved)
            return original(question, choices, **kwargs)

        with mock.patch.object(prompts, "one", side_effect=switch):
            out = self.ok(clone, answers=["developer", "5"])
        self.assertIn("Layered configuration", out)
        self.assertNotIn("Connect to an existing Team", out)

    def test_explore_and_choose_setup_without_installation(self):
        out = self.ok(self.ios, answers=["developer", "6"])
        self.assertIn("Start here", out)
        self.assertIn("Example only", out)
        self.assertNotIn("Which roles", out)
        out = self.ok(self.ios, answers=["developer", "7", "help", "cancel"])
        for command in ("--solo", "--project NAME", "--team-repo URL", "--organisation URL"):
            self.assertIn(command, out)
        self.assertIn("layered-setup.md#choose-a-mode", out)
        self.assertTrue(self.untouched(self.ios))
        self.assertFalse(paths.tug_home().exists())

    def test_back_invalid_answers_and_cancellation(self):
        out = self.ok(self.ios, answers=["developer", "5", "back", "back", "qa", "none"])
        self.assertEqual(out.count(self.question), 2)
        self.assertIn("Build 184", out)
        out = self.ok(self.ios, answers=["developer", "0", "cancel"])
        self.assertIn("not one of the choices", out)
        self.assertIn("Setup cancelled", out)
        for answers in (["no", "0", "99"], [EOFError()], [KeyboardInterrupt()]):
            code, _, err = self.init(self.ios, answers=["developer", *answers])
            self.assertEqual(code, 1)
            self.assertIn("stopped", err)
        self.assertTrue(self.untouched(self.ios))
        self.assertFalse(paths.tug_home().exists())

    def test_invalid_menu_numbers_retry_without_installing_or_selecting_roles(self):
        out = self.ok(self.ios, answers=["developer", "²", "9" * 5000, "cancel"])
        self.assertEqual(out.count("That is not one of the choices."), 2)
        self.assertIn("Setup cancelled", out)
        out = self.ok(self.ios, answers=["explore", "1,²", "9" * 5000, "3"])
        self.assertEqual(out.count("Those are not all numbers from the list."), 2)
        self.assertIn("Your roles: QA", out)
        self.assertNotIn("Your roles: Product", out)
        self.assertTrue(self.untouched(self.ios))
        self.assertFalse(paths.tug_home().exists())

    def test_supplied_team_and_scripted_calls_bypass_the_questionnaire(self):
        with mock.patch.object(onboarding, "environment", side_effect=AssertionError):
            code, out, err = self.init(self.ios, "--team-repo", TEAM, answers=["developer", "n"])
            self.assertEqual(code, 1)
            self.assertIn("Nothing was changed", err)
            self.assertNotIn(self.question, out)
            self.assertIn("Welcome to acme/team", out)
            self.assertEqual(len(self.questions), 2)
            self.assertEqual(self.init(self.ios)[0], 1)
            self.assertEqual(self.questions, [])
            self.ok(self.ios, "--yes", "--team-repo", TEAM, *FIRST)
            self.assertEqual(self.questions, [])
            self.assertNotIn(self.question, self.ok(self.ios, answers=["qa", "none"]))


class ReaderTests(InitCase):
    def test_readers_can_start_outside_git_without_writes_or_connections(self):
        with mock.patch("tugboat.sync.sync_team_repo", side_effect=AssertionError("unexpected sync")), \
             mock.patch("tugboat.setup.offer", side_effect=AssertionError("unexpected setup")):
            for activity in ("product", "qa", "manager", "designer", "explore"):
                out = self.ok(self.tmp, answers=[activity, "none"])
                self.assertIn("Example only", out)
                self.assertIn("Start here", out)
                guide = "https://github.com/selcukyucel/tugboat/blob/main/src/tugboat/starter/onboarding/README.md"
                self.assertIn(f"{guide}#{activity}", out)
                self.assertIn(f"{guide}#choose-a-setup", out)
                self.assertNotIn("Connect a coding tool", out)
            code, _, err = self.init(self.tmp, answers=["developer"])
            self.assertEqual(code, 1)
            self.assertIn("Open the app repository", err)
        self.assertFalse((self.tmp / ".tugboat").exists())
        self.assertFalse(paths.tug_home().exists())

    def test_unknown_account_can_use_a_custom_role_without_saving_it(self):
        out = self.ok(self.ios, "--team-repo", TEAM, answers=["qa", "1,3,6", "Research Lead"])
        self.assertIn("Product, QA, Research Lead", out)
        self.assertIn("https://github.com/acme/team", out)
        self.assertIn("only to this visit", out)
        self.assertFalse((paths.tug_home() / "onboarding").exists())
        self.assertTrue(self.untouched(self.ios))

    def test_activity_and_roles_are_private_resettable_and_scoped_to_account_and_team(self):
        path = onboarding._file(self.address, "lee")
        with mock.patch("tugboat.brief.signing_account", return_value="lee"):
            self.ok(self.tmp, "--team-repo", TEAM, answers=["qa", "1,3,6", "bad/name", "Research"])
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(onboarding._load(path), onboarding.Preferences("qa", ("product", "qa"), "Research"))
            out = self.ok(self.tmp, "--team-repo", TEAM, answers=["", ""])
            self.assertIn("1. Check a build", out)
            self.assertIn("2. Review a story", out)
            self.assertIn("Product, QA, Research", out)
            for other in ("git@github.com:acme/other.git", "git@company.test:acme/team.git"):
                self.assertNotIn("Research", self.ok(self.tmp, "--team-repo", other, answers=["explore", ""]))
            with mock.patch("tugboat.brief.signing_account", return_value="kim"):
                self.assertNotIn("Research", self.ok(self.tmp, "--team-repo", TEAM, answers=["explore", ""]))
            self.assertTrue(path.exists())
            self.ok(self.tmp, "--team-repo", TEAM, answers=["product", "none"])
            self.assertFalse(path.exists())
        self.assertEqual(self.proposals(), [])

    def test_suggestions_use_approved_policy_and_changes_never_assign_authority(self):
        self.ok(self.ios, "--yes", "--team-repo", TEAM, *FIRST)
        self.merge()
        self.push(decisionpolicy.FILE, json.dumps(POLICY))
        self.assertTrue(self.sync().ok)
        before = self.git(self.remote, "rev-parse", "main")
        clone = paths.team_repo_clone(self.address)
        with mock.patch("tugboat.brief.signing_account", return_value="lee"):
            out = self.ok(self.ios, answers=["manager", "3,4"])
            self.assertIn("Team role suggestions: product", out)
            self.assertIn("onboarding/README.md#manager", out)
            self.assertIn("grant no permissions", out)
        self.assertEqual(decisionpolicy.suggest_roles(clone, "lee"), ["product"])
        self.assertEqual(decisionpolicy.suggest_roles(clone, "sam"), [])
        self.assertEqual(self.git(self.remote, "rev-parse", "main"), before)
        self.assertEqual(self.git(self.ios, "status", "--porcelain"), "")

    def test_tampered_preferences_do_not_supply_terminal_text(self):
        account = "pat"
        path = onboarding._file(self.address, account)
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(dict(schema=onboarding.SCHEMA, activity="qa", roles=["qa"], custom="x\nunsafe")))
        with mock.patch("tugboat.brief.signing_account", return_value=account):
            out = self.ok(self.tmp, "--team-repo", TEAM, answers=["explore", ""])
        self.assertNotIn("unsafe", out)
        self.assertIn("1. Review a story", out)


class GuideTests(InitCase):
    def test_developer_steps_match_join_menu(self):
        guide = (self.work / team_repo.GUIDE).read_text()
        developer = guide.split("## Developer")[1].split("## Explore")[0]
        out = self.ok(self.ios, answers=["developer", "join", "checkout"])
        for label in (onboarding.ACTIVITIES["developer"], "How will you use Tugboat?",
                      dict(onboarding.ENVIRONMENTS)["join"], "Connect to an existing Team repository"):
            self.assertIn(label, out)
            self.assertIn(f"**{label}**", developer)
        self.assertTrue(self.untouched(self.ios))

    def test_new_team_has_working_role_links_and_no_private_report_data(self):
        text = (self.work / team_repo.GUIDE).read_text()
        self.assertIn("](onboarding/README.md)", (self.work / "README.md").read_text())
        headings = {line.lstrip("# ").lower().replace(" ", "-") for line in text.splitlines() if line.startswith("#")}
        self.assertTrue(set(onboarding.ACTIVITIES) <= headings)
        for link in re.findall(r"\]\(([^)]+)\)", text):
            if link.startswith("#"):
                self.assertIn(link[1:], headings)
            elif not link.startswith("https:"):
                self.assertTrue(((self.work / team_repo.GUIDE).parent / link).exists(), link)
        for word in ("Passed", "Failed", "Untested", "fictional", "No story linked", "15 December"):
            self.assertIn(word, text)
        self.assertFalse(team_repo.check_team_repo(self.work).errors)
        self.assertEqual(self.tug(self.tmp, "team", "guide")[1].strip(), text.strip())

    def test_existing_team_has_to_confirm_and_merge_a_separate_proposal(self):
        (self.work / team_repo.GUIDE).unlink()
        original = "# Current project\n\nKeep our private links.\n\nExample: `[Start here](onboarding/README.md)`\n"
        before = self.push("README.md", original)
        command = ["team", "guide", "--propose", "--team-repo", TEAM]
        self.assertEqual(self.tug(self.tmp, *command)[0], 1)
        self.assertIn("Nothing was proposed", self.tug(self.tmp, *command, answers=[""])[1])
        self.assertEqual(self.proposals(), [])
        code, out, err = self.tug(self.tmp, *command, answers=["y"])
        self.assertEqual((code, err), (0, ""), out)
        branch, = self.proposals()
        self.assertEqual(self.git(self.remote, "rev-parse", "main"), before)
        proposed = self.git(self.remote, "show", branch + ":README.md")
        self.assertTrue(proposed.startswith(original))
        self.assertIn("**[Start here](onboarding/README.md)**", proposed[len(original):])
        self.assertEqual(self.git(self.remote, "diff", "--name-only", "main", branch).splitlines(),
                         ["README.md", team_repo.GUIDE])
        template = team_repo.starter_layout()[team_repo.GUIDE]
        self.assertEqual(self.git(self.remote, "show", branch + ":" + team_repo.GUIDE), template.strip())
        self.merge()
        custom = template.replace("No story linked yet | —", "[Our story](https://example.org/42) | 2026-12-19")
        self.assertNotEqual(custom, template)
        revision = self.push(team_repo.GUIDE, custom)
        self.assertEqual(self.tug(self.tmp, *command, answers=["y"])[0], 1)
        self.assertEqual(self.git(self.remote, "rev-parse", "main"), revision)
        self.assertEqual(self.git(self.remote, "show", "main:" + team_repo.GUIDE), custom.strip())
        self.assertEqual(self.proposals(), [branch])

    def test_guide_proposal_distinguishes_examples_from_navigation(self):
        (self.work / team_repo.GUIDE).unlink()
        link = "[Our guide](onboarding/README.md)"
        for example in (f"`{link}`", f"``example ` {link}``", f"```md\n{link}\n```", f"~~~\n{link}\n~~~",
                        f"    {link}", f"<!-- {link} -->", f"!{link}", f"\\{link}"):
            with self.subTest(example=example):
                original = f"# Team\n\n{example}\n".encode()
                readme = self.work / "README.md"
                readme.write_bytes(original)
                proposal = team_repo.guide_changes(self.work)["README.md"]
                self.assertTrue(proposal.startswith(original))
                self.assertIn(b"**[Start here](onboarding/README.md)**", proposal[len(original):])
                readme.write_bytes(original + f"\nSee `tug` and {link}.\n".encode())
                self.assertNotIn("README.md", team_repo.guide_changes(self.work))

    def test_guide_mode_never_overwrites_other_material(self):
        with self.assertRaises(TugError):
            teampr.propose(self.address, title="Unexpected", body="", changes={"README.md": b"change"}, add_guide=True)
        with self.assertRaises(TugError):
            team_repo.guide_changes(self.work)
        destination = self.tmp / "outside"
        destination.mkdir()
        (self.ios / "onboarding").symlink_to(destination)
        with self.assertRaises(TugError):
            team_repo.guide_changes(self.ios)
        self.assertEqual(list(destination.iterdir()), [])
