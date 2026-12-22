import contextlib
import json
import re
import subprocess
from unittest.mock import patch

from test_configlock import commit, write
from test_layerinit import InitFixture
from tugboat import apprepo, layerinit, layers, layersync, locksource, prompts, recommendation
from tugboat.gitrun import git
from tugboat.layers import Role


class RecommendationTests(InitFixture):
    def menu(self, *answers):
        def snapshot():
            return {path: (path.stat().st_mtime_ns, path.read_bytes() if path.is_file() else None)
                    for path in self.base.rglob("*")}

        run = subprocess.run

        def local(argv, **kwargs):
            self.assertEqual(argv[0], "git")
            self.assertEqual(kwargs["env"]["GIT_ALLOW_PROTOCOL"], "")
            self.assertEqual(kwargs["env"]["GIT_OPTIONAL_LOCKS"], "0")
            self.assertFalse({"fetch", "clone", "ls-remote", "pull", "push"} & set(argv))
            return run(argv, **kwargs)

        before = snapshot()
        with patch.object(prompts, "interactive", return_value=True), \
                patch("builtins.input", side_effect=["developer", *answers]), \
                patch("subprocess.run", side_effect=local), \
                patch.object(locksource, "prepare", side_effect=AssertionError("cache access")), \
                patch.object(layerinit, "run", side_effect=AssertionError("installer started")):
            out = self.cmd("init")
        self.assertEqual(before, snapshot())
        return out

    def test_initial_suggestions_offline(self):
        git("remote", "remove", "origin", cwd=self.app)
        cases = [
            ("independent", "Core", 0, "Tugboat maintainers", "--solo --preview"),
            ("application", "Core and Project", 0, "Application maintainers", "--project NAME"),
            ("repositories", "Core and Team", "1 or 2", "product team", "--team-repo URL"),
            ("standards", "Core and Organisation", 1, "engineering organisation", "--organisation URL"),
        ]
        for choice, title, count, owner, flag in cases:
            with self.subTest(choice=choice):
                out = self.menu(choice, "continue")
                self.assertIn(f"Recommended setup — {title}.", out)
                self.assertIn(f"Extra Git repositories: {count}", out.splitlines())
                self.assertIn(owner, out)
                self.assertIn(flag, out)
                self.assertIn(apprepo.LOCK, out)
                self.assertEqual(apprepo.CONFIG in out, choice != "independent")
                self.assertEqual(apprepo.PROJECT in out, choice == "application")
                self.assertIn("task records stay on this machine", out)
                self.assertIn("local hook trust", out)
                self.assertIn("trusted signer", out)
                self.assertIn("existing Team services", out)
                self.assertIn("signed review runs", out)
                self.assertIn("automatic task checkpoints", out)
                if count:
                    self.assertIn("Missing local approval", out)
                    self.assertIn("tugboat-trust.json", out)
                    section = "#use-organisation-without-team" if choice == "standards" else "#attach-or-change-a-shared-source"
                    self.assertIn(recommendation.GUIDE + section, out)
                    self.assertIn("tugboat-layer.json", out)
                    self.assertLess(out.index("contacts GitHub"), out.index("Continue to preview"))
                    self.assertIn("local cache", out)
                else:
                    self.assertIn("preview this setup offline", out)
                    self.assertNotIn("Missing local approval", out)
                if choice == "standards":
                    self.assertNotIn("--team-repo", out)
                    self.assertIn("Team is optional", out)

    def test_change_count_and_explicit_local_fallback_keep_project(self):
        out = self.menu("standards", "change", "team", "change", "project", "change", "organisation",
                        "local", "continue")
        self.assertEqual(re.findall(r"Extra Git repositories: (.+)", out), ["1", "2", "2", "1 or 2", "0"])
        self.assertIn("tug init --solo --project NAME --preview", out)
        self.assertNotIn("--team-repo", out)
        self.assertNotIn("--organisation", out)

    def test_learn_back_and_cancel(self):
        out = self.menu("independent", "learn", "back", "standards", "change", "back", "cancel")
        self.assertIn("#choose-a-mode", out)
        self.assertEqual(out.count("How will you use Tugboat?"), 2)
        self.assertIn("Setup cancelled", out)
        self.assertNotIn("Preview with", out)

    def test_configuration_appearing_during_review_blocks_local_fallback(self):
        original = prompts.one

        def enroll(question, choices, **kwargs):
            if "local" in dict(choices):
                write(apprepo.enrollment(self.app), {"platform": "ios", "repo": "acme/shop-ios"})
            return original(question, choices, **kwargs)

        with patch.object(prompts, "interactive", return_value=True), \
                patch.object(prompts, "one", side_effect=enroll), \
                patch("builtins.input", side_effect=["developer", "repositories", "local"]):
            out = self.cmd("init", False)
        self.assertIn("checkout changed", out)
        self.assertNotIn("--solo", out)
        self.assertTrue(apprepo.enrollment(self.app).is_file())
        self.assertFalse(self.lock.exists())

    def test_team_parent_is_counted_after_resolution(self):
        team = self.repo("product", "team")
        org = self.repo("standards", "organisation")
        manifest = team / layers.MANIFEST
        write(manifest, dict(json.loads(manifest.read_text()), organisation="https://github.com/acme/standards"))
        commit(team)

        out = self.menu("repositories", "continue")
        self.assertIn("Extra Git repositories: 1 or 2", out.splitlines())
        self.assertIn("parent Organisation", out)
        command = re.search(r"Preview with `tug (.+?)`", out)[1].replace("URL", "https://github.com/acme/product")
        self.assertNotIn("--organisation", command)
        with patch.object(locksource, "_fetch", side_effect=AssertionError):
            self.approve(team=team)
            missing = self.cmd(command, False)
            self.assertIn("acme/standards", missing)
            self.assertIn("tugboat-trust.json", missing)
            self.assertFalse(self.lock.exists())
            self.approve(team=team, organisation=org)
            preview = self.cmd(command)
            self.assertFalse(self.lock.exists())
            self.cmd(command.replace("--preview", "--yes"))
            sources = json.loads(self.lock.read_text())["sources"]
            self.assertEqual(set(sources), {"team", "organisation"})
            self.assertIn(f"Extra Git repositories: {len(sources)}", preview.splitlines())
            self.cmd("init --check")

    def test_all_source_combinations_match_the_installer(self):
        team = self.repo("product", "team")
        org = self.repo("standards", "organisation")
        urls = {Role.TEAM: "https://github.com/acme/product", Role.ORGANISATION: "https://github.com/acme/standards"}
        for index in range(8):
            selected = {Role.CORE}
            if index & 1:
                selected.add(Role.PROJECT)
            if index & 2:
                selected.add(Role.TEAM)
            if index & 4:
                selected.add(Role.ORGANISATION)
            with self.subTest(selected=selected):
                app = self.repo(f"checkout-{index}")
                git("remote", "set-url", "origin", "https://github.com/acme/shop-ios", cwd=app)
                shared = {role: source for role, source in (("team", team), ("organisation", org)) if role in selected}
                command = recommendation.preview_command(frozenset(selected)).replace("NAME", "shop")
                for role, url in urls.items():
                    if role in selected:
                        placeholder = ("TEAM_URL" if role == Role.TEAM else "ORG_URL") if len(shared) == 2 else "URL"
                        command = command.replace(placeholder, url)
                with contextlib.chdir(app), patch.object(locksource, "_fetch", side_effect=AssertionError):
                    if shared:
                        self.cmd(command.removeprefix("tug "), False)
                        self.assertFalse((app / apprepo.LOCK).exists())
                        with patch.object(self, "trust", apprepo.trust_file(app)):
                            self.approve(**shared)
                    preview = self.cmd(command.removeprefix("tug "))
                    self.assertIn(f"Extra Git repositories: {len(shared)}", preview.splitlines())
                    self.assertIn("Preview only", preview)
                    self.assertIn(layersync.REVIEW_LIMIT, preview)
                    self.assertFalse((app / apprepo.LOCK).exists())
                    self.cmd(command.removeprefix("tug ").replace("--preview", "--yes"))
                    self.assertIn("Ready.", self.cmd("init --check"))
                    lock = json.loads((app / apprepo.LOCK).read_text())
                    self.assertEqual(set(lock["sources"]), set(shared))
                    self.assertEqual((app / apprepo.CONFIG).exists(), len(selected) > 1)
                    if Role.PROJECT in selected:
                        self.assertEqual(json.loads((app / apprepo.CONFIG).read_text())["project"]["id"], "shop")
