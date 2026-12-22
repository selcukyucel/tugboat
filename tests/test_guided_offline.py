import contextlib
import json
import os
import re
import subprocess
from unittest.mock import patch

from test_configlock import write
from test_layerinit import InitFixture
from tugboat import apprepo, layerinit, layersync, localtasks, prompts, remove
from tugboat.errors import TugError
from tugboat.gitrun import git


class GuidedOfflineTests(InitFixture):
    def setUp(self):
        super().setUp()
        git("remote", "remove", "origin", cwd=self.app)
        self.enterContext(patch.dict(os.environ, {
            "HOME": str(self.base), "PATH": os.environ["PATH"], "TUG_HOME": str(self.base / "home"),
            "TUG_COMMAND": "/opt/tools/tug", "GIT_CONFIG_NOSYSTEM": "1", "GIT_ALLOW_PROTOCOL": "",
        }, clear=True))

    def menu(self, *answers, success=True):
        run = subprocess.run

        def offline(argv, **kwargs):
            self.assertEqual(argv[0], "git")
            self.assertEqual(kwargs["env"]["GIT_ALLOW_PROTOCOL"], "")
            self.assertFalse({"clone", "push", "fetch", "pull", "ls-remote"} & set(argv))
            return run(argv, **kwargs)

        with patch.object(prompts, "interactive", return_value=True), \
                patch("subprocess.run", side_effect=offline), patch("socket.socket.connect", side_effect=AssertionError), \
                patch("builtins.input", side_effect=answers):
            return self.cmd("init", success)

    def compare(self, project):
        answers = ["2", "2", "", "shop", ""] if project else ["2", "1", ""]
        def snapshot():
            return {p.relative_to(self.app).as_posix(): p.read_bytes() for p in self.app.rglob("*") if p.is_file()}

        before = snapshot()
        out = self.menu(*answers, "y", "", "")
        after = snapshot()
        changed = {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)}
        self.assertEqual(changed, set(re.findall(r"^(?:Git|Local) — (?:Create|Update|Remove) (.+)$", out, re.M)))
        self.assertIn("Start locally", out)
        self.assertIn("Keep project guidance in this repository", out)
        self.assertIn(self.cmd("init --check").strip(), out)
        self.assertIn("hook trust", out)
        self.assertFalse(localtasks._file(self.app).exists())
        expected = {apprepo.LOCK, apprepo.CONFIG} if project else {apprepo.LOCK}
        self.assertEqual(set(git("ls-files", "--others", "--exclude-standard", cwd=self.app).splitlines()), expected)
        other = self.repo("other")
        git("remote", "remove", "origin", cwd=other)
        with contextlib.chdir(other):
            self.cmd("init --solo --project shop --yes" if project else "init --solo --yes")

        def files(root):
            return {p.relative_to(root).as_posix(): p.read_bytes().replace(str(root).encode(), b"ROOT")
                    for p in root.rglob("*") if p.is_file() and ".git" not in p.relative_to(root).parts}

        actual = files(self.app)
        self.assertEqual(actual, files(other))
        for name in actual:
            location = "Git" if name in expected else "Local"
            self.assertIn(f"{location} — Create {name}", out.splitlines())
        self.assertIn("Local — Update .git/info/exclude", out)
        self.assertIn("Local inputs match the lock", self.menu())
        self.assertEqual(files(self.app), actual)

    def test_core(self):
        self.compare(False)

    def test_project(self):
        self.compare(True)

    def test_project_retry_and_example(self):
        out = self.menu("developer", "independent", "project", "Bad Name", "core", "shop", "android", "y", "codex", "y")
        self.assertEqual(out.count("That will not do"), 2)
        self.assertEqual(json.loads(self.lock.read_text())["platform"], "android")
        self.assertIn("/hooks", out)
        self.assertIn("records stay on this machine", out)
        self.assertIn("LOCAL-1 start", out)
        self.assertIn("report.html", out)
        self.assertEqual(len(localtasks._events(self.app)), 1)
        self.assertIn("LOCAL-1 start", self.cmd("task report LOCAL-1"))

    def test_example_uses_unused_key_after_reinstall(self):
        self.cmd("init --solo --yes")
        self.cmd("task start LOCAL-1")
        self.cmd("task start LOCAL-2")
        history = localtasks._events(self.app)
        remove.execute(remove.read_plan(self.app))
        self.lock.unlink()
        out = self.menu("2", "1", "", "y", "", "y")
        self.assertIn("LOCAL-3 start", out)
        self.assertIn("tug task report LOCAL-3", out)
        self.assertIn("report.html", out)
        self.assertEqual(localtasks._events(self.app)[:-1], history)
        self.assertEqual(len(localtasks._events(self.app)), 3)

    def test_ignored_inputs_warn_before_confirmation(self):
        ignore = self.app / ".gitignore"
        write(ignore, ".tugboat/\n")
        out = self.menu("2", "2", "", "shop", "", "n")
        for path in (apprepo.CONFIG, apprepo.LOCK, apprepo.PROJECT):
            self.assertIn(f"Git currently ignores {path}", out)
        self.assertIn("Setup cancelled", out)
        self.assertFalse(self.lock.exists())
        self.assertEqual(ignore.read_text(), ".tugboat/\n")
        write(ignore, "*.lock\n")
        out = self.menu("2", "1", "", "y", "", "")
        self.assertIn(f"Git currently ignores {apprepo.LOCK}", out)
        self.assertNotIn(f"Git currently ignores {apprepo.CONFIG}", out)
        self.assertEqual(ignore.read_text(), "*.lock\n")

    def test_ignored_guidance_file(self):
        skill = apprepo.PROJECT + "/skills/extra/SKILL.md"
        write(self.app / skill, "---\nname: extra\ndescription: Extra\n---\nGuidance.")
        write(self.app / ".gitignore", "SKILL.md\n")
        out = self.menu("2", "2", "", "shop", "", "n")
        self.assertIn(f"Git currently ignores {skill}", out)
        self.assertNotIn(f"Git currently ignores {apprepo.LOCK}", out)

    def test_cancel(self):
        for answers in (["2", "2", "", "shop", "cancel"], ["2", "1", "", "n"]):
            before = {p: p.read_bytes() for p in self.app.rglob("*") if p.is_file()}
            self.assertIn("Setup cancelled", self.menu(*answers))
            self.assertEqual(before, {p: p.read_bytes() for p in self.app.rglob("*") if p.is_file()})

    def test_enrollment_during_confirmation(self):
        def enroll(_):
            write(apprepo.enrollment(self.app), {"repo": "acme/shop", "platform": "ios"})
            return True

        with patch.object(prompts, "confirm", side_effect=enroll):
            self.assertIn("checkout changed", self.menu("2", "1", "", success=False))
        self.assertNotIn("Start locally", self.menu(success=False))
        self.assertFalse(self.lock.exists())
        self.assertTrue(apprepo.enrollment(self.app).exists())

    def test_changed_settings_need_a_new_preview(self):
        settings = self.app / layersync.SETTINGS

        def edit(_):
            write(settings, {"disableAllHooks": True})
            return True

        with patch.object(prompts, "confirm", side_effect=edit):
            self.assertIn("Files changed during preview", self.menu("2", "1", "", success=False))
        self.assertFalse(layerinit._pending(self.app).exists())
        self.assertFalse(self.lock.exists())
        self.assertEqual(json.loads(settings.read_text()), {"disableAllHooks": True})
        self.assertIn("hooks are disabled", self.menu("2", "1", "", "y", "", ""))

    def interrupt_install(self, platform=""):
        replace = layersync._replace

        def fail(path, data, mode):
            if path == self.app / layersync.MANIFEST:
                raise OSError("disk full")
            replace(path, data, mode)

        with patch.object(layersync, "_replace", side_effect=fail):
            self.assertIn("disk full", self.menu("2", "2", "", "shop", platform, "yes", success=False))
        self.assertFalse(self.lock.exists())
        self.assertFalse(self.config.exists())
        self.assertIn("tug init --resume", self.menu())

    def test_resume_preserves_new_enrollment(self):
        git("remote", "add", "origin", "https://github.com/acme/shop-ios", cwd=self.app)
        self.interrupt_install("ios")
        marker = apprepo.enrollment(self.app)
        write(marker, {"repo": "acme/shop-ios", "platform": "ios"})
        self.approve()
        pending = layerinit._pending(self.app)
        before = marker.read_bytes(), self.trust.read_bytes(), pending.read_bytes()
        self.assertIn("enrolled", self.cmd("init --resume", False))
        self.assertEqual(before, (marker.read_bytes(), self.trust.read_bytes(), pending.read_bytes()))
        self.assertFalse(self.lock.exists())
        self.assertFalse(self.config.exists())

    def test_failed_write_and_resume(self):
        self.interrupt_install()
        self.cmd("init --resume")
        self.assertIn("Ready.", self.cmd("init --check"))
        self.assertEqual(json.loads(self.config.read_text())["project"]["id"], "shop")
        self.assertFalse(localtasks._file(self.app).exists())

    def test_failed_check_stops_before_task(self):
        with patch.object(layerinit, "check", side_effect=TugError("Missing hooks")):
            out = self.menu("2", "1", "", "y", success=False)
        self.assertIn("Missing hooks", out)
        self.assertNotIn("Ready.", out)
        self.assertFalse(localtasks._file(self.app).exists())
