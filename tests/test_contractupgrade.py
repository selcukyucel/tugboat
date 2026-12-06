import json
import unittest

import tugboat
from tugboat import paths, profile, sync, team_repo

from test_init import TEAM, InitCase


class UpgradeCase(InitCase):
    """A project with an approved version 1 profile."""

    def setUp(self):
        super().setUp()
        self.ok(self.ios, "--yes", "--team-repo", TEAM, "--tracker", "jira", "--approval", "owner")
        self.merge()

    def upgrade(self, *argv, answers=None):
        return self.tug(self.ios, "team", "upgrade", *argv, answers=answers)

    def set_minimum(self, version):
        """A person merges a profile that accepts an older tool."""
        self.git(self.work, "fetch", "--quiet", "origin", "main")
        self.git(self.work, "merge", "--quiet", "--ff-only", "FETCH_HEAD")
        data = json.loads((self.work / "profile.json").read_text(encoding="utf-8"))
        data["minimum_tool_version"] = version
        (self.work / "profile.json").write_text(profile.to_bytes(data).decode("utf-8"), encoding="utf-8")
        self.git(self.work, "commit", "--quiet", "-am", "an older minimum")
        self.git(self.work, "push", "--quiet", "origin", "HEAD:main")

    def upgrade_branch(self):
        (branch,) = [name for name in self.proposals() if name.startswith("tug/contract-2-")]
        return branch

    def changed_files(self, branch):
        return sorted(self.git(self.remote, "diff", "--name-only", "main", branch).splitlines())


class RaiseMinimumTests(UpgradeCase):
    def test_the_switch_waits_until_the_profile_needs_a_tug_that_reads_version_2(self):
        self.set_minimum("0.40.0")
        before = self.proposals()
        code, _, err = self.upgrade("--yes")
        self.assertEqual(code, 1)
        self.assertIn("still accepts tug 0.40.0, which cannot read contract version 2", err)
        self.assertIn("tug team upgrade --raise-minimum", err)
        self.assertEqual(self.proposals(), before)

    def test_raise_minimum_proposes_this_tug_as_the_minimum_and_nothing_else(self):
        self.set_minimum("0.40.0")
        code, out, err = self.upgrade("--raise-minimum", "--yes")
        self.assertEqual((code, err), (0, ""), out)
        branch = self.upgrade_branch()
        self.assertEqual(self.changed_files(branch), ["profile.json"])
        proposed = self.proposed(branch)
        self.assertEqual((proposed["schema"], proposed["minimum_tool_version"]), ("tug.profile/1", tugboat.__version__))
        self.assertIn("run `tug team upgrade`", out)

    def test_raise_minimum_is_refused_when_the_minimum_already_reads_version_2(self):
        code, _, err = self.upgrade("--raise-minimum", "--yes")
        self.assertEqual(code, 1)
        self.assertIn("which reads contract version 2. `tug team upgrade` switches the team repo", err)


class SwitchTests(UpgradeCase):
    def test_the_switch_changes_four_schemas_and_no_content(self):
        before = json.loads(self.git(self.remote, "show", "main:profile.json"))
        code, out, err = self.upgrade("--yes")
        self.assertEqual((code, err), (0, ""), out)
        branch = self.upgrade_branch()
        self.assertEqual(self.changed_files(branch), ["estate/estate.json", "permissions/protected-paths.json", "profile.json", "tugboat.json"])
        diff = self.git(self.remote, "diff", "main", branch, "--", "estate/estate.json", "permissions/protected-paths.json", "tugboat.json")
        changed = [line for line in diff.splitlines() if line[:1] in "+-" and line[:3] not in {"+++", "---"}]
        self.assertEqual(len(changed), 6, diff)  # one line out and one line in, in each of the three files
        after = self.proposed(branch)
        self.assertEqual(after["minimum_versions"], {"tugboat": before["minimum_tool_version"]})
        self.assertEqual({key: value for key, value in after.items() if key not in {"schema", "minimum_versions"}}, {key: value for key, value in before.items() if key not in {"schema", "minimum_tool_version"}})

        # A person merges it. The team repo passes its check, and the next sync works with version 2.
        self.merge(branch)
        self.git(self.work, "checkout", "--quiet", "main")
        self.git(self.work, "reset", "--quiet", "--hard", "origin/main")
        self.assertEqual(team_repo.check_team_repo(self.work).errors, [])
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        self.assertEqual(profile.contract(paths.team_repo_clone(self.address)), 2)
        self.assertEqual((self.ios / ".tugboat/team/tugboat.json").read_text(encoding="utf-8").strip(), '{\n  "schema": "tug.team-repo/2"\n}')

        code, _, err = self.upgrade("--yes")
        self.assertEqual(code, 1)
        self.assertIn("already on contract version 2", err)

    def test_the_switch_needs_a_person_to_confirm_it(self):
        before = self.proposals()
        code, _, err = self.upgrade()
        self.assertEqual(code, 1)
        self.assertIn("needs a person to confirm it", err)
        code, out, _ = self.upgrade(answers=["n"])
        self.assertIn("tugboat.json: \"tug.team-repo/1\" becomes \"tug.team-repo/2\"", out)
        self.assertEqual(self.proposals(), before)
        self.assertTrue(sync.sync_team_repo(self.address).ok)


class MarkerGuardTests(unittest.TestCase):
    def test_only_the_upgrade_writes_the_marker_and_only_as_version_2(self):
        from tugboat import teampr
        from tugboat.errors import TugError

        self.assertEqual(teampr._check_changes({"tugboat.json": teampr.UPGRADED_MARKER}, upgrade=True), {"tugboat.json": teampr.UPGRADED_MARKER})
        for changes, upgrade in (
            ({"tugboat.json": teampr.UPGRADED_MARKER}, False),
            ({"tugboat.json": b'{"schema": "tug.team-repo/3"}\n'}, True),
            ({"tugboat.json": None}, True),
        ):
            with self.subTest(changes=changes, upgrade=upgrade), self.assertRaisesRegex(TugError, "not in a part of the team repo"):
                teampr._check_changes(changes, upgrade=upgrade)


if __name__ == "__main__":
    unittest.main()
