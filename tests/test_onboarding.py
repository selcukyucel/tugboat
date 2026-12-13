import json
import re
import stat
from unittest import mock

from tugboat import decisionpolicy, onboarding, paths, team_repo, teampr
from tugboat.errors import TugError
from test_decisionpolicy import POLICY
from test_init import FIRST, TEAM, InitCase


class ReaderTests(InitCase):
    def test_readers_can_start_outside_git_without_writes_or_connections(self):
        with mock.patch("tugboat.sync.sync_team_repo", side_effect=AssertionError("unexpected sync")), \
             mock.patch("tugboat.setup.offer", side_effect=AssertionError("unexpected setup")):
            for activity in ("product", "qa", "manager", "designer", "explore"):
                out = self.ok(self.tmp, answers=[activity, "none"])
                self.assertIn("Example only", out)
                self.assertIn("Start here", out)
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
        original = "# Current project\n\nKeep our private links.\n"
        before = self.push("README.md", original)
        command = ["team", "guide", "--propose", "--team-repo", TEAM]
        self.assertEqual(self.tug(self.tmp, *command)[0], 1)
        self.assertIn("Nothing was proposed", self.tug(self.tmp, *command, answers=[""])[1])
        self.assertEqual(self.proposals(), [])
        code, out, err = self.tug(self.tmp, *command, answers=["y"])
        self.assertEqual((code, err), (0, ""), out)
        branch, = self.proposals()
        self.assertEqual(self.git(self.remote, "rev-parse", "main"), before)
        self.assertTrue(self.git(self.remote, "show", branch + ":README.md").startswith(original))
        self.assertEqual(self.git(self.remote, "diff", "--name-only", "main", branch).splitlines(),
                         ["README.md", team_repo.GUIDE])
        self.merge()
        self.assertEqual(self.tug(self.tmp, *command, answers=["y"])[0], 1)
        self.assertEqual(self.proposals(), [branch])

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
