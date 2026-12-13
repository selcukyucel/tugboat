"""Offline architecture probes. Run with PYTHONPATH=src python3 .north-starr/check_examples.py."""

import subprocess
import tempfile
import unittest
from pathlib import Path

from tugboat import decisions, formats, frontmatter, knowledge, strict_json, team_repo, teamcopy
from tugboat.errors import DataError

FIELDS = {
    "title": "Keep offline totals pending",
    "owner": "example-team",
    "repo": "example/shop-ios",
    "paths": ["Sources/Cart/**"],
    "last_verified": "2026-12-13",
}
BODY = "Keep the cached estimate pending until the server confirms it. Check the offline cart test."


class Compatibility(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_snapshot_excludes_dirty_and_untracked_text_and_distinguishes_links(self):
        def git(*args):
            return subprocess.check_output(["git", *args], cwd=self.root, timeout=10)

        git("init", "-q")
        cart = self.root / "Cart.swift"
        cart.write_text("pending\n")
        (self.root / "Link.swift").symlink_to(cart.name)
        git("add", "Cart.swift", "Link.swift")
        tree = git("write-tree").decode().strip()
        cart.write_text("edited\n")
        (self.root / "Other.swift").write_text("untracked\n")
        rows = git("ls-tree", "-rz", tree).rstrip(b"\0").split(b"\0")
        self.assertEqual(len(rows), 2)
        self.assertTrue(rows[0].startswith(b"100644 blob "))
        self.assertTrue(rows[1].startswith(b"120000 blob "))
        self.assertEqual(git("cat-file", "blob", tree + ":Cart.swift"), b"pending\n")

    def test_reviewed_note_passes_team_checks_and_reaches_only_the_intended_app_and_path(self):
        team = teamcopy.copy_path(self.root)
        team.mkdir(parents=True)
        team_repo.new_team_repo(team)
        target = team / "knowledge" / "offline.md"
        target.write_text(frontmatter.render(FIELDS, BODY))
        self.assertFalse(team_repo.check_team_repo(team).errors)
        loaded = knowledge.load(self.root)
        self.assertFalse(loaded.problems)
        ios = knowledge.notes_of(loaded.notes, "example/shop-ios")
        self.assertEqual(len(knowledge.matching(ios, [("Sources/Cart/Price.swift", False)])), 1)
        self.assertFalse(knowledge.matching(ios, [("Sources/Orders/Price.swift", False)]))
        self.assertFalse(knowledge.notes_of(loaded.notes, "example/shop-android"))

    def test_only_accepted_decisions_for_this_app_appear_as_guidance(self):
        folder = teamcopy.copy_path(self.root) / "decisions"
        folder.mkdir(parents=True)
        for number, status, app, choice in (
            (1, "superseded", "ios", "Use callbacks everywhere"),
            (2, "accepted", "ios", "Use async for new cart requests"),
            (3, "proposed", "ios", "Convert existing callbacks on every edit"),
            (4, "accepted", "android", "Use coroutines"),
        ):
            identifier = f"DEC-{number:04}"
            fields = dict(id=identifier, date=f"2026-12-0{number}", title=choice,
                          repo=f"example/shop-{app}", paths=["Sources/Cart/**"], status=status)
            body = f"## Context\n\nCart requests.\n\n## Options\n\nKeep or migrate.\n\n## Choice\n\n{choice}.\n\n## Reason\n\nLimit regression risk."
            (folder / f"{identifier}-requests.md").write_text(frontmatter.render(fields, body))
        records = decisions.load(self.root)
        self.assertFalse(records.problems)
        self.assertEqual(len(records.records), 4)
        guidance = decisions.render(records, FIELDS["repo"])
        self.assertIn("DEC-0002", guidance)
        self.assertIn("Sources/Cart/**", guidance)
        for excluded in ("DEC-0001", "DEC-0003", "DEC-0004"):
            self.assertNotIn(excluded, guidance)

    def test_one_scoped_note_can_distinguish_new_work_from_fixes_and_migration(self):
        team = teamcopy.copy_path(self.root)
        team.mkdir(parents=True)
        team_repo.new_team_repo(team)
        body = ("New requests use async. Keep existing callbacks for routine fixes.\n"
                "Convert only in a migration task. Check cancellation before removing the adapter.")
        note = team / "knowledge" / "cart-requests.md"
        note.write_text(frontmatter.render(dict(FIELDS, title="Cart request migration"), body))
        self.assertFalse(team_repo.check_team_repo(team).errors)
        notes = knowledge.notes_of(knowledge.load(self.root).notes, FIELDS["repo"])
        self.assertEqual(len(knowledge.matching(notes, [("Sources/Cart/Requests.swift", False)])), 1)
        self.assertFalse(knowledge.matching(notes, [("Sources/Payments/Requests.swift", False)]))
        self.assertIn(body, formats.validate_note(*frontmatter.parse(note.read_text()))["text"])

    def test_private_run_metadata_stays_out_of_note_headers(self):
        with self.assertRaises(DataError):
            formats.validate_note(dict(FIELDS, run_id="local"), BODY)

    def test_four_turn_chat_rejected(self):
        with self.assertRaises(DataError):
            formats.validate_note(FIELDS, "User: Price?\nAssistant: Pending.\nUser: Confirm?\nAssistant: Later.")

    def test_ambiguous_result_rejected(self):
        with self.assertRaises(DataError):
            strict_json.parse_json('{"coverage":"partial","coverage":"complete"}')


if __name__ == "__main__":
    unittest.main()
