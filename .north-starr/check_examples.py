"""Offline architecture probes. Run with PYTHONPATH=src python3 .north-starr/check_examples.py."""

import subprocess
import tempfile
import unittest
from pathlib import Path

from tugboat import formats, frontmatter, knowledge, strict_json, team_repo, teamcopy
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
