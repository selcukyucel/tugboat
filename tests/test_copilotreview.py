"""Copilot CLI provider and transcript checks, with no external model calls."""

import copy
import json
import os
import shutil
import subprocess
import unittest
import uuid
from http.client import HTTPConnection
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from tugboat import copilotreview, frontmatter
from tugboat.errors import DataError
from worker_flow import WorkerCase


def events():
    data = [
        ("session.mcp_servers_loaded", {"servers": [{"status": "disabled"}]}),
        ("session.tools_updated", {"model": "fixture"}),
        ("user.message", {"messageId": "msg", "interactionId": "run", "turnId": "0", "content": "packet"}),
        ("assistant.turn_start", {"turnId": "0", "interactionId": "run"}),
        ("model.call_start", {"turnId": "0", "model": "fixture"}),
        ("model.call_finished", {"turnId": "0", "outcome": "success", "interactionId": "run",
                                 "containsBuiltInFileEditRequest": False}),
        ("assistant.message", {"turnId": "0", "model": "fixture", "interactionId": "run", "originatingMessageId": "msg",
                               "content": "{}", "toolRequests": [], "apiCallId": "call"}),
        ("model.call_final_result", {"result": "success", "model": "fixture", "isByok": True}),
        ("assistant.turn_end", {"turnId": "0"}),
        ("assistant.idle", {}),
    ]
    return [{"type": kind, "data": row} for kind, row in data] + [
        {"type": "result", "sessionId": "session", "exitCode": 0,
         "usage": {"codeChanges": {"linesAdded": 0, "linesRemoved": 0, "filesModified": []}}}]


def observe(rows):
    return copilotreview._result("\n".join(map(json.dumps, rows)), "session", "fixture", "packet", "call", "{}")


class ProtocolTests(unittest.TestCase):
    def test_cli_approval_alone_cannot_dispatch_or_validate_the_bridge(self):
        from tugboat import aitools, delegation
        from tugboat.address import parse_team_repo_address

        team = parse_team_repo_address("git@github.com:acme/team.git")
        revision = "f" * 40
        register = {"schema": "tug.ai-tools/1", "agent_tools": [aitools.agent_entry("copilot-cli")],
                    "models": [], "mcp_servers": []}
        worker = copilotreview.Supervisor(Path("/opt/copilot"), Path.cwd(),
            dict(actor="dev", context="ctx", invocation="id"), {"reviewer": "review"},
            model="fixture", editor=Path("/opt/code"))
        with patch.object(delegation, "validate_hosts", return_value={"hosts": {"copilot-cli": "key"}}), \
                patch.object(delegation, "git", return_value=json.dumps(register)), \
                patch.object(copilotreview.teamcopy, "approved_revision", return_value=revision), \
                patch("subprocess.run") as launch:
            with self.assertRaisesRegex(DataError, "copilot-vscode"):
                delegation._host_key(team, revision, "copilot-cli")
            for value in (revision, "a" * 40):
                with self.assertRaisesRegex(copilotreview.reviewworker.ManualReviewRequired, "manual review"):
                    worker.run({"team": team.url, "revision": value}, "reviewer", "role", {})
            launch.assert_not_called()

    def test_cli_and_editor_timeout_keeps_unsigned_findings(self):
        partial = {"findings": [{"id": "F1"}]}
        body = {"model": "fixture", "messages": [{"role": "system", "content": "review"},
                                                  {"role": "user", "content": "packet"}]}

        def launch(command, *, env, **kwargs):
            endpoint = urlsplit(env["COPILOT_PROVIDER_BASE_URL"])
            connection = HTTPConnection(endpoint.hostname, endpoint.port, timeout=5)
            try:
                connection.request("POST", endpoint.path + "/chat/completions", json.dumps(body))
                self.assertEqual(connection.getresponse().status, 400)
            finally:
                connection.close()
            raise subprocess.TimeoutExpired("copilot", 1)

        interrupted = copilotreview.reviewworker.Interrupted
        with patch("subprocess.run", side_effect=launch), \
                patch("tugboat.vscodereview.subscription_request", side_effect=interrupted(partial)) as editor, \
                patch("tugboat.reviewworker._claim") as claim, self.assertRaises(interrupted) as caught:
            copilotreview.subscription_request(Path("/cli"), Path("/editor"), "fixture", "reviewer",
                "---\nname: reviewer\ntools: Read\n---\nreview", "packet", 5)
        self.assertEqual(caught.exception.response, partial)
        editor.assert_called_once()
        claim.assert_not_called()

    def test_missing_editor_offers_manual_review_without_launch(self):
        worker = copilotreview.Supervisor(
            Path("/opt/copilot"), Path.cwd(), dict(actor="dev", context="ctx", invocation="id"),
            {"reviewer": "review"}, model="fixture")
        with patch("subprocess.run") as launch, self.assertRaisesRegex(DataError, "manual review"):
            worker._execute("---\nname: reviewer\ntools: Read\n---\nreview", "packet")
        launch.assert_not_called()
        with self.assertRaisesRegex(DataError, "Missing confirmed"):
            worker.confirmation()

    def test_bound_tool_free_request(self):
        messages = [{"role": "system", "content": "approved role"}, {"role": "user", "content": "packet"}]
        request = dict(model="fixture", messages=messages)
        copilotreview._check_request(request, "fixture", "approved role", "packet")
        for change in ({"tools": [{"name": "shell"}]}, {"functions": ["write"]}, {"model": "other"},
                       {"messages": [*messages, messages[1]]}, {"messages": [messages[0], dict(messages[1], content="other")]},
                       {"messages": [dict(messages[0], content="wrong role"), messages[1]]}):
            with self.subTest(change=change), self.assertRaises(DataError):
                copilotreview._check_request(request | change, "fixture", "approved role", "packet")

    def test_repeated_or_tool_bearing_request_cannot_invoke_provider_twice(self):
        credential = "worker-only-credential"
        complete = Mock(return_value=(str(uuid.uuid4()), str(uuid.uuid4()), {"ok": True}))
        worker = copilotreview.Supervisor(
            Path("/opt/copilot"), Path.cwd(), dict(actor="dev", context="ctx", invocation="id"),
            {"reviewer": "review"}, model="fixture", editor=Path("/opt/code"))
        instructions = "---\nname: reviewer\ntools: Read\n---\nreview"
        request = {"model": "fixture", "messages": [{"role": "system", "content": "review"},
                                                    {"role": "user", "content": "packet"}]}

        def launch(command, *, env, **kwargs):
            self.assertNotIn(credential, str((command, env, kwargs)))
            self.assertEqual(env["COPILOT_OFFLINE"], "true")
            endpoint = urlsplit(env["COPILOT_PROVIDER_BASE_URL"])
            self.assertEqual(endpoint.hostname, "127.0.0.1")
            for body, status in ((first, expected), (request, 403)):
                connection = HTTPConnection(endpoint.hostname, endpoint.port, timeout=5)
                try:
                    connection.request("POST", endpoint.path + "/chat/completions", json.dumps(body))
                    response = connection.getresponse()
                    self.assertEqual(response.status, status)
                    self.assertNotIn(credential.encode(), response.read())
                finally:
                    connection.close()
            return SimpleNamespace(returncode=0, stdout=b"")

        for first, expected, calls in ((request, 200, 1), (dict(request, tools=["view"]), 400, 0)):
            complete.reset_mock()
            with patch("tugboat.vscodereview.subscription_request", complete), \
                    patch("tugboat.reviewworker._claim"), patch("subprocess.run", side_effect=launch), self.assertRaisesRegex(DataError, "one verified"):
                worker._execute(instructions, "packet")
            self.assertEqual(complete.call_count, calls)

    def test_provider_result_and_interaction_must_match(self):
        self.assertEqual(observe(events()), ("session", "run", {}))
        for index, change in ((0, {"servers": [{"status": "running"}]}), (1, {"tools": ["shell"]}),
                              (2, {"content": "changed"}), (3, {"turnId": "1"}), (4, {"model": "other"}),
                              (5, {"containsBuiltInFileEditRequest": True}), (6, {"toolRequests": ["view"]}),
                              (6, {"interactionId": "other"}), (6, {"apiCallId": "old"}), (6, {"content": '{"ok":true}'}),
                              (7, {"isByok": False}), (8, {"turnId": "2"})):
            rows = events()
            rows[index]["data"].update(change)
            with self.subTest(change=change), self.assertRaises(DataError):
                observe(rows)

    def test_missing_extra_edited_or_resumed_sessions_never_pass(self):
        rows = events()
        edited = copy.deepcopy(rows)
        edited[-1]["usage"]["codeChanges"]["filesModified"] = ["app"]
        for changed in (rows[1:], rows[:-1], edited, rows + rows, [*rows[:-1], dict(rows[-1], sessionId="old")],
                        [*rows[:5], {"type": "tool.execution_start"}, *rows[5:]]):
            with self.assertRaises(DataError):
                observe(changed)


@unittest.skipUnless(os.getenv("TUG_TEST_HOST_DISCOVERY") == "1" and shutil.which("copilot"), "requires installed Copilot CLI")
class CopilotTests(WorkerCase):
    surface = "copilot-cli"
    definition = ".claude/agents/{role}.md"

    def worker(self, implementer, actors):
        self.calls = []

        def complete(editor, model, role, instructions, packet, timeout):
            self.calls.append(dict(model=model, instructions=instructions, packet=packet))
            return str(uuid.uuid4()), str(uuid.uuid4()), self.response

        self.enterContext(patch("tugboat.vscodereview.subscription_request", complete))

        return copilotreview.Supervisor(Path(shutil.which("copilot")), self.ios, implementer, actors,
                                        model="fixture", editor=Path("/opt/code"))

    def answer(self, answer):
        self.response = answer

    def test_three_offline_sessions_with_scripted_answers_and_signed_checkpoint(self):
        self.check_signed_reviews()
        self.assertEqual(len(self.calls), 3)
        for role, call in zip(("reviewer", "security-reviewer", "acceptance-verifier"), self.calls, strict=True):
            definition = (self.ios / self.definition.format(role=role)).read_text()
            self.assertIn(frontmatter.parse(definition)[1], call["instructions"])
            self.assertIn("+let authorised = true", call["packet"])
            self.assertEqual(call["model"], "fixture")
