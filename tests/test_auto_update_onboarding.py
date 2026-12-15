import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tugboat import autoupdate, update
from tugboat.errors import TugError

from test_setup import SetupCase


class OfferTests(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        patches = (
            mock.patch.dict(os.environ, {"TUG_HOME": str(Path(holder.name) / "home")}),
            mock.patch("tugboat.prompts.interactive", return_value=True),
            mock.patch.object(update, "find_uv", return_value="/test/uv"),
            mock.patch.object(update, "installed_by_uv", return_value=True),
        )
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def offer(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            autoupdate.offer_onboarding()
        return out.getvalue()

    def test_saved_choices_are_reported_without_another_prompt_or_write(self):
        for enabled in (False, True):
            with contextlib.redirect_stdout(io.StringIO()):
                autoupdate.configure(enabled)
            file = autoupdate.setting_file()
            before = file.read_bytes(), file.stat().st_mtime_ns
            with mock.patch("tugboat.prompts.confirm", side_effect=AssertionError("asked again")):
                out = self.offer()
            self.assertIn("enabled" if enabled else "disabled", out)
            self.assertIn("--no-auto" if enabled else "--auto", out)
            self.assertEqual((file.read_bytes(), file.stat().st_mtime_ns), before)

    def test_unattended_or_unsupported_installations_do_not_ask_or_save_a_choice(self):
        with mock.patch("tugboat.prompts.confirm", side_effect=AssertionError("unexpected question")):
            with mock.patch("tugboat.prompts.interactive", return_value=False):
                self.assertEqual(self.offer(), "")
            with mock.patch.object(update, "find_uv", return_value=None):
                self.assertIn("manual updates", self.offer())
            with mock.patch.object(update, "installed_by_uv", return_value=False):
                self.assertIn("uv tool install", self.offer())
        self.assertFalse(autoupdate.setting_file().exists())

    def test_failure_to_save_the_choice_keeps_onboarding_available(self):
        with mock.patch("tugboat.prompts.confirm", return_value=True), \
                mock.patch.object(autoupdate, "configure", side_effect=OSError("read-only folder")):
            out = self.offer()
        self.assertIn("read-only folder", out)
        self.assertIn("continue onboarding", out)
        self.assertIn("tug update --auto", out)
        self.assertFalse(autoupdate.setting_file().exists())

    def test_an_unanswered_prompt_stops_without_saving_a_choice(self):
        with mock.patch("tugboat.prompts.confirm", side_effect=TugError("no answer")):
            with self.assertRaisesRegex(TugError, "no answer"):
                self.offer()
        self.assertIsNone(autoupdate.preference())


class DeveloperOnboardingTests(SetupCase):
    def setUp(self):
        super().setUp()
        for patch in (
            mock.patch.object(update, "find_uv", return_value="/test/uv"),
            mock.patch.object(update, "installed_by_uv", return_value=True),
            mock.patch.object(update, "run", side_effect=AssertionError("unexpected installation")),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def test_init_can_enable_updates_before_deferring_tool_setup_and_keeps_the_choice_on_resume(self):
        out = self.ok(self.ios, answers=["developer", "y", "", "y", "2"])
        self.assertIn("across all projects on this machine", out)
        self.assertLess(out.index("Automatic Tugboat updates"), out.index("Connect a coding tool now?"))
        self.assertTrue(autoupdate.enabled())
        self.assertFalse(self.log.exists())
        file = autoupdate.setting_file()
        before = file.read_bytes(), file.stat().st_mtime_ns
        out = self.ok(self.ios, "--resume", answers=["5"])
        self.assertIn("Automatic updates are enabled", out)
        self.assertFalse(any("Enable automatic" in question for question in self.questions))
        self.assertEqual((file.read_bytes(), file.stat().st_mtime_ns), before)
        self.assertEqual(self.git(self.ios, "status", "--porcelain"), "")

    def test_enter_keeps_manual_updates_and_saves_the_choice_for_other_projects(self):
        self.ok(self.ios, answers=["developer", "y", "", "", "2"])
        self.assertIs(autoupdate.preference(), False)
        from test_init import IOS_FILES, TEAM

        other = self.app("second-ios", IOS_FILES, "acme/shop-ios")
        out = self.ok(other, "--team-repo", TEAM, answers=["developer", "y", "", "2"])
        self.assertIn("Automatic updates are disabled", out)
        self.assertFalse(any("Enable automatic" in question for question in self.questions))
        self.assertIs(autoupdate.preference(), False)

    def test_scripted_init_and_read_only_checks_leave_the_choice_unset_then_resume_can_offer_it(self):
        for args, answers in (
            (("--yes",), []), (("--yes",), None), (("--check",), []), (("--resume",), None),
        ):
            self.ok(self.ios, *args, answers=answers)
            self.assertFalse(autoupdate.setting_file().exists())
            self.assertFalse(any("Enable automatic" in question for question in self.questions))
        self.assertEqual(self.tug(self.ios, "setup", "--check", answers=[])[0], 0)
        self.assertFalse(autoupdate.setting_file().exists())
        out = self.ok(self.ios, "--resume", answers=["y", "5"])
        self.assertIn("Automatic updates are enabled", out)
        self.assertTrue(autoupdate.enabled())
