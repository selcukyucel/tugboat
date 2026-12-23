import json
import os
import re
import shlex
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

import tugboat
from tugboat import aitools, appsync, codexhooks, doctor, remove

from test_questions import Commands
from test_taskstart import StartCase

OTHER = {"hooks": [{"type": "command", "command": "echo existing"}]}


class CodexHooks(Commands, StartCase):
    def setUp(self):
        super().setUp()
        self.file = self.ios / codexhooks.FILE
        self.program = self.tmp / "Pat's Mac $(false)" / "tug"
        self.program.parent.mkdir()
        self.program.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -m tugboat "$@"\n')
        self.program.chmod(0o755)
        env = mock.patch.dict(os.environ, {"TUG_COMMAND": str(self.program),
                                          "PYTHONPATH": str(Path(tugboat.__file__).resolve().parents[1])})
        env.start()
        self.addCleanup(env.stop)

    def cli(self, action):
        code, out, err = self.tug(self.ios, "codex", action)
        self.assertEqual((code, err), (0, ""), out)
        return out

    def test_session_from_subfolder_syncs_and_reports_open_work(self):
        identifier = self.open_question()
        self.assertIn("/hooks", self.cli("install"))
        self.assertIn(str(self.program), self.cli("status"))
        self.assertTrue(any("Codex SessionStart" in check.text for check in doctor.run(self.ios).checks))
        entry, = json.loads(self.file.read_text())["hooks"]["SessionStart"]
        for event in ("startup", "resume", "clear", "fork"):
            self.assertRegex(event, entry["matcher"])
        self.assertIsNone(re.fullmatch(entry["matcher"], "compact"))
        before = self.file.read_bytes()
        old = self.ios / ".tugboat/state.json"
        old.write_text(json.dumps({**json.loads(old.read_text()), "tool_version": "0.58.0"}))
        hook, = entry["hooks"]
        run = subprocess.run(["/bin/sh", "-c", hook["command"]], cwd=self.ios / "Shop", text=True,
                             input=json.dumps({"source": "startup", "cwd": str(self.ios / "Shop")}),
                             capture_output=True, timeout=hook["timeout"])
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("Tugboat sync report for Codex", run.stdout)
        self.assertIn("Codex is not approved", run.stdout)
        self.assertIn("Run tug setup codex", run.stdout)
        self.assertIn("show the warning and setup command", (self.ios / ".claude/rules/tugboat.md").read_text())
        self.assertIn('{"id":"codex","name":"Codex"}', run.stdout)
        self.assertIn("permissions/ai-tools.json", run.stdout)
        self.assertIn(identifier, run.stdout)
        self.assertEqual(json.loads(old.read_text())["tool_version"], tugboat.__version__)
        self.assertEqual(before, self.file.read_bytes())
        self.assertEqual(self.git(self.ios, "status", "--porcelain"), "")

    def test_bootstrap_approval_follows_the_synced_register_independently_of_hook_trust(self):
        def setup_check():
            code, out, err = self.tug(self.ios, "setup", "codex", "--check")
            self.assertEqual((code, err), (0, ""))
            return out

        self.assertIn("Codex is not approved", setup_check())
        self.assertFalse(self.file.exists())
        self.native()
        self.assertIn("Codex is not approved", self.cli("status"))
        excluded = json.loads(self.invoke("SessionStart", source="startup").stdout)
        self.assertIn("Codex is not approved", excluded["systemMessage"])
        self.assertIn("Run tug setup codex", excluded["systemMessage"])
        self.assertNotIn("additionalContext", excluded)
        before = self.file.read_bytes()
        register = aitools.load(self.ios).entries
        register["agent_tools"].append({"id": "codex", "name": "OpenAI Codex"})
        self.git(self.work, "pull", "--quiet", "--ff-only", "origin", "main")
        self.push(aitools.FILE, json.dumps(register))
        self.assertIn("Codex is not approved", setup_check())
        start = self.invoke("SessionStart", source="startup")
        self.assertEqual(start.returncode, 0, start.stderr)
        self.assertNotIn("systemMessage", json.loads(start.stdout))
        context = json.loads(start.stdout)["hookSpecificOutput"]["additionalContext"]
        for text in (context, setup_check(), self.cli("status"), (self.ios / ".claude/rules/tugboat.md").read_text()):
            self.assertIn("lists Codex as an approved agent tool", text)
            self.assertNotIn("Codex is not approved", text)
        self.assertIn(".agents/skills/tug-bootstrap/SKILL.md", context)
        self.assertTrue((self.ios / ".agents/skills/tug-bootstrap/assets/report.md").is_file())
        self.assertEqual(before, self.file.read_bytes())
        result = appsync.run(self.ios, self.address)
        offline = appsync.render(result._replace(sync=result.sync._replace(ok=False, error="offline")))
        self.assertIn("Codex bootstrap: sync incomplete", offline)
        self.assertNotIn("lists Codex as an approved agent tool", offline)

    def test_ownership_and_idempotence(self):
        self.file.parent.mkdir()
        existing = {"description": "My settings", "hooks": {"SessionStart": [OTHER], "Stop": [OTHER]}}
        self.file.write_text(json.dumps(existing))
        self.cli("install")
        before = self.file.stat().st_mtime_ns
        self.assertIn("already", self.cli("install"))
        self.assertEqual(before, self.file.stat().st_mtime_ns)
        self.assertEqual(json.loads(self.file.read_text())["hooks"]["SessionStart"][0], OTHER)
        self.cli("remove")
        self.assertEqual(json.loads(self.file.read_text()), existing)
        self.assertIn("not configured", self.cli("status"))
        self.assertIn("No Tugboat", self.cli("remove"))

    def test_repair_keeps_hook_order_and_does_not_overwrite_edits(self):
        self.cli("install")
        config = json.loads(self.file.read_text())
        config["hooks"]["SessionStart"].append(OTHER)
        self.file.write_text(json.dumps(config))
        replacement = self.tmp / "tug"
        self.program.rename(replacement)
        self.assertEqual(self.tug(self.ios, "codex", "status")[0], 1)
        with mock.patch.dict(os.environ, {"TUG_COMMAND": str(replacement)}):
            self.cli("install")
        groups = json.loads(self.file.read_text())["hooks"]["SessionStart"]
        self.assertEqual(groups, [codexhooks.group(str(replacement)), OTHER])
        groups[0]["hooks"][0]["timeout"] = 77
        changed = json.dumps({"hooks": {"SessionStart": groups}})
        self.file.write_text(changed)
        for action in ("install", "remove"):
            self.assertEqual(self.tug(self.ios, "codex", action)[0], 1)
            self.assertEqual(self.file.read_text(), changed)

    def test_remove_app_also_removes_our_hook(self):
        self.cli("install")
        plan = remove.read_plan(self.ios)
        self.assertTrue(plan.codex)
        self.assertIn(codexhooks.FILE, remove.render_plan(plan))
        remove.execute(plan)
        self.assertFalse(self.file.exists())
        self.assertNotIn(codexhooks.FILE, (self.ios / ".git/info/exclude").read_text())

    def test_damaged_tracked_or_redirected_config_stays_untouched(self):
        self.file.parent.mkdir()
        for raw in ("{", '{"hooks":null}', '{"hooks":{"SessionStart":false}}'):
            self.file.write_text(raw)
            self.assertEqual(self.tug(self.ios, "codex", "install")[0], 1)
            self.assertEqual(self.file.read_text(), raw)
        self.file.unlink()
        outside = self.tmp / "foreign"
        outside.write_text("{}")
        self.file.symlink_to(outside)
        self.assertEqual(self.tug(self.ios, "codex", "install")[0], 1)
        self.assertEqual(outside.read_text(), "{}")
        self.file.unlink()
        self.file.write_text("{}")
        self.git(self.ios, "add", "-f", codexhooks.FILE)
        self.assertEqual(self.tug(self.ios, "codex", "install")[0], 1)
        self.assertEqual(self.file.read_text(), "{}")

    def native(self):
        code, out, err = self.tug(self.ios, "codex", "install", "--full")
        self.assertEqual((code, err), (0, ""), out)
        self.assertTrue(codexhooks.full(self.ios))
        self.assertIn("PreCompact", self.cli("status"))

    def invoke(self, event, **fields):
        groups = json.loads(self.file.read_text())["hooks"][event]
        command = groups[-1]["hooks"][0]["command"]
        payload = {"cwd": str(self.ios), "session_id": "codex-chat", "hook_event_name": event,
                   "transcript_path": "/unused/transcript.jsonl", **fields}
        return subprocess.run(["/bin/sh", "-c", command], input=json.dumps(payload),
                              cwd=self.ios, capture_output=True, text=True, timeout=65)

    def test_native_upgrade_preserves_non_tugboat_hooks_and_rejects_downgrade(self):
        self.file.parent.mkdir()
        original = {"hooks": {"PreToolUse": [OTHER], "SessionStart": [OTHER], "PreCompact": [OTHER]}}
        self.file.write_text(json.dumps(original))
        self.cli("install")
        self.native()
        before = self.file.stat().st_mtime_ns
        self.native()
        self.assertEqual(self.file.stat().st_mtime_ns, before)
        for groups in json.loads(self.file.read_text())["hooks"].values():
            self.assertEqual(len(groups), 2)
            self.assertEqual(groups[0], OTHER)
        self.assertEqual(self.tug(self.ios, "codex", "install")[0], 1)
        with mock.patch.dict(os.environ, {"TUG_COMMAND": "/usr/bin/true"}):
            self.assertEqual(self.tug(self.ios, "codex", "install", "--full")[0], 1)
        self.assertEqual(self.file.stat().st_mtime_ns, before)
        self.cli("remove")
        self.assertEqual(json.loads(self.file.read_text()), original)

    def test_native_tool_policy_does_not_ask_or_expose_sensitive_input(self):
        from test_knowledge import GITHUB_TOKEN

        self.native()
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        def call(name, text):
            proc = self.invoke("PreToolUse", tool_name=name, tool_input={"command": text})
            self.assertEqual((proc.returncode, proc.stderr), (0, ""), proc.stdout)
            return proc.stdout
        self.assertEqual(call("Bash", "git status"), "")
        for name, text in (("Bash", "git push --force origin main"), ("Bash", "tug records publish"),
                           ("Bash", "tug question confirm KEY ID"), ("Bash", "tug codex remove"),
                           ("Bash", "echo test > .codex/hooks.json"),
                           ("Bash", "apply_patch <<'PATCH'\n*** Begin Patch\n*** Delete File: .codex/hooks.json\n*** End Patch\nPATCH"),
                           ("apply_patch", "*** Begin Patch\n*** Add File: ok\n+x\n*** Update File: ~/../.codex/hooks.json\n*** End Patch"),
                           ("apply_patch", "*** Begin Patch\n*** Delete File: .tugboat/state.json\n*** End Patch"),
                           ("apply_patch", "*** Begin Patch\n*** Update File: Shop/App.swift\n*** Move to: .codex/hooks.json\n*** End Patch"),
                           ("apply_patch", f"*** Begin Patch\n*** Add File: New.swift\n+{GITHUB_TOKEN}\n*** End Patch")):
            raw = call(name, text)
            self.assertNotIn(GITHUB_TOKEN, raw)
            self.assertEqual(json.loads(raw)["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertEqual(call("apply_patch", "*** Begin Patch\n*** Add File: New.swift\n+let n = 1\n*** End Patch"), "")
        for args in ({}, {"command": "not a patch"}):
            self.assertEqual(self.invoke("PreToolUse", tool_name="apply_patch", tool_input=args).returncode, 2)
        self.program.unlink()
        self.assertEqual(self.invoke("PreToolUse", tool_name="Bash", tool_input={"command": "git status"}).returncode, 2)

    def test_native_checkpoint_and_restore_only_this_chat_and_branch(self):
        from test_init import to_contract_2
        from test_taskstart import KEY
        from tugboat import checkrun, observed, records, recordstore

        to_contract_2(self)
        self.native()
        def context(source):
            result = self.invoke("SessionStart", source=source)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
        def checkpoints():
            return [r for r in self.mine() if r.get("step") == records.CHECKPOINT]
        text = context("startup")
        self.assertIn('session="codex-chat", surface="codex"', text)
        self.assertIn("Tugboat sync report", text)
        self.assertIn("codex", observed.read(self.ios))
        verify = ["doctor", "observe", "--surface", "codex", "--tracker", "none", "--github", "none"]
        result = self.invoke("PreToolUse", tool_name="Bash", tool_input={"command": "tug " + " ".join(verify)})
        self.assertEqual((result.returncode, result.stdout), (0, ""))
        code, out, err = self.tug(self.ios, *verify)
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("inside a session of Codex", out)
        self.assertIn("session-start hook ran in this session", out)
        self.assertEqual(self.invoke("PreCompact", trigger="manual").returncode, 0)
        self.assertEqual(checkpoints(), [])
        started = self.start_cli(KEY, "--surface", "codex", "--session", "codex-chat")
        self.assertEqual(started[0], 0, started)
        checkrun.record(self.ios, self.address, [checkrun.Outcome("test", "failed", "One test failed.", 1, None)])
        for extra in ({"session_id": "other"}, {"agent_id": "child"}, {"session_id": ""}):
            self.assertEqual(self.invoke("PreCompact", trigger="auto", **extra).returncode, 0)
        self.assertEqual(checkpoints(), [])
        self.assertEqual(self.invoke("PreCompact", trigger="auto").returncode, 0)
        saved, = checkpoints()
        self.assertEqual((saved["session"], saved["surface"]), ("codex-chat", "codex"))
        self.assertIn(recordstore.record_path(saved), recordstore.unpublished(self.address))
        text = context("compact")
        self.assertIn("test: failed", text)
        self.assertNotIn("Tugboat sync report", text)
        self.git(self.ios, "switch", "-qc", "other-branch")
        self.invoke("PreCompact", trigger="manual")
        self.assertEqual(checkpoints(), [saved])

    def test_contract_one_never_creates_codex_task_records(self):
        from test_taskstart import KEY

        self.native()
        startup = self.invoke("SessionStart", source="startup")
        self.assertIn("contract 2", startup.stdout)
        before = self.mine()
        code, out, err = self.start_cli(KEY, "--session", "codex-chat", "--surface", "codex")
        self.assertEqual(code, 1)
        self.assertIn("contract 2", err)
        self.assertEqual(self.mine(), before)


class CodexFailure(unittest.TestCase):
    def test_failed_sync_does_not_announce_a_current_brief(self):
        entry = codexhooks.group("/usr/bin/false")["hooks"][0]
        run = subprocess.run(["/bin/sh", "-c", entry["command"]], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0)
        self.assertIn("could not finish", run.stdout)
