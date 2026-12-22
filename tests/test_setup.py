import json
import os
import shlex
import sys
from unittest import mock

from tugboat import appsync, codexhooks, hook, observed, settingsmerge, setup

from test_init import IOS_FILES, TEAM
from test_taskstart import KEY, StartCase


class SetupCase(StartCase):
    def setUp(self):
        super().setUp()
        self.bin = self.tmp / "Test tools"
        self.bin.mkdir()
        self.config_file = self.ios / codexhooks.FILE
        self.log = self.tmp / "opened.txt"
        for host in setup.HOSTS.values():
            executable = self.bin / host.program
            executable.write_text('#!/bin/sh\nprintf "%s\\n" "$0" "$PWD" "$@" > "$OPEN_LOG"\n')
            executable.chmod(0o755)
        tug = self.bin / "tug"
        tug.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -m tugboat "$@"\n')
        tug.chmod(0o755)
        env = mock.patch.dict(os.environ, {"PATH": str(self.bin) + os.pathsep + os.environ["PATH"],
                                         "TUG_COMMAND": str(tug), "OPEN_LOG": str(self.log)})
        env.start()
        self.addCleanup(env.stop)


class GuidedSetupTests(SetupCase):
    def test_each_excluded_tool_warns_and_proposes_only_its_own_entry(self):
        path = "permissions/ai-tools.json"
        register = json.loads(self.git(self.remote, "show", f"main:{path}"))
        tools = register["agent_tools"]
        register["agent_tools"] = [{"id": "codex", "name": "Codex"}]
        self.push(path, json.dumps(register))
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        settings = self.ios / settingsmerge.SETTINGS_FILE
        before = settings.read_bytes()
        all_checks = self.tug(self.ios, "setup", "--check", answers=[])[1]
        for number, entry in enumerate(tools, start=2):
            tool, name = entry["id"], entry["name"]
            with self.subTest(tool=tool):
                warning = f"{name} is not approved"
                self.assertIn(warning, all_checks)
                branches = set(self.branches())
                code, out, err = self.tug(self.ios, "setup", tool, "--check", answers=[])
                self.assertEqual((code, err), (0, ""))
                self.assertIn(warning, out)
                self.assertIn(f"Run tug setup {tool}", out)
                self.assertNotIn("Codex bootstrap", out)
                out = self.tug(self.ios, "setup", tool, answers=["request", ""])[1]
                self.assertIn("Nothing was proposed", out)
                self.assertEqual(set(self.branches()), branches)
                out = self.ok(self.ios, answers=["developer", "y", "", "1", str(number), "request", "y"])
                self.assertIn(warning, out)
                self.assertIn(f"Type request to ask the team to approve {name}", out)
                self.assertIn(f"Run tug setup {tool} to continue", out)
                branch, = set(self.branches()) - branches
                self.assertEqual(self.git(self.remote, "diff", "--name-only", "main", branch), path)
                self.assertEqual(json.loads(self.git(self.remote, "show", f"{branch}:{path}")),
                                 {**register, "agent_tools": [*register["agent_tools"], entry]})
                self.assertEqual(json.loads(self.git(self.remote, "show", f"main:{path}")), register)
                self.assertEqual(settings.read_bytes(), before)
                self.assertFalse(self.log.exists())
                self.merge(branch)
                register["agent_tools"].append(entry)
                self.assertEqual(self.tug(self.ios, "sync")[0], 0)
                out = self.tug(self.ios, "setup", tool, answers=["n"])[1]
                self.assertIn(f"{name} approval: approved by the team", out)
                self.assertNotIn("Type request", out)

    def test_codex_request_during_init_needs_review_and_preserves_sync_only(self):
        codexhooks.configure(self.ios, str(self.bin / "tug"))
        original = self.config_file.read_bytes()
        path = "permissions/ai-tools.json"
        register = json.loads(self.git(self.remote, "show", f"main:{path}"))
        register["models"].append({"id": "example", "name": "Existing model", "note": "Keep this"})
        self.push(path, json.dumps(register))
        before = set(self.branches())
        out = self.ok(self.ios, answers=["developer", "y", "", "1", "1", "request", "y"])
        branch, = set(self.branches()) - before
        self.assertIn(branch, out)
        self.assertEqual(self.git(self.remote, "diff", "--name-only", "main", branch), path)
        self.assertEqual(json.loads(self.git(self.remote, "show", f"main:{path}")), register)
        register["agent_tools"].append({"id": "codex", "name": "Codex"})
        self.assertEqual(json.loads(self.git(self.remote, "show", f"{branch}:{path}")), register)
        self.assertEqual(self.config_file.read_bytes(), original)
        self.assertFalse(self.log.exists())
        self.assertIn("Codex is not approved", self.tug(self.ios, "setup", "codex", "--check")[1])
        self.merge(branch)
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        result = self.tug(self.ios, "setup", "codex", answers=["n"])
        self.assertIn("lists Codex as an approved agent tool", result[1])
        self.assertNotIn("Type request", result[1])

    def test_codex_request_cancellation_or_changed_team_revision_does_not_push(self):
        before = self.branches()
        code, out, err = self.tug(self.ios, "setup", "codex", answers=["request", ""])
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Nothing was proposed", out)
        self.push("README.md", "Changed while onboarding")
        code, _, err = self.tug(self.ios, "setup", "codex", answers=["request", "y"])
        self.assertEqual(code, 1)
        self.assertIn("Run tug sync", err)
        self.assertEqual(self.branches(), before)
        self.assertFalse(self.config_file.exists())
        self.assertFalse(self.log.exists())

    def test_join_from_init_and_keep_tool_approval_separate(self):
        other = self.app("new-ios", IOS_FILES, "acme/shop-ios")
        out = self.ok(other, answers=["developer", "join", "connect", "y", TEAM, "2", "1", "1", "y"])
        self.assertLess(out.index("Connect a coding tool now?"), out.index("Which coding tool"))
        self.assertIn("No fresh session verified", out)
        self.assertIn("Codex checkpoints require contract 2", out)
        self.assertTrue(codexhooks.full(other))
        self.assertFalse((other / ".codex/config.toml").exists())
        self.assertEqual(self.log.read_text().splitlines(), [str(self.bin / "codex"), str(other)])
        self.assertEqual(self.git(other, "status", "--porcelain"), "")
        self.assertNotIn(observed.CODEX, observed.read(self.ios))

    def test_later_and_cancel_preserve_sync_only_then_upgrade_on_retry(self):
        codexhooks.configure(self.ios, str(self.bin / "tug"))
        data = json.loads(self.config_file.read_text())
        foreign = {"hooks": [{"type": "command", "command": "echo existing"}]}
        data["hooks"]["SessionStart"].append(foreign)
        self.config_file.write_text(json.dumps(data))
        original = self.config_file.read_bytes()
        for answers in ([""], ["2"], ["1", "5"], ["1", "1", "n"]):
            out = self.ok(self.ios, answers=["developer", "y", "", *answers])
            self.assertIn("Codex is configured for sync only", out)
            self.assertIn("Run tug setup", out)
            self.assertEqual(self.config_file.read_bytes(), original)
            self.assertFalse(self.log.exists())
            self.assertNotIn(observed.CODEX, observed.read(self.ios))
        self.ok(self.ios, answers=["developer", "y", "", "1", "1", "y"])
        self.assertTrue(codexhooks.full(self.ios))
        self.assertIn(foreign, json.loads(self.config_file.read_text())["hooks"]["SessionStart"])
        self.assertTrue(self.log.exists())

    def test_yes_never_enters_setup_even_in_a_terminal(self):
        for answers in (None, []):
            out = self.ok(self.ios, "--yes", answers=answers)
            self.assertNotIn("Connect a coding tool", out)
            self.assertEqual(self.questions, [])
        self.assertFalse(self.config_file.exists())
        self.assertFalse(self.log.exists())

    def test_setup_error_after_init_can_resume_without_reinitialising(self):
        with mock.patch.object(setup, "_open", return_value=9):
            code, out, _ = self.init(self.ios, answers=["developer", "y", "", "1", "1", "y"])
        self.assertEqual(code, 1)
        self.assertIn("Run tug setup to retry", out)
        self.assertTrue(self.set_up(self.ios))
        self.assertTrue(codexhooks.full(self.ios))
        self.assertEqual(self.tug(self.ios, "setup", "codex", answers=["y"])[0], 0)
        self.assertTrue(self.log.exists())

    def test_new_attempt_needs_a_new_session_and_matching_tool(self):
        def status():
            return self.tug(self.ios, "setup", "claude-code", "--check")[1]

        self.ok(self.ios, answers=["developer", "y", "", "1", "2", "y"])
        observed.record_hook(self.ios, observed.CLAUDE, "session_start", "old", sync_ok=True)
        observed.record_hook(self.ios, observed.CLAUDE, "command_check", "old")
        self.assertIn("checked a tool call", status())
        self.assertEqual(self.tug(self.ios, "setup", "claude-code", answers=["y"])[0], 0)
        self.assertIn("No fresh session", status())
        observed.record_hook(self.ios, observed.CLAUDE, "session_start", "old", sync_ok=True)
        self.assertIn("No fresh session", status())
        observed.record_hook(self.ios, observed.CLAUDE, "session_start", "new", sync_ok=True)
        observed.record_hook(self.ios, observed.CODEX, "command_check", "new")
        self.assertIn("Ask Claude Code to run git status", status())
        observed.record_hook(self.ios, observed.CLAUDE, "command_check", "new")
        self.assertIn("checked a tool call", status())
        self.assertIn("Checkpoint saving is untested", status())
        self.assertIn("Session sync and command checks verified", status())
        observed.record_hook(self.ios, observed.CLAUDE, "session_start", "older-client")
        observed.record_hook(self.ios, observed.CLAUDE, "command_check", "older-client")
        self.assertIn("sync result is unknown", status())
        self.assertNotIn("checks verified", status())

    def test_failed_sync_and_cached_copy_do_not_pass_for_current_rules(self):
        self.ok(self.ios, answers=["developer", "y", "", "1", "2", "y"])
        good = appsync.run(self.ios, self.address)
        offline = good._replace(sync=good.sync._replace(ok=False, error="offline"))
        for session, result in (("cached", offline), ("failure", RuntimeError("failed"))):
            payload = json.dumps({"cwd": str(self.ios), "session_id": session, "transcript_path": "/unused",
                                  "tool_name": "Bash", "tool_input": {"command": "git status"}})
            with mock.patch.object(appsync, "run", side_effect=[result]):
                hook.session_start(payload)
            hook.pre_tool_use(payload)
            out = self.tug(self.ios, "setup", "claude-code", "--check")[1]
            self.assertIn("Sync failed or was incomplete", out)
            self.assertIn("checked a tool call", out)
            self.assertIn("Run tug sync", out)
            self.assertNotIn("Team rules synced", out)

    def test_one_menu_connects_each_host_without_granting_trust(self):
        for number, (surface, host) in enumerate(setup.HOSTS.items(), 1):
            with self.subTest(surface=surface):
                code, out, err = self.tug(self.ios, "setup", answers=[str(number), "y"])
                self.assertEqual((code, err), (0, ""), out)
                self.assertIn(host.review, out)
                self.assertIn("will not grant trust", out)
                self.assertEqual(self.log.read_text().splitlines(), [str(self.bin / host.program), str(self.ios)] +
                                 ([str(self.ios)] if host.program == "code" else []))
                self.log.unlink()
                self.assertTrue(codexhooks.full(self.ios))
        self.assertFalse((self.ios / ".codex/config.toml").exists())

    def test_cancel_or_no_terminal_changes_nothing(self):
        for answers in (["5"], ["1", ""], None):
            result = self.tug(self.ios, "setup", answers=answers)
            self.assertEqual(result[0], 0, result)
        self.assertEqual(self.tug(self.ios, "setup", "codex", "--check", answers=[])[0], 0)
        self.assertFalse(self.config_file.exists())
        self.assertFalse(self.log.exists())

    def test_missing_tool_never_installs_hooks(self):
        (self.bin / "codex").unlink()
        which = setup.shutil.which
        with mock.patch.object(setup.shutil, "which", side_effect=lambda name: None if name == "codex" else which(name)):
            result = self.tug(self.ios, "setup", "codex", answers=[])
        self.assertIn("Cannot find codex", result[2])
        self.assertFalse(self.config_file.exists())

    def test_only_matching_activity_counts_and_no_command_is_saved(self):
        self.assertEqual(self.tug(self.ios, "setup", "claude-code", answers=["yes"])[0], 0)
        def status():
            return self.tug(self.ios, "setup", "claude-code", "--check")[1]
        def mark(name):
            return json.dumps({"session_id": name, "cwd": str(self.ios), "transcript_path": "/unused",
                               "tool_name": "Bash", "tool_input": {"command": "echo unrecorded-test"}})
        hook.session_start(mark("first"))
        self.assertIn("Team rules synced at session start", status())
        hook.pre_tool_use(mark("other"))
        self.assertIn("No matching command", status())
        hook.pre_tool_use(mark("first"))
        self.assertIn("checked a tool call", status())
        self.assertNotIn("unrecorded-test", json.dumps(observed.read(self.ios)))
        self.assertIsNone(hook.pre_compact(mark("first")))
        self.assertNotIn("saved a checkpoint", status())
        self.assertEqual(self.start_cli(KEY, "--session", "first", "--surface", "claude-code")[0], 0)
        self.assertIsNotNone(hook.pre_compact(mark("first")))
        self.assertIn("saved a checkpoint", status())
        hook.session_start(mark("second"))
        self.assertNotIn("checked a tool call", status())
        self.assertNotIn("saved a checkpoint", status())

    def test_disabled_claude_hooks_stay_disabled(self):
        path = self.ios / settingsmerge.SETTINGS_FILE
        data = json.loads(path.read_text())
        data["disableAllHooks"] = True
        saved = json.dumps(data)
        path.write_text(saved)
        for args in (["--check"], []):
            code, out, err = self.tug(self.ios, "setup", "claude-code", *args, answers=["y"])
            self.assertEqual(code, 0 if args else 1)
            self.assertIn("disableAllHooks", out + err)
            self.assertFalse(self.log.exists())
            self.assertEqual(path.read_text(), saved)

    def test_agent_can_only_check(self):
        def call(command):
            return hook.pre_tool_use(json.dumps({"cwd": str(self.ios), "tool_name": "Bash", "tool_input": {"command": command}}))
        self.assertEqual(call("tug setup --check"), "")
        self.assertEqual(call("tug setup layers --check"), "")
        for command in ("tug setup layers", "tug init --layers"):
            self.assertEqual(json.loads(call(command))["permissionDecision"], "deny")
        self.assertEqual(call("tug update --auto-status"), "")
        for command in ("tug update --auto", "tug update --no-auto"):
            self.assertEqual(json.loads(call(command))["permissionDecision"], "deny")
        self.assertEqual(call("tug init --check --tool codex"), "")
        self.assertEqual(call("tug init --help && tug init --yes"), "")
        for command in ("tug setup", "tug setup codex", "tug setup --check && tug setup", "tug init", "tug init --resume", "tug init --yes && tug init"):
            self.assertEqual(json.loads(call(command))["permissionDecision"], "deny")

    def test_malformed_codex_hook_file_kept_and_tool_not_opened(self):
        self.config_file.parent.mkdir()
        self.config_file.write_text("{")
        self.assertEqual(self.tug(self.ios, "setup", "codex", answers=["yes"])[0], 1)
        self.assertEqual(self.config_file.read_text(), "{")
        self.assertFalse(self.log.exists())
