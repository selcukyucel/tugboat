import contextlib
import json
from unittest.mock import patch

from test_configlock import commit, write
from test_formats import NOTE
from test_layerinit import InitFixture
from tugboat import apprepo, frontmatter, layerinit, layers, layersync, locksource, prompts
from tugboat.errors import TugError
from tugboat.gitrun import git

TEAM = "https://github.com/acme/product"
ORG = "https://github.com/acme/standards"


class CustomiseTests(InitFixture):
    def setUp(self):
        super().setUp()
        self.team = self.repo("product", "team")
        self.org = self.repo("standards", "organisation")

    def menu(self, *answers, success=True):
        with patch.object(prompts, "interactive", return_value=True), \
                patch("builtins.input", side_effect=["2", *answers]), \
                patch.object(locksource, "_fetch", side_effect=AssertionError("unexpected fetch")):
            return self.cmd("init", success)

    def update(self, repo, **changes):
        path = repo / layers.MANIFEST
        write(path, dict(json.loads(path.read_text()), **changes))
        commit(repo)

    def checkout(self, name, sources):
        app = self.repo(name)
        git("remote", "set-url", "origin", "https://github.com/acme/shop-ios", cwd=app)
        if sources:
            with patch.object(self, "trust", apprepo.trust_file(app)):
                self.approve(**sources)
        return app

    def installed(self, app):
        return {p.relative_to(app): p.read_bytes().replace(str(app).encode(), b"ROOT")
                for p in app.rglob("*") if p.is_file() and ".git" not in p.relative_to(app).parts}

    def test_eight_combinations_match_cli(self):
        for mask in range(8):
            with self.subTest(mask=mask):
                sources, details, flags = {}, [], []
                toggles = [str(n + 1) for n in range(3) if mask & (1 << n)]
                if mask & 1:
                    details.append("shop")
                    flags.extend(["--project", "shop"])
                if mask & 2:
                    sources["team"] = self.team
                    details.append(TEAM)
                    flags.extend(["--layered", "--team-repo", TEAM])
                if mask & 4:
                    sources["organisation"] = self.org
                    details.append(ORG)
                    flags.extend(["--organisation", ORG])
                if not sources:
                    flags.append("--solo")
                    if mask & 1:
                        details.append("general")
                app = self.checkout(f"guided-{mask}", sources)
                other = self.checkout(f"explicit-{mask}", sources)
                with contextlib.chdir(app):
                    out = self.menu("7", *toggles, "4", *details, "1")
                    self.assertIn("Core stays selected", out)
                    self.assertIn(f"Extra Git repositories: {len(sources)}", out.splitlines())
                    self.assertIn("Ready.", out)
                    self.assertEqual(apprepo.enrollment(app).exists(), bool(sources))
                    lock = json.loads((app / apprepo.LOCK).read_text())
                    self.assertEqual(set(lock["sources"]), set(sources))
                    self.assertEqual((app / apprepo.CONFIG).exists(), bool(mask))
                    self.assertEqual(out.count("Selected setup"), len(toggles) + 1)
                with contextlib.chdir(other):
                    self.cmd(" ".join(["init", *flags, "--yes"]))
                    self.assertIn(self.cmd("init --check").strip(), out)
                self.assertEqual(self.installed(app), self.installed(other))

    def test_recommendation_back_reuses_answers_and_replaces_preview(self):
        self.approve(team=self.team)
        out = self.menu("repositories", "custom", "project", "preview", "shop", ":back",
                        "preview", "", TEAM, "back", "project", "preview", "", "apply")
        self.assertIn("Selected setup — Core and Team.", out)
        self.assertIn("Selected setup — Core, Team and Project.", out)
        self.assertEqual(out.count("Apply this preview?"), 2)
        self.assertNotIn("project", json.loads(self.config.read_text()))
        self.assertEqual(len(set(line for line in out.splitlines() if line.startswith("Proposed lock"))), 2)

    def test_back_to_environment_keeps_choices_and_valid_details(self):
        out = self.menu("7", "1", "4", "shop", "ios", "back", "back", "7", "4", "", "", "apply")
        self.assertEqual(out.count("Apply this preview?"), 2)
        self.assertEqual(json.loads(self.config.read_text())["project"]["id"], "shop")
        self.assertEqual(json.loads(self.lock.read_text())["platform"], "ios")

    def test_provisioned_checkout_refuses_local_fallback(self):
        self.approve(team=self.team)
        original = self.trust.read_bytes()
        out = self.menu("independent", "custom", "preview", "cancel")
        self.assertIn("Local setup cannot remove approval", out)
        self.assertNotIn("Apply this preview?", out)
        self.assertEqual(self.trust.read_bytes(), original)
        self.assertFalse(self.installed(self.app))

    def test_parent_needs_independent_approval_then_confirmation(self):
        self.update(self.team, organisation=ORG)
        self.approve(team=self.team)
        out = self.menu("7", "team", "preview", TEAM, success=False)
        self.assertIn("Team requires its parent Organisation", out)
        self.assertIn("No trusted cache", out)
        self.assertIn("No trusted cache", self.cmd(f"init --layered --team-repo {TEAM} --yes", False))
        self.assertIn(ORG, out)
        self.assertNotIn("Apply this preview?", out)
        self.approve(team=self.team, organisation=self.org)
        original = self.trust.read_bytes()
        explicit = self.menu("7", "team", "organisation", "preview", TEAM, ORG, "cancel")
        self.assertIn("Team requires its parent Organisation github.com/acme/standards", explicit)
        out = self.menu("7", "team", "preview", TEAM, "cancel")
        self.assertIn("Team requires its parent Organisation github.com/acme/standards", out)
        self.assertIn("Extra Git repositories: 2", out)
        self.assertEqual(original, self.trust.read_bytes())
        self.assertFalse(apprepo.enrollment(self.app).exists())
        self.assertFalse(self.installed(self.app))
        self.menu("7", "team", "preview", TEAM, "apply")
        self.assertEqual(set(json.loads(self.lock.read_text())["sources"]), {"team", "organisation"})
        self.assertNotIn("organisation", json.loads(self.config.read_text()))
        other = self.checkout("parent-explicit", dict(team=self.team, organisation=self.org))
        with contextlib.chdir(other):
            self.cmd(f"init --layered --team-repo {TEAM} --yes")
        self.assertEqual(self.installed(self.app), self.installed(other))

    def test_mandatory_conflict_blocks_both_routes(self):
        category = {"requirement:audit": "mandatory"}
        self.update(self.org, requirements={"audit": True}, categories=category)
        self.update(self.team, requirements={"audit": False}, categories=category)
        self.approve(team=self.team, organisation=self.org)
        for out in [self.menu("7", "2", "3", "4", TEAM, ORG, success=False),
                    self.cmd(f"init --layered --team-repo {TEAM} --organisation {ORG} --yes", False)]:
            self.assertIn("contradictory requirements", out)
            self.assertIn("mandatory", out)
            self.assertIn("Remove", out)
            self.assertNotIn("Apply this preview?", out)
        self.assertFalse(self.installed(self.app))

    def test_defaults_and_additive_guidance(self):
        self.update(self.org, commands={"test": ["make", "old"]})
        write(self.team / "knowledge/login.md", frontmatter.render(NOTE, "Login."))
        self.update(self.team, commands={"test": ["make", "new"]})
        sources = dict(team=self.team, organisation=self.org)
        self.approve(**sources)
        out = self.menu("7", "2", "3", "4", TEAM, ORG, "1")
        self.assertIn("Effective test command ['make', 'new']", out)
        self.assertIn("replaces standards/", out)
        self.assertIn("Effective additive knowledge:", out)
        other = self.checkout("explicit", sources)
        with contextlib.chdir(other):
            self.cmd(f"init --layered --team-repo {TEAM} --organisation {ORG} --yes")
        self.assertEqual(self.installed(self.app), self.installed(other))

    def test_incompatible_parent(self):
        self.update(self.team, organisation=ORG)
        self.approve(team=self.team, organisation=self.org)
        out = self.menu("7", "2", "3", "4", TEAM, "https://github.com/acme/wrong", success=False)
        self.assertIn("inconsistent organisation references", out)
        explicit = self.cmd(f"init --layered --team-repo {TEAM} --organisation https://github.com/acme/wrong --yes", False)
        self.assertIn("inconsistent organisation references", explicit)
        self.assertIn(ORG, out)
        self.assertFalse(self.installed(self.app))

    def test_untrusted_revision_and_unavailable_network(self):
        self.approve(team=self.team)
        trust = json.loads(self.trust.read_text())
        entry = trust["sources"]["team"]
        original = entry["commit"]
        entry["commit"] = "a" * 40
        write(self.trust, trust)
        out = self.menu("7", "2", "4", TEAM, success=False)
        self.assertIn("Restore the trusted cache", out)
        self.assertIn("Restore the trusted cache", self.cmd(f"init --layered --team-repo {TEAM} --yes", False))
        entry.pop("cache")
        entry.update(account="developer", commit=original)
        write(self.trust, trust)
        with patch.object(locksource, "run_process", side_effect=TugError("offline")) as network:
            self.menu("7", "2", "cancel")
            network.assert_not_called()
            out = self.menu("7", "2", "4", TEAM, success=False)
            network.assert_called_once()
            explicit = self.cmd(f"init --layered --team-repo {TEAM} --yes", False)
        self.assertIn("Check gh auth status", explicit)
        self.assertIn("refresh the cache", out)
        self.assertIn("Check gh auth status", out)
        self.assertFalse(apprepo.enrollment(self.app).exists())
        self.assertFalse(self.installed(self.app))

    def test_unapproved_address_never_contacts_remote(self):
        self.approve(team=self.team)
        wrong = "https://github.com/acme/other"
        with patch.object(locksource, "prepare", side_effect=AssertionError("unapproved cache access")):
            for out in (self.menu("7", "2", "4", wrong, success=False),
                        self.cmd(f"init --layered --team-repo {wrong} --yes", False)):
                self.assertIn("No trusted cache", out)
                self.assertIn("tugboat-trust.json", out)
                self.assertNotIn("Apply this preview?", out)
        self.assertFalse(self.installed(self.app))

    def change_at_confirmation(self, change):
        original = prompts.one

        def edit(question, choices, **kwargs):
            if question == "Apply this preview?":
                change()
            return original(question, choices, **kwargs)

        with patch.object(prompts, "one", side_effect=edit):
            return self.menu("7", "1", "4", "shop", "general", "apply", success=False)

    def test_remote_change_requires_fresh_preview(self):
        def change():
            git("remote", "set-url", "origin", "https://github.com/acme/other", cwd=self.app)

        self.assertIn("changed during preview", self.change_at_confirmation(change))
        self.assertFalse(self.lock.exists())
        self.assertFalse(layerinit._pending(self.app).exists())
        out = self.menu("7", "1", "4", "shop", "general", "apply")
        self.assertIn("acme/other", out)
        self.assertEqual(json.loads(self.lock.read_text())["repo"], "acme/other")

    def test_project_change_returns_to_guided_setup(self):
        skill = self.app / apprepo.PROJECT / "skills/extra/SKILL.md"
        write(skill, "---\nname: extra\ndescription: Extra\n---\nFirst.")
        out = self.change_at_confirmation(lambda: write(skill, skill.read_text().replace("First", "Second")))
        self.assertIn("Run tug init again", out)
        self.assertFalse(self.config.exists())
        self.assertFalse(self.lock.exists())
        self.assertFalse(layerinit._pending(self.app).exists())
        self.assertIn("Second", skill.read_text())
        self.assertIn("Apply this preview?", self.menu("7", "1", "4", "shop", "general", "apply"))
        self.assertIn("Second", (self.app / ".claude/skills/extra/SKILL.md").read_text())

    def test_project_edit_during_write_leaves_no_stale_proposal_after_rollback(self):
        skill = self.app / apprepo.PROJECT / "skills/extra/SKILL.md"
        write(skill, "---\nname: extra\ndescription: Extra\n---\nFirst.")
        replace = layersync._replace

        def edit(path, data, mode):
            if path == self.app / layersync.MANIFEST:
                write(skill, skill.read_text().replace("First", "Second"))
            replace(path, data, mode)

        with patch.object(layersync, "_replace", side_effect=edit):
            out = self.menu("7", "1", "4", "shop", "general", "apply", success=False)
        self.assertIn("Run tug init again", out)
        self.assertFalse(layerinit._pending(self.app).exists())
        self.assertFalse(layersync._journal(self.app).exists())
        self.assertFalse(self.lock.exists())
        self.assertIn("Second", skill.read_text())
        self.assertIn("Apply this preview?", self.menu("7", "1", "4", "shop", "general", "cancel"))

    def test_changed_settings_on_resume_require_fresh_confirmation(self):
        self.approve(team=self.team)
        replace = layersync._replace

        def fail(path, data, mode):
            if path == self.app / layersync.MANIFEST:
                raise OSError("disk full")
            replace(path, data, mode)

        with patch.object(layersync, "_replace", side_effect=fail):
            out = self.menu("7", "2", "4", TEAM, "apply", success=False)
        self.assertIn(f"Create {layersync.SETTINGS}", out)
        settings = self.app / layersync.SETTINGS
        write(settings, {"custom": "keep this"})
        pending = layerinit._pending(self.app)
        before = settings.read_bytes(), pending.read_bytes()
        with patch.object(prompts, "interactive", return_value=False):
            self.assertIn("tug init --resume", self.cmd("init --resume", False))
        with patch.object(prompts, "interactive", return_value=True), patch("builtins.input", return_value="n"):
            out = self.cmd("init --resume")
        self.assertIn(f"Update {layersync.SETTINGS}", out)
        self.assertEqual(before, (settings.read_bytes(), pending.read_bytes()))
        self.assertFalse(apprepo.enrollment(self.app).exists())
        self.assertFalse(self.lock.exists())
        with patch.object(prompts, "interactive", return_value=True), patch("builtins.input", return_value="y"):
            self.cmd("init --resume")
        self.assertFalse(pending.exists())
        self.assertTrue(apprepo.enrollment(self.app).exists())
        self.assertEqual(json.loads(settings.read_text())["custom"], "keep this")
        self.assertIn("Ready.", self.cmd("init --check"))

    def test_changed_approval_blocks_apply(self):
        self.approve(team=self.team)
        original = prompts.one

        def change(question, choices, **kwargs):
            if question == "Apply this preview?":
                self.approve()
            return original(question, choices, **kwargs)

        with patch.object(prompts, "one", side_effect=change):
            out = self.menu("7", "2", "4", TEAM, "1", success=False)
        self.assertIn("Configuration changed during preview", out)
        self.assertFalse(self.installed(self.app))
        self.assertFalse(apprepo.enrollment(self.app).exists())

    def test_help_and_cancellation(self):
        out = self.menu("7", "help", "team", "preview", "bad", ":cancel")
        for text in ("Missing local approval", "tugboat-layer.json", "existing Team installation",
                     "does not create or push", "Setup cancelled", "That will not do"):
            self.assertIn(text, out)
        self.assertFalse(self.installed(self.app))
