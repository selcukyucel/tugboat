"""Exercise the installed guide format against a disposable checkout."""

import contextlib
import io
import json
from unittest import mock

from tugboat import guide
from tugboat.errors import TugError
from tugboat.strict_json import parse_json
from test_sync import SyncCase, run


class GuideTests(SyncCase):
    def setUp(self):
        super().setUp()
        example = guide.TEMPLATE.parents[1] / "rendering.md"
        self.data = parse_json(example.read_text().split("```json\n")[1].split("```")[0])
        self.data["revision"] = self.git(self.work, "rev-parse", "HEAD")
        self.exclude = self.work / ".git/info/exclude"
        self.exclude.write_text("/.tugboat/\n")
        self.folder = self.work / ".tugboat/capture/bootstrap" / self.data["revision"]

    def test_discussion_and_help_do_not_start_discovery(self):
        with contextlib.chdir(self.work), mock.patch("tugboat.bootstrap.run") as scan, \
                mock.patch("tugboat.guide.write") as write, mock.patch("tugboat.apprepo.find_app_repo") as checkout:
            code, text, err = run("task", "route", "discussion")
            self.assertEqual((code, err), (0, ""))
            self.assertIn("Read only", text)
            for command in ("bootstrap", "guide"):
                self.assertEqual(run(command, "--help")[0], 0)
            scan.assert_not_called()
            write.assert_not_called()
            checkout.assert_not_called()
        self.assertFalse((self.work / ".tugboat").exists())

    def test_partial_guide(self):
        before = self.git(self.remote, "show-ref")
        self.data["patterns"] = "<script>bad()</script> {{TITLE}}"
        with contextlib.chdir(self.work), mock.patch("sys.stdin", io.StringIO(json.dumps(self.data))):
            code, out, err = run("guide")
        self.assertEqual((code, err), (0, ""), out)
        self.assertEqual(set(self.folder.iterdir()), {self.folder / "checkout.html", self.folder / "checkout.md"})
        for name in ("checkout.html", "checkout.md"):
            text = (self.folder / name).read_text()
            for value in ("partial", "1/2 reviewed", self.data["revision"], "Checkout.swift:8", "unavailable",
                          "Pricing failure handling remains unverified.", "&lt;script&gt;bad()", "{{TITLE}}", *guide.SECTIONS.values()):
                self.assertIn(value, text)
            self.assertNotIn("<script>bad()", text)
        self.assertEqual(before, self.git(self.remote, "show-ref"))
        self.assertEqual(self.git(self.work, "status", "--porcelain"), "")

    def test_status_follows_all_modules_and_gaps(self):
        self.data["modules"].pop()
        for output in guide.render(self.data):
            self.assertIn("partial", output)
        self.data["gaps"] = []
        for output in guide.render(self.data):
            self.assertIn("complete", output)
        self.data["modules"].append(self.data["modules"][0])
        with self.assertRaises(TugError):
            guide.render(self.data)

    def test_reject_escape_or_unverified_revision_before_writing(self):
        for changes in ({"slug": "../notes"}, {"revision": "HEAD"}, {"revision": "0" * 40}):
            with self.subTest(changes=changes), self.assertRaises(TugError):
                guide.write(self.work, self.data | changes)
        self.assertFalse((self.work / ".tugboat").exists())

    def test_unsafe_or_existing_destinations_never_replace_a_guide(self):
        self.exclude.write_text("*.html\n")
        with self.assertRaises(TugError):
            guide.write(self.work, self.data)
        self.assertFalse(self.folder.exists())
        self.exclude.write_text("/.tugboat/\n")
        self.folder.mkdir(parents=True)
        draft = self.folder / "checkout.md"
        draft.write_text("Human edits")
        with self.assertRaises(TugError):
            guide.write(self.work, self.data)
        self.assertEqual(draft.read_text(), "Human edits")
        self.assertFalse(draft.with_suffix(".html").exists())
        self.git(self.work, "add", "-f", str(draft))
        draft.unlink()
        with self.assertRaises(TugError):
            guide.write(self.work, self.data)
        self.assertFalse(draft.exists())

    def test_link_and_broken_navigation_block_rendering(self):
        (self.work / ".tugboat").symlink_to(self.tmp)
        with self.assertRaises(TugError):
            guide.write(self.work, self.data)
        self.assertFalse((self.tmp / "capture").exists())
        broken = self.tmp / "broken.html"
        broken.write_text(guide.TEMPLATE.read_text().replace('id="start"', 'id="missing"'))
        with mock.patch.object(guide, "TEMPLATE", broken), self.assertRaisesRegex(TugError, "navigation"):
            guide.render(self.data)
