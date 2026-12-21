"""Codex subscription, isolation and event checks without model calls."""

import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tugboat import codexreview
from tugboat.errors import DataError


class ProtocolTests(unittest.TestCase):
    def test_require_fresh_read_only_thread(self):
        response = {"sandbox": {"type": "readOnly", "networkAccess": False}, "approvalPolicy": "never",
                    "instructionSources": [], "modelProvider": "openai", "model": "fixture", "cwd": "/tmp",
                    "thread": {"id": "abc", "ephemeral": True, "turns": [], "cwd": "/tmp"}}
        self.assertEqual(codexreview._thread(response, "/tmp", "fixture"), "abc")
        for change in ({"modelProvider": "other"}, {"sandbox": {"type": "workspaceWrite"}}, {"sandbox": {"type": "readOnly", "networkAccess": True}},
                       {"approvalPolicy": "on-request"}, {"instructionSources": ["/local"]}, {"model": "other"},
                       *({"thread": response["thread"] | item} for item in (
                           {"turns": [{}]}, {"ephemeral": False}, {"forkedFromId": "old"}, {"parentThreadId": "old"}))):
            with self.subTest(change=change), self.assertRaises(DataError):
                codexreview._thread(response | change, "/tmp", "fixture")

    def test_tool_requests_and_closed_streams_fail(self):
        for reply in (b"", b'{"id":1,"method":"item/tool/call"}\n', b'{"id":2,"result":{}}\n'):
            server = SimpleNamespace(stdin=io.BytesIO(), stdout=io.BytesIO(reply))
            with self.assertRaises(DataError):
                codexreview._exchange(server, "/tmp", "fixture", "role", "packet")
            self.assertNotIn(b"packet", server.stdin.getvalue())

    def test_reject_tool_events_even_when_final_summary_is_clean(self):
        start = ("turn/started", {"threadId": "t", "turn": {"id": "u", "items": [], "status": "inProgress"}})
        user = {"id": "q", "type": "userMessage", "content": [{"type": "text", "text": "packet"}]}
        answer = {"id": "a", "type": "agentMessage", "text": '{"ok":true}', "phase": "final_answer"}
        end = ("turn/completed", {"threadId": "t", "turn": {"id": "u", "items": [answer], "status": "completed"}})

        def items(item):
            return [(f"item/{action}", {"threadId": "t", "turnId": "u", "item": item}) for action in ("started", "completed")]

        def observe(middle, final=end):
            stream = iter([start, *items(user), *middle, *items(answer), final])
            return codexreview._turn(stream.__next__, "t", "u", "packet")

        self.assertEqual(observe([]), {"ok": True})
        for kind in ("commandExecution", "fileChange", "mcpToolCall", "collabAgentToolCall", "webSearch", "unknown"):
            with self.subTest(kind=kind), self.assertRaises(DataError):
                observe(items({"id": "unsafe", "type": kind}))
        for change in ({"threadId": "other"}, {"turn": dict(end[1]["turn"], id="old")},
                       {"turn": dict(end[1]["turn"], status="failed")}, {"turn": dict(end[1]["turn"], items=[])}):
            with self.assertRaises(DataError):
                observe([], (end[0], end[1] | change))

    def test_refuse_unsigned_or_api_session_before_sending_evidence(self):
        for account in (None, {"type": "apiKey"}, {"type": "unknown"}):
            replies = [{"id": 1, "result": {}}, {"id": 4, "result": {"account": account}}]
            server = SimpleNamespace(stdin=io.BytesIO(), stdout=io.BytesIO("\n".join(map(json.dumps, replies)).encode()))
            with self.assertRaises(DataError):
                codexreview._exchange(server, "/tmp", "fixture", "role", "packet")
            self.assertNotIn(b"packet", server.stdin.getvalue())
            self.assertNotIn(b"thread/start", server.stdin.getvalue())

    def test_custom_profile_cannot_start_a_worker(self):
        with tempfile.TemporaryDirectory() as folder:
            profile = Path(folder)
            (profile / "config.toml").write_text('model_provider="other"')
            worker = codexreview.Supervisor(Path("/opt/codex"), profile,
                dict(actor="dev", context="ctx", invocation="id"), {"reviewer": "other"}, model="fixture", profile=profile)
            with patch("subprocess.Popen") as launch, self.assertRaisesRegex(DataError, "isolated"):
                worker._execute("role", "packet")
            launch.assert_not_called()

    @unittest.skipUnless(os.getenv("TUG_TEST_HOST_DISCOVERY") == "1" and shutil.which("codex"), "requires installed Codex")
    def test_installed_server_rejects_empty_profile_before_dispatch(self):
        with tempfile.TemporaryDirectory() as folder:
            profile = Path(folder)
            worker = codexreview.Supervisor(Path(shutil.which("codex")), profile,
                dict(actor="dev", context="ctx", invocation="id"), {"reviewer": "other"}, model="fixture", profile=profile)
            with patch.object(codexreview.analysis, "LIMIT_MINUTES", 0.25), self.assertRaisesRegex(DataError, "ChatGPT"):
                worker._execute("role", "packet")
