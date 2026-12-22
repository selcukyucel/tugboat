import json
from unittest.mock import patch

from test_configlock import commit, write
from test_formats import PROFILE
from test_init import FIRST, TEAM
from test_layerinit import InitFixture
from test_publish import PublishCase
from test_records import CLAIM
from tugboat import apprepo, hostfiles, layerinit, layers, layersync, localtasks, locksource
from tugboat import observed, paths, permissions, prompts, publish, team_repo, teamcopy


class SourceMenuTests(InitFixture):
    def menu(self, *answers, command="setup layers", success=True):
        with patch.object(prompts, "interactive", return_value=True), patch("builtins.input", side_effect=answers):
            return self.cmd(command, success)

    def snapshot(self):
        return {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in self.base.rglob("*") if p.is_file()}

    def interrupt_team(self):
        replace = layersync._replace

        def interrupt(path, data, mode):
            if path == self.app / layersync.MANIFEST:
                raise OSError("interrupted")
            replace(path, data, mode)

        with patch.object(layersync, "_replace", side_effect=interrupt):
            self.assertIn("tug init --resume", self.menu("team", "y", success=False))
        self.assertTrue(layerinit._pending(self.app).exists())

    def test_source_change_does_not_adopt_project_drift(self):
        self.cmd("init --solo --platform ios --project shop --yes")
        self.approve(team=self.repo("product", "team"))
        manifest = json.loads(self.config.read_text())
        manifest["project"]["id"] = "other"
        write(self.config, manifest)
        for missing in (False, True):
            with self.subTest(missing=missing):
                if missing:
                    self.config.unlink()
                before = self.snapshot()
                out = self.menu("team", "y", success=False)
                self.assertIn("Restore the reviewed configuration", out)
                self.assertEqual(before, self.snapshot())

    def test_changed_approval_after_interruption_requires_revised_confirmation(self):
        self.cmd("init --solo --platform ios --project shop --yes")
        team = self.repo("product", "team")
        self.approve(team=team)
        self.interrupt_team()
        write(team / "README.md", "Updated guidance")
        revision = commit(team)
        self.approve(team=team)
        before = self.snapshot()
        self.assertIn("approved configuration changed", self.cmd("init --resume", False))
        out = self.menu("resume", "y", "n")
        self.assertIn("Setup paused", out)
        self.assertIn(revision, out)
        self.assertEqual(before, self.snapshot())
        out = self.menu("resume", "y", "y")
        self.assertIn("Ready.", out)
        self.assertFalse(layerinit._pending(self.app).exists())
        self.assertEqual(json.loads(self.lock.read_text())["sources"]["team"]["commit"], revision)
        self.assertEqual(json.loads(self.config.read_text())["project"]["id"], "shop")

    def test_restart_after_replacement_approval(self):
        self.cmd("init --solo --yes")
        self.approve(team=self.repo("product", "team"))
        self.interrupt_team()
        self.approve(team=self.repo("replacement", "team"))
        before = self.snapshot()
        self.menu("restart", "n")
        self.assertEqual(before, self.snapshot())
        self.menu("restart", "y")
        self.assertFalse(layerinit._pending(self.app).exists())
        self.assertEqual(self.lock.read_bytes(), before[self.lock][1])
        self.assertIn("Ready.", self.menu("team", "y"))
        self.assertIn("replacement", json.loads(self.config.read_text())["team"])

    def test_restart_restores_partial_writes_after_interrupted_recovery(self):
        self.cmd("init --solo --yes")
        self.cmd("task start LOCAL-1")
        history = localtasks._events(self.app)
        old = self.lock.read_bytes()
        self.approve(team=self.repo("product", "team"))
        journal = layersync._journal(self.app)
        with patch.object(layersync, "_recover", side_effect=OSError("recovery interrupted")):
            self.interrupt_team()
        self.assertTrue(journal.exists())
        self.assertNotEqual(self.lock.read_bytes(), old)
        before = self.snapshot()
        self.menu("restart", "n")
        self.assertEqual(before, self.snapshot())
        self.menu("restart", "y")
        self.assertFalse(journal.exists())
        self.assertFalse(layerinit._pending(self.app).exists())
        self.assertFalse(self.config.exists())
        self.assertEqual(self.lock.read_bytes(), old)
        self.assertEqual(localtasks._events(self.app), history)
        self.assertIn("Ready.", self.menu("team", "y"))

    def test_independent_sources_approved_together(self):
        self.cmd("init --solo --yes")
        self.approve(team=self.repo("product", "team"), organisation=self.repo("standards", "organisation"))
        before = self.snapshot()
        for role in ("team", "organisation"):
            out = self.menu(role, "n")
            self.assertIn("Pin team", out)
            self.assertIn("Pin organisation", out)
            self.assertEqual(before, self.snapshot())
        self.assertIn("Ready.", self.menu("organisation", "y"))
        self.assertEqual(set(json.loads(self.lock.read_text())["sources"]), {"organisation", "team"})
        self.assertIn("Detach Organisation", self.menu("keep"))

    def test_offline_inspection_keep_cancel_and_returning_route(self):
        self.cmd("init --solo --yes")
        before = self.snapshot()
        with patch.object(locksource, "run_process", side_effect=AssertionError), \
                patch("socket.socket.connect", side_effect=AssertionError):
            self.assertIn("tug init --layers", self.menu(command="init"))
            for command in ("setup layers --check", "setup layers", "init --layers"):
                out = self.menu(*([] if "--check" in command else [""]), command=command)
                for text in ("Core — active", "Project — optional", "Team — optional", "Organisation — optional", "Ready."):
                    self.assertIn(text, out)
            self.assertIn("Setup cancelled", self.menu("project", "shop", "n"))
        self.assertEqual(before, self.snapshot())
        self.cmd("init --layers --yes", False)
        self.assertIn("administrator", self.menu("team", success=False))
        (self.app / hostfiles.RULES_FILE).unlink()
        self.assertIn("tug init --resume", self.cmd("setup layers --check", False))

    def test_incremental_setup_and_approved_release(self):
        self.cmd("init --solo --yes")
        self.cmd("task start WORK-1")
        history = localtasks._events(self.app)
        out = self.menu("project", "shop", "y", command="init --layers")
        for text in ("Gain guidance — project", "Git — Create .tugboat/config.yaml", "Running tug init --check"):
            self.assertIn(text, out)
        team = self.repo("product", "team")
        org = self.repo("standards", "organisation")
        self.approve(team=team)
        out = self.menu("team", "y")
        for text in ("Gain guidance — team", "Pin team", "trusted signer", "Ready."):
            self.assertIn(text, out)
        self.approve(team=team, organisation=org)
        self.assertIn("Gain guidance — organisation", self.menu("organisation", "y"))
        before = self.snapshot()
        self.assertIn("Detach requires", self.menu("detach-organisation", success=False))
        self.assertEqual(before, self.snapshot())
        self.approve(team=team)
        self.assertIn("Lose guidance — organisation", self.menu("detach-organisation", "y"))
        self.assertEqual(json.loads(self.config.read_text())["project"]["id"], "shop")
        self.assertEqual(localtasks._events(self.app), history)
        self.assertEqual(set(json.loads(self.lock.read_text())["sources"]), {"team"})

    def test_organisation_first_changed_approval_interruption_and_resume(self):
        self.cmd("init --solo --yes")
        org = self.repo("standards", "organisation")
        team = self.repo("product", "team")
        self.approve(organisation=org)
        self.menu("organisation", "y")
        self.approve(organisation=org, team=team)
        old = self.lock.read_bytes()

        def change(_):
            self.approve(organisation=org)
            return True

        with patch.object(prompts, "confirm", side_effect=change):
            self.assertIn("changed during preview", self.menu("team", success=False))
        self.assertEqual(self.lock.read_bytes(), old)
        self.approve(organisation=org, team=team)
        self.interrupt_team()
        self.assertEqual(self.lock.read_bytes(), old)
        self.assertIn("Ready.", self.menu("resume", "y"))
        self.assertEqual(set(json.loads(self.lock.read_text())["sources"]), {"organisation", "team"})

    def test_required_parent_and_offline_verification(self):
        self.cmd("init --solo --yes")
        org = self.repo("standards", "organisation")
        team = self.repo("product", "team")
        manifest = team / layers.MANIFEST
        write(manifest, dict(json.loads(manifest.read_text()), organisation="https://github.com/acme/standards"))
        commit(team)
        self.approve(team=team, organisation=org)
        self.menu("team", "y")
        before = self.snapshot()
        with patch.object(locksource, "_fetch", side_effect=AssertionError):
            out = self.menu("keep")
        self.assertIn("Team requires its parent Organisation", out)
        self.assertNotIn("Detach Organisation", out)
        self.assertNotIn("Change Organisation", out)
        self.assertEqual(before, self.snapshot())
        self.approve(team=team)
        self.assertNotIn("Detach Organisation", self.cmd("setup layers --check", False))

    def test_policy_preview_and_refresh_preserve_personal_trust(self):
        self.cmd("init --solo --yes")
        settings = self.app / layersync.SETTINGS
        write(settings, dict(json.loads(settings.read_text()), disableAllHooks=True))
        org = self.repo("standards", "organisation")
        write(org / permissions.SOURCE, {"schema": "tug.protected-paths/1", "paths": [
              {"pattern": "Private/**", "reason": "Private data", "platform": "any"}]})
        write(org / "permissions/ai-tools.json", {"schema": "tug.ai-tools/1", "models": [], "mcp_servers": [],
              "agent_tools": [{"id": observed.CLAUDE, "name": "Claude Code"}]})
        first = commit(org)
        self.approve(organisation=org)
        before = self.snapshot()
        preview = self.menu("organisation", "")
        for message in ("Gain protected path — Private/**", "Lose tool approval — codex",
                        "Lose tool approval — copilot-vscode", "Lose tool approval — copilot-cli", first):
            self.assertIn(message, preview)
        self.assertEqual(before, self.snapshot())
        self.menu("organisation", "y")
        write(org / permissions.SOURCE, {"schema": "tug.protected-paths/1", "paths": []})
        latest = commit(org)
        self.approve(organisation=org)
        out = self.menu("refresh", "y")
        for message in (first, latest, "Lose protected path — Private/**", "Ready."):
            self.assertIn(message, out)
        self.assertTrue(json.loads(settings.read_text())["disableAllHooks"])
        self.assertEqual(json.loads(self.lock.read_text())["sources"]["organisation"]["commit"], latest)

    def test_migration_choices_can_be_cancelled_or_resolved_without_flags(self):
        team = self.repo("legacy")
        team_repo.new_team_repo(team)
        write(team / "profile.json", PROFILE)
        write(self.app / ".tugboat/state.json", dict(schema=teamcopy.STATE_SCHEMA,
              team_repo="https://github.com/acme/legacy", revision=commit(team),
              tool_version="1.0.0", refreshed_at="now", files=0))
        local = self.app / layersync.PROJECT_PROFILE
        write(local, dict(PROFILE, ci_features=[]))
        self.approve(team=team)
        before = self.snapshot()
        self.assertIn("Migration cancelled", self.menu("migrate", "cancel"))
        self.assertEqual(before, self.snapshot())
        self.assertIn("Ready.", self.menu("migrate", "team", "y"))
        self.assertEqual(json.loads(local.read_text()), PROFILE)


class MigrationTests(PublishCase):
    def test_migrate_and_rollback_keep_signed_and_local_records(self):
        self.ok(self.ios, "--yes", "--team-repo", TEAM, *FIRST)
        self.merge()
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        self.write(CLAIM)
        publish.publish(self.address, publish.plan(self.address))
        signatures = self.signatures()
        records = self.git(self.remote, "rev-parse", "records")
        state = teamcopy.read_state(self.ios)
        trust = apprepo.trust_file(self.ios)
        approval = dict(schema="tug.trust/1", platform="ios", repo="acme/shop-ios", expires="2099-01-01T00:00:00Z",
                        sources={"team": dict(url=TEAM, cache=str(paths.team_repo_clone(self.address)), commit=state["revision"])})
        write(trust, approval)
        out = self.ok(self.ios, answers=["layers", "migrate", "y"])
        self.assertIn("Migration is optional", out)
        self.assertIn("Ready.", out)
        self.assertEqual(self.tug(self.ios, "task", "start", "--local", "LOCAL-5")[0], 0)
        self.assertEqual(self.tug(self.ios, "setup", "layers", answers=["rollback"])[0], 1)
        write(trust, dict(approval, sources={}))
        code, out, err = self.tug(self.ios, "setup", "layers", answers=["rollback", "y"])
        self.assertEqual(code, 0, out + err)
        self.assertIn("Restored the previous installation", out)
        self.assertEqual(teamcopy.read_state(self.ios), state)
        self.assertIn("LOCAL-5", self.tug(self.ios, "task", "report", "--local")[1])
        self.assertEqual(self.git(self.remote, "rev-parse", "records"), records)
        self.assertEqual(self.signatures(), signatures)
