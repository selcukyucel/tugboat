import contextlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_cli import run
from test_configlock import write, commit
from test_formats import PROFILE
from test_init import FIRST, TEAM
from test_publish import PublishCase
from test_records import CLAIM
from tugboat import hook, paths, publish
from tugboat import apprepo, hostfiles, layers, layersync, localtasks, locksource, observed, team_repo, teamcopy
from tugboat.gitrun import git


class InitFixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.app = self.repo("shop-ios")
        self.enterContext(contextlib.chdir(self.app))
        self.enterContext(patch.dict(os.environ, TUG_HOME=str(self.base / "home"), TUG_COMMAND="/opt/tools/tug"))
        self.trust = apprepo.trust_file(self.app)
        self.config = self.app / apprepo.CONFIG
        self.lock = self.app / apprepo.LOCK

    def repo(self, name, role=None):
        repo = self.base / name
        git("init", "-q", "-b", "main", str(repo), cwd=self.base)
        git("remote", "add", "origin", f"https://github.com/acme/{name}", cwd=repo)
        if role:
            write(repo / layers.MANIFEST, {"schema": "tug.layer/1", "id": name, "role": role, "version": "1.0.0"})
            commit(repo)
        return repo

    def approve(self, **sources):
        data = {"schema": "tug.trust/1", "platform": "ios", "repo": "acme/shop-ios",
                "expires": "2099-01-01T00:00:00Z", "sources": {}}
        for role, source in sources.items():
            data["sources"][role] = dict(url=git("remote", "get-url", "origin", cwd=source), cache=str(source),
                                         commit=git("rev-parse", "HEAD", cwd=source))
        write(self.trust, data)

    def cmd(self, command, success=True):
        code, out, err = run(*command.split())
        self.assertEqual(code, 0 if success else 1, command + out + err)
        self.assertNotIn("internal error", err)
        return out + err


class InitTests(InitFixture):
    def test_solo_history_and_host_readiness(self):
        git("remote", "remove", "origin", cwd=self.app)
        with patch.object(locksource, "_fetch", side_effect=AssertionError), patch.object(
                locksource, "run_process", side_effect=AssertionError):
            self.cmd("init --solo --preview")
            self.assertFalse(self.lock.exists())
            self.cmd("init --solo --yes")
            self.assertFalse(self.config.exists())
            self.cmd("task start WORK-1")
            self.cmd("task release WORK-1 --reason pause --next inspect")
            self.cmd("task resume WORK-1")
            self.assertIn("inspect", self.cmd("task report WORK-1"))
            self.assertIn("WORK-1", self.cmd("status"))
            self.assertIn("inspect", self.cmd("records history WORK-1"))
            self.assertIn("Team setup", self.cmd("records publish --yes", False))
            for host in observed.SURFACES:
                self.cmd(f"init --check --tool {host}")
            self.cmd("init --check --activity product")
            (self.app / hostfiles.RULES_FILE).unlink()
            self.cmd("doctor", False)
            self.cmd("init --resume")
            self.cmd("doctor")

    def test_project_drift_during_confirmation_restores_installation(self):
        self.cmd("init --solo --project shop --yes")
        before = self.lock.read_bytes()
        skill = self.app / apprepo.PROJECT / "skills/extra/SKILL.md"
        write(skill, "---\nname: extra\ndescription: Extra\n---\nFirst version.")

        def edit(_):
            write(skill, skill.read_text().replace("First", "Second"))
            return True

        with patch("tugboat.prompts.interactive", return_value=True), patch("tugboat.prompts.confirm", side_effect=edit):
            self.assertIn("drift", self.cmd("init --layered", False))
        self.assertEqual(self.lock.read_bytes(), before)
        self.assertIn("Second", skill.read_text())
        self.assertFalse((self.app / ".claude/skills/extra/SKILL.md").exists())
        self.assertIn("changed", self.cmd("init --resume", False))
        self.cmd("init --layered --yes")
        self.cmd("doctor")

    def test_incremental_adoption_and_governed_detach(self):
        team = self.repo("product", "team")
        org = self.repo("standards", "organisation")
        self.cmd("init --solo --platform ios --project shop --yes")
        solo = json.loads(self.cmd("explain --json"))["locked"]
        self.cmd("task start WORK-2")
        start = localtasks._events(self.app)[0]
        self.approve(team=team)
        before = self.config.read_bytes(), self.lock.read_bytes()
        attach = "init --layered --team-repo https://github.com/acme/product"
        self.assertIn("team", self.cmd(attach + " --preview"))
        self.assertEqual(before, (self.config.read_bytes(), self.lock.read_bytes()))
        self.cmd(attach + " --yes")
        self.approve(team=team, organisation=org)
        self.cmd("init --organisation https://github.com/acme/standards --yes")
        self.assertEqual(json.loads(self.config.read_text())["project"]["id"], "shop")
        self.assertEqual(localtasks._events(self.app), [start])
        history = json.loads(self.cmd(f"explain --task WORK-2 --run {start['id']} --json"))
        self.assertEqual(history["recorded"], solo)
        self.assertEqual(set(history["current"]["revisions"]), {"team", "organisation"})
        self.cmd("task release WORK-2 --reason pause --next review")
        self.cmd("task resume WORK-2")
        self.assertEqual([event["action"] for event in localtasks._events(self.app)], ["start", "release", "resume"])
        self.assertIn("WORK-2", self.cmd("task report"))
        self.cmd("init --detach organisation --yes", False)
        self.config.unlink()
        self.cmd("init --solo --yes", False)
        self.cmd("init --resume", False)
        self.cmd("lock update", False)
        self.trust.unlink()
        self.cmd("lock update", False)
        self.approve(team=team, organisation=org)
        self.cmd("init --layered --project shop --team-repo https://github.com/acme/product --organisation https://github.com/acme/standards --yes")
        self.approve(team=team)
        self.cmd("init --detach organisation --yes")
        self.assertEqual(set(json.loads(self.lock.read_text())["sources"]), {"team"})

    def test_release_cannot_change_the_enrolled_scope(self):
        org = self.repo("standards", "organisation")
        self.approve(organisation=org)
        self.cmd("init --organisation https://github.com/acme/standards --yes")
        before = self.config.read_bytes(), self.lock.read_bytes()
        for changes, args in [({"repo": "acme/other"}, "--repo acme/other"),
                              ({"platform": "android"}, "--platform android")]:
            self.approve()
            write(self.trust, dict(json.loads(self.trust.read_text()), **changes))
            for mode in ("--preview", "--yes"):
                self.assertIn("scope", self.cmd(f"init {args} --detach organisation {mode}", False))
            self.assertIn("scope", self.cmd(f"lock update {args}", False))
            self.assertEqual(before, (self.config.read_bytes(), self.lock.read_bytes()))
        self.config.unlink()
        self.lock.unlink()
        self.assertIn("scope", self.cmd("init --solo --platform android --yes", False))
        self.assertIn("scope", self.cmd("lock create --platform android --repo acme/shop-ios", False))
        self.config.write_bytes(before[0])
        self.lock.write_bytes(before[1])
        self.approve()
        self.cmd("init --detach organisation --yes")
        self.cmd("doctor")

    def test_organisation_then_team_and_install_failure(self):
        org = self.repo("standards", "organisation")
        team = self.repo("product", "team")
        self.approve(organisation=org)
        self.cmd("init --organisation https://github.com/acme/standards --yes")
        before = self.config.read_bytes(), self.lock.read_bytes()
        self.approve(organisation=org, team=team)
        original = layersync._replace

        def fail(path, data, mode):
            if path == self.app / layersync.MANIFEST:
                raise OSError("interrupted")
            original(path, data, mode)

        with patch.object(layersync, "_replace", side_effect=fail):
            self.cmd("init --layered --team-repo https://github.com/acme/product --yes", False)
        self.assertEqual(before, (self.config.read_bytes(), self.lock.read_bytes()))
        self.cmd("init --resume")
        self.cmd("doctor")

    def test_migration_conflict_repeat_and_rollback(self):
        team = self.repo("legacy")
        team_repo.new_team_repo(team)
        write(team / "profile.json", PROFILE)
        revision = commit(team)
        write(self.app / ".tugboat/state.json", dict(schema=teamcopy.STATE_SCHEMA, team_repo="https://github.com/acme/legacy",
              revision=revision, tool_version="1.0.0", refreshed_at="now", files=0))
        local = self.app / layersync.PROJECT_PROFILE
        write(local, dict(PROFILE, ci_features=[]))
        self.approve(team=team)
        self.assertIn("competing", self.cmd("init --migrate --yes", False).lower())
        self.assertFalse(self.lock.exists())
        self.cmd("init --migrate --prefer team --yes")
        self.assertEqual(json.loads(local.read_text()), PROFILE)
        before = self.lock.read_bytes()
        self.cmd("init --migrate --yes")
        self.assertEqual(self.lock.read_bytes(), before)
        self.cmd("init --rollback --yes", False)
        self.approve()
        archive = self.trust.with_name("tugboat-released-trust.json")
        backup = self.trust.with_name("tugboat-migration.json")
        archive.mkdir()
        self.cmd("init --rollback --preview", False)
        self.cmd("init --rollback --yes", False)
        self.assertEqual(self.lock.read_bytes(), before)
        self.assertTrue(backup.is_file() and self.trust.is_file())
        archive.rmdir()
        original = layersync._replace

        def interrupt(path, data, mode):
            if path == local:
                raise OSError("interrupted restoration")
            original(path, data, mode)

        with patch.object(layersync, "_replace", side_effect=interrupt):
            self.assertIn("interrupted restoration", self.cmd("init --rollback --yes", False))
        self.assertTrue(backup.exists() and archive.exists())
        self.assertTrue(apprepo.lock_required(self.app))
        saved_approval = archive.read_bytes()
        write(archive, dict(json.loads(saved_approval), expires="2098-01-01T00:00:00Z"))
        self.cmd("init --rollback --yes", False)
        self.assertTrue(backup.exists())
        archive.write_bytes(saved_approval)
        self.cmd("init --rollback --yes")
        self.assertFalse(backup.exists())
        self.assertFalse(self.lock.exists())
        self.assertEqual(json.loads(local.read_text())["ci_features"], [])
        self.assertEqual(teamcopy.read_state(self.app)["revision"], revision)


class ExistingTeamTests(PublishCase):
    def test_actual_legacy_host_files_survive_round_trip(self):
        self.ok(self.ios, "--yes", "--team-repo", TEAM, *FIRST)
        self.merge()
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        self.write(CLAIM)
        publish.publish(self.address, publish.plan(self.address))
        signatures = self.signatures()
        self.assertEqual(signatures, [["G", "pat-dev", ""]])
        previous_commit = self.git(self.remote, "rev-parse", "records")
        state = teamcopy.read_state(self.ios)
        before = {p: (self.ios / p).read_bytes() for p in hostfiles.read_manifest(self.ios)}
        trust = apprepo.trust_file(self.ios)
        approval = dict(schema="tug.trust/1", platform="ios", repo="acme/shop-ios", expires="2099-01-01T00:00:00Z",
                        sources={"team": dict(url=TEAM, cache=str(paths.team_repo_clone(self.address)), commit=state["revision"])})
        baseline = self.tug(self.ios, "init", "--check")[0]
        write(trust, approval)
        self.assertFalse(apprepo.lock_required(self.ios))
        self.assertEqual(self.tug(self.ios, "init", "--migrate", "--preview")[0], 0)
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        self.assertEqual(self.tug(self.ios, "init", "--check")[0], baseline)
        context = hook.session_start(json.dumps({"cwd": str(self.ios), "transcript_path": "chat"}))
        self.assertTrue(context)
        self.assertNotIn("Configuration lock failed", context)
        self.assertFalse((self.ios / apprepo.LOCK).exists())
        code, out, err = self.tug(self.ios, "init", "--migrate", "--yes")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.tug(self.ios, "profile", "show")[0], 0)
        self.assertEqual(self.tug(self.ios, "init", "--migrate", "--yes")[0], 0)
        self.assertEqual(self.tug(self.ios, "task", "start", "--local", "LOCAL-5")[0], 0)
        self.assertFalse(publish.plan(self.address).pending)
        self.assertEqual(self.git(self.remote, "rev-parse", "records"), previous_commit)
        self.assertEqual(self.signatures(), signatures)
        write(trust, dict(approval, sources={}))
        code, out, err = self.tug(self.ios, "init", "--rollback", "--yes")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(before, {p: (self.ios / p).read_bytes() for p in hostfiles.read_manifest(self.ios)})
        self.assertEqual(teamcopy.read_state(self.ios), state)
        self.assertTrue(self.set_up(self.ios))
        self.assertIn("LOCAL-5", self.tug(self.ios, "task", "report", "--local")[1])
        self.assertEqual(self.git(self.remote, "rev-parse", "records"), previous_commit)
        self.assertEqual(self.signatures(), signatures)
