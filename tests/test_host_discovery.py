"""Opt-in discovery tests. Use temporary host settings and make no model calls."""

import json
import os
import shutil
import subprocess
import threading
import unittest

from tugboat import aitools, observed
from test_hostfiles import HostCase


@unittest.skipUnless(os.environ.get("TUG_TEST_HOST_DISCOVERY") == "1", "requires local host executables")
class HostDiscoveryTests(HostCase):
    def setUp(self):
        super().setUp()
        self.add_agent_and_skill()
        self.push(aitools.FILE, json.dumps({
            "schema": "tug.ai-tools/1",
            "agent_tools": [aitools.agent_entry(tool) for tool in observed.SURFACES],
            "models": [], "mcp_servers": [],
        }))
        self.assertEqual(self.apply().problems, ())
        self.expected = {path.parent.name for path in (self.app / ".claude/skills").glob("*/SKILL.md")}

    @unittest.skipUnless(shutil.which("copilot"), "Copilot CLI unavailable")
    def test_copilot_project_skills(self):
        env = {**os.environ, "HOME": str(self.tmp), "COPILOT_HOME": str(self.tmp / "copilot")}
        data = subprocess.check_output(["copilot", "skill", "list", "--json"], env=env, cwd=self.app, timeout=20)
        self.assertCountEqual([item["name"] for item in json.loads(data) if item["source"] == "project"], self.expected)

    @unittest.skipUnless(shutil.which("codex"), "Codex CLI unavailable")
    def test_codex_project_skills(self):
        home = self.tmp / "codex"
        home.mkdir()
        (home / "config.toml").write_text(f'[projects.{json.dumps(str(self.app))}]\ntrust_level="trusted"\n')
        env = {**os.environ, "CODEX_HOME": str(home)}
        with subprocess.Popen(["codex", "app-server"], cwd=self.app, env=env, text=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as server:
            timer = threading.Timer(20, server.kill)
            timer.start()
            try:
                def request(method, params, identifier=None):
                    message = {"method": method, "params": params}
                    if identifier is not None:
                        message["id"] = identifier
                    print(json.dumps(message), file=server.stdin, flush=True)
                    if identifier is not None:
                        for line in server.stdout:
                            reply = json.loads(line)
                            if reply.get("id") == identifier:
                                self.assertNotIn("error", reply)
                                return reply["result"]
                        self.fail(f"Codex closed before answering {method}")

                request("initialize", {"clientInfo": {"name": "tug_test", "version": "1"}}, 1)
                request("initialized", {})
                result = request("skills/list", {"cwds": [str(self.app)], "forceReload": True}, 2)
                data = result["data"][0]
                self.assertEqual(data["errors"], [])
                project = [item["name"] for item in data["skills"] if item["path"].startswith(f"{self.app}/")]
                self.assertCountEqual(project, self.expected)
            finally:
                timer.cancel()
                server.kill()
