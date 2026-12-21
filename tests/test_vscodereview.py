"""Exercise the VS Code adapter without Copilot credentials or external model requests."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tugboat import taskreport, vscodereview
from tugboat.errors import DataError
from worker_flow import WorkerCase


@unittest.skipUnless(os.getenv("TUG_TEST_VSCODE_WORKER") == "1" and shutil.which("code"), "requires VS Code and TUG_TEST_VSCODE_WORKER=1")
class VSCodeTests(WorkerCase):
    surface = "copilot-vscode"
    definition = ".claude/agents/{role}.md"

    def answer(self, answer):
        self.response = answer

    def worker(self, implementer, actors):
        command = vscodereview._command

        def fixture_command(binary, root):
            args = command(binary, root)
            extension = root / "extension"
            manifest = extension / "package.json"
            data = json.loads(manifest.read_text())
            data.update(main="./index.js", activationEvents=[], contributes={
                "languageModelChatProviders": [{"vendor": "tugfixture", "displayName": "Tug fixture"}]})
            manifest.write_text(json.dumps(data))
            (extension / "index.js").write_text("exports.activate = () => {}")
            (extension / "fixture.json").write_text(json.dumps(self.response))
            script = extension / "test.js"
            shutil.copyfile(Path(__file__).with_name("vscode_fixture.js"), script)
            args.insert(-1, f"--extensionTestsPath={script}")
            return args

        self.enterContext(patch.object(vscodereview, "_command", fixture_command))
        self.enterContext(patch.object(vscodereview, "_VENDOR", "tugfixture"))
        self.enterContext(patch.object(vscodereview.analysis, "LIMIT_MINUTES", 1))
        return vscodereview.Supervisor(Path(shutil.which("code")), self.ios, implementer, actors, model="tugmodel")

    def test_signed_reviews(self):
        self.check_signed_reviews()


ROLE = "---\nname: reviewer\ntools: Read\n---\nReview the change."


def supervisor():
    return vscodereview.Supervisor(Path("/unused/code"), Path.cwd(),
                                  {"actor": "dev", "invocation": "dev-i", "context": "dev-c"},
                                  {"reviewer": "reader"}, model="test-model")


class ProtocolTests(unittest.TestCase):
    def test_reuse_only_private_role_profile_with_fresh_workspace(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, TUG_HOME=folder):
            base = Path(folder) / "copilot-profiles"
            role = base / "reviewer"
            role.mkdir(mode=0o700, parents=True)
            (role / "profile").mkdir()
            extensions = role / "extensions"
            extensions.mkdir()
            (extensions / "github.copilot-chat-1.2.3").mkdir()
            workspaces = []

            def launch(cmd, cwd, **kwargs):
                self.assertEqual(cmd[cmd.index("--user-data-dir") + 1], str(role / "profile"))
                self.assertEqual(cmd[cmd.index("--extensions-dir") + 1], str(extensions))
                self.assertEqual(cmd[-1], str(cwd / "workspace"))
                self.assertFalse(cwd.is_relative_to(base))
                workspaces.append(cwd)
                with self.assertRaisesRegex(DataError, "active"), vscodereview._profile("reviewer", cwd):
                    self.fail("busy profile reused")
                with vscodereview._profile("security-reviewer", cwd) as other:
                    self.assertEqual(other, cwd)
                request = json.loads((cwd / "request.json").read_text())
                (cwd / "response.json").write_text(json.dumps({
                    "digest": taskreport.identity(request), "session": "session", "invocation": request["invocation"],
                    "model": request["model"], "vendor": "copilot", "text": '{"ok":true}'}))

            with patch.object(subprocess, "run", side_effect=launch):
                for _ in range(2):
                    self.assertEqual(supervisor()._execute(ROLE, "{}")[2], {"ok": True})
            self.assertEqual(len(set(workspaces)), 2)
            self.assertFalse(any(path.exists() for path in workspaces))
            self.assertFalse((role / "request.json").exists())
            (extensions / "other.extension-1").mkdir()
            with patch.object(subprocess, "run") as launch, self.assertRaisesRegex(DataError, "only Copilot"):
                supervisor()._execute(ROLE, "{}")
            launch.assert_not_called()

    def test_unsafe_or_running_profile_never_launches(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, TUG_HOME=folder):
            role = Path(folder) / "copilot-profiles" / "reviewer"
            role.mkdir(mode=0o700, parents=True)
            data = role / "profile"
            data.mkdir()
            extensions = role / "extensions"
            extensions.mkdir()
            with patch.object(subprocess, "run") as launch:
                role.chmod(0o755)
                with self.assertRaisesRegex(DataError, "owner"):
                    supervisor()._execute(ROLE, "{}")
                role.chmod(0o700)
                lock = data / "SingletonLock"
                lock.symlink_to("busy")
                with self.assertRaisesRegex(DataError, "active"):
                    supervisor()._execute(ROLE, "{}")
                lock.unlink()
                extensions.rmdir()
                extensions.symlink_to(data)
                with self.assertRaisesRegex(DataError, "dedicated"):
                    supervisor()._execute(ROLE, "{}")
                launch.assert_not_called()

    def test_response_must_match_request(self):
        request = {"invocation": "i", "model": "test-model", "packet": "evidence"}
        response = {"digest": taskreport.identity(request), "session": "s", "invocation": "i",
                    "model": "test-model", "vendor": "copilot", "text": '{"ok":true}'}
        self.assertEqual(vscodereview._result(response, request), ("s", "i", {"ok": True}))
        for change in ({"session": ""}, {"session": "a/b"}, {"vendor": "other"}, {"model": "auto"},
                       {"digest": "old"}, {"invocation": "other"}, {"extra": True}, {"text": "[]"},
                       {"text": '{"ok":true,"ok":false}'}, {"text": "invalid"}, {"text": "\ud800"}, {"text": "x" * 1000001}):
            with self.subTest(field=next(iter(change))), self.assertRaises(DataError):
                vscodereview._result(response | change, request)

    def test_forbid_keys_and_write_access(self):
        worker = supervisor()
        with patch.object(subprocess, "run") as launch:
            with self.assertRaises(TypeError):
                worker.run({}, "reviewer", ROLE, {}, api_key="secret")
            for definition in (ROLE.replace("Read", "Read, Write"), ROLE.replace("reviewer", "implementer")):
                with self.assertRaises(DataError):
                    worker._instructions("reviewer", definition)
            launch.assert_not_called()

    def test_process_failure_missing_output_and_symlink(self):
        def symlink(*args, cwd, env, **kwargs):
            self.assertNotIn("GITHUB_TOKEN", env)
            self.assertEqual(env["HOME"], str(cwd))
            (cwd / "response.json").symlink_to(cwd / "request.json")

        for effect in (None, symlink, subprocess.TimeoutExpired("code", 1), subprocess.CalledProcessError(1, "code")):
            with self.subTest(effect=effect), patch.dict(os.environ, GITHUB_TOKEN="fixture"), \
                    patch.object(subprocess, "run", side_effect=effect), self.assertRaises(DataError):
                supervisor()._execute(ROLE, "{}")


@unittest.skipUnless(shutil.which("node"), "requires Node.js")
class HeadlessTests(WorkerCase):
    surface = "copilot-vscode"
    definition = ".claude/agents/{role}.md"
    scenario = "success"
    response = {}

    def answer(self, answer):
        self.response = answer

    def install_fixture(self):
        command = vscodereview._command

        def headless(binary, root):
            command(binary, root)
            if self.scenario == "expired":
                path = root / "request.json"
                path.write_text(json.dumps(json.loads(path.read_text()) | {"expiresAt": 0}))
            if self.scenario == "repeated":
                (root / "started").touch()
            script = root / "node_modules" / "vscode.js"
            script.parent.mkdir()
            shutil.copyfile(Path(__file__).with_name("vscode_headless.js"), script)
            (root / "fixture.json").write_text(json.dumps({"scenario": self.scenario, "answer": self.response}))
            return [shutil.which("node"), str(script)]

        self.enterContext(patch.object(vscodereview, "_command", headless))

    def worker(self, implementer, actors):
        self.install_fixture()
        return vscodereview.Supervisor(Path("/unused/code"), self.ios, implementer, actors, model="test-model")

    def test_stream_deadline_returns_unsigned_message(self):
        self.install_fixture()
        self.scenario = "deadline"
        self.response = {"findings": [{"id": "F1"}]}
        with self.assertRaises(vscodereview.reviewworker.Interrupted) as caught:
            supervisor()._execute(ROLE, "{}")
        self.assertEqual(caught.exception.response, self.response)

    def test_editor_timeout_recovers_only_valid_bound_message(self):
        self.install_fixture()
        self.response = {"findings": [{"id": "F1"}]}
        run = subprocess.run

        def timeout(command, cwd, **kwargs):
            run(command, cwd=cwd, **kwargs)
            (cwd / "response.json").unlink()
            if tamper:
                path = cwd / "partial.json"
                path.write_text(json.dumps(json.loads(path.read_text()) | {"digest": "old"}))
            raise subprocess.TimeoutExpired("editor", 1)

        with patch.object(subprocess, "run", side_effect=timeout):
            tamper = False
            with self.assertRaises(vscodereview.reviewworker.Interrupted) as caught:
                supervisor()._execute(ROLE, "{}")
            self.assertEqual(caught.exception.response, self.response)
            tamper = True
            with self.assertRaisesRegex(DataError, "could not be verified"):
                supervisor()._execute(ROLE, "{}")

    def test_signed_findings_without_editor(self):
        self.check_signed_reviews(with_findings=True)

    def test_signed_reviews_without_editor(self):
        self.check_signed_reviews()

    def test_routine_change_skips_security_review(self):
        self.check_signed_reviews(routine=True)

    def test_always_on_policy_reviews_the_same_routine_change(self):
        self.check_signed_reviews(routine=True, always=True)

    def test_refuse_unverified_results(self):
        self.install_fixture()
        for self.scenario in ("declined", "wrong", "multiple", "tool", "oversize", "changed", "cancelled", "expired", "repeated"):
            expected = "operator cancelled" if self.scenario == "declined" else "Unverified Copilot"
            with self.subTest(scenario=self.scenario), self.assertRaisesRegex(DataError, expected):
                supervisor()._execute(ROLE, "{}")
