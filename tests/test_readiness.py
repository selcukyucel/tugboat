import json
from datetime import datetime, timedelta, timezone
from unittest import mock

from tugboat import appsync, observed, onboarding_progress, paths, setup, sync, team_repo, teamcopy
from test_init import FIRST, TEAM, InitCase
from test_setup import SetupCase


class DeveloperReadinessTests(SetupCase):
    def test_configured_claude_hooks_do_not_override_a_team_exclusion(self):
        path = "permissions/ai-tools.json"
        register = json.loads(self.git(self.remote, "show", f"main:{path}"))
        register["agent_tools"] = [{"id": "copilot-cli", "name": "Copilot CLI"}]
        self.push(path, json.dumps(register))
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        self.connect("claude-code")
        observed.record_hook(self.ios, "claude-code", "session_start", "s", sync_ok=True)
        observed.record_hook(self.ios, "claude-code", "command_check", "s")
        out = self.check("--tool", "claude-code")
        self.assertIn("Claude Code hooks are ready", out)
        self.assertIn("Claude Code is not approved", out)
        self.assertNotIn("Ready for a development session", out)

    def check(self, *args):
        code, out, err = self.init(self.ios, "--check", *args, answers=[])
        self.assertEqual((code, err), (0, ""), out)
        return out

    def connect(self, tool="codex"):
        result = self.tug(self.ios, "setup", tool, answers=["y"])
        self.assertEqual(result[0], 0, result)
        self.log.unlink()

    def observe(self, session="new", now=None):
        observed.record_hook(self.ios, "codex", "session_start", session, now, sync_ok=True)
        observed.record_hook(self.ios, "codex", "command_check", session, now)

    def test_resume_later_from_welcome_without_repeating_init_or_starting_sync(self):
        self.ok(self.ios, answers=["developer", "y", "2", "later"])
        before = self.proposals()
        with mock.patch("tugboat.sync.sync_team_repo", side_effect=AssertionError("unexpected fetch")):
            self.assertIn("deferred", self.check())
            out = self.ok(self.ios, answers=["", "1", "y"])
            self.assertIn("Resume", out)
            self.assertNotIn("Is this right?", out)
            self.assertNotIn("Which roles", out)
            self.assertIn("No fresh session", out)
        self.assertTrue(self.log.exists())
        self.assertTrue(self.config_file.exists())
        self.assertEqual(self.proposals(), before)
        self.assertEqual(self.git(self.ios, "status", "--porcelain"), "")

    def test_failed_launch_can_reopen_without_rewriting_hooks_or_silently_approving(self):
        with mock.patch.object(setup, "_open", return_value=9):
            self.assertEqual(self.tug(self.ios, "setup", "codex", answers=["y"])[0], 1)
        before = self.config_file.stat().st_mtime_ns
        self.assertIn("launch did not finish", self.check())
        self.ok(self.ios, "--resume", answers=[""])
        self.assertFalse(self.log.exists())
        self.ok(self.ios, "--resume", answers=["y"])
        self.assertTrue(self.log.exists())
        self.assertEqual(self.config_file.stat().st_mtime_ns, before)
        self.assertFalse((self.ios / ".codex/config.toml").exists())

    def test_choosing_an_already_verified_tool_skips_configuration_and_launch(self):
        self.connect()
        self.observe()
        onboarding_progress.save(self.ios, self.address, "later")
        before = self.config_file.stat().st_mtime_ns
        out = self.ok(self.ios, "--resume", answers=["1"])
        self.assertIn("Codex hooks are ready", out)
        self.assertIn("Codex is not approved", out)
        self.assertNotIn("Ready for a development session", out)
        self.assertIn("Codex hooks are ready", self.check())
        self.assertFalse(self.log.exists())
        self.assertEqual(self.config_file.stat().st_mtime_ns, before)

    def test_role_prompt_can_resume_after_interruption(self):
        onboarding_progress.save(self.ios, self.address, "roles")
        self.assertIn("Role selection is unfinished", self.check())
        out = self.ok(self.ios, "--resume", answers=["2", "later"])
        self.assertIn("Your roles: Developer", out)
        self.assertIn("deferred", self.check())
        self.assertFalse(self.log.exists())

    def test_command_check_and_session_need_matching_identity_tool_and_revision(self):
        with mock.patch("tugboat.brief.signing_account", return_value="lee"):
            self.connect()
            observed.record_hook(self.ios, "codex", "session_start", "s", sync_ok=True)
            self.assertIn("Ask Codex to run git status", self.check())
            observed.record_hook(self.ios, "codex", "command_check", "s")
            self.assertIn("Codex hooks are ready", self.check())
            self.assertNotIn("Ready for a development session", self.check("--tool", "claude-code"))
            with mock.patch("tugboat.brief.signing_account", return_value="kim"):
                self.assertNotIn("Codex hooks are ready", self.check())
                self.assertIn("No matching session", self.check("--tool", "codex"))
            self.assertIn("Codex hooks are ready", self.check())
            self.push("README.md", "team changed")
            self.assertTrue(self.sync().ok)
            self.assertIn("Run tug sync", self.check())
            self.assertTrue(appsync.run(self.ios, self.address).rules_synced)
            self.assertIn("No matching session", self.check())
            self.observe()
            self.assertIn("Codex hooks are ready", self.check())

    def test_failed_sync_cannot_pass_and_repair_requires_a_person(self):
        self.connect()
        self.observe()
        saved = sync.read_state(self.address)
        sync._write_state(self.address, dict(saved, last_error="offline"))
        with mock.patch.object(appsync, "run", side_effect=AssertionError("unexpected sync")):
            self.assertIn("last sync failed", self.check())
            self.assertNotIn("Codex hooks are ready", self.ok(self.ios, "--resume"))
            self.ok(self.ios, "--resume", answers=["n"])
        self.assertEqual(sync.read_state(self.address)["last_error"], "offline")
        self.ok(self.ios, "--resume", answers=["y"])
        self.assertIsNone(sync.read_state(self.address)["last_error"])
        self.assertFalse(self.log.exists())

    def test_stale_session_and_old_or_invalid_progress_are_never_proof(self):
        self.connect()
        events = observed.read(self.ios)
        events["codex"].pop("setup_started")
        observed._write(self.ios, events)
        self.observe(now=datetime.now(timezone.utc) - timedelta(days=31))
        self.assertIn("session is stale", self.check())
        file = onboarding_progress._path(self.ios, self.address)
        for bad in ("{", json.dumps({"schema": onboarding_progress.SCHEMA, "step": "verify", "surface": "../x"})):
            file.write_text(bad)
            self.assertIn("Choose a coding tool", self.check())
            self.assertEqual(file.read_text(), bad)
        self.assertFalse(self.log.exists())

    def test_no_mutation_or_other_team_reuse(self):
        self.connect()
        self.observe()
        def snapshot():
            return {file: file.read_bytes() for folder in (self.ios / ".tugboat", paths.tug_home() / "onboarding")
                    for file in folder.rglob("*") if file.is_file()}
        before = snapshot()
        self.assertIn("Codex hooks are ready", self.ok(self.ios, "--resume", answers=[]))
        self.assertIn("Codex hooks are ready", self.ok(self.ios, "--resume"))
        code, _, err = self.init(self.ios, "--resume", "--team-repo", "git@github.com:acme/other.git", answers=[])
        self.assertEqual(code, 1)
        self.assertIn("different team", err)
        self.assertEqual(before, snapshot())
        self.assertFalse(self.log.exists())

    def test_removed_configuration_and_missing_program_require_repair(self):
        self.connect()
        self.observe()
        self.config_file.unlink()
        self.assertIn("No project hook", self.check())
        self.ok(self.ios, "--resume", answers=["n"])
        self.assertFalse(self.config_file.exists())
        self.assertFalse(self.log.exists())
        with mock.patch("tugboat.readiness.shutil.which", return_value=None):
            self.assertIn("Cannot find codex", self.check())
        self.ok(self.ios, "--resume", answers=["y"])
        self.assertIn("No fresh session", self.check())

    def test_partial_team_copy_requires_consent_to_rebuild(self):
        self.connect()
        self.observe()
        marker = teamcopy.copy_path(self.ios) / team_repo.MARKER
        original = marker.read_bytes()
        marker.unlink()
        self.assertIn("tug sync --force", self.check())
        self.ok(self.ios, "--resume", answers=["n"])
        self.assertFalse(marker.exists())
        self.ok(self.ios, "--resume", answers=["y"])
        self.assertEqual(marker.read_bytes(), original)
        self.assertIn("Codex hooks are ready", self.check())
        self.assertFalse(self.log.exists())

    def test_no_tool_can_reuse_another_checkout(self):
        from test_init import IOS_FILES

        self.connect()
        self.observe()
        other = self.app("second-checkout", IOS_FILES, "acme/shop-ios")
        self.ok(other, "--yes", "--team-repo", TEAM)
        observed._write(other, observed.read(self.ios))
        other_config = other / ".codex/hooks.json"
        other_config.parent.mkdir(exist_ok=True)
        other_config.write_bytes(self.config_file.read_bytes())
        self.assertIn("Choose a coding tool", self.ok(other, "--check"))
        self.assertIn("No matching session", self.ok(other, "--check", "--tool", "codex"))


class ReaderReadinessTests(InitCase):
    def test_readers_see_only_their_material_and_can_continue_offline(self):
        self.ok(self.ios, "--yes", "--team-repo", TEAM, *FIRST)
        guide = self.work / team_repo.GUIDE
        self.push(team_repo.GUIDE, guide.read_text().replace("No build linked yet | —", "[Build](https://example.test/report) | 2000-01-01"))
        self.assertTrue(self.sync().ok)
        sync._write_state(self.address, dict(sync.read_state(self.address), last_error="unavailable"))
        with mock.patch("tugboat.brief.signing_account", return_value="kim"), \
             mock.patch("tugboat.sync.sync_team_repo", side_effect=AssertionError("no fetch")), \
             mock.patch("tugboat.doctor.check_host_files", side_effect=AssertionError("no app checks")):
            self.ok(self.ios, answers=["qa", "3,4"])
            out = self.ok(self.tmp, "--resume", "--team-repo", TEAM, answers=[])
            self.assertIn("last sync failed", out)
            self.assertIn("Test plan and build report: the guide lists a link", out)
            self.assertIn("Review date 2000-01-01 is stale", out)
            self.assertNotIn("example.test", out)
            self.assertIn("README.md#qa", out)
            manager = self.ok(self.ios, "--check", "--activity", "manager", answers=[])
            self.assertIn("Delivery risks and owners: no link verified", manager)
            self.assertIn("README.md#manager", manager)
            self.assertIn("README.md#qa", self.ok(self.ios, "--check", answers=[]))

    def test_pending_profile_review_is_preserved(self):
        self.ok(self.ios, "--yes", "--team-repo", TEAM, *FIRST)
        proposals = self.proposals()
        self.assertIn("awaits review", self.ok(self.ios, "--check"))
        self.assertEqual(self.proposals(), proposals)
        self.assertTrue(self.pending())

    def test_no_repository_or_conflicting_options(self):
        self.assertIn("Start here", self.ok(self.tmp, "--check", "--activity", "product"))
        self.assertIn("Open the app checkout", self.ok(self.tmp, "--resume", "--activity", "developer"))
        for args in (("--check", "--yes"), ("--check", "--change"), ("--resume", "--activity", "product", "--tool", "codex")):
            self.assertEqual(self.init(self.tmp, *args)[0], 1)
        self.assertFalse(paths.tug_home().exists())
