import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from test_cli import run
from test_configlock import commit, write
from test_formats import AGENT, NOTE
from tugboat import apprepo, configlock, frontmatter, guidance, hook, hostfiles, layers, layersync
from tugboat import codexhooks, locksource, observed, permissions, remove
from tugboat.errors import DataError, TugError
from tugboat.gitrun import git


class LayerSync(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.env = patch.dict(os.environ, TUG_HOME=str(self.base / "home"), TUG_COMMAND="/opt/tools/tug")
        self.env.start()
        self.addCleanup(self.env.stop)

    def repo(self, name):
        root = self.base / name
        git("init", "-q", "-b", "main", str(root), cwd=self.base)
        return root

    def shared(self, name, role):
        root = self.repo(name)
        git("remote", "add", "origin", f"https://github.com/acme/{name}", cwd=root)
        write(root / layers.MANIFEST, {"schema": "tug.layer/1", "role": role, "id": name, "version": "1.0.0"})
        return root

    def app(self, name, *, include_project=True, **sources):
        repo = self.repo(name)
        project = {"id": name, "version": "1.0.0", "commands": {"test": ["test", name]},
                   "requirements": {"domain-review": True}}
        data = {"schema": "tug.config/1", "project": project}
        if not include_project:
            del data["project"]
        trust = {"schema": "tug.trust/1", "platform": "ios", "repo": f"acme/{name}",
                 "expires": "2099-01-01T00:00:00Z", "sources": {}}
        for role, root in sources.items():
            data[role] = f"https://github.com/acme/{root.name}"
            trust["sources"][role] = {"url": data[role], "cache": str(root), "commit": git("rev-parse", "HEAD", cwd=root)}
        write(repo / apprepo.CONFIG, data)
        if sources:
            write(apprepo.trust_file(repo), trust)
        configlock.run(repo, "create", platform="ios", application=trust["repo"], say=lambda _: None)
        return repo

    def test_guide_access_all_layer_combinations_and_hosts(self):
        from itertools import product
        from tugboat import aitools, guideaccess
        sources = {}
        for role in ("organisation", "team"):
            root = self.shared(role, role)
            write(root / aitools.FILE, {"schema": "tug.ai-tools/1",
                  "agent_tools": [{"id": h, "name": h} for h in observed.SURFACES],
                  "models": [], "mcp_servers": []})
            from test_aiuse import page
            write(root / page()[0], page()[1])
            commit(root)
            sources[role] = root
        for index, combination in enumerate(product((False, True), repeat=3)):
            repo = self.app(f"guide{index}", include_project=combination[2], **{r: sources[r] for r, enabled in zip(sources, combination[:2]) if enabled})
            layersync.sync(repo, online=False)
            before = {p: p.read_bytes() for p in repo.rglob("*") if p.is_file()}
            for host in observed.SURFACES:
                with self.subTest(layers=combination, host=host):
                    self.assertTrue(guideaccess.check(repo, host).allowed)
                    with contextlib.chdir(repo):
                        code, out, err = run("guide-access", "--surface", host)
                    self.assertEqual((code, err), (0, ""), out)
                    self.assertEqual(json.loads(out)["status"], "eligible")
            self.assertEqual(before, {p: p.read_bytes() for p in before})
            (repo / hostfiles.RULES_FILE).chmod(0o600)
            (repo / hostfiles.RULES_FILE).write_text("Previous approval")
            for host in observed.SURFACES:
                self.assertFalse(guideaccess.check(repo, host).allowed)

    def test_guide_access_rejects_expired_trust(self):
        from tugboat import guideaccess
        team = self.shared("expiry", "team")
        commit(team)
        repo = self.app("expired-guide", team=team)
        layersync.sync(repo, online=False)
        trust = json.loads(apprepo.trust_file(repo).read_text())
        trust["expires"] = "2000-01-01T00:00:00Z"
        write(apprepo.trust_file(repo), trust)
        for host in observed.SURFACES:
            self.assertFalse(guideaccess.check(repo, host).allowed)

    def test_offline_idempotence_hooks_and_removal(self):
        repo = self.app("solo")
        write(repo / "AGENTS.md", "Personal instructions.")
        write(repo / ".claude/rules/personal.md", "Keep.")
        write(repo / layersync.SETTINGS, {"permissions": {"deny": ["Write"]}, "custom": True})
        with contextlib.chdir(repo), patch("tugboat.locksource._fetch", side_effect=AssertionError):
            self.assertEqual(run("sync", "--offline")[0], 0)
            before = {p: p.stat().st_mtime_ns for p in repo.rglob("*") if p.is_file()}
            self.assertIn("Changed 0 files", run("sync")[1])
            self.assertEqual(before, {p: p.stat().st_mtime_ns for p in before})
            self.assertEqual(run("context", "Sources/Auth/Login.swift", "--surface", "codex")[0], 0)
        rules = json.loads((repo / layersync.SETTINGS).read_text())["permissions"]
        self.assertEqual(rules["deny"], ["Write"])
        self.assertTrue(any(apprepo.LOCK in rule for rule in rules["ask"]))
        visible = git("ls-files", "--others", "--exclude-standard", cwd=repo).splitlines()
        self.assertEqual(set(visible), {"AGENTS.md", ".claude/rules/personal.md", apprepo.CONFIG, apprepo.LOCK})
        payload = {"cwd": str(repo), "tool_name": "Write", "tool_input": {"file_path": apprepo.LOCK}}
        self.assertIn("permissionDecision", hook.pre_tool_use(json.dumps(payload)))
        remove.execute(remove.read_plan(repo))
        self.assertEqual(json.loads((repo / layersync.SETTINGS).read_text())["permissions"], {"deny": ["Write"]})
        self.assertEqual((repo / "AGENTS.md").read_text(), "Personal instructions.")
        self.assertEqual((repo / ".claude/rules/personal.md").read_text(), "Keep.")
        self.assertTrue((repo / apprepo.LOCK).is_file())
        self.assertFalse((repo / hostfiles.RULES_FILE).exists())

    def test_all_host_sessions_use_one_installation(self):
        repo = self.app("app")
        layersync.sync(repo, online=False)
        revision = layersync.active(repo)[1].revision
        program = shutil.which("tug")
        self.assertIsNotNone(program)
        codexhooks.configure(repo, program, extended=True)
        self.assertTrue(codexhooks.full(repo))
        self.assertEqual(layersync.active(repo, observed.CODEX)[1].revision, revision)
        for host in observed.SURFACES:
            payload = {"cwd": str(repo), "hook_event_name": "SessionStart"}
            if host == observed.CLAUDE:
                payload["transcript_path"] = "session.json"
            raw = json.dumps(payload)
            if host == observed.CODEX:
                raw = hook._codex_input(raw, "session-start")
            with patch.dict(os.environ, AI_AGENT="vscode" if host == observed.COPILOT_VSCODE else ""):
                self.assertEqual(observed.surface_of(json.loads(raw)), host)
                with patch.object(configlock, "run", wraps=configlock.run) as resolve:
                    message = json.loads(hook.session_start(raw))["additionalContext"]
                    resolve.assert_called_once()
                self.assertIn(revision, message)
                self.assertIn(hostfiles.RULES_FILE, message)
                self.assertIn("Changed 0 files", message)
        self.assertTrue(codexhooks.full(repo))

    def test_host_approval_is_independent_of_local_trust(self):
        org = self.shared("standards", "organisation")
        write(org / "permissions/ai-tools.json", {"schema": "tug.ai-tools/1", "models": [], "mcp_servers": [],
              "agent_tools": [{"id": observed.CLAUDE, "name": "Claude Code"}]})
        commit(org)
        repo = self.app("app", organisation=org)
        write(repo / layersync.SETTINGS, {"disableAllHooks": True})
        report = layersync.sync(repo, online=False)
        self.assertTrue(json.loads((repo / layersync.SETTINGS).read_text())["disableAllHooks"])
        self.assertIn("Claude Code hooks are disabled", report)
        self.assertIn("disableAllHooks", hook.session_start(json.dumps({"cwd": str(repo), "transcript_path": "chat"})))
        self.assertFalse((repo / ".agents").exists())
        self.assertEqual(layersync.active(repo)[1].hosts, (observed.CLAUDE,))
        for host in (observed.CODEX, observed.COPILOT_CLI, observed.COPILOT_VSCODE):
            self.assertIn(f"{host}: no tool approval", report)
            with self.assertRaisesRegex(DataError, "approved host scope"):
                guidance.select(repo, [], surface=host)
        payload = {"cwd": str(repo), "tool_name": "Write", "tool_input": {"file_path": "main.py"}}
        with patch.dict(os.environ, AI_AGENT="vscode"):
            self.assertIn("approved host scope", hook.pre_tool_use(json.dumps(payload)))
        self.assertIn("approved host scope", hook.pre_tool_use(json.dumps(dict(payload, _tug_codex=True))))

    def test_apps_share_reviewer_and_only_see_their_own_team_context(self):
        org = self.shared("standards", "organisation")
        write(org / "agents/reviewer.md", frontmatter.render(dict(AGENT, rules=[]), "Shared reviewer."))
        write(org / "permissions/ai-tools.json", {"schema": "tug.ai-tools/1", "models": [], "mcp_servers": [],
              "agent_tools": [{"id": host, "name": host} for host in observed.SURFACES]})
        write(org / permissions.SOURCE, {"schema": "tug.protected-paths/1", "paths": [
              {"pattern": "Private/**", "reason": "Private data", "platform": "any"}]})
        commit(org)
        for name, other in [("shop", "bank"), ("bank", "shop")]:
            team = self.shared(f"{name}-team", "team")
            write(team / "knowledge/login.md", frontmatter.render(dict(NOTE, repo=f"acme/{name}"), f"Private {name}."))
            commit(team)
            repo = self.app(name, organisation=org, team=team)
            report = layersync.sync(repo, online=False)
            self.assertIn("Codex needs trusted full hooks", report)
            text = (repo / hostfiles.RULES_FILE).read_text()
            self.assertIn(f'["test","{name}"]', text)
            self.assertNotIn(other, text)
            revisions = set()
            for host in observed.SURFACES:
                _, active = layersync.active(repo, host)
                revisions.add(active.revision)
                self.assertTrue(permissions.match(active.compiled, "Private/token"))
                self.assertIn("domain-review", active.files[hostfiles.RULES_FILE].decode())
                path = ".codex/agents/reviewer.toml" if host == "codex" else ".claude/agents/reviewer.md"
                self.assertIn("Shared reviewer.", active.files[path].decode())
                lookup = guidance.select(repo, [str(repo / "Sources/Auth/login.swift")], surface=host)
                self.assertIn(f"Private {name}.", lookup["guidance"])
                self.assertNotIn(f"Private {other}.", lookup["guidance"])
            self.assertEqual(len(revisions), 1)
            self.assertNotIn("Private", guidance.select(repo, [str(repo / "README.md")])["guidance"])

    def interrupt_process(self, repo, target):
        script = """
import os, sys
from pathlib import Path
from tugboat import layersync
root, target = Path(sys.argv[1]), sys.argv[2]
replace = layersync._replace
def interrupted(path, data, mode):
    replace(path, data, mode)
    if path == root / target:
        os._exit(99)
layersync._replace = interrupted
layersync.sync(root, online=False)
"""
        child = subprocess.run([sys.executable, "-c", script, str(repo), target], timeout=30)
        self.assertEqual(child.returncode, 99)
        with self.assertRaisesRegex(DataError, "Incomplete installation"):
            layersync.active(repo)

    def test_process_exit_during_first_install_recovers_and_preserves_later_edits(self):
        repo = self.app("app")
        self.interrupt_process(repo, hostfiles.RULES_FILE)
        path = repo / hostfiles.RULES_FILE
        generated = path.read_bytes()
        path.chmod(0o600)
        path.write_text("Personal edit.")
        with self.assertRaisesRegex(DataError, "changed after interrupted sync"):
            layersync.sync(repo, online=False)
        self.assertEqual(path.read_text(), "Personal edit.")
        path.write_bytes(generated)
        layersync.sync(repo, online=False)
        layersync.active(repo)
        self.assertIn("Changed 0 files", layersync.sync(repo, online=False))

    def test_process_exit_during_update_restores_previous_install_before_validation(self):
        repo = self.app("app")
        layersync.sync(repo, online=False)
        previous = {p: p.read_bytes() for p in repo.rglob("*") if p.is_file()}
        write(repo / apprepo.PROJECT / "skills/extra/SKILL.md",
              frontmatter.render({"name": "extra", "description": "Extra."}, "New skill."))
        configlock.run(repo, "update", say=lambda _: None)
        self.interrupt_process(repo, layersync.MANIFEST)
        (repo / apprepo.LOCK).write_bytes(previous[repo / apprepo.LOCK])
        with self.assertRaises(DataError):
            layersync.sync(repo, online=False)
        for path, raw in previous.items():
            self.assertEqual(path.read_bytes(), raw, path)
        self.assertFalse((repo / ".claude/skills/extra/SKILL.md").exists())
        self.assertFalse((repo / ".agents/skills/extra/SKILL.md").exists())

    def test_remove_keeps_personal_files_inside_local_folder(self):
        repo = self.app("app")
        tracked = repo / ".tugboat/personal.md"
        local = repo / ".tugboat/notes/private.md"
        write(tracked, "My instructions.")
        write(local, "Personal notes.")
        cached = repo / ".tugboat/cache/tracked.md"
        write(cached, "Keep tracked files.")
        git("add", "-f", "--", ".tugboat/personal.md", ".tugboat/cache/tracked.md", cwd=repo)
        layersync.sync(repo, online=False)
        self.assertFalse(remove.execute(remove.read_plan(repo)).problems)
        self.assertEqual(tracked.read_text(), "My instructions.")
        self.assertEqual(local.read_text(), "Personal notes.")
        self.assertEqual(cached.read_text(), "Keep tracked files.")
        self.assertFalse((repo / layersync.MANIFEST).exists())
        self.assertFalse((repo / permissions.COMPILED).exists())
        self.assertFalse(remove.read_plan(repo).anything)

    def test_remove_rechecks_edits_and_ownership_after_branch_inputs_disappear(self):
        repo = self.app("app")
        layersync.sync(repo, online=False)
        (repo / apprepo.CONFIG).unlink()
        (repo / apprepo.LOCK).unlink()
        write(repo / ".tugboat/personal.md", "Keep.")
        plan = remove.read_plan(repo)
        path = repo / hostfiles.RULES_FILE
        path.chmod(0o600)
        write(path, "Personal changes.")
        with self.assertRaisesRegex(TugError, "changed since"):
            remove.execute(plan)
        remove.execute(remove.read_plan(repo))
        self.assertEqual(path.read_text(), "Personal changes.")
        self.assertEqual((repo / ".tugboat/personal.md").read_text(), "Keep.")
        self.assertFalse(remove.read_plan(repo).anything)

    def test_stale_files_rollback_and_unmanaged_collision(self):
        repo = self.app("app")
        path = repo / apprepo.PROJECT / "skills/local-help/SKILL.md"
        write(path, frontmatter.render({"name": "local-help", "description": "Help."}, "Local."))
        configlock.run(repo, "update", say=lambda _: None)
        layersync.sync(repo, online=False)
        managed = repo / ".claude/skills/local-help/SKILL.md"
        self.assertTrue(managed.exists())
        path.unlink()
        path.parent.rmdir()
        configlock.run(repo, "update", say=lambda _: None)
        before = {p: p.read_bytes() for p in repo.rglob("*") if p.is_file()}
        original = layersync._replace

        def interrupt(target, data, mode):
            if target == repo / layersync.MANIFEST and data != before[target]:
                raise KeyboardInterrupt
            original(target, data, mode)

        with patch.object(layersync, "_replace", side_effect=interrupt), self.assertRaises(KeyboardInterrupt):
            layersync.sync(repo, online=False)
        from tugboat import syncgate
        self.assertIsNotNone(syncgate.problem(repo))
        self.assertEqual(before, {p: p.read_bytes() for p in repo.rglob("*")
                                  if p.is_file() and p != syncgate.path(repo)})
        layersync.sync(repo, online=False)
        self.assertIsNone(syncgate.problem(repo))
        self.assertFalse(managed.exists())
        write(managed, "Mine.")
        write(path, frontmatter.render({"name": "local-help", "description": "Help."}, "Changed."))
        configlock.run(repo, "update", say=lambda _: None)
        with self.assertRaisesRegex(DataError, "unmanaged"):
            layersync.sync(repo, online=False)
        self.assertEqual(managed.read_text(), "Mine.")

    def test_tracked_and_edited_instructions_are_preserved(self):
        repo = self.app("app")
        path = repo / hostfiles.RULES_FILE
        write(path, "Tracked instructions.")
        git("add", "--", hostfiles.RULES_FILE, cwd=repo)
        with self.assertRaisesRegex(DataError, "Git tracks"):
            layersync.sync(repo, online=False)
        self.assertEqual(path.read_text(), "Tracked instructions.")
        self.assertFalse((repo / layersync.MANIFEST).exists())
        git("rm", "-q", "--cached", "--", hostfiles.RULES_FILE, cwd=repo)
        path.unlink()
        layersync.sync(repo, online=False)
        path.chmod(0o600)
        write(path, "Personal changes.")
        with self.assertRaisesRegex(DataError, "edited"):
            layersync.sync(repo, online=False)
        remove.execute(remove.read_plan(repo))
        self.assertEqual(path.read_text(), "Personal changes.")

    def test_worktrees_install_independently(self):
        repo = self.app("app")
        commit(repo)
        other = self.base / "other"
        git("worktree", "add", "-q", "-b", "other", str(other), cwd=repo)
        write(other / apprepo.PROJECT / "skills/extra/SKILL.md",
              frontmatter.render({"name": "extra", "description": "Other."}, "Only on this branch."))
        configlock.run(other, "update", say=lambda _: None)
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda work: layersync.sync(work, online=False), (repo, other)))
        extra = ".claude/skills/extra/SKILL.md"
        self.assertFalse((repo / extra).exists())
        self.assertTrue((other / extra).exists())
        self.assertNotEqual(layersync.active(repo)[1].revision, layersync.active(other)[1].revision)
        remove.execute(remove.read_plan(other))
        self.assertEqual(git("status", "--porcelain", cwd=repo), "")

    def test_managed_cache_reuse_scope_and_loss_of_access(self):
        org = self.shared("org", "organisation")
        commit(org)
        repo = self.app("app", organisation=org)
        trust = apprepo.trust_file(repo)
        data = json.loads(trust.read_text())
        source = data["sources"]["organisation"]
        del source["cache"]
        source["account"] = "alice"
        write(trust, data)
        with self.assertRaisesRegex(DataError, "missing verified cache"):
            layersync.sync(repo, online=False)

        downloads = []

        def local_transport(*args, cwd):
            if "fetch" in args:
                downloads.append(args)
                return git("fetch", "--no-tags", str(org), args[-1], cwd=cwd)
            return git(*args, cwd=cwd)

        granted = ["alice", "acme/org", source["commit"]]
        responses = granted * 2 + ["alice", "acme/org", "unavailable", "bob"]
        with patch.object(locksource, "git", side_effect=local_transport), patch.object(
                locksource, "run_process", side_effect=responses):
            layersync.sync(repo, online=True)
            layersync.sync(repo, online=True)
            layersync.sync(repo, online=False)
            self.assertEqual(len(downloads), 1)
            with self.assertRaisesRegex(DataError, "cannot verify access"):
                layersync.sync(repo, online=True)
            with self.assertRaisesRegex(DataError, "access unavailable"):
                layersync.active(repo)
            with self.assertRaisesRegex(DataError, "cannot verify access"):
                layersync.sync(repo, online=True)
        source["account"] = "bob"
        write(trust, data)
        with self.assertRaisesRegex(DataError, "missing verified cache"):
            layersync.sync(repo, online=False)
