"""Real Codex app server with a loopback provider. No model requests leave the machine."""

import io
import json
import os
import shutil
import threading
import tomllib
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tugboat import codexreview
from tugboat.errors import DataError
from worker_flow import WorkerCase


class ProtocolTests(unittest.TestCase):
    def test_require_fresh_read_only_thread(self):
        response = {"sandbox": {"type": "readOnly", "networkAccess": False}, "approvalPolicy": "never",
                    "instructionSources": [], "modelProvider": "tugboat", "model": "fixture", "cwd": "/tmp",
                    "thread": {"id": "abc", "ephemeral": True, "turns": [], "cwd": "/tmp"}}
        self.assertEqual(codexreview._thread(response, "/tmp", "fixture"), "abc")
        for change in ({"sandbox": {"type": "workspaceWrite"}}, {"sandbox": {"type": "readOnly", "networkAccess": True}},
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


class Provider(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.server.calls.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        item = {"type": "message", "id": "msg_1", "role": "assistant", "phase": "final_answer",
                "content": [{"type": "output_text", "text": json.dumps(self.server.answer)}]}
        for event in ({"type": "response.created", "response": {"id": "resp_1"}},
                      {"type": "response.output_item.done", "item": item},
                      {"type": "response.completed", "response": {"id": "resp_1", "output": [item]}}):
            self.wfile.write(("data: " + json.dumps(event) + "\n\n").encode())


@unittest.skipUnless(os.getenv("TUG_TEST_HOST_DISCOVERY") == "1" and shutil.which("codex"), "requires installed Codex")
class CodexTests(WorkerCase):
    surface = "codex"
    definition = ".codex/agents/{role}.toml"

    def worker(self, implementer, actors):
        server = HTTPServer(("127.0.0.1", 0), Provider)
        server.calls = []
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.enterContext(patch.object(codexreview, "_ENDPOINT", f"http://127.0.0.1:{server.server_port}/v1"))

        self.server = server
        return codexreview.Supervisor(Path(shutil.which("codex")), self.ios, implementer, actors, model="fixture")

    def answer(self, answer):
        self.server.answer = answer

    def test_three_live_threads_with_scripted_answers_and_signed_checkpoint(self):
        self.check_signed_reviews()
        self.assertEqual(len(self.server.calls), 3)
        for role, call in zip(("reviewer", "security-reviewer", "acceptance-verifier"), self.server.calls, strict=True):
            spec = tomllib.loads((self.ios / f".codex/agents/{role}.toml").read_text())
            self.assertIn(json.dumps(spec["developer_instructions"])[1:-1], json.dumps(call["input"]))
            self.assertIn("+let authorised = true", json.dumps(call["input"]))
            self.assertLessEqual({tool.get("name", tool["type"]) for tool in call["tools"]}, {"message_user"})
