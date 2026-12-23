"""Offline Bootstrap access contract with real installed host files."""
import contextlib
import json
import unittest
from unittest.mock import patch

from tugboat import aitools, aiuse, apprepo, guide, guideaccess, hostfiles, layersync, observed, syncgate
from tugboat.errors import DataError
from tugboat.gitrun import git
from test_aiuse import page
from test_cli import run
from test_configlock import commit, write
import test_layersync


class AccessTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_layersync.LayerSync()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def installed(self, name="guide", *, policy=True, tools=None, models=None, servers=None):
        team = self.fixture.shared(name + "-team", "team")
        if policy:
            write(team / aiuse.FILE, page()[1])
        write(team / aitools.FILE, {"schema": "tug.ai-tools/1", "agent_tools":
              [{"id": h, "name": h} for h in (observed.SURFACES if tools is None else tools)],
              "models": models or [], "mcp_servers": servers or []})
        commit(team)
        repo = self.fixture.app(name, team=team)
        write(repo / "App.swift", "struct Application {}\n")
        commit(repo)
        layersync.sync(repo, online=False)
        return repo, team

    def test_failed_sync_blocks_previous_files_until_success(self):
        repo, _ = self.installed()
        before = (repo / hostfiles.RULES_FILE).read_bytes()
        with patch("tugboat.layersync.configlock.run", side_effect=DataError("Unavailable source")):
            with self.assertRaises(DataError):
                layersync.sync(repo, online=True)
        with patch("tugboat.layersync.active", side_effect=AssertionError("Must stop before installation reads")):
            for host in observed.SURFACES:
                result = guideaccess.check(repo, host)
                self.assertEqual(result.status, "unknown")
                self.assertEqual(result.reason, "Unavailable source")
                self.assertIn("sync", result.repair)
        self.assertEqual(before, (repo / hostfiles.RULES_FILE).read_bytes())
        layersync.sync(repo, online=False)
        self.assertIsNone(syncgate.problem(repo))
        self.assertTrue(guideaccess.check(repo, observed.CODEX).allowed)

    def test_missing_policy_never_becomes_local_mode(self):
        repo, _ = self.installed(policy=False)
        for host in observed.SURFACES:
            access = guideaccess.check(repo, host)
            self.assertEqual(access.status, "unknown")
            self.assertEqual(access.source, "team/" + aiuse.FILE)
            self.assertIn("adopted", access.repair)

    def test_changed_approval_blocks_old_installation(self):
        repo, team = self.installed()
        register = json.loads((team / aitools.FILE).read_text())
        register["agent_tools"] = [{"id": observed.CLAUDE, "name": "Claude Code"}]
        write(team / aitools.FILE, register)
        commit(team)
        trust = json.loads(apprepo.trust_file(repo).read_text())
        trust["sources"]["team"]["commit"] = git("rev-parse", "HEAD", cwd=team)
        write(apprepo.trust_file(repo), trust)
        for host in observed.SURFACES:
            self.assertFalse(guideaccess.check(repo, host).allowed)

    def test_denied_host_returns_register_and_repair_before_discovery(self):
        repo, _ = self.installed(tools=(observed.CLAUDE,))
        for host in (observed.CODEX, observed.COPILOT_CLI, observed.COPILOT_VSCODE):
            access = guideaccess.check(repo, host)
            self.assertEqual(access.status, "denied")
            self.assertEqual(access.source, "team/" + aitools.FILE)
            self.assertIn("reviewed", access.repair)

    def test_pending_sync_and_invalid_state_never_use_previous_files(self):
        repo, _ = self.installed()
        syncgate.begin(repo, "team source")
        self.assertEqual(guideaccess.check(repo, observed.CLAUDE).status, "unknown")
        syncgate.path(repo).write_text("{}")
        self.assertEqual(guideaccess.check(repo, observed.CLAUDE).status, "unknown")
        layersync.sync(repo, online=False)
        self.assertTrue(guideaccess.check(repo, observed.CLAUDE).allowed)

    def test_policy_and_session_constraints(self):
        register = {"schema": "tug.ai-tools/1", "agent_tools": [{"id": "codex", "name": "Codex"}],
                    "models": [{"id": "approved-model", "name": "Approved model"}],
                    "mcp_servers": [{"id": "github", "name": "GitHub", "hosts": ["api.github.com"]}]}
        content = {aiuse.FILE: page()[1].encode(), aitools.FILE: json.dumps(register).encode()}
        def access(**kwargs):
            return guideaccess.policies({"team": content}, observed.CODEX, shared=True, **kwargs)
        self.assertEqual(access().status, "unknown")
        self.assertEqual(access(model="other", mcp=()).status, "denied")
        self.assertEqual(access(model="approved-model").status, "unknown")
        self.assertEqual(access(model="approved-model", mcp=("other",)).status, "denied")
        self.assertTrue(access(model="approved-model", mcp=("github",)).allowed)
        self.assertTrue(access(model="approved-model", mcp=()).allowed)
        content[aiuse.FILE] = page(status="example")[1].encode()
        self.assertEqual(access(model="approved-model", mcp=()).source, "team/" + aiuse.FILE)
        content[aiuse.FILE] = b"invalid policy"
        self.assertEqual(access().status, "unknown")

    def test_session_constraints_cli(self):
        repo, _ = self.installed(models=[{"id": "model", "name": "Model"}],
                                 servers=[{"id": "github", "name": "GitHub", "hosts": ["api.github.com"]}])
        cases = [((), "unknown"), (("--model", "other", "--no-mcp"), "denied"),
                 (("--model", "model"), "unknown"),
                 (("--model", "model", "--mcp", "other"), "denied"),
                 (("--model", "model", "--mcp", "github"), "eligible"),
                 (("--model", "model", "--no-mcp"), "eligible")]
        for host in observed.SURFACES:
            for options, expected in cases:
                with self.subTest(host=host, options=options), contextlib.chdir(repo):
                    code, output, err = run("guide-access", "--surface", host, *options)
                    self.assertEqual(err, "")
                    self.assertEqual(code, 0 if expected == "eligible" else 1)
                    self.assertEqual(json.loads(output)["status"], expected)

    def test_conflicting_sources_name_the_restricting_register(self):
        for host in observed.SURFACES:
            allowed = {"schema": "tug.ai-tools/1", "agent_tools": [{"id": h, "name": h} for h in observed.SURFACES],
                       "models": [], "mcp_servers": []}
            denied = dict(allowed, agent_tools=[e for e in allowed["agent_tools"] if e["id"] != host])
            source = {aiuse.FILE: page()[1].encode(), aitools.FILE: json.dumps(allowed).encode()}
            restriction = dict(source, **{aitools.FILE: json.dumps(denied).encode()})
            for files in ({"organisation": restriction, "team": source}, {"team": source, "organisation": restriction}):
                result = guideaccess.policies(files, host, shared=True)
                self.assertEqual(result.status, "denied")
                self.assertEqual(result.source, "organisation/" + aitools.FILE)

    def test_approved_guide_request(self):
        """Offline prompt replay: access, installed procedure, private guide; no scanner."""
        repo, team = self.installed()
        draft = json.loads((guide.TEMPLATE.parents[1] / "rendering.md").read_text().split("```json\n")[1].split("```")[0])
        draft["revision"] = git("rev-parse", "HEAD", cwd=repo)
        before = {p: p.read_bytes() for root in (repo, team) for p in root.rglob("*") if p.is_file()}
        for host in observed.SURFACES:
            with self.subTest(host=host), contextlib.chdir(repo):
                root = hostfiles.CODEX_SKILLS if host == observed.CODEX else hostfiles.SKILLS_FOLDER
                prompt = repo / root / "tug-bootstrap/SKILL.md"
                self.assertTrue(prompt.is_file())
                text = prompt.read_text()
                self.assertIn("tug guide-access", text)
                self.assertIn("Hook trust", text)
                self.assertTrue((prompt.parent / "discovery.md").is_file())
                code, output, err = run("guide-access", "--surface", host)
                self.assertEqual((code, err), (0, ""), output)
                self.assertEqual(json.loads(output)["status"], "eligible")
                from tugboat import permissions, pretool
                payload = {"cwd": str(repo), "tool_name": "exec_command" if host == observed.CODEX else "Bash",
                           "tool_input": {"command": f"tug guide-access --surface {host}"}}
                if host == observed.CODEX:
                    payload["_tug_codex"] = True
                elif host == observed.CLAUDE:
                    payload["transcript_path"] = "chat.json"
                compiled = permissions.read_compiled(repo)
                self.assertEqual(pretool.decide(payload, repo, compiled, lambda _: "main").action, pretool.ALLOW)
                payload["tool_input"] = {"command": "tug bootstrap plan"}
                self.assertEqual(pretool.decide(payload, repo, compiled, lambda _: "main").action, pretool.DENY)
                draft["slug"] = "guide-" + host
                with patch("tugboat.bootstrap.run", side_effect=AssertionError("Maintainer scanner is separate")):
                    paths = guide.write(repo, draft)
                self.assertTrue(all(p.is_file() for p in paths))
        self.assertEqual(before, {p: p.read_bytes() for p in before})
        for p in repo.rglob("*"):
            if p.is_file() and p not in before:
                self.assertTrue(p.is_relative_to(repo / ".tugboat/capture/bootstrap"), p)

    def test_bootstrap_help_request(self):
        """Static prompt evaluation of the natural-language help guard; no model inference."""
        repo, _ = self.installed()
        for host in observed.SURFACES:
            root = hostfiles.CODEX_SKILLS if host == observed.CODEX else hostfiles.SKILLS_FOLDER
            text = (repo / root / "tug-bootstrap/SKILL.md").read_text()
            self.assertIn('For a question such as “How does bootstrap work?”', text)
            self.assertIn("Stop without scanning or writing files", text)
            self.assertIn("Only a request for a guide starts discovery", text)
        before = {p: p.read_bytes() for p in repo.rglob("*") if p.is_file()}
        with contextlib.chdir(repo), patch("tugboat.guideaccess.check") as check, \
                patch("tugboat.bootstrap.run") as scanner, patch("tugboat.guide.write") as writer:
            self.assertEqual(run("guide-access", "--help")[0], 0)
            check.assert_not_called()
            scanner.assert_not_called()
            writer.assert_not_called()
        self.assertEqual(before, {p: p.read_bytes() for p in before})
