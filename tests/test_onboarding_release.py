"""Run the onboarding release walkthrough with the visible choices and local Git fixtures."""

import contextlib
import json
import os
import re
import sys
from unittest.mock import patch

from test_configlock import commit, write
from test_layerinit import InitFixture
from test_readme_start import README, ROOT
from tugboat import apprepo, hostfiles, layerinit, layers, layersync, localtasks, locksource, onboarding, prompts, team_repo
from tugboat.gitrun import git

GUIDE = ROOT / "src/tugboat/starter" / team_repo.GUIDE
SETUP = ROOT / "docs/layered-setup.md"
ANSWERS = dict(onboarding.ENVIRONMENTS)


class ReleaseWalkthrough(InitFixture):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, HOME=str(self.base), GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file"))
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("network access")))
        self.enterContext(patch.object(locksource, "_fetch", side_effect=AssertionError("unexpected fetch")))
        self.enterContext(patch.object(prompts, "interactive", return_value=True))

    def visit(self, *steps, command="init", success=True):
        # Translate visible labels to numbers at each prompt. Never rely on internal choice keys.
        answers = iter(steps)
        previous = 0
        previews = []

        def answer(question):
            nonlocal previous
            printed = sys.stdout.getvalue()
            menu = printed[previous:]
            previous = len(printed)
            step = next(answers)
            if "Install these changes in this checkout?" in question or "Apply this preview?" in menu:
                previews.append(printed)
            if question.startswith("Type a number"):
                choices = {label: number for number, label in re.findall(r"^  (\d+)\. (.+)$", menu, re.M)}
                self.assertIn(step, choices, question)
                return choices[step]
            return step

        with patch("builtins.input", side_effect=answer):
            out = self.cmd(command, success)
        self.assertEqual(list(answers), [])
        for preview in previews:
            for text in ("trusted signer", "Team services", "local hook trust", "local task history",
                         "Proposed lock", "Git —", "Local —"):
                self.assertIn(text, preview)
        if "Installed. Running tug init --check." in out:
            self.assertEqual(len(previews), 1)
        return out

    def test_offline_start_and_grow_without_a_remote(self):
        git("remote", "remove", "origin", cwd=self.app)
        choices = ("Develop a change", ANSWERS["independent"], "Start locally")
        self.visit(*choices, "n")
        self.assertFalse(self.lock.exists())
        out = self.visit(*choices, "y", "Skip tool setup", "n")
        self.assertIn("Recommended setup — Core.", out)
        self.assertIn("Ready. Configuration", out)
        self.assertIn("tug setup layers", out)
        self.assertFalse(self.config.exists())
        self.assertFalse(localtasks._file(self.app).exists())
        self.assertIn("tug setup layers", self.visit())
        out = self.visit("Add Project guidance for this application", "shop", "y", command="setup layers")
        self.assertIn("Ready. Configuration", out)
        self.assertIn("Project shop", self.visit())
        self.assertEqual(json.loads(self.lock.read_text())["sources"], {})
        self.assertFalse(git("remote", cwd=self.app))

    def connect(self, scenario, *addresses):
        out = self.visit("Develop a change", ANSWERS[scenario], "Customise sources and preview approved setup",
                         "Review details and preview changes", *addresses,
                         "Install and enrol this checkout with the listed sources")
        self.assertIn("Ready. Configuration", out)
        self.assertNotIn("Which roles", out)
        return out

    def test_shared_team_parent_and_fresh_clone(self):
        team = self.repo("product", "team")
        org = self.repo("standards", "organisation")
        manifest = team / layers.MANIFEST
        write(manifest, dict(json.loads(manifest.read_text()), organisation="https://github.com/acme/standards",
                             commands={"test": ["make", "test-payments"]}))
        revision = commit(team)
        self.approve(team=team, organisation=org)
        out = self.connect("repositories", "https://github.com/acme/product")
        self.assertIn("Team requires its parent Organisation", out)
        self.assertIn("test-payments", out)
        commit(self.app)
        clone = self.base / "clone"
        git("clone", "--quiet", "--local", str(self.app), str(clone), cwd=self.base)
        with contextlib.chdir(clone):
            inputs = {p: (clone / p).read_bytes() for p in (apprepo.CONFIG, apprepo.LOCK)}
            missing = self.visit(success=False)
            for text in ("github.com/acme/standards", revision, "Missing local approval", "tugboat-trust.json"):
                self.assertIn(text, missing)
            self.assertFalse((clone / layersync.MANIFEST).exists())
            trust = json.loads(self.trust.read_text())
            for role in ("team", "organisation"):
                with self.subTest(missing=role):
                    partial = json.loads(self.trust.read_text())
                    del partial["sources"][role]
                    remaining = next(iter(partial["sources"].values()))
                    del remaining["cache"]
                    remaining["account"] = "alice"
                    write(apprepo.trust_file(clone), partial)
                    out = self.visit(success=False)
                    self.assertIn(f"Missing local approval for {role}", out)
                    self.assertIn("administrator", out)
                    self.assertIn("Then run tug init again", out)
                    self.assertNotIn("tug init --check", out)
                    self.assertNotIn("tug sync", out)
                    self.assertFalse((clone / layersync.MANIFEST).exists())
            write(apprepo.trust_file(clone), trust)
            detected = self.visit()
            self.assertIn("tug init --resume", detected)
            self.assertIn("local tool files and hooks", detected)
            self.visit(command="init --resume")
            self.assertIn("tug init --check", self.visit())
            self.assertIn("Ready. Configuration", self.visit(command="init --check"))
            self.assertEqual(inputs, {p: (clone / p).read_bytes() for p in inputs})
        # A second application uses the same approved Team commit with its own scope.
        other = self.repo("shop-android")
        write(apprepo.trust_file(other), dict(json.loads(self.trust.read_text()), repo="acme/shop-android", platform="android"))
        with contextlib.chdir(other):
            self.connect("repositories", "https://github.com/acme/product")
            self.assertEqual(json.loads((other / apprepo.LOCK).read_text())["sources"]["team"]["commit"], revision)
        for repo in (self.app, clone, other):
            self.assertIn("test-payments", (repo / hostfiles.RULES_FILE).read_text())

    def test_fresh_clone_cache_recovery(self):
        team = self.repo("product", "team")
        self.approve(team=team)
        self.connect("repositories", "https://github.com/acme/product")
        commit(self.app)
        clone = self.base / "clone"
        git("clone", "--quiet", "--local", str(self.app), str(clone), cwd=self.base)
        trust = json.loads(self.trust.read_text())
        entry = trust["sources"]["team"]
        path = apprepo.trust_file(clone)

        def fetch(source, target):
            git("clone", "--bare", "-q", str(team), str(target), cwd=target.parent)
            git("remote", "set-url", "origin", entry["url"], cwd=target)
            git("update-ref", "refs/tugboat/approved", source.current, cwd=target)

        with contextlib.chdir(clone):
            inputs = {p: (clone / p).read_bytes() for p in (apprepo.CONFIG, apprepo.LOCK)}
            entry["cache"] = str(self.base / "missing")
            write(path, trust)
            local = self.visit(success=False)
            self.assertIn("restore the trusted cache", local)
            self.assertNotIn("tug sync", local)
            del entry["cache"]
            entry["account"] = "alice"
            write(path, trust)
            for command in ("init", "init --check"):
                out = self.visit(command=command, success=False)
                self.assertIn("missing verified cache", out)
                self.assertNotIn("tug sync online", out)
                self.assertNotIn("tug init --resume", out)
                for effect in ("GitHub access", "local cache", "local tool files and hooks",
                               "local Git exclusions", "local hook trust"):
                    self.assertLess(out.index(effect), out.index("run tug sync."))
                self.assertFalse((clone / layersync.MANIFEST).exists())
            with patch.object(locksource, "run_process", return_value="wrong-account"):
                self.assertIn("cannot verify access", self.visit(command="sync", success=False))
            denied = self.visit(success=False)
            self.assertIn("access unavailable", denied)
            self.assertIn("run tug sync.", denied)
            self.assertNotIn("tug sync online", denied)
            self.assertFalse((clone / layersync.MANIFEST).exists())
            with patch.object(locksource, "run_process", side_effect=["alice", "acme/product", entry["commit"]]), \
                    patch.object(locksource, "_fetch", side_effect=fetch):
                self.assertIn("Installed", self.visit(command="sync"))
            self.assertIn("Ready. Configuration", self.visit(command="init --check"))
            self.assertEqual(inputs, {p: (clone / p).read_bytes() for p in inputs})

    def test_organisation_without_team(self):
        self.approve(organisation=self.repo("standards", "organisation"))
        out = self.connect("standards", "https://github.com/acme/standards")
        self.assertIn("Team is optional", out)
        self.assertEqual(set(json.loads(self.lock.read_text())["sources"]), {"organisation"})

    def test_interruption_reuses_confirmed_project(self):
        original = layersync._replace

        def stop(path, data, mode):
            if path == self.app / layersync.MANIFEST:
                raise OSError("interruption")
            original(path, data, mode)

        with patch.object(layersync, "_replace", side_effect=stop):
            self.visit("Develop a change", ANSWERS["application"], "Keep project guidance in this repository",
                       "shop", "General", "y", success=False)
        self.assertTrue(layerinit._pending(self.app).exists())
        out = self.visit()
        self.assertIn("tug init --resume", out)
        self.assertIn("tug setup layers", out)
        self.visit(command="init --resume")
        self.assertIn("Ready. Configuration", self.visit(command="init --check"))
        self.assertEqual(json.loads(self.config.read_text())["project"]["id"], "shop")
        self.assertFalse(layerinit._pending(self.app).exists())

    def test_readme_guide_and_fictional_demo_match_the_menu(self):
        readme = README.read_text(encoding="utf-8").split("## Status")[0]
        guide = GUIDE.read_text(encoding="utf-8")
        setup = SETUP.read_text(encoding="utf-8")
        self.assertLess(readme.index("`tug init`"), readme.index("tug init --solo"))
        for page in (readme, setup, guide):
            for key in ("independent", "application", "repositories", "standards"):
                self.assertIn("| " + ANSWERS[key] + " |", page)
            for phrase in ("How will you use Tugboat?", "grant no permissions", "trusted signer", "Team services"):
                self.assertIn(phrase, page)
        demo = guide.split("## Explore")[1]
        for key in ("independent", "repositories", "standards"):
            self.assertIn(ANSWERS[key], demo)
        out = self.visit("Develop a change", ANSWERS["explore"])
        self.assertIn("fictional CHECKOUT-42", out)
        self.assertIn("onboarding/README.md#explore", out)
        self.assertNotIn("Which roles", out)
        self.assertFalse(apprepo.local_folder(self.app).exists())
