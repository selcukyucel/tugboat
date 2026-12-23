"""Private scanner acceptance uses local Git objects, without hosts or credentials."""

import contextlib
import json
import os
import re
from pathlib import Path
from unittest.mock import patch

from test_configlock import commit, write
from test_layerinit import InitFixture
from tugboat import apprepo, bootstrap, brief, hostfiles, locksource, observed, paths, permissions, pretool, syncgate
from tugboat import bootstrap_coordination as coordination
from tugboat import bootstrap_history as history
from tugboat import bootstrap_model as model
from tugboat import bootstrap_source as source
from tugboat.gitrun import git


class PrivateBootstrapFixture(InitFixture):
    def setUp(self):
        super().setUp()
        git("remote", "remove", "origin", cwd=self.app)
        write(self.app / "Sources/Cart/Load.swift", "func load() async throws -> Int { try! parse() }\n")
        write(self.app / "Sources/Other/Other.swift", "import Foundation\nstruct Other {}\n")
        commit(self.app)
        for target, method in ((locksource, "_fetch"), (brief, "signing_account"),
                               (coordination, "coordinate"), (model, "request")):
            self.enterContext(patch.object(target, method, side_effect=AssertionError("Unexpected shared or model access")))

    def scan(self, command, *, confirm=False, success=True):
        with patch("tugboat.prompts.interactive", return_value=confirm), \
                patch("tugboat.prompts.confirm", return_value=confirm):
            return self.cmd("bootstrap " + command, success)

    def plan(self, flags=""):
        return re.search(r"Plan ([a-f0-9]{16}) ", self.scan("plan " + flags))[1]

    def start(self, key, flags=""):
        return re.search(r"Run ([a-f0-9]{16})\n", self.scan(f"start {key} {flags}", confirm=True))[1]

    def record(self, run):
        return next((paths.tug_home() / "bootstrap").rglob(f"run-{run}.json"))

    def snapshot(self):
        return {str(p): p.read_bytes() for root in (self.app, paths.tug_home())
                for p in root.rglob("*") if p.is_file()}


class PrivateBootstrapTests(PrivateBootstrapFixture):
    def test_core_and_project_preview_scan_and_private_storage(self):
        for project in (False, True):
            with self.subTest(project=project):
                self.cmd("init --solo --platform ios --yes" + (" --project shop" if project else ""))
                before = self.snapshot()
                out = self.scan("plan --path Sources/Cart --preview")
                self.assertIn("No plan or storage was created", out)
                self.assertIn("Optional models", out)
                self.assertEqual(before, self.snapshot())
                self.assertFalse((paths.tug_home() / "bootstrap").exists() and not project)
                key = self.plan("--path Sources/Cart")
                self.scan(f"start {key}", success=False)
                self.scan(f"start {key} --claim", confirm=True, success=False)
                run = self.start(key)
                out = self.scan(f"preview {run}")
                self.assertIn("Forced error handling", out)
                self.assertIn("Private evidence only", out)
                self.assertNotIn("review " + run, out)
                self.assertIn("no shared history", self.scan("history"))
                self.assertIn(run, self.scan("status"))
                for command in (f"review {run} --list", f"propose {run}", "history --remote", "plan --model optional"):
                    self.scan(command, success=False)
                for path in self.record(run).parent.iterdir():
                    self.assertEqual(path.stat().st_mode & 0o077, 0)
                    self.assertNotIn("try! parse()", path.read_text())
                for name, data in before.items():
                    self.assertEqual(Path(name).read_bytes(), data)

    def test_unconfigured_checkout_and_empty_repository(self):
        before = self.snapshot()
        self.scan("plan --preview")
        self.assertEqual(before, self.snapshot())
        empty = self.repo("empty")
        with contextlib.chdir(empty):
            out = self.scan("plan --preview", success=False)
            self.assertIn("Commit eligible source files", out)
        self.assertFalse(paths.tug_home().exists())

    def test_resume_cancel_discard_and_checkout_binding(self):
        self.cmd("init --solo --yes")
        run = self.start(self.plan(), "--limit 1")
        self.assertIn("paused", self.scan("status"))
        with patch.object(bootstrap, "inspect_packet", wraps=bootstrap.inspect_packet) as inspect:
            self.scan(f"resume {run}", confirm=True)
        self.assertEqual(inspect.call_count, 1)
        self.assertIn("previewable", self.scan("status"))
        plan = bootstrap.read_plan(self.record(run).parent, bootstrap.load(self.record(run))["plan"])
        other = self.repo("other")
        write(other / "Other.swift", "struct Other {}\n")
        commit(other)
        from tugboat.errors import DataError
        with self.assertRaises(DataError):
            bootstrap.verify(source.context(other), plan)
        again = self.start(self.plan(), "--repeat --limit 1")
        self.scan(f"cancel {again}", confirm=True)
        self.scan(f"resume {again}", confirm=True, success=False)
        self.scan(f"discard {again}", confirm=True)
        self.assertFalse(self.record(run).parent.joinpath(f"run-{again}.json").exists())

    def test_changed_revision_configuration_exclusions_and_analyser_invalidate_resume(self):
        self.cmd("init --solo --project shop --yes")
        run = self.start(self.plan(), "--limit 1")
        with patch.object(model, "PROMPT_HASH", "changed"):
            self.assertIn("inputs changed", self.scan(f"resume {run}", confirm=True, success=False))
        ignore = self.app / ".gitignore"
        write(ignore, "Sources/Other/\n")
        self.assertIn("inputs changed", self.scan(f"resume {run}", confirm=True, success=False))
        ignore.unlink()
        before = self.config.read_bytes()
        data = json.loads(before)
        data["project"]["version"] = "2.0.0"
        write(self.config, data)
        self.scan(f"resume {run}", confirm=True, success=False)
        self.config.write_bytes(before)
        write(self.app / "Sources/Cart/Load.swift", "func changed() {}\n")
        commit(self.app)
        self.scan(f"resume {run}", confirm=True, success=False)
        self.assertIn("Stale draft", self.scan(f"preview {run}"))

    def test_ignored_sensitive_and_untracked_paths_stay_out(self):
        write(self.app / ".gitignore", "Sources/Other/\n")
        write(self.app / "Sources/Cart/Secret.swift", 'let password = "private sample"\n')
        commit(self.app)
        write(self.app / "Sources/Cart/Untracked.swift", "try! notInSnapshot()\n")
        out = self.scan("plan --preview")
        self.assertIn("ignored path", out)
        run = self.start(self.plan())
        out = self.scan(f"preview {run}")
        self.assertNotIn("Other.swift", out)
        self.assertNotIn("Untracked.swift", out)
        self.assertNotIn("private sample", out)
        self.assertIn("restricted", out)

    def test_pinned_history_paths_obey_current_ignores_without_an_index_entry(self):
        pinned = git("rev-parse", "HEAD", cwd=self.app)
        git("rm", "-q", "Sources/Other/Other.swift", cwd=self.app)
        write(self.app / ".gitignore", "Sources/Other/\n")
        commit(self.app)
        key = self.plan(f"--commit {pinned}")
        run = self.start(key)
        out = self.scan(f"preview {run}")
        self.assertNotIn("Other.swift", out)
        self.assertIn("ignored path", out)
        write(self.app / "Later.swift", "struct Later {}\n")
        commit(self.app)
        self.assertNotIn("Stale draft", self.scan(f"preview {run}"))

    def test_project_guidance_and_all_host_command_guards_remain_separate(self):
        self.cmd("init --solo --platform ios --repo acme/shop-ios --project shop --yes")
        note = "---\ntitle: Local cart\nowner: Maintainer\nrepo: acme/shop-ios\npaths: [\"Sources/Cart/**\"]\nlast_verified: 2026-12-01\n---\nCheck the failure path.\n"
        write(self.app / apprepo.PROJECT / "knowledge/cart.md", note)
        self.cmd("lock update")
        self.cmd("sync --offline")
        run = self.start(self.plan())
        self.assertIn("Existing note: Local cart", self.scan(f"preview {run}"))
        compiled = permissions.read_compiled(self.app)
        for host in observed.SURFACES:
            root = hostfiles.CODEX_SKILLS if host == observed.CODEX else hostfiles.SKILLS_FOLDER
            text = (self.app / root / "tug-bootstrap/SKILL.md").read_text()
            self.assertIn("Do not run `tug bootstrap`", text)
            for command in ("tug bootstrap plan --preview", "tug bootstrap refresh",
                            "tug bootstrap start " + "a" * 16, "tug bootstrap accept " + "a" * 16):
                payload = {"cwd": str(self.app), "tool_name": "exec_command" if host == observed.CODEX else "Bash",
                           "tool_input": {"command": command}}
                if host == observed.CODEX:
                    payload["_tug_codex"] = True
                elif host == observed.CLAUDE:
                    payload["transcript_path"] = "chat.json"
                self.assertEqual(pretool.decide(payload, self.app, compiled, lambda _: "main").action, pretool.DENY)

    def test_interrupted_packet_write_recovers_without_partial_evidence(self):
        key = self.plan()
        replace = os.replace
        def interrupt(old, new):
            if str(new).endswith("-1.packet"):
                raise OSError("Interrupted packet write")
            return replace(old, new)
        with patch.object(os, "replace", side_effect=interrupt):
            out = self.scan(f"start {key}", confirm=True, success=False)
        run = re.search(r"Run ([a-f0-9]{16})\n", out)[1]
        record = self.record(run)
        self.assertEqual(bootstrap.load(record)["done"], 1)
        self.assertFalse((record.parent / f"{run}-1.packet").exists())
        with patch.object(bootstrap, "inspect_packet", wraps=bootstrap.inspect_packet) as inspect:
            self.scan(f"resume {run}", confirm=True)
        self.assertEqual(inspect.call_count, 1)
        self.assertIn("previewable", self.scan("status"))

    def test_changed_restrictions_during_collection_discard_the_packet(self):
        key = self.plan()
        inspect = bootstrap.inspect_packet
        def restrict(*args):
            rows = inspect(*args)
            write(self.app / ".gitignore", "Sources/Cart/\n")
            return rows
        with patch.object(bootstrap, "inspect_packet", side_effect=restrict):
            out = self.scan(f"start {key}", confirm=True, success=False)
        run = re.search(r"Run ([a-f0-9]{16})\n", out)[1]
        record = self.record(run)
        self.assertEqual(bootstrap.load(record)["done"], 0)
        self.assertFalse((record.parent / f"{run}-0.packet").exists())

    def test_deleted_manifest_expired_trust_and_damaged_team_never_fall_back(self):
        team = self.repo("team", "team")
        self.approve(team=team)
        self.cmd("init --layered --team-repo https://github.com/acme/team --yes")
        self.scan("plan --preview", success=False)
        trust = json.loads(self.trust.read_text())
        trust["expires"] = "2000-01-01T00:00:00Z"
        write(self.trust, trust)
        self.scan("plan --preview", success=False)
        self.config.unlink()
        self.scan("plan --preview", success=False)
        self.lock.unlink()
        self.trust.unlink()
        self.scan("plan --preview", success=False)

    def test_legacy_damage_and_failed_sync_block_local_mode(self):
        for path in (".tugboat/state.json", ".tugboat/team/tugboat.json"):
            target = self.app / path
            write(target, "damaged")
            self.scan("plan --preview", success=False)
            target.unlink()
        (self.app / ".tugboat/team").rmdir()
        syncgate.begin(self.app, "Team")
        self.scan("plan --preview", success=False)

    def test_later_team_connection_keeps_private_evidence_separate(self):
        self.cmd("init --solo --platform ios --yes")
        run = self.start(self.plan())
        record = self.record(run)
        before = record.read_bytes()
        team = self.repo("team", "team")
        self.approve(team=team)
        self.cmd("init --layered --team-repo https://github.com/acme/team --yes")
        self.assertEqual(record.read_bytes(), before)
        self.assertFalse((team / history.ROOT).exists())
        self.assertFalse((team / "knowledge").exists())
        self.scan(f"propose {run}", success=False)
