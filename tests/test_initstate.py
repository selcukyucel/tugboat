import contextlib
import json
import subprocess
from pathlib import Path
from unittest.mock import patch

from test_configlock import commit, write
from test_formats import PROFILE
from test_init import FIRST, TEAM, InitCase
from test_layerinit import InitFixture
from tugboat import apprepo, hostfiles, layerinit, layers, layersync, observed, onboarding_progress, team_repo, teamcopy
from tugboat.gitrun import git


class DetectionTests(InitFixture):
    def plain(self, success=True):
        def snapshot():
            return {p: (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
                    for p in self.base.rglob("*")}

        original = subprocess.run

        def offline(argv, **kwargs):
            self.assertEqual(argv[0], "git")
            self.assertEqual(kwargs["env"]["GIT_NO_LAZY_FETCH"], "1")
            self.assertEqual(kwargs["env"]["GIT_ALLOW_PROTOCOL"], "")
            self.assertEqual(kwargs["env"]["GIT_OPTIONAL_LOCKS"], "0")
            self.assertFalse({"fetch", "ls-remote", "clone", "pull", "push"} & set(argv))
            return original(argv, **kwargs)

        before = snapshot()
        with patch("tugboat.prompts.interactive", return_value=True), \
                patch("builtins.input", side_effect=AssertionError("unexpected question")), \
                patch("tempfile.TemporaryDirectory", side_effect=AssertionError("unexpected write")), \
                patch("subprocess.run", side_effect=offline):
            out = self.cmd("init", success)
        self.assertEqual(before, snapshot())
        return out

    def test_new_and_explicit_routes(self):
        with patch("tugboat.prompts.interactive", return_value=True), \
                patch("tugboat.onboarding.choose", return_value=0) as welcome:
            self.cmd("init")
            welcome.assert_called_once()
            self.cmd("init --solo --yes")
        with patch("tugboat.initstate.route", side_effect=AssertionError):
            self.cmd("init --check")
            with patch("tugboat.prompts.interactive", return_value=False):
                self.cmd("init", False)

    def test_clone_shared_approval_worktree_and_host_drift(self):
        team = self.repo("product", "team")
        write(team / "permissions/ai-tools.json", {"schema": "tug.ai-tools/1", "models": [], "mcp_servers": [],
              "agent_tools": [{"id": host, "name": host} for host in observed.SURFACES]})
        commit(team)
        self.approve(team=team)
        self.cmd("init --layered --team-repo https://github.com/acme/product --project shop --yes")
        commit(self.app)
        out = self.plain()
        self.assertIn("tug init --check", out)
        for host in observed.SURFACES:
            self.assertIn(host, out)
        clone = self.base / "clone"
        git("clone", "-q", str(self.app), str(clone), cwd=self.base)
        with contextlib.chdir(clone):
            out = self.plain(False)
            self.assertIn("Project shop", out)
            self.assertIn("acme/product", out)
            self.assertIn("tugboat-trust.json", out)
            self.assertIn("Local inputs match the lock", out)
            self.assertIn(git("rev-parse", "HEAD", cwd=team), out)
        other = self.base / "other"
        git("worktree", "add", "--detach", str(other), cwd=self.app)
        with contextlib.chdir(other):
            out = self.plain()
            self.assertIn("Verified local team revision", out)
            self.assertIn("tug init --resume", out)
            self.cmd("init --resume")
            self.assertIn("tug init --check", self.plain())
        (self.app / hostfiles.RULES_FILE).unlink()
        self.assertIn("tug init --resume", self.plain())
        self.config.unlink()
        self.assertIn(apprepo.CONFIG, self.plain(False))
        git("rm", "--cached", apprepo.CONFIG, apprepo.LOCK, cwd=self.app)
        self.lock.unlink()
        self.assertIn(apprepo.LOCK, self.plain(False))

    def test_uninstalled_clone_with_deleted_inputs_does_not_start_team_setup(self):
        self.cmd("init --solo --project shop --yes")
        commit(self.app)
        clone = self.base / "new"
        git("clone", "-q", str(self.app), str(clone), cwd=self.base)
        with contextlib.chdir(clone):
            self.assertIn("tug init --resume", self.plain())
            git("rm", "-q", apprepo.LOCK, apprepo.CONFIG, cwd=clone)
            self.assertIn("Missing tracked", self.plain(False))

    def test_core_lock_without_manifest_and_invalid_inputs(self):
        self.cmd("init --solo --yes")
        self.assertIn("tug init --check", self.plain())
        self.config.write_bytes(b"\xff")
        self.assertIn(apprepo.CONFIG, self.plain(False))
        self.config.unlink()
        self.lock.unlink()
        self.assertIn(apprepo.LOCK, self.plain(False))

    def test_interrupted_records_are_local_and_must_be_readable(self):
        pending = layerinit._pending(self.app)
        write(pending, {"options": {}})
        self.assertIn("Incomplete saved setup", self.plain(False))
        pending.unlink()
        journal = layersync._journal(self.app)
        write(journal, {"some-file": {}})
        self.assertIn("Incomplete installation journal", self.plain(False))
        write(journal, {apprepo.LOCK: {"before": None, "after": "0" * 64, "mode": 384}})
        self.assertIn("tug init --resume", self.plain())

    def test_damaged_journal_never_restores_files(self):
        journal = layersync._journal(self.app)
        self.cmd("init --solo --yes")
        before = self.lock.read_bytes()
        write(journal, "{")
        self.assertIn("Damaged installation journal", self.plain(False))
        for invalid in ({"before": "broken!"}, {"after": []}, {"mode": "384"}):
            with self.subTest(invalid=invalid):
                entry = {"before": None, "after": layersync.digest(before), "mode": 0o600}
                write(journal, {apprepo.LOCK: {**entry, **invalid}})
                self.assertIn("Damaged installation journal", self.plain(False))
                self.assertIn("Damaged installation journal", self.cmd("init --resume", False))
                self.assertEqual(self.lock.read_bytes(), before)
                self.assertTrue(journal.exists())

    def test_migration_requires_valid_backup_for_coexisting_markers(self):
        team = self.repo("legacy")
        team_repo.new_team_repo(team)
        write(team / "profile.json", PROFILE)
        write(self.app / ".tugboat/state.json", dict(schema=teamcopy.STATE_SCHEMA,
              team_repo="https://github.com/acme/legacy", revision=commit(team),
              tool_version="1.0.0", refreshed_at="now", files=0))
        self.approve(team=team)
        self.cmd("init --migrate --yes")
        self.assertIn("tug init --check", self.plain())
        backup = layersync._journal(self.app).with_name("tugboat-migration.json")
        records = json.loads(backup.read_text())
        write(backup, {})
        self.assertIn("Conflicting Team", self.plain(False))
        for scope in ({}, {"platform": [], "repo": "acme/shop-ios"}):
            records[apprepo.LOCK]["scope"] = scope
            write(backup, records)
            self.assertIn("Conflicting Team", self.plain(False))

    def test_missing_organisation_with_team_and_inherited_organisation(self):
        team = self.repo("product", "team")
        org = self.repo("standards", "organisation")
        self.approve(team=team, organisation=org)
        url = "https://github.com/acme/standards"
        self.cmd(f"init --layered --team-repo https://github.com/acme/product --organisation {url} --yes")
        config = json.loads(self.config.read_text())
        del config["organisation"]
        write(self.config, config)
        self.assertIn("enrolled organisation", self.plain(False))
        manifest = team / layers.MANIFEST
        write(manifest, dict(json.loads(manifest.read_text()), organisation=url))
        commit(team)
        self.approve(team=team, organisation=org)
        self.cmd("init --layered --yes")
        self.assertIn("Verified local organisation revision", self.plain())

    def test_resume_after_detach_finished_before_pending_cleanup(self):
        team = self.repo("product", "team")
        org = self.repo("standards", "organisation")
        self.approve(team=team, organisation=org)
        self.cmd("init --layered --team-repo https://github.com/acme/product "
                 "--organisation https://github.com/acme/standards --yes")
        self.approve(team=team)
        pending = layerinit._pending(self.app)
        unlink = Path.unlink

        def interrupt(path, *args, **kwargs):
            if path == pending:
                raise OSError("interrupted cleanup")
            return unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", interrupt):
            self.assertIn("interrupted cleanup", self.cmd("init --detach organisation --yes", False))
        self.assertIn("tug init --resume", self.plain())
        before = self.config.read_bytes(), self.lock.read_bytes()
        self.assertNotIn("organisation", json.loads(before[0]))
        self.cmd("init --resume")
        self.assertFalse(pending.exists())
        self.assertEqual(before, (self.config.read_bytes(), self.lock.read_bytes()))
        self.cmd("init --check")

    def test_legacy_proposal_requires_fresh_review(self):
        original = layersync._replace

        def interrupt(path, data, mode):
            if path == self.app / layersync.MANIFEST:
                raise OSError("interrupted")
            original(path, data, mode)

        with patch.object(layersync, "_replace", side_effect=interrupt):
            self.cmd("init --solo --project shop --yes", False)
        pending = layerinit._pending(self.app)
        saved = json.loads(pending.read_text())
        write(pending, {key: saved[key] for key in ("options", "lock")})
        write(self.app / "README.md", "changed checkout")
        commit(self.app)
        self.assertIn("Cannot verify the saved checkout", self.plain(False))
        self.assertIn("Cannot verify the saved checkout", self.cmd("init --resume", False))
        self.assertFalse(self.lock.exists())
        self.assertTrue(pending.exists())
        self.cmd("init --solo --project shop --yes")
        self.assertFalse(pending.exists())

    def test_missing_enrolled_team(self):
        team = self.repo("product", "team")
        self.approve(team=team)
        self.cmd("init --layered --team-repo https://github.com/acme/product --yes")
        write(self.config, {"schema": "tug.config/1"})
        self.assertIn("Missing enrolled team", self.plain(False))

    def test_interrupted_setup_rechecks_checkout_and_revisions(self):
        team = self.repo("product", "team")
        self.approve(team=team)
        original = layersync._replace

        def interrupt(path, data, mode):
            if path == self.app / layersync.MANIFEST:
                raise OSError("interrupted")
            original(path, data, mode)

        with patch.object(layersync, "_replace", side_effect=interrupt):
            self.cmd("init --layered --team-repo https://github.com/acme/product --yes", False)
        self.assertIn("tug init --resume", self.plain())
        write(team / "README.md", "new revision")
        commit(team)
        self.approve(team=team)
        self.assertIn("configuration changed", self.cmd("init --resume", False))
        write(self.app / "README.md", "new checkout")
        commit(self.app)
        self.assertIn("checkout changed", self.cmd("init --resume", False))
        self.assertTrue(layerinit._pending(self.app).exists())
        self.assertFalse(self.lock.exists())


class TeamDetectionTests(InitCase):
    def test_team_and_progress_stay_in_team_mode(self):
        self.ok(self.ios, "--yes", "--team-repo", TEAM, *FIRST)
        with patch("tugboat.sync.sync_team_repo", side_effect=AssertionError), \
                patch("tugboat.readiness.run", return_value=0) as ready:
            self.assertIn("Existing Team installation", self.ok(self.ios, answers=[""]))
            self.assertFalse(ready.call_args.kwargs["resume"])
            onboarding_progress.save(self.ios, self.address, "later")
            self.assertIn("Resume", self.ok(self.ios, answers=[""]))
            self.assertTrue(ready.call_args.kwargs["resume"])
        write(self.ios / apprepo.CONFIG, {"schema": "tug.config/1"})
        code, _, err = self.init(self.ios, answers=[])
        self.assertEqual(code, 1)
        self.assertIn("Conflicting Team", err)
