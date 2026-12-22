import contextlib
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from test_cli import run
from test_formats import AGENT, RULE
from tugboat import apprepo, configlock, frontmatter, hook, layers, remove
from tugboat.errors import DataError
from tugboat.gitrun import git

APP = "acme/shop"
PROJECT = {"id": "shop", "version": "1.0.0", "commands": {"test": ["swift", "test"]}}


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value if isinstance(value, str) else json.dumps(value), encoding="utf-8")


def commit(root):
    git("add", "-A", cwd=root)
    git("-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false",
        "commit", "-qm", "Fixture", cwd=root)
    return git("rev-parse", "HEAD", cwd=root)


class LockTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.app = self.base / "app"
        self.app.mkdir()
        self.path = self.app / apprepo.LOCK
        self.config = self.app / apprepo.CONFIG
        self.trust = {"schema": "tug.trust/1", "platform": "ios", "repo": APP,
                      "expires": "2099-01-01T00:00:00Z", "sources": {}}
        self.manifest = {"schema": "tug.config/1", "project": PROJECT}
        self.messages = []

    def lock(self, action="frozen", **kwargs):
        return configlock.run(self.app, action, say=self.messages.append, **kwargs)

    def shared(self, role="organisation", **extra):
        if not (self.app / ".git").exists():
            git("init", "-q", "-b", "main", cwd=self.app)
        root = self.base / role
        url = f"https://github.com/acme/{role}"
        git("init", "-q", str(root), cwd=root.parent)
        git("remote", "add", "origin", url, cwd=root)
        write(root / layers.MANIFEST, {"schema": "tug.layer/1", "role": role, "id": role,
                                       "version": "1.0.0", **extra})
        self.manifest[role] = url
        write(self.config, self.manifest)
        self.trust["sources"][role] = {"url": url, "cache": str(root)}
        return root

    def approve(self, root):
        sha = commit(root)
        self.trust["sources"][root.name]["commit"] = sha
        write(apprepo.trust_file(self.app), self.trust)
        return sha

    def create(self):
        return self.lock("create", platform="ios", application=APP)

    def test_core_only_and_project_only_are_reproducible_without_git(self):
        for project in (False, True):
            results = []
            for name in ("one", "two"):
                repo = self.base / f"{name}-{project}"
                repo.mkdir()
                if project:
                    write(repo / apprepo.CONFIG, self.manifest)
                write(repo / ".tugboat/cache/local", name)
                write(repo / ".claude/settings.local.json", name)
                with patch("subprocess.run", side_effect=AssertionError("network or Git")):
                    configlock.run(repo, "create", say=lambda _: None)
                    configlock.run(repo, "frozen", say=lambda _: None)
                data = (repo / apprepo.LOCK).read_bytes()
                self.assertNotIn(str(repo).encode(), data)
                self.assertIn(b"skill:tug-analyse-code", data)
                self.assertIn(b"agent:reviewer", data)
                results.append(data)
            self.assertEqual(*results)

    def test_read_only_cli_and_atomic_refresh(self):
        git("init", "-q", cwd=self.app)
        write(self.config, self.manifest)
        with contextlib.chdir(self.app):
            self.assertNotEqual(run("lock", "frozen")[0], 0)
            self.assertFalse(self.path.exists())
            self.assertEqual(run("lock", "create")[0], 0)
            before = self.path.read_bytes()
            write(self.config, {**self.manifest, "project": dict(PROJECT, requirements={"audit": True})})
            self.assertNotEqual(run("lock", "frozen")[0], 0)
            self.assertIn("requirement:audit", run("lock", "preview")[1])
            self.assertEqual(self.path.read_bytes(), before)
            with patch("tugboat.configlock.os.replace", side_effect=KeyboardInterrupt):
                self.assertNotEqual(run("lock", "update")[0], 0)
            self.assertEqual(self.path.read_bytes(), before)
            self.assertEqual(set(self.path.parent.iterdir()), {self.path, self.config})
            self.assertEqual(run("lock", "update")[0], 0)
            self.assertEqual(run("lock", "frozen")[0], 0)
            apprepo.exclude_local_state(self.app)
            self.assertIn(apprepo.LOCK, git("ls-files", "--others", "--exclude-standard", cwd=self.app))
            remove.execute(remove.read_plan(self.app))
            self.assertTrue(self.path.exists())

    def test_drift_and_incompatible_versions(self):
        write(self.config, self.manifest)
        skill = self.app / apprepo.PROJECT / "skills/help/SKILL.md"
        write(skill, "---\nname: help\ndescription: Help.\n---\nFirst.")
        result = self.create()
        write(skill, skill.read_text() + " Modified.")
        with self.assertRaisesRegex(DataError, "drift"):
            self.lock()
        for key in ("core", "resolver", "schema"):
            write(self.path, {**result.document, key: "0.0.0"})
            with self.assertRaisesRegex(DataError, "Incompatible|Unsupported"):
                self.lock()

    def test_project_references_use_locked_guidance_but_current_restrictions(self):
        org = self.shared()
        rule = org / "rules/ios.md"
        fields = dict(RULE, id="IOS-987", mode="advisory", status="adopted")
        write(rule, frontmatter.render(fields, "Prefer Swift Testing."))
        agent = self.app / apprepo.PROJECT / "agents/reviewer.md"
        write(agent, frontmatter.render(dict(AGENT, rules=["IOS-987"]), "Review."))
        self.approve(org)
        first = self.create()
        before = self.path.read_bytes()

        rule.unlink()
        self.approve(org)
        self.assertEqual(self.lock().snapshot, first.snapshot)
        with self.assertRaisesRegex(DataError, "unresolved rules: IOS-987"):
            self.lock("preview")

        manifest = json.loads((org / layers.MANIFEST).read_text())
        manifest.update(requirements={"audit": True}, categories={"requirement:audit": "mandatory"})
        write(org / layers.MANIFEST, manifest)
        self.approve(org)
        with self.assertRaisesRegex(DataError, "current mandatory"):
            self.lock()
        self.assertEqual(self.path.read_bytes(), before)

    def test_current_tool_limit_applies_to_old_project_only_agent(self):
        org = self.shared()
        fields = dict(AGENT, name="domain-reviewer", rules=[], tools=["Read", "Grep"])
        write(self.app / apprepo.PROJECT / "agents/domain-reviewer.md", frontmatter.render(fields, "Review."))
        self.approve(org)
        self.create()
        write(org / "agents/domain-reviewer.md", frontmatter.render(dict(fields, tools=["Read"]), "Review."))
        self.approve(org)
        with self.assertRaisesRegex(DataError, "domain-reviewer.*revoked"):
            self.lock()

    def test_preview_and_expiry_identify_the_existing_pin(self):
        org = self.shared()
        old = self.approve(org)
        self.create()
        before = self.path.read_bytes()
        write(org / "README.md", "New guidance.")
        current = self.approve(org)
        with contextlib.chdir(self.app):
            code, out, _ = run("lock", "preview")
            self.assertEqual(code, 0)
            self.assertEqual(out.splitlines()[0],
                             f"organisation locked {old} / proposed {current} / current enforcement {current}")
            self.trust["expires"] = "2000-01-01T00:00:00Z"
            write(apprepo.trust_file(self.app), self.trust)
            for action in ("frozen", "preview", "update"):
                code, _, err = run("lock", action)
                self.assertNotEqual(code, 0)
                self.assertIn(f"organisation locked {old} / last known enforcement {current}", err)
                self.assertIn("expired", err)
        self.assertEqual(self.path.read_bytes(), before)

    def test_historical_guidance_and_worktrees(self):
        root = self.shared()
        skill = root / "skills/help/SKILL.md"
        write(skill, "---\nname: help\ndescription: Help.\n---\nFirst.")
        old = self.approve(root)
        first = self.create()
        commit(self.app)
        other = self.base / "other"
        git("worktree", "add", "-q", "-b", "old", str(other), cwd=self.app)
        write(skill, skill.read_text().replace("First", "Next"))
        current = self.approve(root)
        write(skill, "uncommitted changes cannot affect a pin")
        self.assertEqual(self.lock().snapshot, first.snapshot)
        self.assertIn(old, self.messages[-1])
        self.assertIn(current, self.messages[-1])
        self.lock("preview")
        self.assertIn("skill:help", self.messages[-1])
        self.lock("update")
        commit(self.app)

        def pinned(repo):
            return configlock.run(repo, "frozen", say=lambda _: None).document["sources"]["organisation"]["commit"]

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(pinned, (self.app, other))), [current, old])
        git("switch", "-q", "--detach", "HEAD~1", cwd=self.app)
        self.assertEqual(pinned(self.app), old)
        before = self.path.read_bytes()
        with contextlib.chdir(self.app):
            self.assertEqual(run("sync")[0], 0)
            for source in ("startup", "compact"):
                self.assertIn(old, hook.session_start(json.dumps({"cwd": str(self.app), "source": source})))
        self.assertEqual(self.path.read_bytes(), before)
        git("switch", "-q", "main", cwd=self.app)
        self.assertEqual(pinned(self.app), current)

    def test_selective_refresh_keeps_other_pins_and_rejects_missing_objects(self):
        org = self.shared()
        team = self.shared("team")
        old_org = self.approve(org)
        old = self.approve(team)
        self.create()
        write(org / "README.md", "changed")
        write(team / "README.md", "changed")
        new = self.approve(org)
        new_team = self.approve(team)
        before = self.path.read_bytes()
        report = self.lock("preview", only=("organisation",)).report
        self.assertIn(f"organisation locked {old_org} / proposed {new} / current enforcement {new}", report)
        self.assertIn(f"team locked {old} / proposed {old} / current enforcement {new_team}", report)
        self.assertEqual(self.path.read_bytes(), before)
        sources = self.lock("update", only=("organisation",)).document["sources"]
        self.assertEqual(sources["organisation"]["commit"], new)
        self.assertEqual(sources["team"]["commit"], old)
        for missing in (None, "0" * 40):
            lock = json.loads(self.path.read_text())
            lock["sources"]["team"]["commit"] = missing
            write(self.path, lock)
            with self.assertRaisesRegex(DataError, "commit ID|unverifiable"):
                self.lock()
        with self.assertRaises(DataError):
            self.lock("update", only=("organisation",))

    def test_revocations_and_branch_edits_fail_closed(self):
        org = self.shared()
        reviewer = org / "agents/reviewer.md"

        def tools(names):
            write(reviewer, frontmatter.render({"name": "reviewer", "description": "Review.",
                                                "rules": [], "tools": names}, "Review."))

        tools(["Read", "Grep"])
        old = self.approve(org)
        self.create()
        before = self.path.read_bytes()
        tools(["Read"])
        current = self.approve(org)
        with self.assertRaisesRegex(DataError, f"(?s){old}.*{current}.*revoked"):
            self.lock()
        self.assertEqual(self.path.read_bytes(), before)
        self.lock("preview")
        self.assertIn("Grep", self.messages[-1])
        self.lock("update")
        self.lock()
        write(self.config, {"schema": "tug.config/1"})
        with self.assertRaisesRegex(DataError, "omitted"):
            self.lock("update")
        self.path.unlink()
        self.assertTrue(apprepo.lock_required(self.app))
        with self.assertRaisesRegex(DataError, "Missing"):
            self.lock()

    def test_current_mandatory_and_cache_freshness(self):
        org = self.shared()
        self.approve(org)
        self.create()
        manifest = json.loads((org / layers.MANIFEST).read_text())
        manifest.update(requirements={"audit": True}, categories={"requirement:audit": "mandatory"})
        write(org / layers.MANIFEST, manifest)
        self.approve(org)
        with self.assertRaisesRegex(DataError, "current mandatory"):
            self.lock()
        self.lock("update")
        git("remote", "set-url", "origin", "https://github.com/another/org", cwd=org)
        with self.assertRaisesRegex(DataError, "identity"):
            self.lock()
        self.trust["expires"] = "2000-01-01T00:00:00Z"
        write(apprepo.trust_file(self.app), self.trust)
        with self.assertRaisesRegex(DataError, "expired"):
            self.lock()

    def test_shared_clean_checkouts_ignore_paths_and_trust_expiry_in_lock(self):
        org = self.shared()
        self.approve(org)
        self.create()
        clean = self.base / "clean"
        git("init", "-q", str(clean), cwd=self.base)
        write(clean / apprepo.CONFIG, self.manifest)
        cache = self.base / "copy"
        git("clone", "-q", "--no-local", str(org), str(cache), cwd=self.base)
        entry = self.trust["sources"]["organisation"]
        git("remote", "set-url", "origin", entry["url"], cwd=cache)
        entry["cache"] = str(cache)
        self.trust["expires"] = "2098-06-01T00:00:00Z"
        write(apprepo.trust_file(clean), self.trust)
        configlock.run(clean, "create", platform="ios", application=APP, say=self.messages.append)
        self.assertEqual(self.path.read_bytes(), (clean / apprepo.LOCK).read_bytes())
        self.assertNotIn(str(self.base), self.path.read_text())
        self.assertNotIn("2099-01-01", self.path.read_text())

    def test_missing_trust_and_permission_file_revocation_block_actions(self):
        from tugboat import checkrun
        from test_checkrun import profile

        org = self.shared()
        policy = org / "permissions/ai-tools.json"
        write(policy, {"allowed": ["review"]})
        self.approve(org)
        self.create()
        before = self.path.read_bytes()
        apprepo.trust_file(self.app).unlink()
        with self.assertRaisesRegex(DataError, "pin"):
            self.lock()
        write(policy, {"allowed": []})
        self.approve(org)
        with patch.object(checkrun, "_run") as execute:
            with self.assertRaisesRegex(DataError, "permission files differ"):
                checkrun.run(self.app, profile(test=["swift", "test"]), APP, only=("test",))
            execute.assert_not_called()
        self.assertIn("permission files differ", hook.session_start(json.dumps({"cwd": str(self.app)})))
        self.lock("preview")
        self.assertIn("permissions/ai-tools.json", self.messages[-1])
        self.assertEqual(self.path.read_bytes(), before)

    def test_unchanged_mandatory_constraint_survives_version_bump(self):
        org = self.shared(requirements={"audit": True}, categories={"requirement:audit": "mandatory"})
        self.approve(org)
        self.create()
        manifest = json.loads((org / layers.MANIFEST).read_text())
        write(org / layers.MANIFEST, dict(manifest, version="1.0.1"))
        self.approve(org)
        self.assertEqual(self.lock().document["sources"]["organisation"]["version"], "1.0.0")

    def test_tampered_lock_and_scope_cannot_replace_trust(self):
        org = self.shared(requirements={"audit": True}, categories={"requirement:audit": "mandatory"})
        self.approve(org)
        document = self.create().document
        document["resolved"]["requirement:audit"]["enabled"] = False
        write(self.path, document)
        with self.assertRaisesRegex(DataError, "drift"):
            self.lock()
        document["platform"] = "android"
        write(self.path, document)
        with self.assertRaisesRegex(DataError, "scope"):
            self.lock()
