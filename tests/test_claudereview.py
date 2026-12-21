"""No model calls. Scripted host events, real candidate evidence, signature and checkpoint."""

import copy
import json
import os
import shutil
import subprocess
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from tugboat import claudereview, reviewhost, taskreport
from tugboat.errors import DataError
from test_acceptanceverify import TEST, assessment
from test_delegation import ReceiptCase, receipt
from test_securityreview import result


def events(session, value):
    text = json.dumps(value)
    return [
        dict(type="system", subtype="init", tools=[], mcp_servers=[], session_id=session),
        dict(type="assistant", session_id=session, message={"content": [{"type": "text", "text": text}]}),
        dict(type="result", subtype="success", session_id=session, num_turns=1, result=text, is_error=False,
             permission_denials=[], uuid=str(uuid.uuid4())),
    ]


def encode(rows):
    return "\n".join(map(json.dumps, rows))


class StreamTests(unittest.TestCase):
    def test_tool_access_session_switch_or_missing_completion_is_not_proof(self):
        base = events("fresh", {"findings": []})
        for index, change in (
            (0, {"apiKeySource": "user"}),
            (0, {"tools": ["Read"]}), (0, {"mcp_servers": ["external"]}), (0, {"tools": None}),
            (1, {"session_id": "old"}), (1, {"parent_tool_use_id": "parent"}),
            (1, {"message": {"content": [{"type": "tool_use"}]}}),
            (2, {"permission_denials": ["Write"]}), (2, {"num_turns": 2}), (2, {"result": "{}"}),
            (2, {"is_error": True}), (2, {"num_turns": True}),
        ):
            with self.subTest(change=change), self.assertRaises(DataError):
                rows = copy.deepcopy(base)
                rows[index].update(change)
                claudereview._result(encode(rows), "fresh")
        for rows in (base[1:], base[:-1], base + base, base[::-1]):
            with self.assertRaises(DataError):
                claudereview._result(encode(rows), "fresh")

    def test_launch_limits_and_environment(self):
        with patch.dict(os.environ, {"TUG_PRIVATE": "do not copy"}), patch("subprocess.run") as launch:
            launch.side_effect = [subprocess.CompletedProcess([], 0, stdout=json.dumps(
                dict(loggedIn=True, authMethod="claude.ai", apiProvider="firstParty", subscriptionType="pro")).encode()),
                subprocess.TimeoutExpired("claude", 1)]
            with self.assertRaisesRegex(DataError, "timed out"):
                claudereview._launch(Path("/opt/claude"), "session", "definition", "packet")
            args, kwargs = launch.call_args
            self.assertEqual(args[0][args[0].index("--tools") + 1], "")
            for option in ("--restricted", "--strict-mcp-config", "--no-session-persistence", "--safe-mode"):
                self.assertIn(option, args[0])
            self.assertNotIn("TUG_PRIVATE", kwargs["env"])
            self.assertEqual(kwargs["input"], b"packet")
            self.assertFalse(Path(kwargs["cwd"]).exists())

    @unittest.skipUnless(os.getenv("TUG_TEST_HOST_DISCOVERY") == "1" and shutil.which("claude"), "requires Claude Code")
    def test_live_worker_initialization_without_prompt(self):
        session = str(uuid.uuid4())
        request = {"type": "control_request", "request_id": "init", "request": {"subtype": "initialize"}}
        with tempfile.TemporaryDirectory() as folder:
            data = subprocess.check_output(
                ["claude", *claudereview._OPTIONS, "--session-id", session, "--input-format", "stream-json"],
                input=json.dumps(request) + "\n", text=True, timeout=20, cwd=folder,
                env={"PATH": os.environ["PATH"], "HOME": folder, "CLAUDE_CONFIG_DIR": folder,
                     "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"})
        rows = [json.loads(line) for line in data.splitlines()]
        self.assertTrue(any(row.get("session_id") == session for row in rows))
        self.assertTrue(any(row["type"] == "control_response" and row["response"]["subtype"] == "success" for row in rows))
        with self.assertRaises(DataError):
            claudereview._result(data, session)


class SupervisorTests(ReceiptCase):
    def test_three_observed_roles_to_signed_checkpoint(self):
        self.commit_change("let authorised = true\n")
        snapshot = self.verification_inputs()
        records = {r["id"]: r for r in self.mine()}
        implementer = receipt(snapshot)["implementer"]
        actors = {role: "principal-" + role for role in snapshot["roles"]}
        actors["reviewer"] = records[snapshot["analysis"]]["review"]["proof"]["receipt"]["reviewer"]["actor"]
        with self.assertRaisesRegex(DataError, "independent"):
            claudereview.Supervisor(Path("/opt/claude"), self.ios, implementer, dict(actors, reviewer=implementer["actor"]))
        supervisor = claudereview.Supervisor(Path("/opt/claude"), self.ios, implementer, actors)
        checks = {key: records[key] for key in snapshot["checks"]}
        materials = {"checks": checks, "rules": ["permissions"]}
        evidence = records[snapshot["analysis"]]["review"]
        review = evidence["response"]
        identity = evidence["proof"]["receipt"]["reviewer"]
        answers = {"reviewer": review, "security-reviewer": result(snapshot["checks"][0]),
                   "acceptance-verifier": assessment(snapshot)}
        sessions = set()
        for role in ("reviewer", "security-reviewer", "acceptance-verifier"):
            scope = copy.deepcopy(snapshot)
            stage = "analysis"
            material = materials
            if role == "acceptance-verifier":
                stage = "acceptance"
                material = {"checks": checks, "acceptance": records[snapshot["acceptance"]],
                            "originals": ["The fee shows."], "tests": [TEST]}
            else:
                for key in ("analysis", "acceptance"):
                    del scope["evidence"][scope.pop(key)]
                del scope["verification"]
                scope["review_request"] = evidence["request"]
            stamp = snapshot["evidence"][snapshot[stage]]["at"]
            definition = (self.ios / f".claude/agents/{role}.md").read_text()

            def stream(binary, session, instructions, packet, role=role, definition=definition, material=material):
                self.assertNotIn(session, sessions)
                sessions.add(session)
                self.assertIn(definition, instructions)
                self.assertNotIn("team", json.loads(packet)["scope"])
                received = json.loads(packet)["material"]
                self.assertIn("+let authorised = true", received.pop("diff"))
                self.assertEqual(received.pop("paths"), snapshot["security"]["paths"])
                guides = received.pop("review_guides")
                self.assertIn("counterexample", guides["investigation"])
                self.assertIn("permission checks", guides["authentication"])
                self.assertEqual(received, material)
                rows = events(session, answers[role])
                if role == "reviewer":
                    rows[-1]["uuid"] = identity["invocation"]
                return encode(rows)

            with patch.object(claudereview, "_launch", side_effect=stream) as worker, patch.object(claudereview.reviewworker, "_now", return_value=stamp):
                with self.assertRaisesRegex(DataError, "definition"):
                    supervisor.run(scope, role, "replaced", material)
                with self.assertRaisesRegex(DataError, "check evidence"):
                    supervisor.run(scope, role, definition, dict(material, checks={snapshot["checks"][0]: {}}))
                if role == "acceptance-verifier":
                    with self.assertRaisesRegex(DataError, "passing test names"):
                        supervisor.run(scope, role, definition, dict(material, tests=["unrelated"]))
                if role == "reviewer":
                    from test_knowledge import GITHUB_TOKEN

                    with self.assertRaisesRegex(DataError, "possible secret"):
                        supervisor.run(scope, role, definition, dict(material, rules=[GITHUB_TOKEN]))
                    with self.assertRaisesRegex(DataError, "all changed paths"):
                        supervisor.run(dict(scope, security={"paths": []}), role, definition, material)
                worker.assert_not_called()
                if role == "reviewer":
                    with patch.object(uuid, "uuid4", return_value=identity["context"]):
                        answer = supervisor.run(scope, role, definition, material)
                else:
                    answer = supervisor.run(scope, role, definition, material)
                self.assertEqual(answer, answers[role])
                answer.clear()
                with self.assertRaisesRegex(DataError, "repeated"):
                    supervisor.run(scope, role, definition, material)
                worker.assert_called_once()
        analysis = records[snapshot["analysis"]]
        with self.assertRaisesRegex(DataError, "observed review"):
            supervisor.observation(snapshot, dict(analysis, reason="replaced"))
        data = supervisor.observation(snapshot, analysis)
        root = self.tmp / "publisher"
        root.mkdir(mode=0o700)
        self.key.rename(root / "host-key")
        identifier = reviewhost.record(root, snapshot["team"], snapshot["host"], data)
        self.assertEqual(identifier, taskreport.identity(snapshot))
        self.assertEqual(identifier, reviewhost.record(root, snapshot["team"], snapshot["host"], data))
        changed = copy.deepcopy(data)
        changed["executions"]["reviewer"]["run"]["invocation"] = "replacement"
        with self.assertRaisesRegex(DataError, "different observation"):
            reviewhost.record(root, snapshot["team"], snapshot["host"], changed)
        proof = reviewhost.publish(root, snapshot["team"], snapshot["host"], identifier)
        code, out, err = self.submit(json.loads(proof))
        self.assertEqual(code, 0, err)
        self.assertEqual(out.count("delegation verified by claude-code"), 3)
        self.assertIn("Recommended: leave the code unchanged", self.cli("show")[1])
