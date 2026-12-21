"""Opt-in discovery tests. No model calls. Copilot agent discovery uses an existing login."""

import json
import os
import shutil
import subprocess
import threading
import unittest

from tugboat import aitools, formats, frontmatter, observed, team_repo
from test_hostfiles import HostCase


@unittest.skipUnless(os.environ.get("TUG_TEST_HOST_DISCOVERY") == "1", "requires local host executables")
class HostDiscoveryTests(HostCase):
    def setUp(self):
        super().setUp()
        self.roles = {}
        starter = team_repo.starter_layout()
        for role in sorted(formats.REVIEW_ROLES):
            path = f"agents/{role}.md"
            self.push(path, starter[path])
            self.roles[role] = frontmatter.parse(starter[path])[0]["description"]
        self.push(aitools.FILE, json.dumps({
            "schema": "tug.ai-tools/1",
            "agent_tools": [aitools.agent_entry(tool) for tool in observed.SURFACES],
            "models": [], "mcp_servers": [],
        }))
        self.assertEqual(self.apply().problems, ())
        # The test hook command is a placeholder. No discovery probe needs hooks.
        self.settings.unlink(missing_ok=True)
        self.expected = {path.parent.name for path in (self.app / ".claude/skills").glob("*/SKILL.md")}

    def check_roles(self, agents):
        discovered = {item["name"]: item.get("description") for item in agents}
        for role, description in self.roles.items():
            with self.subTest(role=role):
                self.assertEqual(discovered.get(role), description)

    @unittest.skipUnless(shutil.which("claude"), "Claude Code unavailable")
    def test_claude_review_roles(self):
        env = {"PATH": os.environ["PATH"], "HOME": str(self.tmp), "CLAUDE_CONFIG_DIR": str(self.tmp / "claude"),
               "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
        request = {"type": "control_request", "request_id": "1", "request": {"subtype": "initialize"}}
        data = subprocess.check_output(
            ["claude", "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
             "--strict-mcp-config", "--no-session-persistence"],
            cwd=self.app, env=env, text=True, input=json.dumps(request) + "\n", timeout=30)
        for line in data.splitlines():
            reply = json.loads(line)
            if reply.get("type") == "control_response" and reply["response"]["request_id"] == "1":
                self.check_roles(reply["response"]["response"]["agents"])
                return
        self.fail("Claude Code did not return an agent inventory")

    @unittest.skipUnless(os.environ.get("TUG_TEST_COPILOT_SESSION") == "1" and shutil.which("copilot"),
                         "requires an authenticated Copilot CLI session")
    def test_copilot_review_roles(self):
        # The Agent Client Protocol returns the agent selector before any prompt.
        messages = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": 1, "clientCapabilities": {}}},
            {"jsonrpc": "2.0", "id": 2, "method": "session/new", "params": {"cwd": str(self.app), "mcpServers": []}},
        ]
        data = subprocess.check_output(
            ["copilot", "--acp", "--disable-builtin-mcps"], cwd=self.app, text=True, timeout=30,
            input="".join(json.dumps(message) + "\n" for message in messages))
        for line in data.splitlines():
            reply = json.loads(line)
            if reply.get("id") == 2:
                self.assertNotIn("error", reply, "Copilot CLI could not open a session. Check authentication.")
                for option in reply["result"]["configOptions"]:
                    if option["id"] == "agent":
                        self.check_roles(option["options"])
                        return
        self.fail("Copilot CLI did not return an agent selector")

    @unittest.skipUnless(os.environ.get("TUG_TEST_VSCODE") == "1" and shutil.which("code"),
                         "requires the VS Code desktop extension test host")
    def test_vscode_review_roles(self):
        extension = self.tmp / "probe"
        extension.mkdir()
        manifest = {
            "name": "tug-test", "publisher": "local", "version": "0.0.1", "engines": {"vscode": "^1.95.0"},
            "enabledApiProposals": ["chatPromptFiles"], "main": "./index.js",
        }
        (extension / "package.json").write_text(json.dumps(manifest))
        (extension / "index.js").write_text("exports.activate = () => {}")
        (extension / "test.js").write_text("""
const vscode = require("vscode");
exports.run = async () => {
    const source = new vscode.CancellationTokenSource();
    try {
        const agents = await vscode.chat.getCustomAgents(source.token);
        const rows = agents.map(a => ({ name: a.name, tools: a.tools, path: a.uri.fsPath }));
        require("fs").writeFileSync(__dirname + "/agents.json", JSON.stringify(rows));
    } finally {
        source.dispose();
    }
};
""")
        subprocess.run([
            "code", "--enable-proposed-api", "local.tug-test", "--new-window", "--wait",
            "--user-data-dir", str(self.tmp / "data"), "--extensions-dir", str(self.tmp / "extensions"),
            "--skip-welcome", "--skip-release-notes",
            f"--extensionDevelopmentPath={extension}", f"--extensionTestsPath={extension / 'test.js'}", str(self.app),
        ], check=True, timeout=60)
        agents = json.loads((extension / "agents.json").read_text())
        for role in self.roles:
            with self.subTest(role=role):
                expected = self.app / f".claude/agents/{role}.md"
                found = [a for a in agents if a["name"] == role and expected.samefile(a["path"])]
                self.assertEqual(len(found), 1)
                tools = set(found[0]["tools"])
                self.assertTrue({"read/readFile", "search/textSearch", "search/fileSearch"} <= tools)
                self.assertLessEqual(tools, {"read/readFile", "read/getNotebookSummary", "search/textSearch", "search/fileSearch"})

    @unittest.skipUnless(shutil.which("copilot"), "Copilot CLI unavailable")
    def test_copilot_project_skills(self):
        env = {**os.environ, "HOME": str(self.tmp), "COPILOT_HOME": str(self.tmp / "copilot")}
        data = subprocess.check_output(["copilot", "skill", "list", "--json"], env=env, cwd=self.app, timeout=20)
        self.assertCountEqual([item["name"] for item in json.loads(data) if item["source"] == "project"], self.expected)

    @unittest.skipUnless(shutil.which("codex"), "Codex CLI unavailable")
    def test_codex_project_skills_and_review_roles(self):
        home = self.tmp / "codex"
        home.mkdir()
        (home / "config.toml").write_text(f'[projects.{json.dumps(str(self.app))}]\ntrust_level="trusted"\n')
        env = {**os.environ, "CODEX_HOME": str(home)}
        prompt = subprocess.check_output(["codex", "debug", "prompt-input"], env=env, cwd=self.app, text=True, timeout=20)
        for role, description in self.roles.items():
            with self.subTest(role=role):
                entry = json.dumps(f"{role}: {{\n{description}\n}}")[1:-1]
                self.assertTrue(entry in prompt, f"Codex did not list {role}")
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
